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
