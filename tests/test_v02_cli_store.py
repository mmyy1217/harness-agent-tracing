"""Comprehensive tests for v0.2 CLI, store, runner, ingest, doctor, upgrade, and render --all."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest import mock

import harness_tracer
from harness_tracer.cli import main as cli_main
from harness_tracer.graph import build_dag
from harness_tracer.ingest import ingest_payload
from harness_tracer.runner import infer_phase_and_primitive
from harness_tracer.store import TraceStore


def _capture_cli(argv):
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        rc = cli_main(argv)
    return rc, stdout.getvalue(), stderr.getvalue()


def test_attempt_code_from_reason_isolation_and_inline_from_reason(tmp_path: Path):
    base_dir = tmp_path / ".agent-tracing"
    assert cli_main(["--dir", str(base_dir), "init", "Reason isolation", "--id", "t1"]) == 0
    assert cli_main(["--dir", str(base_dir), "attempt", "Base", "--id", "A1", "--no-git"]) == 0
    assert cli_main(["--dir", str(base_dir), "attempt", "Failed try", "--id", "A2", "--no-git"]) == 0

    # --pivot + --code-from + --reason: causal reason must NOT leak onto code_from edge
    assert (
        cli_main(
            [
                "--dir", str(base_dir),
                "attempt", "Pivot with clean code base",
                "--id", "A3",
                "--pivot", "A2",
                "--code-from", "A1",
                "--reason", "A2 spilled registers",
                "--no-git",
            ]
        )
        == 0
    )

    # --code-from with explicit --code-reason and --from SRC:EDGE_TYPE:REASON
    assert (
        cli_main(
            [
                "--dir", str(base_dir),
                "attempt", "Inline reasons",
                "--id", "A4",
                "--from", "A2:motivated_by:Inline causal note: with colon",
                "--code-from", "A1",
                "--code-reason", "Clean A1 kernel template",
                "--reason", "Fallback causal reason",
                "--no-git",
            ]
        )
        == 0
    )

    store = TraceStore(base_dir=base_dir, trace_id="t1")
    edges = [e for e in store.load_events() if e["type"] == "edge_added"]
    by_pair = {(e["source"], e["target"], e["edge_type"]): e["reason"] for e in edges}

    assert by_pair[("A2", "A3", "pivoted_from")] == "A2 spilled registers"
    assert by_pair[("A1", "A3", "code_from")] == "Reuse code base from A1"
    assert by_pair[("A2", "A4", "motivated_by")] == "Inline causal note: with colon"
    assert by_pair[("A1", "A4", "code_from")] == "Clean A1 kernel template"


def test_current_attempt_per_actor_and_cli_fallbacks(tmp_path: Path):
    base_dir = tmp_path / ".agent-tracing"
    store = TraceStore(base_dir=base_dir, workspace_root=tmp_path)
    store.init_trace("Current attempt context", trace_id="t1")

    assert store.get_current_attempt() is None
    store.add_attempt("Main A1", attempt_id="A1", capture_git=False, actor="main")
    store.add_attempt("Worker A2", attempt_id="A2", capture_git=False, actor="worker1")

    assert store.get_current_attempt("main") == "A1"
    assert store.get_current_attempt("worker1") == "A2"
    assert store.current_attempts_path.exists()

    store.set_current_attempt("A2", actor="main")
    assert store.get_current_attempt("main") == "A2"
    store.set_current_attempt("A1", actor="main")

    # CLI commands omitting --attempt should attach to current_attempt ("A1" for main)
    assert cli_main(["--dir", str(base_dir), "phase", "start", "analysis"]) == 0
    assert cli_main(["--dir", str(base_dir), "action", "use_skill", "Read skill"]) == 0
    assert cli_main(["--dir", str(base_dir), "evidence", "Roofline bound"]) == 0
    assert cli_main(["--dir", str(base_dir), "result", "Acc check", "--status", "passed"]) == 0
    assert (
        cli_main(
            [
                "--dir", str(base_dir),
                "run", "--phase", "eval", "--primitive", "eval_perf",
                "--", sys.executable, "-c", "print('ok')",
            ]
        )
        == 0
    )
    # update with omitted attempt_id updates current_attempt
    assert cli_main(["--dir", str(base_dir), "update", "--status", "improved", "--summary", "Fast"]) == 0

    # --no-attempt detaches from current_attempt; explicit --attempt overrides
    assert cli_main(["--dir", str(base_dir), "action", "web_search", "Detached", "--no-attempt"]) == 0
    assert cli_main(["--dir", str(base_dir), "action", "write_kernel", "Explicit A2", "--attempt", "A2"]) == 0

    events = store.load_events()
    ph_ev = next(e for e in events if e["type"] == "phase_started")
    assert ph_ev["attempt_id"] == "A1"

    act_by_title = {e["title"]: e for e in events if e["type"] == "action_recorded"}
    assert act_by_title["Read skill"]["attempt_id"] == "A1"
    assert act_by_title["Detached"]["attempt_id"] is None
    assert act_by_title["Explicit A2"]["attempt_id"] == "A2"

    ev_rec = next(e for e in events if e["type"] == "evidence_recorded")
    assert ev_rec["attempt_id"] == "A1"

    res_recs = [e for e in events if e["type"] == "result_recorded"]
    assert len(res_recs) == 2
    assert all(r["attempt_id"] == "A1" for r in res_recs)

    upd_ev = next(e for e in events if e["type"] == "attempt_updated")
    assert upd_ev["attempt_id"] == "A1"
    assert upd_ev["status"] == "improved"


def test_global_cli_flags_before_and_after_subcommands(tmp_path: Path):
    base_dir = tmp_path / ".agent-tracing"
    # Flags AFTER subcommand
    rc, out, _ = _capture_cli(["init", "Flag Order", "--id", "t-flags", "--dir", str(base_dir), "--json"])
    assert rc == 0
    assert json.loads(out)["trace_id"] == "t-flags"

    # Mix: --dir before, --actor and --json after
    rc, out, _ = _capture_cli(
        ["--dir", str(base_dir), "attempt", "First", "--id", "A1", "--no-git", "--actor", "agent-x", "--json"]
    )
    assert rc == 0
    ev = json.loads(out)
    assert ev["actor"] == "agent-x"

    # --json BEFORE subcommand must NOT be clobbered by subparser defaults
    rc, out, _ = _capture_cli(["--dir", str(base_dir), "--json", "show"])
    assert rc == 0
    dag1 = json.loads(out)
    assert dag1["meta"]["trace_id"] == "t-flags"

    # --json AFTER subcommand
    rc, out, _ = _capture_cli(["show", "--dir", str(base_dir), "--trace", "t-flags", "--json"])
    assert rc == 0
    dag2 = json.loads(out)
    assert dag2["meta"]["trace_id"] == "t-flags"

    # Nested subcommand (phase start) with flags after
    rc, out, _ = _capture_cli(
        ["phase", "start", "edit", "--dir", str(base_dir), "--actor", "agent-x", "--json"]
    )
    assert rc == 0
    ph = json.loads(out)
    assert ph["actor"] == "agent-x"
    assert ph["attempt_id"] == "A1"


def test_config_defaults_and_smart_run_inference(tmp_path: Path):
    # Verify all 5 inference categories
    assert infer_phase_and_primitive(["nvcc", "kernel.cu"]) == ("compile", "compile")
    assert infer_phase_and_primitive(["make", "build"]) == ("compile", "compile")
    assert infer_phase_and_primitive(["cmake", "--build", "out"]) == ("compile", "compile")
    assert infer_phase_and_primitive(["pytest", "-q"]) == ("eval", "eval_accuracy")
    assert infer_phase_and_primitive(["python3", "scripts/verify_accuracy.py"]) == ("eval", "eval_accuracy")
    assert infer_phase_and_primitive(["python3", "bench_gemm.py"]) == ("eval", "eval_perf")
    assert infer_phase_and_primitive(["ncu", "./build/bench"]) == ("profile", "run_profiler")
    assert infer_phase_and_primitive(["nsys", "profile", "./app"]) == ("profile", "run_profiler")
    assert infer_phase_and_primitive(["python3", "run_simulator.py"]) == ("simulate", "run_simulator")

    base_dir = tmp_path / ".agent-tracing"
    base_dir.mkdir(parents=True)
    metrics_json = tmp_path / "metrics.json"
    (base_dir / "config.json").write_text(
        json.dumps(
            {
                "default_target": "CUDA H100",
                "default_metric": "latency_ms",
                "default_metric_json": str(metrics_json),
                "default_metric_regex": [r"gflops=gflops:\s*([0-9.]+)"],
            }
        ),
        encoding="utf-8",
    )

    store = TraceStore(base_dir=base_dir, workspace_root=tmp_path)
    cfg = store.load_config()
    assert cfg["default_target"] == "CUDA H100"

    # init picks up default_target and default_metric
    rc, out, _ = _capture_cli(["--dir", str(base_dir), "--json", "init", "Config Test", "--id", "cfg1"])
    assert rc == 0
    meta = json.loads(out)
    assert meta["target"] == "CUDA H100"
    assert meta["primary_metric"] == "latency_ms"

    assert cli_main(["--dir", str(base_dir), "attempt", "A1", "--id", "A1", "--no-git"]) == 0

    # 1) Compile command inferred from token 'compile': should NOT attach missing metrics_json
    rc, out, _ = _capture_cli(
        [
            "--dir", str(base_dir), "--json",
            "run", "--", sys.executable, "-c", "print('compile ok')", "compile",
        ]
    )
    assert rc == 0
    compile_ev = json.loads(out)["event"]
    assert compile_ev["phase"] == "compile"
    assert compile_ev["primitive"] == "compile"
    assert compile_ev["metrics"] == {}

    # 2) Bench command inferred -> eval_perf; metrics.json doesn't exist yet -> safe, no missing artifact
    rc, out, _ = _capture_cli(
        [
            "--dir", str(base_dir), "--json",
            "run", "--", sys.executable, "-c", "print('gflops: 99.5')", "bench",
        ]
    )
    assert rc == 0
    bench1_ev = json.loads(out)["event"]
    assert bench1_ev["phase"] == "eval"
    assert bench1_ev["primitive"] == "eval_perf"
    assert bench1_ev["metrics"] == {"gflops": 99.5}
    assert all(a["kind"] != "metrics_json" for a in bench1_ev["artifacts"])

    # 3) Bench command that writes metrics.json -> automatically picks up both JSON and regex metrics
    writer_code = f"import json; open({str(metrics_json)!r}, 'w').write(json.dumps({{'latency_ms': 0.42}})); print('gflops: 120.0')"
    rc, out, _ = _capture_cli(
        [
            "--dir", str(base_dir), "--json",
            "run", "--", sys.executable, "-c", writer_code, "bench",
        ]
    )
    assert rc == 0
    bench2_ev = json.loads(out)["event"]
    assert bench2_ev["metrics"]["latency_ms"] == 0.42
    assert bench2_ev["metrics"]["gflops"] == 120.0


def test_version_doctor_repair_upgrade_and_render_all(tmp_path: Path):
    assert harness_tracer.__version__ == "0.2.0"

    # --version / -V exits 0 and prints 0.2.0
    for flag in ("--version", "-V"):
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                cli_main([flag])
            assert False, "Expected SystemExit from --version"
        except SystemExit as exc:
            assert exc.code == 0
        assert "0.2.0" in buf.getvalue()

    # Set up workspace with a symlinked skill mount and two traces
    skill_src = tmp_path / "skill_repo"
    skill_src.mkdir()
    (skill_src / "SKILL.md").write_text("# skill\n", encoding="utf-8")
    mount_dir = tmp_path / ".agents" / "skills"
    mount_dir.mkdir(parents=True)
    (mount_dir / "harness-tracer").symlink_to(skill_src)

    base_dir = tmp_path / ".agent-tracing"
    orig_cwd = os.getcwd()
    try:
        os.chdir(tmp_path)
        assert cli_main(["--dir", str(base_dir), "init", "Trace One", "--id", "t1"]) == 0
        assert cli_main(["--dir", str(base_dir), "attempt", "A1", "--no-git"]) == 0
        assert cli_main(["--dir", str(base_dir), "init", "Trace Two", "--id", "t2"]) == 0
        assert cli_main(["--dir", str(base_dir), "attempt", "B1", "--no-git"]) == 0

        # render --all renders both traces
        rc, out, _ = _capture_cli(["--dir", str(base_dir), "render", "--all", "--json"])
        assert rc == 0
        res = json.loads(out)
        assert res["count"] == 2
        assert (base_dir / "traces" / "t1" / "index.html").exists()
        assert (base_dir / "traces" / "t2" / "index.html").exists()

        # doctor healthy
        rc, out, _ = _capture_cli(["--dir", str(base_dir), "doctor", "--json"])
        assert rc == 0
        rep = json.loads(out)
        assert rep["version"] == "0.2.0"
        assert rep["skill_mount"]["status"] == "ok"
        assert any(m["mode"] == "symlink" and m["skill_md"] for m in rep["skill_mount"]["mounts"])
        assert rep["trace"]["status"] == "ok"

        # Corrupt events.jsonl on active trace t2
        events_path = base_dir / "traces" / "t2" / "events.jsonl"
        with events_path.open("a", encoding="utf-8") as f:
            f.write("{corrupt json line\n")

        rc, out, _ = _capture_cli(["--dir", str(base_dir), "doctor", "--json"])
        assert rc == 1
        rep = json.loads(out)
        assert rep["trace"]["status"] == "corrupt"
        assert len(rep["trace"]["invalid_lines"]) == 1

        # doctor --repair creates .bak and keeps valid lines
        rc, out, _ = _capture_cli(["--dir", str(base_dir), "doctor", "--repair", "--json"])
        assert rc == 0
        rep = json.loads(out)
        assert rep["trace"]["status"] == "repaired"
        assert rep["trace"]["repaired"] is True
        assert rep["trace"]["dropped_lines"] == 1
        assert (events_path.with_name("events.jsonl.bak")).exists()

        # Subsequent doctor passes cleanly
        rc, out, _ = _capture_cli(["--dir", str(base_dir), "doctor", "--json"])
        assert rc == 0
        assert json.loads(out)["trace"]["status"] == "ok"
    finally:
        os.chdir(orig_cwd)

    # upgrade (mock subprocess.run to avoid network/git mutation in worktree)
    fake_proc = subprocess.CompletedProcess(["git", "pull", "--ff-only"], 0, "Already up to date.\n", "")
    with mock.patch("harness_tracer.cli.subprocess.run", return_value=fake_proc) as mocked_run:
        rc, out, _ = _capture_cli(["upgrade", "--json"])
        assert rc == 0
        up = json.loads(out)
        assert up["status"] == "ok"
        assert "Already up to date." in up["stdout"]
        mocked_run.assert_called_once()
        assert mocked_run.call_args[0][0] == ["git", "pull", "--ff-only"]


def test_batch_locked_ingest_and_windows_fcntl_fallback(tmp_path: Path):
    base_dir = tmp_path / ".agent-tracing"
    store = TraceStore(base_dir=base_dir, workspace_root=tmp_path)
    store.init_trace("Batch ingest", trace_id="b1")

    payload = {
        "schema": "agent-tracing/ingest@1",
        "primitives": [{"name": "custom_op", "category": "custom"}],
        "attempts": [
            {"id": "A1", "title": "First", "status": "passed", "metrics": {"latency_ms": 2.0}},
            {
                "id": "A2",
                "title": "Second",
                "status": "improved",
                "relations": [{"source": "A1", "type": "motivated_by", "reason": "faster"}],
                "metrics": {"latency_ms": 1.0},
            },
        ],
        "actions": [{"attempt_id": "A1", "primitive": "write_kernel", "title": "Edit"}],
        "evidence": [{"attempt_id": "A1", "title": "Profile finding"}],
        "results": [{"attempt_id": "A2", "title": "Bench", "status": "improved"}],
        "phases": [{"attempt_id": "A1", "phase": "analysis", "started_at": "2026-11-25T00:00:00+00:00", "ended_at": "2026-11-25T00:00:10+00:00"}],
        "edges": [{"source": "A1", "target": "A2", "type": "code_from", "reason": "base"}],
    }

    fsync_calls = []
    real_fsync = os.fsync

    def counting_fsync(fd):
        fsync_calls.append(fd)
        return real_fsync(fd)

    # Count actual disk loads inside ingest_payload
    load_calls = []
    real_open = Path.open

    def tracking_open(self_path, *args, **kwargs):
        if self_path == store.events_path and (not args or "r" in str(args[0])):
            load_calls.append(self_path)
        return real_open(self_path, *args, **kwargs)

    with mock.patch("harness_tracer.store.os.fsync", side_effect=counting_fsync):
        with mock.patch.object(Path, "open", tracking_open):
            counts = ingest_payload(store, payload)

    assert counts["attempts"] == 2
    assert counts["results"] == 1
    assert counts["phases"] == 1
    # Single events.jsonl read + single events.jsonl fsync (+ 1 fsync for atomic current_attempts.json)
    assert len(load_calls) == 1
    assert len(fsync_calls) <= 2

    dag = build_dag(store)
    assert [a["id"] for a in dag["attempts"]] == ["A1", "A2"]
    assert store.get_current_attempt() == "A2"

    # Windows-safe fcntl=None fallback must work seamlessly
    with mock.patch("harness_tracer.store.fcntl", None):
        ev = store.add_action("write_kernel", "No-fcntl action", attempt_id="A2")
        assert ev["title"] == "No-fcntl action"
        assert len(store.load_events()) > 0


def test_attempt_from_auto_infers_code_from_unless_overridden(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    assert cli_main(["--dir", str(base), "init", "Auto CodeFrom", "--id", "auto-cf"]) == 0
    assert cli_main(["--dir", str(base), "attempt", "Baseline", "--no-git"]) == 0
    # --from A1 auto-infers code_from=A1
    assert cli_main(["--dir", str(base), "attempt", "Step 2", "--from", "A1", "--reason", "coalesce", "--no-git"]) == 0
    # --pivot A2 alone does NOT auto-infer code_from=A2
    assert cli_main(["--dir", str(base), "attempt", "Step 3", "--pivot", "A2", "--reason", "regressed", "--no-git"]) == 0
    # --from A2 --no-code-from suppresses auto code_from
    assert cli_main(["--dir", str(base), "attempt", "Step 4", "--from", "A2", "--no-code-from", "--no-git"]) == 0

    store = TraceStore(base_dir=base, trace_id="auto-cf")
    dag = build_dag(store)
    edges = {(e["source"], e["target"], e["type"]) for e in dag["edges"]}
    assert ("A1", "A2", "motivated_by") in edges
    assert ("A1", "A2", "code_from") in edges
    assert ("A2", "A3", "pivoted_from") in edges
    assert ("A2", "A3", "code_from") not in edges
    assert ("A2", "A4", "motivated_by") in edges
    assert ("A2", "A4", "code_from") not in edges


def test_init_language_default_and_override(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    assert cli_main(["--dir", str(base), "init", "ZH Default", "--id", "lang-zh"]) == 0
    assert TraceStore(base_dir=base, trace_id="lang-zh").load_meta()["language"] == "zh-CN"

    assert cli_main(["--dir", str(base), "init", "EN Explicit", "--id", "lang-en", "--lang", "en"]) == 0
    assert TraceStore(base_dir=base, trace_id="lang-en").load_meta()["language"] == "en"

    (base / "config.json").write_text(json.dumps({"default_language": "en"}), encoding="utf-8")
    assert cli_main(["--dir", str(base), "init", "EN From Config", "--id", "lang-cfg"]) == 0
    assert TraceStore(base_dir=base, trace_id="lang-cfg").load_meta()["language"] == "en"
