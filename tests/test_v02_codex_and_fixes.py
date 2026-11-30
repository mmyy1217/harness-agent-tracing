"""Tests for small-artifact snapshotting, Codex/sandbox result fallback, checker, phase colors, and duration rounding."""

import json
from pathlib import Path
import sys
from zipfile import ZipFile

from harness_tracer.checker import check_trace
from harness_tracer.cli import main as cli_main
from harness_tracer.exporters import _fmt_dur, export_bundle
from harness_tracer.graph import build_dag
from harness_tracer.primitives import PHASE_COLORS, phase_color
from harness_tracer.renderer import render_html
from harness_tracer.runner import _is_sandbox_network_block, run_wrapped_command
from harness_tracer.store import TraceStore


def test_result_evidence_action_auto_snapshot_and_bundle(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    res_json = tmp_path / "results.json"
    res_json.write_text(json.dumps({"latency_ms": 1.045, "speedup": 1.48}), encoding="utf-8")
    job_log = tmp_path / "job.log"
    job_log.write_text("kernel ok\nlatency=1.045ms\n", encoding="utf-8")
    ev_note = tmp_path / "note.txt"
    ev_note.write_text("MTE2 91.8%\n", encoding="utf-8")
    big_dump = tmp_path / "big.bin"
    big_dump.write_bytes(b"x" * 70000)

    assert cli_main(["--dir", str(base), "init", "RMSNorm", "--metric", "latency_ms"]) == 0
    assert cli_main(["--dir", str(base), "attempt", "Tiled SIMD"]) == 0
    assert (
        cli_main(
            [
                "--dir",
                str(base),
                "result",
                "Remote benchmark",
                "--status",
                "improved",
                "--primitive",
                "eval_perf",
                "--phase",
                "eval_perf",
                "--target",
                "python3 tools/run_blue.py rmsnorm benchmark",
                "--started-at",
                "2026-11-26T16:40:00+00:00",
                "--ended-at",
                "2026-11-26T16:41:10+00:00",
                "--metric-json",
                str(res_json),
                "--log",
                str(job_log),
            ]
        )
        == 0
    )
    assert cli_main(["--dir", str(base), "evidence", "Profile finding", "--artifact", str(ev_note)]) == 0
    assert cli_main(["--dir", str(base), "update", "--status", "improved", "--metric", "latency_ms=1.045"]) == 0
    assert cli_main(["--dir", str(base), "render"]) == 0

    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    dag = build_dag(store)
    items = dag["attempts"][0]["items"]
    res_item = next(it for it in items if it["kind"] == "result")
    assert res_item["target"] == "python3 tools/run_blue.py rmsnorm benchmark"
    assert res_item["duration_s"] == 70.0
    assert res_item["metrics"]["latency_ms"] == 1.045
    assert res_item["metrics"]["speedup"] == 1.48
    assert all(a.get("snapshot") for a in res_item["artifacts"])
    assert any(a["kind"] == "command_log" for a in res_item["artifacts"])
    assert any(a["kind"] == "metrics_json" for a in res_item["artifacts"])

    ev_item = next(it for it in items if it["kind"] == "evidence")
    assert ev_item["artifacts"][0].get("snapshot")

    # All small artifacts are snapshotted -> check --final passes with 0 findings
    report = check_trace(store, final=True)
    assert report["ok"] is True

    # Exported bundle contains all snapshotted artifacts
    bundle = tmp_path / "handoff.zip"
    export_bundle(store, bundle)
    with ZipFile(bundle, "r") as zf:
        names = zf.namelist()
    assert any("results.json" in n and "/artifacts/" in n for n in names)
    assert any("job.log" in n and "/artifacts/" in n for n in names)
    assert any("note.txt" in n and "/artifacts/" in n for n in names)

    # Attaching a large (>64KB) or --no-snapshot artifact triggers unsnapshotted_artifacts in check --final
    assert cli_main(["--dir", str(base), "evidence", "Big profiler dump", "--artifact", str(big_dump)]) == 0
    assert cli_main(["--dir", str(base), "render"]) == 0
    report2 = check_trace(store, final=True)
    rules = [f["rule"] for f in report2["findings"]]
    assert "unsnapshotted_artifacts" in rules

    # --no-snapshot skips copying even for small files
    small2 = tmp_path / "small2.txt"
    small2.write_text("tiny\n", encoding="utf-8")
    assert (
        cli_main(["--dir", str(base), "action", "analyze", "Ref only", "--artifact", str(small2), "--no-snapshot"])
        == 0
    )
    events = store.load_events()
    act_ev = [e for e in events if e["type"] == "action_recorded"][-1]
    assert "snapshot" not in act_ev["artifacts"][0]


def test_sandbox_network_block_detection_and_hint(tmp_path: Path, capsys):
    assert _is_sandbox_network_block("ssh: connect to host 1.2.3.4 port 22: Operation not permitted\n")
    assert _is_sandbox_network_block("Control socket connect(/tmp/s): Operation not permitted\n")
    assert not _is_sandbox_network_block("AssertionError: max diff 1e-2 > 1e-4\n")

    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Sandbox test")
    store.add_attempt("A1")
    rc, _ = run_wrapped_command(
        store,
        [sys.executable, "-c", "import sys; sys.stderr.write('ssh: connect to host x port 22: Operation not permitted\\n'); sys.exit(255)"],
        echo=True,
    )
    assert rc == 255
    captured = capsys.readouterr()
    assert "[trace-hint]" in captured.err
    assert "沙箱" in captured.err


def test_phase_colors_and_duration_rounding(tmp_path: Path):
    # Distinct colors for eval_perf, eval_accuracy, preflight, and custom phases
    assert PHASE_COLORS["eval_perf"] != PHASE_COLORS["eval_accuracy"]
    assert phase_color("eval_perf") != "#64748b"
    assert phase_color("eval_accuracy") != "#64748b"
    assert phase_color("my_custom_stage") != "#64748b"
    assert phase_color("my_custom_stage") == phase_color("my_custom_stage")

    # No 2m60s rounding bug
    assert _fmt_dur(179.6393) == "3m0s"
    assert _fmt_dur(59.9) == "59.9s"
    assert _fmt_dur(60.0) == "1m0s"
    assert _fmt_dur(119.5) == "2m0s"

    # Graph + HTML include eval_perf / eval_accuracy colors & labels
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Phase test")
    store.add_attempt("A1")
    store.start_phase("eval_accuracy", attempt_id="A1", ts="2026-11-26T16:00:00+00:00")
    store.end_phase("eval_accuracy", attempt_id="A1", ts="2026-11-26T16:01:00+00:00")
    store.start_phase("eval_perf", attempt_id="A1", ts="2026-11-26T16:01:00+00:00")
    store.end_phase("eval_perf", attempt_id="A1", ts="2026-11-26T16:02:00+00:00")
    dag = build_dag(store)
    tl = dag["attempts"][0]["timeline"]
    assert tl[0]["color"] == PHASE_COLORS["eval_accuracy"]
    assert tl[1]["color"] == PHASE_COLORS["eval_perf"]
    assert tl[0]["color"] != tl[1]["color"]
    html = render_html(dag)
    assert "eval_accuracy: '精度验证'" in html
    assert "eval_perf: '性能测速'" in html
    assert "const totalSec = Math.round(s);" in html


def test_result_rejects_corrupt_or_missing_metric_json(tmp_path: Path, capsys):
    base = tmp_path / ".agent-tracing"
    assert cli_main(["--dir", str(base), "init", "Bad JSON test", "--metric", "latency_ms"]) == 0
    assert cli_main(["--dir", str(base), "attempt", "A1"]) == 0

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{oops", encoding="utf-8")
    rc = cli_main(
        [
            "--dir",
            str(base),
            "result",
            "Broken metrics",
            "--status",
            "passed",
            "--metric-json",
            str(bad_json),
        ]
    )
    assert rc != 0
    err = capsys.readouterr().err
    assert "Failed to parse metric JSON" in err

    missing_json = tmp_path / "missing.json"
    rc2 = cli_main(
        [
            "--dir",
            str(base),
            "result",
            "Missing metrics",
            "--status",
            "passed",
            "--metric-json",
            str(missing_json),
        ]
    )
    assert rc2 != 0
    err2 = capsys.readouterr().err
    assert "Metric JSON file not found" in err2

    # Ensure neither failed call wrote any result_recorded event or snapshot
    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    events = store.load_events()
    assert not any(e["type"] == "result_recorded" for e in events)
    assert list(store.artifacts_dir.glob("snap-*")) == []


def test_check_final_detects_missing_and_corrupted_snapshots(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    res_json = tmp_path / "res.json"
    res_json.write_text(json.dumps({"latency_ms": 1.2}), encoding="utf-8")
    note = tmp_path / "note.txt"
    note.write_text("original content\n", encoding="utf-8")

    assert cli_main(["--dir", str(base), "init", "Snap integrity", "--metric", "latency_ms"]) == 0
    assert cli_main(["--dir", str(base), "attempt", "A1"]) == 0
    assert (
        cli_main(
            [
                "--dir",
                str(base),
                "result",
                "Bench",
                "--status",
                "passed",
                "--metric-json",
                str(res_json),
                "--artifact",
                str(note),
            ]
        )
        == 0
    )
    assert cli_main(["--dir", str(base), "update", "--status", "passed", "--metric", "latency_ms=1.2"]) == 0
    assert cli_main(["--dir", str(base), "render"]) == 0

    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    assert check_trace(store, final=True)["ok"] is True

    # Delete one snapshot and tamper with the other
    snaps = sorted(store.artifacts_dir.glob("snap-*"))
    assert len(snaps) == 2
    snaps[0].unlink()
    snaps[1].write_text("tampered!\n", encoding="utf-8")

    report = check_trace(store, final=True)
    rules = {f["rule"] for f in report["findings"]}
    assert "missing_artifact_snapshots" in rules
    assert "corrupted_artifact_snapshots" in rules


def test_fastest_vs_verified_best_and_checker_warning(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    store.init_trace("TopK", primary_metric="latency_ms", lower_is_better=True)

    # A1: verified baseline (2.0ms)
    store.add_attempt("Baseline")
    store.add_result("Acc", status="passed", attempt_id="A1", primitive="eval_accuracy", phase="eval_accuracy")
    store.add_result("Perf", status="passed", attempt_id="A1", primitive="eval_perf", phase="eval_perf", metrics={"latency_ms": 2.0})
    store.update_attempt("A1", status="passed", metrics={"latency_ms": 2.0})

    # A2: verified improved (0.26ms)
    store.add_attempt("Verified warp", relations=[("motivated_by", "A1", "warp")])
    store.add_result("Acc", status="passed", attempt_id="A2", primitive="eval_accuracy", phase="eval_accuracy")
    store.add_result("Perf", status="improved", attempt_id="A2", primitive="eval_perf", phase="eval_perf", metrics={"latency_ms": 0.26})
    store.update_attempt("A2", status="improved", metrics={"latency_ms": 0.26})

    # A3: faster (0.24ms) but NO eval_accuracy
    store.add_attempt("Unverified deferred", relations=[("motivated_by", "A2", "defer")])
    store.add_result("Perf", status="improved", attempt_id="A3", primitive="eval_perf", phase="eval_perf", metrics={"latency_ms": 0.24})
    store.update_attempt("A3", status="improved", metrics={"latency_ms": 0.24})

    dag = build_dag(store)
    assert dag["best_attempt_id"] == "A3"
    assert dag["best_verified_attempt_id"] == "A2"
    by_id = {a["id"]: a for a in dag["attempts"]}
    assert by_id["A2"]["accuracy_status"] == "passed"
    assert by_id["A3"]["accuracy_status"] == "unverified"

    from harness_tracer.exporters import format_summary

    summary = format_summary(dag)
    assert "Best: A3 (unverified) | Verified best: A2" in summary

    html = render_html(dag)
    assert "★ 最快:" in html
    assert "✓ 已验证" in html

    # Render and check --final -> should warn about best_unverified
    out_html = store.trace_dir / "index.html"
    out_html.write_text(html, encoding="utf-8")
    from harness_tracer.checker import record_render_state

    record_render_state(store, out_html, dag)
    report = check_trace(store, final=True)
    rules = {f["rule"] for f in report["findings"]}
    assert "best_unverified" in rules


def test_disjoint_inferred_result_preserves_phase_time(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    store.init_trace("Async timing")
    store.add_attempt("A1", ts="2026-11-26T23:43:00+00:00")
    store.start_phase("eval_perf", attempt_id="A1", ts="2026-11-26T23:43:06+00:00")
    # Switching to A2 auto-closes A1's eval_perf after 48s (mirrors live add_attempt auto_closed=True)
    store.append_event(
        "phase_ended",
        {"span_id": "P1", "phase": "eval_perf", "attempt_id": "A1", "auto_closed": True},
        ts="2026-11-26T23:43:54+00:00",
    )
    store.add_attempt("A2", ts="2026-11-26T23:43:54+00:00")
    store.start_phase("edit", attempt_id="A2", ts="2026-11-26T23:43:55+00:00")
    # A1's async result arrives 1 min later with duration_s=47.5 and no started_at
    store.add_result(
        "Async bench",
        status="passed",
        attempt_id="A1",
        primitive="eval_perf",
        phase="eval_perf",
        duration_s=47.5,
        ts="2026-11-26T23:44:56+00:00",
    )
    store.end_phase("edit", attempt_id="A2", ts="2026-11-26T23:44:57+00:00")

    dag = build_dag(store)
    a1 = dag["attempts"][0]
    # With no overlap or shared run ID these intervals may be independent.
    assert a1["phase_summary"]["eval_perf"] == 95.5
    # Inferred started_at on item-R1 should reflect ts - duration_s, not equal ended_at
    item_span = next(sp for sp in a1["timeline"] if sp["source"] == "item")
    assert item_span["started_at"] != item_span["ended_at"]
    assert item_span["started_at"].startswith("2026-11-26T23:44:08.5")


def test_selected_attempt_accuracy_summary_and_metric_sources(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    assert cli_main(["--dir", str(base), "init", "TopK handoff", "--metric", "latency_ms"]) == 0
    assert cli_main(["--dir", str(base), "attempt", "Fast single shape"]) == 0
    assert (
        cli_main(
            [
                "--dir",
                str(base),
                "result",
                "Smoke accuracy",
                "--status",
                "passed",
                "--primitive",
                "eval_accuracy",
                "--target",
                "python3 run.py --suite smoke",
                "--summary",
                "64x256 smoke passed",
            ]
        )
        == 0
    )
    assert (
        cli_main(
            [
                "--dir",
                str(base),
                "result",
                "Primary bench",
                "--status",
                "improved",
                "--primitive",
                "eval_perf",
                "--metric",
                "latency_ms=0.2465",
            ]
        )
        == 0
    )
    assert cli_main(["--dir", str(base), "update", "A1", "--status", "improved", "--metric", "speedup=7.6"]) == 0
    # Re-measure A1 latency later -> latency_ms comes from R3 while speedup came from attempt_updated
    assert (
        cli_main(
            [
                "--dir",
                str(base),
                "result",
                "Recheck bench",
                "--attempt",
                "A1",
                "--status",
                "passed",
                "--primitive",
                "eval_perf",
                "--metric",
                "latency_ms=0.2464",
            ]
        )
        == 0
    )

    assert cli_main(["--dir", str(base), "attempt", "Full matrix delivery", "--from", "A1", "--reason", "fix small shapes"]) == 0
    assert (
        cli_main(
            [
                "--dir",
                str(base),
                "result",
                "Full 35-case accuracy",
                "--status",
                "passed",
                "--primitive",
                "eval_accuracy",
                "--target",
                "python3 run.py --suite full",
                "--summary",
                "35/35 bit-exact",
            ]
        )
        == 0
    )
    assert (
        cli_main(
            [
                "--dir",
                str(base),
                "result",
                "Full bench",
                "--status",
                "improved",
                "--primitive",
                "eval_perf",
                "--metric",
                "latency_ms=0.2467",
            ]
        )
        == 0
    )
    assert cli_main(["--dir", str(base), "update", "A2", "--select", "--status", "improved"]) == 0

    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    dag = build_dag(store)
    assert dag["best_attempt_id"] == "A1"
    assert dag["selected_attempt_id"] == "A2"

    by_id = {a["id"]: a for a in dag["attempts"]}
    # Accuracy summary preserves coverage details
    assert by_id["A1"]["accuracy_summary"]["title"] == "Smoke accuracy"
    assert "smoke" in by_id["A1"]["accuracy_summary"]["target"]
    assert by_id["A2"]["accuracy_summary"]["title"] == "Full 35-case accuracy"
    assert "35/35" in by_id["A2"]["accuracy_summary"]["detail"]

    # Metric sources distinguish different measurement rounds
    assert by_id["A1"]["metric_sources"]["latency_ms"]["kind"] == "result"
    assert by_id["A1"]["metric_sources"]["speedup"]["kind"] == "attempt_updated"
    assert by_id["A1"]["metric_sources"]["latency_ms"]["source"] != by_id["A1"]["metric_sources"]["speedup"]["source"]

    from harness_tracer.exporters import format_summary

    summary = format_summary(dag)
    assert "latency_ms from R3" in summary
    assert "speedup from " in summary
    assert "Selected: A2" in summary
    assert "[selected]" in summary

    html = render_html(dag)
    assert "交付版本" in html
    assert "✓ 交付:" in html

    # --unselect clears selected_attempt_id
    assert cli_main(["--dir", str(base), "update", "A2", "--unselect"]) == 0
    dag2 = build_dag(store)
    assert dag2["selected_attempt_id"] is None


def test_multishape_measurements_extraction_and_table_rendering(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    res_json = tmp_path / "results.json"
    res_json.write_text(
        json.dumps(
            {
                "operator": "topk",
                "latency_ms": 0.2467,
                "cases": [
                    {
                        "case": "64x256-k8",
                        "rows": 64,
                        "width": 256,
                        "k": 8,
                        "correctness": ["normal"],
                        "latency_ms": 0.0546,
                        "event_span_ms": 0.0489,
                        "profile": {"aiv_total_cycles": 535366, "aiv_mte2": 0.66},
                    },
                    {
                        "case": "1024x1024-k8",
                        "rows": 1024,
                        "width": 1024,
                        "k": 8,
                        "correctness": ["normal"],
                        "latency_ms": 0.2467,
                        "event_span_ms": 0.2253,
                        "profile": {"aiv_total_cycles": 2400000},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    assert cli_main(["--dir", str(base), "init", "TopK shapes", "--metric", "latency_ms"]) == 0
    assert cli_main(["--dir", str(base), "attempt", "Single tile"]) == 0
    assert (
        cli_main(
            [
                "--dir",
                str(base),
                "result",
                "Full matrix bench",
                "--status",
                "improved",
                "--primitive",
                "eval_perf",
                "--metric-json",
                str(res_json),
            ]
        )
        == 0
    )

    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    dag = build_dag(store)
    att = dag["attempts"][0]
    assert att["metrics"]["latency_ms"] == 0.2467
    assert len(att["measurements"]) == 2
    assert att["measurements"][0]["case"] == "64x256-k8"
    assert att["measurements"][0]["latency_ms"] == 0.0546
    assert att["measurements"][0]["correctness"] == ["normal"]
    # Deeply nested profile dict is omitted to keep events.jsonl compact
    assert "profile" not in att["measurements"][0]
    assert att["measurements_source"]["item_id"] == "R1"
    assert att["measurements_source"]["primitive"] == "eval_perf"

    html = render_html(dag)
    assert "renderMeasurementsTable" in html
    assert "多形状 / 细粒度测量" in html
    assert "64x256-k8" in html
    assert "1024x1024-k8" in html
    assert "原始 JSON" in html

    # Review regressions:
    # 1) Top-level measurement arrays are preserved losslessly (>200 rows + nested objects)
    from harness_tracer.runner import _read_measurements

    top_list = tmp_path / "top_list.json"
    rows = [{"case": f"c{i}", "profile": {"cycles": i}} for i in range(205)]
    top_list.write_text(json.dumps(rows), encoding="utf-8")
    _, parsed_rows = _read_measurements(top_list, strict=True)
    assert len(parsed_rows) == 205
    assert parsed_rows[204]["profile"] == {"cycles": 204}

    # 2) Huge (>309-digit) integer in a dict case row does not raise OverflowError
    huge_int_json = tmp_path / "huge_int.json"
    huge_id = 10**320
    huge_int_json.write_text(
        json.dumps({"latency_ms": 1.0, "cases": [{"case": "big", "run_id": huge_id, "latency_ms": 1.0}]}),
        encoding="utf-8",
    )
    m_dict, m_rows = _read_measurements(huge_int_json, strict=True)
    assert m_dict["latency_ms"] == 1.0
    assert m_rows[0]["run_id"] == huge_id





def test_preparing_accuracy_does_not_verify_and_legacy_actor_is_preserved(tmp_path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("handoff", primary_metric="latency_ms")
    store.add_attempt("candidate")
    store.add_action("eval_accuracy", "Prepare inputs", attempt_id="A1")
    event = store.update_attempt("A1", "passed", None, None, {"latency_ms": 1}, "worker")
    dag = build_dag(store)
    assert event["actor"] == "worker"
    assert dag["selected_attempt_id"] is None
    assert dag["best_verified_attempt_id"] is None
    assert dag["attempts"][0]["accuracy_summary"] is None
