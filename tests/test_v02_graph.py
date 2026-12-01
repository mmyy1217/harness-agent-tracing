"""Regression tests for active attempt timing and automatic loop folding."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from harness_tracer.graph import build_dag
from harness_tracer.store import TraceStore


def _ts(seconds: float) -> str:
    base = datetime(2026, 11, 25, tzinfo=timezone.utc)
    return (base + timedelta(seconds=seconds)).isoformat()


def _new_trace(tmp_path: Path) -> TraceStore:
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Graph v0.2")
    return store


def test_return_to_attempt_excludes_same_actor_work_and_late_update(tmp_path: Path):
    store = _new_trace(tmp_path)
    actor = "kernel-agent"
    store.add_attempt("Baseline", attempt_id="A1", actor=actor, capture_git=False, ts=_ts(0))
    store.add_result(
        "Compile baseline", "passed", attempt_id="A1", primitive="compile", actor=actor,
        started_at=_ts(0), ended_at=_ts(30), ts=_ts(30),
    )

    # The agent spends 14 minutes testing other candidates before returning to A1.
    for number in range(2, 8):
        aid = f"A{number}"
        start = 30 + (number - 2) * 140
        end = start + 140
        store.add_attempt(f"Candidate {number}", attempt_id=aid, actor=actor, capture_git=False, ts=_ts(start))
        if number % 2 == 0:
            store.start_phase("analysis", attempt_id=aid, actor=actor, ts=_ts(start))
            store.end_phase(attempt_id=aid, actor=actor, ts=_ts(end))
        else:
            store.add_evidence("Candidate rejected", attempt_id=aid, actor=actor, ts=_ts(end))

    store.add_result(
        "Retest baseline", "passed", attempt_id="A1", primitive="eval_accuracy", actor=actor,
        started_at=_ts(875), ended_at=_ts(895), ts=_ts(895),
    )
    store.add_evidence("Baseline retained", attempt_id="A1", actor=actor, ts=_ts(900))
    store.update_attempt("A2", status="abandoned", actor=actor, ts=_ts(950))
    store.update_attempt(
        "A1", status="passed", summary="Kept as reference", metrics={"latency_ms": 1.2},
        actor=actor, ts=_ts(1020),
    )

    dag = build_dag(store)
    baseline = dag["attempts"][0]
    assert baseline["updated_at"] == _ts(1020)
    assert baseline["summary"] == "Kept as reference"
    assert baseline["metrics"] == {"latency_ms": 1.2}
    assert baseline["stats"]["wall_duration_s"] == 900.0
    assert baseline["phase_summary"] == {"compile": 30.0, "eval": 20.0, "unattributed": 10.0}
    assert dag["attempts"][1]["stats"]["wall_duration_s"] == 140.0


def test_peer_windows_merge_with_timed_work_and_respect_actor(tmp_path: Path):
    store = _new_trace(tmp_path)
    store.add_attempt("Baseline", attempt_id="A1", actor="compiler", capture_git=False, ts=_ts(100))
    store.add_action(
        "compile", "Build", attempt_id="A1", actor="compiler", duration_s=25, ts=_ts(125),
    )
    store.add_action(
        "eval_accuracy", "Verify", attempt_id="A1", actor="compiler", duration_s=25, ts=_ts(200),
    )

    store.add_attempt("Earlier candidate", attempt_id="A2", actor="compiler", capture_git=False, ts=_ts(80))
    store.add_action(
        "compile", "Build candidate", attempt_id="A2", actor="compiler", duration_s=55, ts=_ts(135),
    )
    store.update_attempt("A2", summary="Reviewed later", actor="compiler", ts=_ts(190))
    store.add_attempt("Overlapping candidate", attempt_id="A3", actor="compiler", capture_git=False, ts=_ts(130))
    store.add_evidence("Inspect candidate", attempt_id="A3", actor="compiler", ts=_ts(160))

    store.add_attempt("Parallel candidate", attempt_id="A4", actor="reviewer", capture_git=False, ts=_ts(160))
    store.add_action(
        "compile", "Build in parallel", attempt_id="A4", actor="reviewer", duration_s=15, ts=_ts(175),
    )

    baseline = build_dag(store)["attempts"][0]
    assert baseline["stats"]["wall_duration_s"] == 100.0
    # 160..175 remains unassigned for the compiler even though the reviewer was active.
    assert baseline["phase_summary"] == {"compile": 25.0, "eval": 25.0, "unattributed": 15.0}


def test_open_phase_estimate_and_metadata_only_attempt_do_not_extend_wall(tmp_path: Path):
    store = _new_trace(tmp_path)
    store.add_attempt("Open analysis", attempt_id="A1", actor="compiler", capture_git=False, ts=_ts(0))
    store.start_phase("analysis", attempt_id="A1", actor="compiler", ts=_ts(10))
    store.add_evidence("Initial finding", attempt_id="A1", actor="compiler", ts=_ts(20))
    store.update_attempt("A1", summary="Still analyzing", actor="compiler", ts=_ts(840))

    store.add_attempt("Draft", attempt_id="A2", actor="compiler", capture_git=False, ts=_ts(0))
    store.update_attempt("A2", status="abandoned", actor="compiler", ts=_ts(900))

    active, draft = build_dag(store)["attempts"]
    assert active["updated_at"] == _ts(840)
    assert active["stats"]["wall_duration_s"] == 20.0
    assert active["phase_summary"]["unattributed"] == 10.0
    assert active["timeline"][0]["open"] is True
    assert active["timeline"][0]["duration_s"] == 830.0
    assert draft["updated_at"] == _ts(900)
    assert draft["stats"]["wall_duration_s"] == 0.0
    assert draft["phase_summary"] == {}


def test_wall_duration_includes_inferred_span_start_and_recorded_work_end(tmp_path: Path):
    store = _new_trace(tmp_path)
    store.add_attempt("Imported timings", attempt_id="A1", capture_git=False, ts=_ts(10))
    store.add_action("compile", "Build", attempt_id="A1", duration_s=20, ts=_ts(15))
    store.start_phase("analysis", attempt_id="A1", ts=_ts(20))
    store.end_phase(attempt_id="A1", ts=_ts(30))
    store.add_action("write_kernel", "Record an untimed edit", attempt_id="A1", ended_at=_ts(40), ts=_ts(100))
    store.update_attempt("A1", summary="Imported later", ts=_ts(120))

    attempt = build_dag(store)["attempts"][0]
    assert attempt["updated_at"] == _ts(120)
    assert attempt["stats"]["wall_duration_s"] == 45.0
    assert attempt["phase_summary"] == {"compile": 20.0, "analysis": 10.0, "unattributed": 15.0}


def test_compile_wait_eval_then_compile_eval_folds(tmp_path: Path):
    store = _new_trace(tmp_path)
    store.add_attempt("Retry on device", attempt_id="A1", capture_git=False)
    first_iteration_items = [
        store.add_action("compile", "Compile", attempt_id="A1"),
        store.add_action("wait_device", "Wait for device", attempt_id="A1"),
        store.add_result("Evaluate", "failed", attempt_id="A1", primitive="eval_accuracy"),
    ]
    second_iteration_items = [
        store.add_action("compile", "Recompile", attempt_id="A1"),
        store.add_result("Evaluate again", "passed", attempt_id="A1", primitive="eval_accuracy"),
    ]

    (loop,) = build_dag(store)["attempts"][0]["blocks"]
    assert loop["auto_grouped"] is True
    assert [iteration["item_ids"] for iteration in loop["iterations"]] == [
        [event["item_id"] for event in first_iteration_items],
        [event["item_id"] for event in second_iteration_items],
    ]


def test_compile_eval_loop_folds_with_internal_bridges_and_trims_edges(tmp_path: Path):
    store = _new_trace(tmp_path)
    store.add_attempt("Verify the kernel", attempt_id="A1", capture_git=False)
    leading = store.add_evidence("Previous baseline", attempt_id="A1", primitive="compile")
    compile_first = store.add_result("Compile first version", "passed", attempt_id="A1", primitive="compile")
    wait = store.add_action("wait_device", "Wait for the accelerator", attempt_id="A1")
    eval_first = store.add_result("Check accuracy", "failed", attempt_id="A1", primitive="eval_accuracy")
    profile = store.add_action("run_profiler", "Diagnose failure", attempt_id="A1")
    evidence = store.add_evidence("Capture diagnostics", attempt_id="A1", primitive="write_kernel")
    compile_second = store.add_result("Recompile", "passed", attempt_id="A1", primitive="compile")
    simulate = store.add_action("run_simulator", "Verify scheduling", attempt_id="A1")
    eval_second = store.add_result("Check accuracy again", "passed", attempt_id="A1", primitive="eval_accuracy")
    trailing_profile = store.add_action("run_profiler", "Profile the final kernel", attempt_id="A1")
    trailing_evidence = store.add_evidence("Archive the profile", attempt_id="A1")

    attempt = build_dag(store)["attempts"][0]
    (loop,) = attempt["blocks"]
    first_iteration = [event["item_id"] for event in (compile_first, wait, eval_first, profile, evidence)]
    second_iteration = [event["item_id"] for event in (compile_second, simulate, eval_second)]
    assert loop["kind"] == "loop"
    assert loop["auto_grouped"] is True
    assert loop["iterations"] == [
        {"iteration": 1, "status": "failed", "item_ids": first_iteration},
        {"iteration": 2, "status": "passed", "item_ids": second_iteration},
    ]
    assert loop["item_ids"] == first_iteration + second_iteration
    assert [item["id"] for item in attempt["items"]] == (
        [leading["item_id"]] + loop["item_ids"] + [trailing_profile["item_id"], trailing_evidence["item_id"]]
    )


def test_bridges_and_unchecked_edit_do_not_create_an_iteration(tmp_path: Path):
    store = _new_trace(tmp_path)
    store.add_attempt("One verified iteration", attempt_id="A1", capture_git=False)
    store.add_action("compile", "Compile", attempt_id="A1")
    store.add_action("wait_device", "Wait for the accelerator", attempt_id="A1")
    store.add_result("Check performance", "passed", attempt_id="A1", primitive="eval_perf")
    store.add_evidence("Compiler log", attempt_id="A1", primitive="compile")
    store.add_action("write_kernel", "Start another edit", attempt_id="A1")
    store.add_action("run_simulator", "Inspect edit", attempt_id="A1")

    assert build_dag(store)["attempts"][0]["blocks"] == []


def test_unrelated_action_and_explicit_bridge_still_break_auto_loops(tmp_path: Path):
    store = _new_trace(tmp_path)
    store.add_attempt("Separate checks", attempt_id="A1", capture_git=False)
    store.add_action("compile", "First compile", attempt_id="A1")
    store.add_action("decision", "Change direction", attempt_id="A1")
    store.add_action("compile", "Second compile", attempt_id="A1")
    store.start_block("loop", "Explicit check", attempt_id="A1", block_id="B1")
    grouped = store.add_evidence("Grouped diagnostics", attempt_id="A1", block_id="B1")
    store.end_block("B1")
    store.add_action("compile", "Third compile", attempt_id="A1")

    (block,) = build_dag(store)["attempts"][0]["blocks"]
    assert block["auto_grouped"] is False
    assert block["item_ids"] == [grouped["item_id"]]


def test_measured_phase_totals_separated_from_untimed_unattributed_wall_spans(tmp_path: Path):
    """Untimed attempts (timeline == []) keep wall-clock unattributed estimate separate from measured
    phase totals so cards, profiling bars, and Mermaid exports never contradict '未计时'."""
    from harness_tracer.exporters import export_mermaid, format_summary
    from harness_tracer.renderer import render_html

    store = _new_trace(tmp_path)
    # A1 has NO explicit timed spans, only created_at -> untimed result 130s later
    store.add_attempt("Untimed baseline", attempt_id="A1", capture_git=False, ts=_ts(0))
    store.add_result("Backfilled perf", "passed", attempt_id="A1", primitive="eval_perf", ts=_ts(130))

    # A2 has explicit timed compile (20s) + 10s inter-phase gap + eval_perf (5s)
    store.add_attempt("Timed follow-up", attempt_id="A2", capture_git=False, ts=_ts(200))
    store.add_result(
        "Compile", "passed", attempt_id="A2", primitive="compile", phase="compile",
        started_at=_ts(200), ended_at=_ts(220), duration_s=20.0, ts=_ts(220),
    )
    store.add_result(
        "Bench", "passed", attempt_id="A2", primitive="eval_perf", phase="eval_perf",
        started_at=_ts(230), ended_at=_ts(235), duration_s=5.0, ts=_ts(235),
    )

    dag = build_dag(store)
    a1, a2 = dag["attempts"]
    gp = dag["global_profiling"]

    assert a1["timeline"] == []
    assert a1["stats"]["has_measured_timing"] is False
    assert a1["stats"]["measured_duration_s"] == 0.0
    assert a1["stats"]["unattributed_duration_s"] == 130.0

    assert len(a2["timeline"]) == 2
    assert a2["stats"]["has_measured_timing"] is True
    assert a2["stats"]["measured_duration_s"] == 25.0
    assert a2["stats"]["unattributed_duration_s"] == 10.0

    assert gp["measured_by_phase"] == {"compile": 20.0, "eval_perf": 5.0}
    assert gp["measured_total_s"] == 25.0
    assert gp["unattributed_timed_attempts_s"] == 10.0
    assert gp["unattributed_untimed_attempts_s"] == 130.0
    assert gp["timed_attempt_count"] == 1
    assert gp["untimed_attempt_count"] == 1

    # Terminal summary & Mermaid show time=unknown for untimed A1 and 25.0s (not 35.0s) for A2
    summary = format_summary(dag)
    assert "Measured phase time: 25.0s" in summary
    assert "A1" in summary and "time=unknown" in summary
    assert "A2" in summary and "time=25.0s" in summary
    mmd = export_mermaid(dag)
    assert "A1: Untimed baseline<br/>[passed] compiles=0 time=unknown" in mmd
    assert "A2: Timed follow-up<br/>[passed] compiles=1 time=25.0s" in mmd

    # Rendered HTML cleanly isolates measured phases from untimed wall-clock estimates
    html = render_html(dag)
    assert "全局实测阶段耗时分布" in html
    assert "unattributed_untimed_attempts_s" in html

    # Explicit span whose phase name happens to be "unattributed" MUST stay measured (separated by source, not name!)
    store2 = _new_trace(tmp_path / "explicit-unattr")
    store2.add_attempt("Explicit unattr span", attempt_id="A1", capture_git=False, ts=_ts(0))
    store2.start_phase("unattributed", attempt_id="A1", ts=_ts(0))
    store2.end_phase(attempt_id="A1", ts=_ts(20))
    # Plus a standalone global phase span
    store2.start_phase("preflight", attempt_id=None, ts=_ts(20))
    store2.end_phase(attempt_id=None, ts=_ts(30))
    dag2 = build_dag(store2)
    a1_2 = dag2["attempts"][0]
    assert a1_2["measured_phase_summary"] == {"unattributed": 20.0}
    assert a1_2["stats"]["measured_duration_s"] == 20.0
    assert a1_2["stats"]["unattributed_duration_s"] == 0.0
    assert dag2["global_profiling"]["measured_total_s"] == 30.0
    assert dag2["global_profiling"]["unattributed_timed_attempts_s"] == 0.0


def test_evidence_quality_uncollected_skipped_and_blocked_timeout_states(tmp_path: Path):
    """Distinguishes uncollected telemetry, skipped-after-failure, diagnostic/non-exclusive evidence,
    and blocked/timeout wait_device events in CLI, DAG projection, terminal summary, and HTML."""
    import re
    import shutil
    import subprocess
    from harness_tracer.cli import main
    from harness_tracer.exporters import format_summary
    from harness_tracer.renderer import render_html

    base = tmp_path / ".agent-tracing"
    assert main(["--dir", str(base), "init", "Evidence States", "--metric", "decode_us"]) == 0

    # A1: uncollected compile + uncollected accuracy (only eval_perf with primary metric)
    assert main(["--dir", str(base), "attempt", "Backfilled baseline", "--no-git"]) == 0
    assert main(["--dir", str(base), "result", "Perf only", "--attempt", "A1", "--status", "passed", "--primitive", "eval_perf", "--metric", "decode_us=12400"]) == 0

    # A2: compiled + accuracy FAILED -> skipped_after_failure (no eval_perf)
    assert main(["--dir", str(base), "attempt", "Broken kernel", "--no-git"]) == 0
    assert main(["--dir", str(base), "result", "Build", "--attempt", "A2", "--status", "passed", "--primitive", "compile", "--duration", "4.0"]) == 0
    assert main(["--dir", str(base), "result", "Acc fail", "--attempt", "A2", "--status", "failed", "--primitive", "eval_accuracy", "--duration", "0.2", "--error", "95.8% out of tol"]) == 0

    # A3: exclusive verified winner (decode_us=12200)
    assert main(["--dir", str(base), "attempt", "Exclusive baseline", "--no-git"]) == 0
    assert main(["--dir", str(base), "result", "Build", "--attempt", "A3", "--status", "passed", "--primitive", "compile", "--duration", "4.0"]) == 0
    assert main(["--dir", str(base), "result", "Acc pass", "--attempt", "A3", "--status", "passed", "--primitive", "eval_accuracy", "--duration", "0.5"]) == 0
    assert main(["--dir", str(base), "result", "Exclusive perf", "--attempt", "A3", "--status", "improved", "--primitive", "eval_perf", "--evidence-quality", "exclusive", "--metric", "decode_us=12200", "--duration", "1.0"]) == 0

    # A4: explicit diagnostic evidence with numerically faster decode_us=11500 + 300s wait_device timeout!
    # MUST NOT steal best_verified_attempt_id from exclusive A3, and MUST retain the 300s timeout event!
    assert main(["--dir", str(base), "attempt", "L2 bypass diagnostic", "--no-git"]) == 0
    assert main(["--dir", str(base), "result", "Build", "--attempt", "A4", "--status", "passed", "--primitive", "compile", "--duration", "4.0"]) == 0
    assert main(["--dir", str(base), "result", "Acc pass", "--attempt", "A4", "--status", "passed", "--primitive", "eval_accuracy", "--duration", "0.5"]) == 0
    assert main(["--dir", str(base), "result", "Paired co-tenant", "--attempt", "A4", "--status", "passed", "--primitive", "eval_perf", "--evidence-quality", "diagnostic", "--metric", "decode_us=11500", "--duration", "1.0"]) == 0
    assert main(["--dir", str(base), "result", "Exclusive confirm wait", "--attempt", "A4", "--status", "timeout", "--primitive", "wait_device", "--phase", "wait_device", "--duration", "300.0", "--error", "exit 124: device 0 occupied for 300s"]) == 0
    assert main(["--dir", str(base), "update", "A4", "--status", "passed", "--evidence-quality", "diagnostic", "--blocked-reason", "5-round exclusive retest timed out after 300s (exit 124)"]) == 0

    # A5: inferred diagnostic (only non-primary co_tenant_distinct_us recorded, no primary decode_us)
    assert main(["--dir", str(base), "attempt", "Co-tenant only", "--no-git"]) == 0
    assert main(["--dir", str(base), "result", "Acc pass", "--attempt", "A5", "--status", "passed", "--primitive", "eval_accuracy", "--duration", "0.3"]) == 0
    assert main(["--dir", str(base), "update", "A5", "--status", "passed", "--metric", "co_tenant_distinct_us=11800"]) == 0

    # A6: pure wait_device timeout (no perf result at all) -> auto-status timeout & perf_state == blocked
    assert main(["--dir", str(base), "attempt", "Blocked only", "--no-git"]) == 0
    assert main(["--dir", str(base), "result", "Device busy", "--attempt", "A6", "--status", "timeout", "--primitive", "wait_device", "--phase", "wait_device", "--duration", "120.0", "--error", "device busy"]) == 0

    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    dag = build_dag(store)
    by_id = {a["id"]: a for a in dag["attempts"]}

    # Exclusive A3 stays best_verified_attempt_id (diagnostic A4 with 11500 cannot steal it!)
    assert dag["best_verified_attempt_id"] == "A3"

    # A1: uncollected compile & accuracy telemetry
    assert by_id["A1"]["stats"]["compile_telemetry_status"] == "uncollected"
    assert by_id["A1"]["verification_summary"]["accuracy_state"] == "uncollected"
    assert by_id["A1"]["verification_summary"]["perf_state"] == "measured_primary"

    # A2: skipped_after_failure
    assert by_id["A2"]["verification_summary"]["accuracy_state"] == "failed"
    assert by_id["A2"]["verification_summary"]["perf_state"] == "skipped_after_failure"

    # A4: diagnostic + 300s blocked timeout preserved
    assert by_id["A4"]["evidence_quality"] == "diagnostic"
    assert by_id["A4"]["evidence_quality_inferred"] is False
    assert by_id["A4"]["verification_summary"]["perf_state"] == "diagnostic_only"
    assert by_id["A4"]["verification_summary"]["has_blocked_events"] is True
    assert by_id["A4"]["verification_summary"]["blocked_duration_s"] == 300.0
    assert len(by_id["A4"]["blocked_events"]) == 1
    assert "300s" in by_id["A4"]["blocked_reason"]

    # A5: inferred diagnostic when only non-primary metrics exist
    assert by_id["A5"]["evidence_quality"] == "diagnostic"
    assert by_id["A5"]["evidence_quality_inferred"] is True
    assert by_id["A5"]["verification_summary"]["perf_state"] == "diagnostic_only"

    # A6: auto-status timeout & blocked perf_state
    assert by_id["A6"]["status"] == "timeout"
    assert by_id["A6"]["evidence_quality"] == "blocked"
    assert by_id["A6"]["verification_summary"]["perf_state"] == "blocked"

    # Terminal summary distinguishes compiles=uncollected and diagnostic/blocked tags
    summary = format_summary(dag)
    assert "compiles=uncollected" in summary
    assert "[diagnostic]" in summary
    assert "[blocked/timeout]" in summary

    # HTML renders all state badges & passes node --check
    html = render_html(dag)
    assert "仅诊断/证据不足" in html
    assert "精度未录入" in html
    assert "编译 未采集" in html
    assert "前置失败 · 跳过测速" in html
    if shutil.which("node"):
        m = re.search(r"<script>(.*)</script>", html, re.DOTALL)
        assert m is not None
        js_file = tmp_path / "check_item3.js"
        js_file.write_text(m.group(1), encoding="utf-8")
        proc = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr


def test_evidence_quality_ranking_accuracy_quality_blocked_prereqs_and_validation(tmp_path: Path):
    """Regression suite for Item 3 review findings:
    - diagnostic primary metric + later exclusive secondary metric stays diagnostic and excluded from best_verified
    - eval_accuracy --evidence-quality insufficient cannot win best_verified
    - metric-free eval_perf timeout/skipped and non-perf metrics are not treated as perf measurements
    - eval_perf pass + later eval_accuracy timeout preserves timeout attempt status & accuracy_state='timeout'
    - store boundary validates evidence_quality against the supported vocabulary
    """
    import pytest
    from harness_tracer.cli import main

    base = tmp_path / ".agent-tracing"
    assert main(["--dir", str(base), "init", "Evidence Guards", "--metric", "decode_us"]) == 0

    # A1: verified exclusive baseline (12200)
    assert main(["--dir", str(base), "attempt", "Verified baseline", "--no-git"]) == 0
    assert main(["--dir", str(base), "result", "Acc", "--attempt", "A1", "--status", "passed", "--primitive", "eval_accuracy"]) == 0
    assert main(["--dir", str(base), "result", "Perf", "--attempt", "A1", "--status", "passed", "--primitive", "eval_perf", "--evidence-quality", "exclusive", "--metric", "decode_us=12200"]) == 0

    # A2: diagnostic primary metric (11000) followed by exclusive secondary metric (bw=900)
    # MUST NOT flip A2 to exclusive or steal best_verified_attempt_id from A1!
    assert main(["--dir", str(base), "attempt", "Diagnostic primary + exclusive aux", "--no-git"]) == 0
    assert main(["--dir", str(base), "result", "Acc", "--attempt", "A2", "--status", "passed", "--primitive", "eval_accuracy"]) == 0
    assert main(["--dir", str(base), "result", "Diag perf", "--attempt", "A2", "--status", "passed", "--primitive", "eval_perf", "--evidence-quality", "diagnostic", "--metric", "decode_us=11000"]) == 0
    assert main(["--dir", str(base), "result", "Aux bw", "--attempt", "A2", "--status", "passed", "--primitive", "eval_perf", "--evidence-quality", "exclusive", "--metric", "bw_gbps=900"]) == 0

    # A3: eval_accuracy marked --evidence-quality insufficient + fast exclusive perf (10500)
    # MUST NOT win best_verified_attempt_id!
    assert main(["--dir", str(base), "attempt", "Insufficient accuracy", "--no-git"]) == 0
    assert main(["--dir", str(base), "result", "Smoke acc", "--attempt", "A3", "--status", "passed", "--primitive", "eval_accuracy", "--evidence-quality", "insufficient"]) == 0
    assert main(["--dir", str(base), "result", "Exclusive perf", "--attempt", "A3", "--status", "improved", "--primitive", "eval_perf", "--evidence-quality", "exclusive", "--metric", "decode_us=10500"]) == 0

    # A4: metric-free default eval_perf timeout -> perf_state == blocked (NOT diagnostic_only / measured_primary)
    assert main(["--dir", str(base), "attempt", "Default eval_perf timeout", "--no-git"]) == 0
    assert main(["--dir", str(base), "result", "Timed out waiting for device", "--attempt", "A4", "--status", "timeout", "--duration", "60"]) == 0

    # A5: failed compile + explicit skipped eval_perf + non-perf compile metric -> perf_state == skipped_after_failure
    assert main(["--dir", str(base), "attempt", "Compile fail + skipped perf", "--no-git"]) == 0
    assert main(["--dir", str(base), "result", "Build fail", "--attempt", "A5", "--status", "failed", "--primitive", "compile", "--metric", "compile_s=3.5"]) == 0
    assert main(["--dir", str(base), "result", "Skipped perf", "--attempt", "A5", "--status", "skipped", "--primitive", "eval_perf"]) == 0

    # A6: passing eval_perf followed by eval_accuracy timeout -> attempt status MUST stay timeout & accuracy_state == timeout!
    assert main(["--dir", str(base), "attempt", "Perf pass then acc timeout", "--no-git"]) == 0
    assert main(["--dir", str(base), "result", "Perf pass", "--attempt", "A6", "--status", "passed", "--primitive", "eval_perf", "--metric", "decode_us=11200"]) == 0
    assert main(["--dir", str(base), "result", "Acc timeout", "--attempt", "A6", "--status", "timeout", "--primitive", "eval_accuracy", "--duration", "120"]) == 0

    # A7: standalone eval_accuracy timeout (no perf) -> accuracy_state == timeout (NOT not_run!)
    assert main(["--dir", str(base), "attempt", "Standalone acc timeout", "--no-git"]) == 0
    assert main(["--dir", str(base), "result", "Acc timeout only", "--attempt", "A7", "--status", "timeout", "--primitive", "eval_accuracy", "--duration", "90"]) == 0

    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    dag = build_dag(store)
    by_id = {a["id"]: a for a in dag["attempts"]}

    assert dag["best_verified_attempt_id"] == "A1"

    assert by_id["A2"]["evidence_quality"] == "diagnostic"
    assert by_id["A2"]["verification_summary"]["perf_state"] == "diagnostic_only"

    assert by_id["A3"]["accuracy_summary"]["evidence_quality"] == "insufficient"
    assert by_id["A3"]["verification_summary"]["accuracy_state"] == "insufficient"
    assert by_id["A3"]["stats"]["accuracy_verified"] is False

    assert by_id["A4"]["status"] == "timeout"
    assert by_id["A4"]["verification_summary"]["perf_state"] == "blocked"
    assert by_id["A4"]["stats"]["compile_telemetry_status"] == "none"

    assert by_id["A5"]["status"] == "failed"
    assert by_id["A5"]["verification_summary"]["perf_state"] == "skipped_after_failure"

    assert by_id["A6"]["status"] == "timeout"
    assert by_id["A6"]["verification_summary"]["accuracy_state"] == "timeout"

    assert by_id["A7"]["status"] == "timeout"
    assert by_id["A7"]["verification_summary"]["accuracy_state"] == "timeout"

    # Also verify metric-free and partial-metric eval_perf timeout when NO primary_metric is configured,
    # auxiliary diagnostic result does NOT disqualify untagged primary winner,
    # and explicit --evidence-quality blocked maps perf_state to 'blocked' even with numeric primary metric.
    base2 = tmp_path / ".agent-tracing-no-primary"
    assert main(["--dir", str(base2), "init", "No Primary"]) == 0
    assert main(["--dir", str(base2), "attempt", "Timeout with elapsed metric", "--no-git"]) == 0
    assert main(["--dir", str(base2), "result", "Timeout", "--attempt", "A1", "--status", "timeout", "--metric", "elapsed_s=60.0"]) == 0
    assert main(["--dir", str(base2), "attempt", "Failed perf with partial metric", "--no-git"]) == 0
    assert main(["--dir", str(base2), "result", "Crash", "--attempt", "A2", "--status", "failed", "--metric", "partial_us=999"]) == 0
    dag2 = build_dag(TraceStore(base_dir=base2, workspace_root=tmp_path))
    by_id2 = {a["id"]: a for a in dag2["attempts"]}
    assert by_id2["A1"]["verification_summary"]["perf_state"] == "blocked"
    assert by_id2["A1"]["metrics"]["elapsed_s"] == 60.0
    assert by_id2["A2"]["verification_summary"]["perf_state"] == "failed"
    assert by_id2["A2"]["metrics"]["partial_us"] == 999

    # Also verify compile time_ms does NOT win fallback ranking, explicit --status running still tracks
    # unresolved eval_perf timeout, and failed optional wait_device after passing eval_perf does not invalidate it.
    base2b = tmp_path / ".agent-tracing-r4"
    assert main(["--dir", str(base2b), "init", "R4 Guards"]) == 0
    assert main(["--dir", str(base2b), "attempt", "Compile time_ms only", "--no-git"]) == 0
    assert main(["--dir", str(base2b), "result", "Compile", "--attempt", "A1", "--status", "passed", "--primitive", "compile", "--metric", "time_ms=1.0"]) == 0
    assert main(["--dir", str(base2b), "result", "Acc", "--attempt", "A1", "--status", "passed", "--primitive", "eval_accuracy"]) == 0
    assert main(["--dir", str(base2b), "attempt", "Explicit running + timeout", "--no-git"]) == 0
    assert main(["--dir", str(base2b), "update", "A2", "--status", "running"]) == 0
    assert main(["--dir", str(base2b), "result", "Perf timeout", "--attempt", "A2", "--status", "timeout", "--primitive", "eval_perf"]) == 0
    assert main(["--dir", str(base2b), "attempt", "Pass + failed optional wait_device", "--no-git"]) == 0
    assert main(["--dir", str(base2b), "result", "Acc", "--attempt", "A3", "--status", "passed", "--primitive", "eval_accuracy"]) == 0
    assert main(["--dir", str(base2b), "result", "Perf", "--attempt", "A3", "--status", "passed", "--primitive", "eval_perf", "--metric", "time_ms=5.0"]) == 0
    assert main(["--dir", str(base2b), "result", "Optional wait fail", "--attempt", "A3", "--status", "failed", "--primitive", "wait_device"]) == 0
    dag2b = build_dag(TraceStore(base_dir=base2b, workspace_root=tmp_path))
    by_id2b = {a["id"]: a for a in dag2b["attempts"]}
    assert dag2b["best_verified_attempt_id"] == "A3"
    assert by_id2b["A1"]["verification_summary"]["perf_state"] == "not_run"
    assert by_id2b["A2"]["verification_summary"]["perf_state"] == "blocked"
    assert by_id2b["A3"]["status"] == "passed"
    assert by_id2b["A3"]["verification_summary"]["has_blocked_events"] is True

    # Regression checks for round-4 findings:
    # 1) Failed action metric (`action eval_perf --status failed --metric latency_ms=1`) cannot win best_verified
    # 2) Passing eval_perf followed by failed/timed-out eval_perf retest updates perf_state to failed/blocked
    # 3) Iteration block with passing compile + timed-out eval_perf reports iteration status='timeout'
    # 4) Passing benchmark with skipped eval_accuracy renders '精度已跳过' warning badge
    from harness_tracer.renderer import render_html
    base6 = tmp_path / ".agent-tracing-r5"
    assert main(["--dir", str(base6), "init", "R5 Guards"]) == 0
    assert main(["--dir", str(base6), "attempt", "Valid winner", "--no-git"]) == 0
    assert main(["--dir", str(base6), "result", "Acc", "--attempt", "A1", "--status", "passed", "--primitive", "eval_accuracy"]) == 0
    assert main(["--dir", str(base6), "result", "Perf", "--attempt", "A1", "--status", "passed", "--metric", "latency_ms=10.0"]) == 0
    assert main(["--dir", str(base6), "attempt", "Failed action metric", "--no-git"]) == 0
    assert main(["--dir", str(base6), "result", "Acc", "--attempt", "A2", "--status", "passed", "--primitive", "eval_accuracy"]) == 0
    assert main(["--dir", str(base6), "action", "eval_perf", "Failed bench action", "--attempt", "A2", "--status", "failed", "--metric", "latency_ms=1.0"]) == 0
    assert main(["--dir", str(base6), "attempt", "Retest timeout", "--no-git"]) == 0
    assert main(["--dir", str(base6), "result", "Perf pass", "--attempt", "A3", "--status", "passed", "--metric", "latency_ms=8.0"]) == 0
    assert main(["--dir", str(base6), "result", "Retest timeout", "--attempt", "A3", "--status", "timeout"]) == 0
    assert main(["--dir", str(base6), "attempt", "Skipped acc + loop timeout", "--no-git"]) == 0
    assert main(["--dir", str(base6), "result", "Skipped acc", "--attempt", "A4", "--status", "skipped", "--primitive", "eval_accuracy"]) == 0
    assert main(["--dir", str(base6), "result", "Perf", "--attempt", "A4", "--status", "passed", "--metric", "latency_ms=7.0"]) == 0
    s6 = TraceStore(base_dir=base6, workspace_root=tmp_path)
    blk = s6.start_block(kind="loop", title="Confirm loop", attempt_id="A3")
    s6.add_result("Compile ok", status="passed", attempt_id="A3", primitive="compile", block_id=blk["block_id"], iteration=1)
    s6.add_result("Perf timeout", status="timeout", attempt_id="A3", primitive="eval_perf", block_id=blk["block_id"], iteration=1)
    s6.end_block(blk["block_id"])
    dag6 = build_dag(s6)
    by_id6 = {a["id"]: a for a in dag6["attempts"]}
    assert dag6["best_verified_attempt_id"] == "A1"
    assert by_id6["A2"]["verification_summary"]["perf_state"] == "failed"
    assert by_id6["A3"]["verification_summary"]["perf_state"] == "blocked"
    assert by_id6["A3"]["blocks"][0]["iterations"][0]["status"] == "timeout"
    assert by_id6["A4"]["verification_summary"]["accuracy_state"] == "skipped"
    assert "精度已跳过" in render_html(dag6)

    # Action wait_device timeout sets perf_state='blocked' until cleared by passing retry;
    # retried non-core result primitive resolves to latest status in iteration summary.
    blk2 = s6.start_block(kind="loop", title="Profiler retry", attempt_id="A1")
    s6.add_result("Prof fail", status="failed", attempt_id="A1", primitive="run_profiler", block_id=blk2["block_id"], iteration=1)
    s6.add_result("Prof ok", status="passed", attempt_id="A1", primitive="run_profiler", block_id=blk2["block_id"], iteration=1)
    s6.end_block(blk2["block_id"])
    assert main(["--dir", str(base6), "attempt", "Action wait timeout", "--no-git"]) == 0
    assert main(["--dir", str(base6), "action", "wait_device", "Wait busy", "--attempt", "A5", "--status", "timeout", "--duration", "30"]) == 0
    dag6b = build_dag(s6)
    by_id6b = {a["id"]: a for a in dag6b["attempts"]}
    assert by_id6b["A1"]["blocks"][0]["iterations"][0]["status"] == "passed"
    assert by_id6b["A5"]["verification_summary"]["perf_state"] == "blocked"

    base3 = tmp_path / ".agent-tracing-aux-diag"
    assert main(["--dir", str(base3), "init", "Aux Diag Isolation", "--metric", "decode_us"]) == 0
    assert main(["--dir", str(base3), "attempt", "Baseline", "--no-git"]) == 0
    assert main(["--dir", str(base3), "result", "Acc", "--attempt", "A1", "--status", "passed", "--primitive", "eval_accuracy"]) == 0
    assert main(["--dir", str(base3), "result", "Perf", "--attempt", "A1", "--status", "passed", "--metric", "decode_us=12000"]) == 0
    assert main(["--dir", str(base3), "attempt", "Untagged faster + diagnostic aux", "--no-git"]) == 0
    assert main(["--dir", str(base3), "result", "Acc", "--attempt", "A2", "--status", "passed", "--primitive", "eval_accuracy"]) == 0
    assert main(["--dir", str(base3), "result", "Primary perf", "--attempt", "A2", "--status", "improved", "--metric", "decode_us=11000"]) == 0
    assert main(["--dir", str(base3), "result", "Aux bw", "--attempt", "A2", "--status", "passed", "--evidence-quality", "diagnostic", "--metric", "bw_gbps=850"]) == 0
    assert main(["--dir", str(base3), "attempt", "Explicit blocked perf", "--no-git"]) == 0
    assert main(["--dir", str(base3), "result", "Acc", "--attempt", "A3", "--status", "passed", "--primitive", "eval_accuracy"]) == 0
    assert main(["--dir", str(base3), "result", "Blocked perf", "--attempt", "A3", "--status", "passed", "--evidence-quality", "blocked", "--metric", "decode_us=10000"]) == 0
    dag3 = build_dag(TraceStore(base_dir=base3, workspace_root=tmp_path))
    by_id3 = {a["id"]: a for a in dag3["attempts"]}
    assert dag3["best_verified_attempt_id"] == "A2"
    assert by_id3["A2"]["evidence_quality"] is None
    assert by_id3["A3"]["evidence_quality"] == "blocked"
    assert by_id3["A3"]["verification_summary"]["perf_state"] == "blocked"

    # Regression checks for round-3 findings:
    # 1) Skipped eval_perf with partial primary metric cannot win best_attempt_id / best_verified_attempt_id
    # 2) Resolved compile timeout (retried and passed) clears current perf_state='blocked' while keeping blocked_events
    # 3) Compile-only pass keeps accuracy_state='not_run' (NOT 'uncollected')
    # 4) No primary_metric + unranked eval_perf pass -> perf_state='measured_unranked' (NOT 'measured_primary')
    base4 = tmp_path / ".agent-tracing-r3"
    assert main(["--dir", str(base4), "init", "R3 Guards", "--metric", "decode_us"]) == 0
    assert main(["--dir", str(base4), "attempt", "Verified baseline", "--no-git"]) == 0
    assert main(["--dir", str(base4), "result", "Acc", "--attempt", "A1", "--status", "passed", "--primitive", "eval_accuracy"]) == 0
    assert main(["--dir", str(base4), "result", "Perf", "--attempt", "A1", "--status", "passed", "--metric", "decode_us=12000"]) == 0
    assert main(["--dir", str(base4), "attempt", "Skipped perf with partial primary", "--no-git"]) == 0
    assert main(["--dir", str(base4), "result", "Acc", "--attempt", "A2", "--status", "passed", "--primitive", "eval_accuracy"]) == 0
    assert main(["--dir", str(base4), "result", "Skipped perf", "--attempt", "A2", "--status", "skipped", "--primitive", "eval_perf", "--metric", "decode_us=9000"]) == 0
    assert main(["--dir", str(base4), "attempt", "Recovered compile timeout", "--no-git"]) == 0
    assert main(["--dir", str(base4), "result", "Compile timeout", "--attempt", "A3", "--status", "timeout", "--primitive", "compile", "--duration", "45"]) == 0
    assert main(["--dir", str(base4), "result", "Compile retry ok", "--attempt", "A3", "--status", "passed", "--primitive", "compile", "--duration", "4"]) == 0
    dag4 = build_dag(TraceStore(base_dir=base4, workspace_root=tmp_path))
    by_id4 = {a["id"]: a for a in dag4["attempts"]}
    assert dag4["best_attempt_id"] == "A1"
    assert dag4["best_verified_attempt_id"] == "A1"
    assert by_id4["A2"]["metrics"]["decode_us"] == 9000
    assert by_id4["A2"]["verification_summary"]["perf_state"] == "not_run"
    assert by_id4["A3"]["status"] == "passed"
    assert by_id4["A3"]["verification_summary"]["has_blocked_events"] is True
    assert by_id4["A3"]["verification_summary"]["blocked_duration_s"] == 45.0
    assert by_id4["A3"]["verification_summary"]["perf_state"] == "not_run"
    assert by_id4["A3"]["verification_summary"]["accuracy_state"] == "not_run"

    base5 = tmp_path / ".agent-tracing-unranked"
    assert main(["--dir", str(base5), "init", "Unranked Perf"]) == 0
    assert main(["--dir", str(base5), "attempt", "Auxiliary only", "--no-git"]) == 0
    assert main(["--dir", str(base5), "result", "Perf pass", "--attempt", "A1", "--status", "passed", "--metric", "samples=10"]) == 0
    dag5 = build_dag(TraceStore(base_dir=base5, workspace_root=tmp_path))
    assert dag5["attempts"][0]["verification_summary"]["perf_state"] == "measured_unranked"

    # Store validation rejects invalid / whitespace-padded evidence_quality
    with pytest.raises(ValueError, match="evidence_quality"):
        store.add_result("Bad quality", status="passed", attempt_id="A1", evidence_quality="diagnostic ")
    with pytest.raises(ValueError, match="evidence_quality"):
        store.update_attempt("A1", evidence_quality="unknown_mode")


