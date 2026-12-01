"""Unit tests for TraceStore, PrimitiveRegistry, DAG edges, blocks, and phase profiling."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess

from harness_tracer.graph import build_dag
from harness_tracer.store import TraceStore


def _ts(base: datetime, sec: float) -> str:
    return (base + timedelta(seconds=sec)).isoformat()


def test_independent_attempts_have_no_chronological_edges(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("No fake edges", primary_metric="latency_ms")
    t0 = datetime(2026, 11, 25, 0, 0, 0, tzinfo=timezone.utc)

    store.add_attempt("Double buffering", attempt_id="A1", capture_git=False, ts=_ts(t0, 0))
    store.add_attempt("Independent tiling idea", attempt_id="A2", capture_git=False, ts=_ts(t0, 10))
    store.add_attempt(
        "Pivoted tiling",
        attempt_id="A3",
        relations=[("A1", "pivoted_from", "A1 had no speedup")],
        capture_git=False,
        ts=_ts(t0, 20),
    )

    dag = build_dag(store)
    assert len(dag["attempts"]) == 3
    # Only A1 -> A3 exists; A2 must remain completely independent!
    assert len(dag["edges"]) == 1
    edge = dag["edges"][0]
    assert edge["source"] == "A1"
    assert edge["target"] == "A3"
    assert edge["type"] == "pivoted_from"
    assert edge["kind"] == "causal"


def test_git_parent_commit_auto_creates_code_from_edge(tmp_path: Path):
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True)

    f = tmp_path / "kernel.py"
    f.write_text("v = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "kernel.py"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "v1"], cwd=tmp_path, check=True, capture_output=True)

    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Git lineage")
    store.add_attempt("Baseline", attempt_id="A1", capture_git=True)

    f.write_text("v = 2\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-am", "v2"], cwd=tmp_path, check=True, capture_output=True)
    store.add_attempt("Refine", attempt_id="A2", capture_git=True)

    dag = build_dag(store)
    code_edges = [e for e in dag["edges"] if e["type"] == "code_from"]
    assert len(code_edges) == 1
    assert code_edges[0]["source"] == "A1"
    assert code_edges[0]["target"] == "A2"
    assert code_edges[0]["auto_inferred"] is True


def test_custom_primitives_and_graceful_fallback(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Primitives")
    store.register_primitive("run_ncu", category="verify_diagnose", label="Nsight Compute", default_phase="profile")
    store.add_attempt("Profile test", attempt_id="A1", capture_git=False)
    store.add_action("run_ncu", "Collect NCU metrics", attempt_id="A1")
    store.add_action("brand_new_custom_op", "Unregistered action", attempt_id="A1")

    dag = build_dag(store)
    items = dag["attempts"][0]["items"]
    assert items[0]["primitive_label"] == "Nsight Compute"
    assert items[0]["category"] == "verify_diagnose"
    assert items[1]["primitive_label"] == "brand_new_custom_op"
    assert items[1]["category"] == "custom"


def test_explicit_blocks_and_auto_folded_loops(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Blocks")
    store.add_attempt("Explicit tree + auto loop", attempt_id="A1", capture_git=False)

    # Explicit tree block
    b_tree = store.start_block("tree", "Compare tile shapes", attempt_id="A1", block_id="B1")
    store.add_result("Tile 64", "passed", attempt_id="A1", block_id="B1", branch="64x64")
    store.add_result("Tile 128", "improved", attempt_id="A1", block_id="B1", branch="128x128")
    store.end_block(b_tree["block_id"], summary="Picked 128x128")

    # Ungrouped consecutive compile/fix loop -> should auto-fold!
    store.add_action("write_kernel", "Edit 1", attempt_id="A1")
    store.add_result("Compile 1", "failed", attempt_id="A1", primitive="compile")
    store.add_action("write_kernel", "Fix 2", attempt_id="A1")
    store.add_result("Compile 2", "passed", attempt_id="A1", primitive="compile")

    dag = build_dag(store)
    blocks = dag["attempts"][0]["blocks"]
    explicit_tree = [b for b in blocks if b["kind"] == "tree" and not b["auto_grouped"]]
    auto_loops = [b for b in blocks if b["kind"] == "loop" and b["auto_grouped"]]
    assert len(explicit_tree) == 1
    assert len(explicit_tree[0]["branches"]) == 2
    assert len(auto_loops) == 1
    assert len(auto_loops[0]["iterations"]) == 2


def test_phase_profiling_auto_close_and_unattributed(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Profiling")
    t0 = datetime(2026, 11, 25, 1, 0, 0, tzinfo=timezone.utc)

    store.add_attempt("Timed attempt", attempt_id="A1", capture_git=False, ts=_ts(t0, 0))
    # Start analysis at t=0, switch to edit at t=10 (auto-closes analysis=10s), end edit at t=25 (15s)
    store.start_phase("analysis", attempt_id="A1", ts=_ts(t0, 0))
    store.start_phase("edit", attempt_id="A1", ts=_ts(t0, 10))
    store.end_phase(attempt_id="A1", ts=_ts(t0, 25))
    # Gap from t=25 to t=35 (10s unattributed), then compile from t=35 to t=50 (15s)
    store.add_result(
        "Compile",
        status="passed",
        attempt_id="A1",
        primitive="compile",
        phase="compile",
        started_at=_ts(t0, 35),
        ended_at=_ts(t0, 50),
        duration_s=15.0,
        ts=_ts(t0, 50),
    )

    dag = build_dag(store)
    ps = dag["attempts"][0]["phase_summary"]
    assert ps["analysis"] == 10.0
    assert ps["edit"] == 15.0
    assert ps["compile"] == 15.0
    assert ps["unattributed"] == 10.0
    assert dag["global_profiling"]["total_s"] == 50.0


def test_large_artifact_referenced_without_copying(tmp_path: Path):
    big_file = tmp_path / "dump.nsys"
    big_file.write_bytes(b"X" * 100000)

    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Artifacts")
    ref = store.reference_artifact(str(big_file), copy_if_small=True, max_copy_bytes=1024)
    assert ref["size"] == 100000
    assert "sha256" in ref
    assert "snapshot" not in ref


def test_duplicate_attempt_id_does_not_crash_or_duplicate(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Dup attempt")
    store.add_attempt("First A1", attempt_id="A1", capture_git=False)
    store.add_action("write_kernel", "Edit 1", attempt_id="A1")
    store.add_attempt("Second A1", attempt_id="A1", capture_git=False)

    dag = build_dag(store)
    assert len(dag["attempts"]) == 1
    assert dag["attempts"][0]["id"] == "A1"
    assert len(dag["attempts"][0]["items"]) == 1


def test_add_attempt_event_id_idempotency_does_not_duplicate_edges(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Idempotent edges")
    store.add_attempt("Base", attempt_id="A1", capture_git=False)
    store.add_attempt(
        "Next",
        attempt_id="A2",
        relations=[("A1", "motivated_by", "reason")],
        capture_git=False,
        event_id="ev-a2",
    )
    store.add_attempt(
        "Next",
        attempt_id="A2",
        relations=[("A1", "motivated_by", "reason")],
        capture_git=False,
        event_id="ev-a2",
    )
    edge_events = [e for e in store.load_events() if e["type"] == "edge_added"]
    assert len(edge_events) == 1


def test_path_traversal_blocked_and_artifact_prefix_sanitized(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Safe trace", trace_id="safe")
    ref = store.save_text_artifact("../../escape", "hello")
    saved_path = store.artifacts_dir / ref["path"]
    assert saved_path.exists()
    assert saved_path.resolve().parent == store.artifacts_dir.resolve()

    bad_store = TraceStore(base_dir=tmp_path / ".agent-tracing", trace_id="../escape", workspace_root=tmp_path)
    try:
        _ = bad_store.trace_dir
        assert False, "Expected ValueError for path traversal trace_id"
    except ValueError:
        pass


def test_exclusive_phase_timing_and_open_phase(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Exclusive timing")
    t0 = datetime(2026, 11, 25, 2, 0, 0, tzinfo=timezone.utc)

    store.add_attempt("Nested run", attempt_id="A1", capture_git=False, ts=_ts(t0, 0))
    # Outer phase: analysis 0..60s, inner compile item 10..30s (same actor)
    store.start_phase("analysis", attempt_id="A1", ts=_ts(t0, 0))
    store.add_result(
        "Compile",
        status="passed",
        attempt_id="A1",
        primitive="compile",
        phase="compile",
        started_at=_ts(t0, 10),
        ended_at=_ts(t0, 30),
        duration_s=20.0,
        ts=_ts(t0, 30),
    )
    store.end_phase(attempt_id="A1", ts=_ts(t0, 60))

    # Open phase on A2: started at 0, attempt updated at 40 without ending phase
    store.add_attempt("Open phase", attempt_id="A2", capture_git=False, ts=_ts(t0, 0))
    store.start_phase("analysis", attempt_id="A2", ts=_ts(t0, 0))
    store.update_attempt("A2", summary="Still analyzing", ts=_ts(t0, 40))

    dag = build_dag(store)
    a1 = dag["attempts"][0]
    assert a1["phase_summary"]["analysis"] == 40.0
    assert a1["phase_summary"]["compile"] == 20.0
    assert a1["stats"]["total_duration_s"] == 60.0
    assert a1["stats"]["wall_duration_s"] == 60.0
    assert a1["stats"]["compile_count"] == 1
    assert a1["stats"]["eval_count"] == 0

    a2 = dag["attempts"][1]
    assert a2["phase_summary"]["analysis"] == 40.0
    assert "unattributed" not in a2["phase_summary"]
    assert a2["timeline"][0]["open"] is True


def test_result_status_machine_auto_vs_explicit(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Status machine")
    store.add_attempt("Auto status", attempt_id="A1", capture_git=False)
    store.add_result("Acc", "passed", attempt_id="A1", primitive="eval_accuracy")
    store.add_result("Perf", "failed", attempt_id="A1", primitive="eval_perf")

    store.add_attempt("Explicit status", attempt_id="A2", capture_git=False)
    store.update_attempt("A2", status="abandoned", abandon_reason="OOM")
    store.add_result("Late pass", "passed", attempt_id="A2", primitive="eval_accuracy")

    dag = build_dag(store)
    assert dag["attempts"][0]["status"] == "failed"
    assert dag["attempts"][1]["status"] == "abandoned"


def test_accepted_run_closes_only_unscored_siblings(tmp_path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Candidate registration")
    for cid in ("C1", "C1f", "C2"):
        store.add_attempt(cid, attempt_id=cid, capture_git=False)
    store.update_attempt(attempt_id="C1f", status="passed")
    meta = store.load_meta()
    meta["operator_harness"] = {"candidates": {"C2": {"producer_run": "r2"}}, "execution_timeline": {"runs": [
        {"lifecycle_status": "accepted", "open": False, "evaluated_candidate_id": "C1f",
         "produced_candidate_ids": ["C1", "C1f"]},
        {"run_id": "r2", "stage": "develop", "lifecycle_status": "in_flight", "open": True,
         "jobs": [{"final_status": "running"}], "produced_candidate_ids": ["C2"]},
    ]}}
    store.meta_path.write_text(json.dumps(meta))
    attempts = {a["id"]: a for a in build_dag(store)["attempts"]}
    assert attempts["C1"]["status"] == "producer_finished"
    assert attempts["C1"]["accuracy_status"] == "unverified"
    assert attempts["C1f"]["status"] == "passed"
    assert attempts["C2"]["status"] == "running"
