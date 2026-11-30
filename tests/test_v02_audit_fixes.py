"""Regression tests for the system audit + Codex peer-review fixes."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

from harness_tracer.cli import main as cli_main
from harness_tracer.graph import build_dag
from harness_tracer.ingest import ingest_payload
from harness_tracer.renderer import render_html
from harness_tracer.runner import _extract_regex_metrics, run_wrapped_command
from harness_tracer.store import TraceStore


def _ts(base: datetime, sec: float) -> str:
    return (base + timedelta(seconds=sec)).isoformat()


def test_unresolved_accuracy_failure_cannot_win_best_attempt(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Correctness guard", primary_metric="latency_ms")
    store.add_attempt("Broken fast kernel", attempt_id="A1", capture_git=False)
    store.add_result("Verify", "failed", attempt_id="A1", primitive="eval_accuracy")
    store.add_result(
        "Bench", "passed", attempt_id="A1", primitive="eval_perf", metrics={"latency_ms": 0.01}
    )

    dag = build_dag(store)
    assert dag["attempts"][0]["status"] == "failed"
    assert dag["best_attempt_id"] is None


def test_runner_handles_missing_binary_invalid_utf8_and_non_finite_metrics(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Runner hardening")
    store.add_attempt("Test", attempt_id="A1", capture_git=False)

    # 1. Missing binary records a failed result instead of raising FileNotFoundError
    rc, ev = run_wrapped_command(
        store,
        ["definitely_nonexistent_binary_xyz_12345", "--flag"],
        attempt_id="A1",
        echo=False,
    )
    assert rc == 127
    assert ev["status"] == "failed"
    assert "definitely_nonexistent_binary_xyz_12345" in ev["target"]

    # 2. Invalid UTF-8 bytes do not kill the drain thread or lose captured log
    rc2, ev2 = run_wrapped_command(
        store,
        [sys.executable, "-c", 'import os; os.write(1, b"before\\xffafter\\n")'],
        attempt_id="A1",
        echo=False,
    )
    assert rc2 == 0
    log_path = store.artifacts_dir / ev2["artifacts"][0]["path"]
    log_text = log_path.read_text(encoding="utf-8")
    assert "before" in log_text and "after" in log_text

    # 3. Non-finite float (1e999 -> Infinity) stays string / never produces invalid JSON
    metrics = _extract_regex_metrics("latency 1e999", [r"latency_ms=latency (.+)"])
    assert metrics["latency_ms"] == "1e999"
    json.dumps(metrics, allow_nan=False)


def test_block_start_uses_current_attempt_and_add_attempt_closes_prev_phase(tmp_path: Path):
    base_dir = tmp_path / ".agent-tracing"
    assert cli_main(["--dir", str(base_dir), "init", "Block & Phase", "--id", "bp"]) == 0
    assert cli_main(["--dir", str(base_dir), "attempt", "First", "--id", "A1", "--no-git"]) == 0
    assert cli_main(["--dir", str(base_dir), "phase", "start", "analysis"]) == 0
    assert cli_main(["--dir", str(base_dir), "block", "start", "loop", "Fix loop"]) == 0
    # Creating A2 should auto-close A1's dangling analysis phase
    assert cli_main(["--dir", str(base_dir), "attempt", "Second", "--id", "A2", "--no-git"]) == 0

    store = TraceStore(base_dir=base_dir, trace_id="bp")
    dag = build_dag(store)
    a1 = dag["attempts"][0]
    assert len(a1["blocks"]) == 1
    assert a1["blocks"][0]["title"] == "Fix loop"
    assert a1["timeline"][0]["open"] is False


def test_stale_default_metric_json_ignored_on_verify_and_old_mtime(tmp_path: Path):
    base_dir = tmp_path / ".agent-tracing"
    base_dir.mkdir(parents=True)
    stale_metrics = tmp_path / "metrics.json"
    stale_metrics.write_text(json.dumps({"latency_ms": 9.99}), encoding="utf-8")
    # Backdate mtime by 60 seconds so it's clearly stale
    old_t = stale_metrics.stat().st_mtime - 60
    os.utime(stale_metrics, (old_t, old_t))
    (base_dir / "config.json").write_text(
        json.dumps({"default_metric_json": str(stale_metrics)}), encoding="utf-8"
    )

    assert cli_main(["--dir", str(base_dir), "init", "Stale guard", "--id", "sg"]) == 0
    assert cli_main(["--dir", str(base_dir), "attempt", "A1", "--id", "A1", "--no-git"]) == 0
    # eval_accuracy (verify) must NOT read default_metric_json
    rc = cli_main(
        ["--dir", str(base_dir), "run", "--primitive", "eval_accuracy", "--", sys.executable, "-c", "print('verify ok')"]
    )
    assert rc == 0
    # eval_perf that does not rewrite the stale metrics.json must NOT read the stale file either
    rc2 = cli_main(
        ["--dir", str(base_dir), "run", "--primitive", "eval_perf", "--", sys.executable, "-c", "print('bench no write')"]
    )
    assert rc2 == 0

    dag = build_dag(TraceStore(base_dir=base_dir, trace_id="sg"))
    assert dag["attempts"][0]["metrics"] == {}


def test_init_overwrite_guard_and_ingest_schema_validation(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Initial", trace_id="same")
    store.add_attempt("A1", attempt_id="A1", capture_git=False)

    try:
        store.init_trace("Relabeled", trace_id="same")
        assert False, "Expected FileExistsError when reinitializing non-empty trace without overwrite=True"
    except FileExistsError:
        pass

    store.init_trace("Relabeled", trace_id="same", overwrite=True)
    assert store.load_events() == []

    try:
        ingest_payload(store, {"schema": "agent-tracing/ingest@99", "attempts": []})
        assert False, "Expected ValueError on unsupported ingest schema"
    except ValueError:
        pass


def test_merge_node_depth_propagates_to_tree_descendants_and_artifact_links(tmp_path: Path):
    html_text = render_html({"meta": {"title": "Merge"}, "attempts": [], "edges": [], "global_profiling": {}})
    assert "function pushSubtreeDepth(" in html_text
    assert "function artifactHref(" in html_text

    # Run actual Node.js probe on computeTreeX to verify merge depth never inverts parent -> child
    js_body = html_text.split("function computeTreeX(", 1)[1].split("function roundedOrthogonalPath(", 1)[0]
    probe = (
        "const NODE_W = 256, TREE_H_GAP = 76;\n"
        "function computeTreeX(" + js_body + "\n"
        'const attempts = ["A1", "A2", "A3", "A4", "A5"].map(id => ({id}));\n'
        'const edge = (source, target, kind = "causal", type = "motivated_by") => ({source, target, kind, type});\n'
        'const edges = [edge("A1","A2"), edge("A2","A3"), edge("A1","A4","code","code_from"), edge("A3","A4","causal","absorbed"), edge("A4","A5")];\n'
        "const {depth} = computeTreeX(attempts, edges);\n"
        "if (!(depth.A5 > depth.A4 && depth.A4 > depth.A3)) throw new Error(JSON.stringify(depth));\n"
    )
    subprocess.run(["node", "-e", probe], check=True)


def test_long_pause_excluded_from_unattributed_and_handoff_does_not_inflate_prev_phase(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Pause & Handoff", trace_id="pause")
    t0 = datetime(2026, 11, 25, 0, 0, 0, tzinfo=timezone.utc)

    # A1 compiles at t=0..10s, then user pauses 2 hours (7200s), then runs bench at t=7210..7220s
    store.add_attempt("Paused attempt", attempt_id="A1", capture_git=False, ts=_ts(t0, 0))
    store.add_result(
        "Compile", "passed", attempt_id="A1", primitive="compile", phase="compile",
        started_at=_ts(t0, 0), ended_at=_ts(t0, 10), duration_s=10.0, ts=_ts(t0, 10),
    )
    store.add_result(
        "Bench after 2h pause", "passed", attempt_id="A1", primitive="eval_perf", phase="eval",
        started_at=_ts(t0, 7210), ended_at=_ts(t0, 7220), duration_s=10.0, ts=_ts(t0, 7220),
    )
    # Leave a dangling open phase on A1 from t=7220 (2 hours ago relative to live now)
    store.start_phase("analysis", attempt_id="A1", ts=_ts(t0, 7220))
    # Live handoff creates A2 (ts=None -> utc_now(), which is far after t0):
    # A1's dangling phase must be closed at A1's last activity (t=7220), NOT utc_now()!
    store.add_attempt("Resumed attempt", attempt_id="A2", capture_git=False)

    dag = build_dag(store)
    a1 = dag["attempts"][0]
    assert a1["phase_summary"].get("compile") == 10.0
    assert a1["phase_summary"].get("eval") == 10.0
    assert "unattributed" not in a1["phase_summary"]
    assert a1["stats"]["paused_s"] == 7200.0
    assert a1["stats"]["total_duration_s"] == 20.0
    # Auto-closed dangling analysis phase must have 0s duration (closed at last activity, not inflated)
    analysis_spans = [sp for sp in a1["timeline"] if sp["phase"] == "analysis"]
    assert len(analysis_spans) == 1
    assert analysis_spans[0]["open"] is False
    assert analysis_spans[0]["duration_s"] == 0.0
