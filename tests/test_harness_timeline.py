"""Tests for Operator Harness execution timeline, reservations/jobs separation, and clock domains."""

import hashlib
import json
from pathlib import Path

from harness_tracer.graph import build_dag
from harness_tracer.harness.contracts import decode_execution_receipts
from harness_tracer.harness.timeline import extract_harness_timeline
from harness_tracer.harness_sync import sync_harness_project
from harness_tracer.store import TraceStore


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_ref(root: Path, rel: str, content: str) -> dict:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    raw = content.encode("utf-8")
    p.write_bytes(raw)
    return {"path": rel, "sha256": _sha_bytes(raw)}


def _write_json_ref(root: Path, rel: str, obj: dict) -> dict:
    return _write_ref(root, rel, json.dumps(obj, ensure_ascii=False, indent=2))


def test_replayed_jit_logs_are_counted_once_across_worker_and_guard(tmp_path):
    def pair(minute):
        return "".join(f"2026-11-27 13:{minute}:{second} [TileLang:tilelang.jit.kernel:INFO] "
                       f"TileLang {action} to compile kernel `k`\n"
                       for second, action in [("00", "begins"), ("02", "completes")])

    identity = dict(project_id="p", run_id="r", request_id="j")
    worker = _write_ref(tmp_path, "runs/r/stdout.log", pair("28"))
    proc = _write_json_ref(tmp_path, "runs/r/process.json", dict(identity,
        schema="operator-harness/process-receipt@1", logs={"stdout.log": worker["sha256"]}))
    raw = _write_ref(tmp_path, "runs/r/r-guard.log", pair("28") + pair("29"))
    device = dict(identity, schema="operator-harness/device-receipt@1", candidate_id="C1",
                  conflicts=[], exit_codes={"guard": 0}, status="released", raw_files=[raw])
    rec = dict(identity, schema="operator-harness/execution-receipt@1", candidate_id="C1",
               valid=True, process=proc, device_receipt=device)
    decoded, = decode_execution_receipts(tmp_path, tmp_path, [rec])
    assert [(row.get("scope", "worker"), row["duration_s"]) for row in decoded["phase_spans"]] == [
        ("worker", 2.0), ("guard", 2.0)]


def test_pure_timeline_golden_producer_shaped_scenarios():
    """Golden pure projection covering:
    - 1 reservation shared by 2 jobs (reservation counted once, jobs counted separately)
    - 0-use env failure vs guard_exit=75 vs used_device
    - verify-only run (evaluated C1, produced []) vs producer_run code-only run (produced [C2])
    - elapsed_only, host_local (out-of-window), and coordinator_aligned receipts + duplicate conflict
    - accepted run missing admission (`missing_start`), open `in_flight` run, reversed clock
    - search@1 `develop-batch` with `members[].id`
    """
    tree = {
        "schema": "operator-harness/search@2",
        "project_id": "golden-op",
        "events": [
            # search@1 develop-batch using `members[].id`
            {
                "at": "2026-11-27T10:00:00+00:00",
                "operation": {
                    "event_id": "e-batch",
                    "op": "develop-batch",
                    "id": "batch-1",
                    "members": [{"id": "dev-code", "search_node_id": "N1"}],
                },
            },
            # Parallel verify-only run admitted via queue-admit
            {
                "at": "2026-11-27T10:02:00+00:00",
                "operation": {
                    "event_id": "e-admit-ver",
                    "op": "queue-admit",
                    "id": "q-ver",
                    "run_id": "ver-only",
                    "request_id": "dispatch-ver",
                },
            },
            # Reservation shared by TWO jobs on ver-only
            {
                "at": "2026-11-27T10:02:10+00:00",
                "operation": {
                    "event_id": "e-res1",
                    "op": "control-reserve",
                    "id": "res-shared",
                    "run_id": "ver-only",
                    "pool": "npu-card2",
                    "amount": 1,
                },
            },
            # Job 1: env failure (used=0, device_guard_started=False)
            {
                "at": "2026-11-27T10:02:12+00:00",
                "operation": {
                    "event_id": "e-j1-i",
                    "op": "control-job",
                    "id": "job-env-fail",
                    "reservation_id": "res-shared",
                    "status": "intent",
                },
            },
            {
                "at": "2026-11-27T10:03:12+00:00",
                "operation": {
                    "event_id": "e-j1-e",
                    "op": "control-job",
                    "id": "job-env-fail",
                    "status": "exited",
                },
            },
            # Job 2 on SAME reservation: guard_exit=75 (device_guard_started=True, device_worker_started=False)
            {
                "at": "2026-11-27T10:03:20+00:00",
                "operation": {
                    "event_id": "e-j2-i",
                    "op": "control-job",
                    "id": "job-guard-75",
                    "reservation_id": "res-shared",
                    "status": "intent",
                },
            },
            {
                "at": "2026-11-27T10:04:20+00:00",
                "operation": {
                    "event_id": "e-j2-s",
                    "op": "control-job",
                    "id": "job-guard-75",
                    "status": "submitted",
                },
            },
            {
                "at": "2026-11-27T10:06:20+00:00",
                "operation": {
                    "event_id": "e-j2-e",
                    "op": "control-job",
                    "id": "job-guard-75",
                    "status": "exited",
                },
            },
            # Deferred settlement 40s after job 2 exit
            {
                "at": "2026-11-27T10:07:00+00:00",
                "operation": {
                    "event_id": "e-res1-settle",
                    "op": "control-settle",
                    "id": "res-shared",
                    "used": 0,
                },
            },
            # dev-code finishes at 10:05:00 (overlaps ver-only [10:02..10:08])
            {
                "at": "2026-11-27T10:05:00+00:00",
                "operation": {"event_id": "e-acc-dev", "op": "accept", "id": "dev-code"},
            },
            {
                "at": "2026-11-27T10:08:00+00:00",
                "operation": {"event_id": "e-acc-ver", "op": "accept", "id": "ver-only"},
            },
            # Accepted run with NO admission event (`missing_start`)
            {
                "at": "2026-11-27T10:09:00+00:00",
                "operation": {"event_id": "e-acc-noadmit", "op": "accept", "id": "legacy-acc"},
            },
            # Reversed clock run (accept before admit)
            {
                "at": "2026-11-27T10:12:00+00:00",
                "operation": {"event_id": "e-rev-run", "op": "run", "id": "rev-run"},
            },
            {
                "at": "2026-11-27T10:11:00+00:00",
                "operation": {"event_id": "e-rev-acc", "op": "accept", "id": "rev-run"},
            },
            # Open in-flight run
            {
                "at": "2026-11-27T10:15:00+00:00",
                "operation": {"event_id": "e-open-run", "op": "run", "id": "open-run"},
            },
        ],
        "control": {
            "budgets": {"npu-card2": {"unit": "executions", "limit": 10}},
            "reservations": {
                "res-shared": {
                    "run_id": "ver-only",
                    "pool": "npu-card2",
                    "amount": 1,
                    "used": 0,
                    "settled": True,
                }
            },
            "jobs": {
                "job-env-fail": {"run_id": "ver-only", "reservation_id": "res-shared", "status": "exited"},
                "job-guard-75": {"run_id": "ver-only", "reservation_id": "res-shared", "status": "exited"},
            },
        },
    }

    run_records = {
        "dev-code": {
            "order_idx": 0,
            "search_node_id": "N1",
            "stage": "develop",
            "operation": "code-only",
            "lifecycle_status": "accepted",
            "disposition": None,
            "input_candidate_id": "C0",
            "evaluated_candidate_id": None,
            "summary": "Offline code only",
        },
        "ver-only": {
            "order_idx": 1,
            "search_node_id": "N2",
            "stage": "develop",
            "operation": "verify-only",
            "lifecycle_status": "accepted",
            "disposition": None,
            "input_candidate_id": "C1",
            "evaluated_candidate_id": "C1",
            "summary": "Verify C1 without producing new code",
        },
        "legacy-acc": {
            "order_idx": 2,
            "search_node_id": "N0",
            "stage": "analysis",
            "operation": "",
            "lifecycle_status": "accepted",
            "disposition": None,
            "input_candidate_id": None,
            "evaluated_candidate_id": None,
            "summary": "Legacy run missing admission",
        },
        "rev-run": {
            "order_idx": 3,
            "search_node_id": "N0",
            "stage": "analysis",
            "operation": "",
            "lifecycle_status": "accepted",
            "disposition": None,
            "input_candidate_id": None,
            "evaluated_candidate_id": None,
            "summary": "Reversed clock",
        },
        "open-run": {
            "order_idx": 4,
            "search_node_id": "N2",
            "stage": "develop",
            "operation": "initial-and-validate",
            "lifecycle_status": "in_flight",
            "disposition": None,
            "input_candidate_id": "C1",
            "evaluated_candidate_id": None,
            "summary": "Still running",
        },
    }

    decoded_receipts_by_run = {
        "ver-only": [
            # elapsed_only receipt
            {
                "project_id": "golden-op",
                "run_id": "ver-only",
                "candidate_id": "C1",
                "request_id": "req-elapsed",
                "backend": "torch_npu",
                "status": "ok",
                "valid": True,
                "identity_ok": True,
                "elapsed_seconds": 12.5,
                "elapsed_source": "process_elapsed",
                "started_at": None,
                "ended_at": None,
                "has_paired_endpoints": False,
                "attestation": {"device_status": None, "device_exits_ok": None},
            },
            # coordinator_aligned receipt matching job-guard-75 by request_id
            {
                "project_id": "golden-op",
                "run_id": "ver-only",
                "candidate_id": "C1",
                "request_id": "job-guard-75",
                "backend": "torch_npu",
                "status": "ok",
                "valid": True,
                "identity_ok": True,
                "elapsed_seconds": 30.0,
                "elapsed_source": "process_elapsed",
                "started_at": "2026-11-27T10:05:00+00:00",
                "ended_at": "2026-11-27T10:05:30+00:00",
                "has_paired_endpoints": True,
                "attestation": {"device_status": "ok", "device_exits_ok": True},
            },
            # Conflicting duplicate for job-guard-75 -> deduplicated + warning
            {
                "project_id": "golden-op",
                "run_id": "ver-only",
                "candidate_id": "C1",
                "request_id": "job-guard-75",
                "backend": "torch_npu",
                "status": "ok",
                "valid": True,
                "identity_ok": True,
                "elapsed_seconds": 99.0,
                "elapsed_source": "process_elapsed",
                "started_at": "2026-11-27T10:05:00+00:00",
                "ended_at": "2026-11-27T10:06:39+00:00",
                "has_paired_endpoints": True,
                "attestation": {"device_status": "ok", "device_exits_ok": True},
            },
            # Out-of-window host_local receipt (skewed clock outside [10:02, 10:08])
            {
                "project_id": "golden-op",
                "run_id": "ver-only",
                "candidate_id": "C1",
                "request_id": "req-skew",
                "backend": "torch_npu",
                "status": "ok",
                "valid": True,
                "identity_ok": True,
                "elapsed_seconds": 10.0,
                "elapsed_source": "paired_endpoints",
                "started_at": "2026-11-27T09:50:00+00:00",
                "ended_at": "2026-11-27T09:50:10+00:00",
                "has_paired_endpoints": True,
                "attestation": {"device_status": None, "device_exits_ok": None},
            },
        ]
    }

    verified_observations = {
        "job-env-fail": {
            "device_guard_started": False,
            "device_worker_started": False,
            "query_exit": 1,
            "diagnostic_excerpt": "set_env.sh: No such file or directory",
        },
        "job-guard-75": {
            "device_guard_started": True,
            "device_worker_started": False,
            "guard_exit": 75,
            "diagnostic_excerpt": "guard exited 75 under contention",
        },
    }

    pause_at = "2026-11-27T10:14:00+00:00"
    tree["events"].append({"at": pause_at, "operation": {"op": "control-pause"}})
    tl, warnings = extract_harness_timeline(
        project_id="golden-op",
        project_events=[{"action": "claim", "at": pause_at, "owner": "successor"}],
        tree=tree,
        run_records=run_records,
        cand_producers={"dev-code": ["C2"]},
        decoded_receipts_by_run=decoded_receipts_by_run,
        verified_observations=verified_observations,
        checked_at="2026-11-27T10:20:00+00:00",
    )

    assert tl["lifecycle_events"] == [
        {"at": pause_at, "label": "协调者接管", "owner": "successor"},
        {"at": pause_at, "label": "暂停新任务"},
    ]
    by_run = {r["run_id"]: r for r in tl["runs"]}
    assert tl["reference_end_at"] == "2026-11-27T10:15:00+00:00"

    # search@1 develop-batch members[].id decoded + producer_run linkage
    assert by_run["dev-code"]["batch_id"] == "batch-1"
    assert by_run["dev-code"]["timing_status"] == "timed"
    assert by_run["dev-code"]["duration_s"] == 300.0
    assert by_run["dev-code"]["produced_candidate_ids"] == ["C2"]
    assert by_run["dev-code"]["evaluated_candidate_id"] is None

    # verify-only: evaluates C1, produces NOTHING
    ver = by_run["ver-only"]
    assert ver["queue_item_id"] == "q-ver"
    assert ver["input_candidate_id"] == "C1"
    assert ver["evaluated_candidate_id"] == "C1"
    assert ver["produced_candidate_ids"] == []
    assert ver["duration_s"] == 360.0

    # Reservation counted ONCE (10:02:10 -> 10:07:00 = 290s); 2 jobs counted independently (60s + 180s = 240s)
    assert len(ver["reservations"]) == 1
    assert ver["reservations"][0]["duration_s"] == 290.0
    assert ver["reservations"][0]["unit"] == "executions"
    assert len(ver["jobs"]) == 2
    jobs_map = {j["job_id"]: j for j in ver["jobs"]}
    assert jobs_map["job-env-fail"]["duration_s"] == 60.0
    assert jobs_map["job-env-fail"]["outcome_tag"] == "env_or_launch_failed"
    assert jobs_map["job-guard-75"]["duration_s"] == 180.0
    assert jobs_map["job-guard-75"]["outcome_tag"] == "guard_exited_no_worker"

    # Receipts: deduplicated (3 unique), explicit clock domains, strict request_id join
    rec_map = {r["request_id"]: r for r in ver["receipt_spans"]}
    assert set(rec_map.keys()) == {"req-elapsed", "job-guard-75", "req-skew"}
    assert rec_map["req-elapsed"]["clock_domain"] == "elapsed_only"
    assert rec_map["req-elapsed"]["matched_job_id"] is None
    assert rec_map["job-guard-75"]["clock_domain"] == "coordinator_aligned"
    assert rec_map["job-guard-75"]["matched_job_id"] == "job-guard-75"
    assert rec_map["req-skew"]["clock_domain"] == "host_local"

    # Missing start, reversed clock, and open run all preserved cleanly
    assert by_run["legacy-acc"]["lifecycle_status"] == "accepted"
    assert by_run["legacy-acc"]["timing_status"] == "missing_start"
    assert by_run["rev-run"]["timing_status"] == "reversed_clock"
    assert by_run["rev-run"]["duration_s"] is None
    assert by_run["open-run"]["lifecycle_status"] == "in_flight"
    assert by_run["open-run"]["timing_status"] == "open"
    assert by_run["open-run"]["open"] is True

    # Honest summary denominators over the 2 valid timed runs ([10:00..10:05] and [10:02..10:08])
    sm = tl["summary"]
    assert sm["run_count"] == 5
    assert sm["timed_run_count"] == 2
    assert sm["open_run_count"] == 1
    assert sm["wall_clock_span_s"] == 480.0       # 10:00 -> 10:08
    assert sm["active_wall_union_s"] == 480.0     # overlapping union [10:00..10:08]
    assert sm["cumulative_run_s"] == 660.0        # 300s + 360s
    assert sm["reservation_summary"]["count"] == 1
    assert sm["reservation_summary"]["total_s"] == 290.0
    assert sm["reservation_summary"]["job_count"] == 2
    assert sm["reservation_summary"]["total_job_s"] == 240.0
    assert sm["receipt_summary"]["count"] == 3
    assert sm["receipt_summary"]["total_s"] == 52.5
    assert sm["receipt_summary"]["aligned_count"] == 1
    assert sm["receipt_summary"]["elapsed_only_count"] == 1
    assert sm["receipt_summary"]["host_local_count"] == 1

    warn_kinds = {w["kind"] for w in warnings}
    assert "timeline_reversed_clock" in warn_kinds
    assert "duplicate_conflicting_receipt" in warn_kinds


def test_sync_harness_timeline_idempotency_observation_drift_and_viewer_upgrade(tmp_path: Path, monkeypatch):
    """End-to-end sync verifies:
    - Repeat sync preserves `receipt_spans` across unchanged-revision short-circuit (`rendered is False`)
    - `job-observation@1` drift produces a non-fatal warning and clearing drift repairs it
    - Viewer-only asset signature bump triggers an automatic atomic HTML re-render
    """
    pid = "tlproj"
    prel = f".workspace/{pid}"
    pdir = tmp_path / prel
    _write_json_ref(
        tmp_path,
        f"{prel}/project.json",
        {"schema": "operator-harness/project@1", "id": pid, "title": "TL Proj", "owner": "sess-1", "status": "active"},
    )
    src_ref = _write_ref(tmp_path, f"{prel}/src/k.py", "def k():\n    return 1\n")
    c0_ref = _write_ref(
        tmp_path,
        f"{prel}/candidates/C0/CANDIDATE.md",
        f"<!-- harness-metadata -->\n"
        f"- contract: operator-harness/candidate@2\n"
        f"- project_id: {pid}\n"
        f"- search_node_id: N0\n"
        f"- candidate_id: C0\n"
        f"- producer_run: dev-1\n"
        f"- parent_candidate: not_applicable\n"
        f"- source: {src_ref['path']}\n"
        f"- source_sha256: {src_ref['sha256']}\n"
        f"<!-- /harness-metadata -->\n",
    )
    t1_ref = _write_ref(
        tmp_path,
        f"{prel}/runs/dev-1/TASK.md",
        f"<!-- harness-metadata -->\n"
        f"- contract: operator-harness/node-task@4\n"
        f"- project_id: {pid}\n"
        f"- search_node_id: N0\n"
        f"- run_id: dev-1\n"
        f"- node: develop\n"
        f"- operation: implement-and-validate\n"
        f"<!-- /harness-metadata -->\n",
    )
    r1_ref = _write_ref(
        tmp_path,
        f"{prel}/runs/dev-1/RESULT.md",
        f"<!-- harness-metadata -->\n"
        f"- contract: operator-harness/node-result@4\n"
        f"- project_id: {pid}\n"
        f"- search_node_id: N0\n"
        f"- run_id: dev-1\n"
        f"- node: develop\n"
        f"- status: completed\n"
        f"- accuracy_status: passed\n"
        f"- performance_status: passed\n"
        f"<!-- /harness-metadata -->\n\nImplemented C0.\n",
    )
    plan_ref = _write_json_ref(
        tmp_path,
        f"{prel}/runs/dev-1/plan.json",
        {
            "schema": "operator-harness/evaluation-plan@1",
            "project_id": pid,
            "performance_kind": "measured",
            "statistic": "median",
            "execution": {"backend": "cpu", "metric": "cpu_wall_ms"},
            "cases": [{"id": "c1", "outputs": ["out"], "min_samples": 1}],
        },
    )
    phase = dict(project_id=pid, run_id="dev-1", request_id="job-1", case_id="c1",
                 phase="accuracy", status="completed", duration_s=2.0,
                 started_at="2026-11-27T12:01:00+00:00", ended_at="2026-11-27T12:01:02+00:00")
    stdout = _write_ref(tmp_path, f"{prel}/runs/dev-1/stdout.log", "".join(
        "HARNESS_PHASE_V1 " + json.dumps(row) + "\n" for row in [
            phase, dict(phase, request_id="another"), dict(phase, phase="compile", started_at=None)]))
    proc_ref = _write_json_ref(
        tmp_path,
        f"{prel}/runs/dev-1/proc.json",
        {
            "schema": "operator-harness/process-receipt@1",
            "project_id": pid,
            "run_id": "dev-1",
            "request_id": "job-1",
            "logs": {"stdout.log": stdout["sha256"]},
            "elapsed_seconds": 4.25,
            "started_at": "2026-11-27T12:01:00+00:00",
            "ended_at": "2026-11-27T12:01:04.250000+00:00",
        },
    )
    exec_ref = _write_json_ref(
        tmp_path,
        f"{prel}/runs/dev-1/exec.json",
        {
            "schema": "operator-harness/execution-receipt@1",
            "project_id": pid,
            "run_id": "dev-1",
            "candidate_id": "C0",
            "request_id": "job-1",
            "backend": "cpu",
            "status": "ok",
            "valid": True,
            "process": proc_ref,
        },
    )
    val_ref = _write_json_ref(
        tmp_path,
        f"{prel}/runs/dev-1/validation.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": pid,
            "run_id": "dev-1",
            "candidate_id": "C0",
            "evaluation_plan": plan_ref,
            "receipts": [exec_ref],
            "cases": [
                {
                    "id": "c1",
                    "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"out": True}},
                    "performance": {"schema": "operator-harness/performance@1", "metric": "cpu_wall_ms", "samples_ms": [1.5]},
                }
            ],
        },
    )
    obs_ref = _write_json_ref(
        tmp_path,
        f"{prel}/runs/dev-1/job-obs.json",
        {
            "schema": "operator-harness/job-observation@1",
            "project_id": pid,
            "run_id": "dev-1",
            "request_id": "job-1",
            "status": "exited",
            "device_guard_started": True,
            "process_receipt": proc_ref,
            "device_worker_started": True,
        },
    )
    tree = {
        "schema": "operator-harness/search@2",
        "project_id": pid,
        "operator": "demo-op",
        "current_node": "N0",
        "nodes": {"N0": {"parent": None, "status": "open", "hypothesis": "Root"}},
        "candidates": {"C0": {"search_node_id": "N0", "parent_candidate": None, "manifest": c0_ref}},
        "runs": {
            "dev-1": {
                "search_node_id": "N0",
                "stage": "develop",
                "candidate_id": None,
                "task": t1_ref,
                "result": r1_ref,
                "evaluation_plan": plan_ref,
                "acceptance": {"validation": {"manifest": val_ref, "candidate_id": "C0", "eligible": True}},
            }
        },
        "control": {
            "budgets": {"cpu-local": {"unit": "executions", "limit": 5}},
            "reservations": {"res-1": {"run_id": "dev-1", "pool": "cpu-local", "amount": 1, "used": 1, "settled": True}},
            "jobs": {"job-1": {"run_id": "dev-1", "reservation_id": "res-1", "status": "exited", "evidence": obs_ref}},
        },
        "events": [
            {"at": "2026-11-27T12:00:00+00:00", "operation": {"event_id": "e1", "op": "queue-admit", "id": "q1", "run_id": "dev-1"}},
            {"at": "2026-11-27T12:00:30+00:00", "operation": {"event_id": "e2", "op": "control-reserve", "id": "res-1", "run_id": "dev-1", "pool": "cpu-local", "amount": 1}},
            {"at": "2026-11-27T12:00:31+00:00", "operation": {"event_id": "e3", "op": "control-job", "id": "job-1", "reservation_id": "res-1", "status": "intent"}},
            {"at": "2026-11-27T12:01:05+00:00", "operation": {"event_id": "e4", "op": "control-job", "id": "job-1", "status": "exited"}},
            {"at": "2026-11-27T12:01:06+00:00", "operation": {"event_id": "e5", "op": "control-settle", "id": "res-1", "used": 1}},
            {"at": "2026-11-27T12:01:07+00:00", "operation": {"op": "run-activity", "event_id": "a1", "run_id": "dev-1", "id": "review", "state": "start", "label": "检查测量结果"}},
            {"at": "2026-11-27T12:01:09+00:00", "operation": {"op": "run-activity", "event_id": "a2", "run_id": "dev-1", "id": "review", "state": "end"}},
            {"at": "2026-11-27T12:01:10+00:00", "operation": {"event_id": "e6", "op": "candidate", "id": "C0"}},
            {"at": "2026-11-27T12:02:00+00:00", "operation": {"event_id": "e7", "op": "accept", "id": "dev-1"}},
        ],
    }
    _write_json_ref(tmp_path, f"{prel}/search/tree.json", tree)

    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    s1 = sync_harness_project(pdir, store=store)
    assert s1["rendered"] is True
    dag1 = build_dag(TraceStore(base_dir=store.base_dir, trace_id=s1["trace_id"], workspace_root=tmp_path))
    tl1 = dag1["operator_harness"]["execution_timeline"]
    assert len(tl1["runs"]) == 1
    r_tl1 = tl1["runs"][0]
    assert r_tl1["duration_s"] == 120.0
    assert r_tl1["produced_candidate_ids"] == ["C0"]
    assert r_tl1["evaluated_candidate_id"] == "C0"
    assert len(r_tl1["receipt_spans"]) == 1
    assert r_tl1["receipt_spans"][0]["clock_domain"] == "coordinator_aligned"
    assert r_tl1["receipt_spans"][0]["matched_job_id"] == "job-1"
    assert r_tl1["jobs"][0]["outcome_tag"] == "used_device"

    assert r_tl1["coordinator_activities"] == [dict(id="review", label="检查测量结果",
        started_at="2026-11-27T12:01:07+00:00", ended_at="2026-11-27T12:01:09+00:00")]
    assert [(s["phase"], s["aligned"]) for s in r_tl1["phase_spans"]] == [("accuracy", True), ("compile", False)]

    # Repeat sync MUST be strict no-op AND preserve `receipt_spans` across unchanged-revision continue!
    s2 = sync_harness_project(pdir, store=store)
    assert s2["added_events"] == 0
    assert s2["rendered"] is False
    dag2 = build_dag(TraceStore(base_dir=store.base_dir, trace_id=s2["trace_id"], workspace_root=tmp_path))
    assert len(dag2["operator_harness"]["execution_timeline"]["runs"][0]["receipt_spans"]) == 1

    # Corrupt optional job-observation file -> non-fatal warning, timeline still intact!
    obs_path = tmp_path / obs_ref["path"]
    orig_obs = obs_path.read_bytes()
    obs_path.write_text('{"corrupt": true}', encoding="utf-8")
    s3 = sync_harness_project(pdir, store=store)
    assert s3["warning_count"] >= 1
    dag3 = build_dag(TraceStore(base_dir=store.base_dir, trace_id=s3["trace_id"], workspace_root=tmp_path))
    assert any(w["kind"] == "job_observation_invalid" for w in dag3["operator_harness"]["knowledge"]["warnings"])
    assert dag3["operator_harness"]["execution_timeline"]["runs"][0]["jobs"][0]["duration_s"] == 34.0

    # Repair observation file -> warning clears cleanly
    obs_path.write_bytes(orig_obs)
    s4 = sync_harness_project(pdir, store=store)
    assert s4["warning_count"] == 0

    log_path = tmp_path / stdout["path"]
    original_log = log_path.read_bytes()
    log_path.write_bytes(original_log + b"modified")
    assert sync_harness_project(pdir, store=store)["warning_count"] >= 1
    changed = build_dag(TraceStore(base_dir=store.base_dir, trace_id=s1["trace_id"], workspace_root=tmp_path))
    assert changed["operator_harness"]["execution_timeline"]["runs"][0]["phase_spans"] == []
    log_path.write_bytes(original_log)
    assert sync_harness_project(pdir, store=store)["warning_count"] == 0

    # Viewer-only asset signature upgrade MUST trigger re-render even with zero upstream changes
    import harness_tracer.harness_sync as hs_mod
    monkeypatch.setattr(hs_mod, "VIEWER_ASSETS_SIG", "upgraded9999")
    s5 = sync_harness_project(pdir, store=store)
    assert s5["added_events"] == 0
    assert s5["rendered"] is True


def test_timeline_shared_used_reservation_and_missing_intent_stay_honest():
    """Shared reservation with `used=1` must NOT label a failed sibling job as `used_device`,
    and a terminal job lacking a timestamped `intent` must report `missing_start` instead of 0s.
    """
    tree = {
        "schema": "operator-harness/search@2",
        "project_id": "p-shared",
        "events": [
            {"at": "2026-11-27T10:00:00+00:00", "operation": {"event_id": "e1", "op": "run", "id": "r1"}},
            {"at": "2026-11-27T10:00:05+00:00", "operation": {"event_id": "e2", "op": "control-reserve", "id": "res-1", "run_id": "r1", "pool": "npu", "amount": 1}},
            {"at": "2026-11-27T10:00:10+00:00", "operation": {"event_id": "e3", "op": "control-job", "id": "j-fail", "reservation_id": "res-1", "status": "intent"}},
            {"at": "2026-11-27T10:00:20+00:00", "operation": {"event_id": "e4", "op": "control-job", "id": "j-fail", "status": "exited"}},
            # j-ok has NO intent event, only terminal exited
            {"at": "2026-11-27T10:01:00+00:00", "operation": {"event_id": "e5", "op": "control-job", "id": "j-ok", "reservation_id": "res-1", "status": "exited"}},
            {"at": "2026-11-27T10:01:05+00:00", "operation": {"event_id": "e6", "op": "control-settle", "id": "res-1", "used": 1}},
            {"at": "2026-11-27T10:02:00+00:00", "operation": {"event_id": "e7", "op": "accept", "id": "r1"}},
        ],
        "control": {
            "reservations": {"res-1": {"run_id": "r1", "pool": "npu", "amount": 1, "used": 1, "settled": True}},
            "jobs": {
                "j-fail": {"run_id": "r1", "reservation_id": "res-1", "status": "exited"},
                "j-ok": {"run_id": "r1", "reservation_id": "res-1", "status": "exited"},
            },
        },
    }
    tl, _ = extract_harness_timeline(
        project_id="p-shared",
        tree=tree,
        run_records={"r1": {"order_idx": 0, "search_node_id": "N0", "stage": "develop", "operation": "", "lifecycle_status": "accepted"}},
        cand_producers={},
        decoded_receipts_by_run={},
        verified_observations={
            "j-fail": {"device_guard_started": False, "device_worker_started": False, "query_exit": 1},
            "j-ok": {"device_guard_started": True, "device_worker_started": True, "guard_exit": 0},
        },
        checked_at="2026-11-27T10:05:00+00:00",
    )
    jobs = {j["job_id"]: j for j in tl["runs"][0]["jobs"]}
    assert jobs["j-fail"]["outcome_tag"] == "env_or_launch_failed"
    assert jobs["j-fail"]["timing_status"] == "timed"
    assert jobs["j-fail"]["duration_s"] == 10.0
    assert jobs["j-ok"]["outcome_tag"] == "used_device"
    assert jobs["j-ok"]["timing_status"] == "missing_start"
    assert jobs["j-ok"]["duration_s"] is None

    # Without per-job observations on a shared positive-usage reservation, neither job is misclassified as 0-usage
    # (`unacquired`) or `used_device`: both stay honestly `unknown`. Also, a mismatched device receipt identity
    # must NOT export `device_conflicts`.
    tl_unobs, _ = extract_harness_timeline(
        project_id="p-shared",
        tree=tree,
        run_records={"r1": {"order_idx": 0, "search_node_id": "N0", "stage": "develop", "operation": "", "lifecycle_status": "accepted"}},
        cand_producers={},
        decoded_receipts_by_run={
            "r1": [
                {
                    "project_id": "p-shared",
                    "run_id": "r1",
                    "request_id": "j-fail",
                    "backend": "torch_npu",
                    "status": "ok",
                    "valid": True,
                    "identity_ok": True,
                    "elapsed_seconds": 5.0,
                    "attestation": {
                        "device_identity_ok": False,
                        "device_conflicts_valid": True,
                        "device_conflicts": 2,
                        "device_status": "identity_mismatch",
                        "device_exits_ok": False,
                    },
                }
            ]
        },
        verified_observations={},
        checked_at="2026-11-27T10:05:00+00:00",
    )
    unobs_jobs = {j["job_id"]: j for j in tl_unobs["runs"][0]["jobs"]}
    assert unobs_jobs["j-fail"]["outcome_tag"] == "unknown"
    assert unobs_jobs["j-ok"]["outcome_tag"] == "unknown"
    assert tl_unobs["runs"][0]["receipt_spans"][0]["device_conflicts"] is None



def test_worker_starts_unknown_ends_and_parallel_nested_compile_union(tmp_path):
    from harness_tracer.harness.contracts import _read_phase_lines
    from harness_tracer.harness.timeline import _nest_compiles

    identity = dict(project_id="p", run_id="r", request_id="j")
    log = tmp_path / "stdout.log"
    def record(i, phase, start, end=None):
        row = dict(identity, span_id=i, phase=phase, case_id="small",
                   started_at=f"2026-01-01T00:00:{start:02}+00:00")
        text = "HARNESS_PHASE_START_V1 " + json.dumps(row) + "\n"
        if end is not None:
            row.update(ended_at=f"2026-01-01T00:00:{end:02}+00:00", duration_s=end-start, status="completed")
            text += "HARNESS_PHASE_V1 " + json.dumps(row) + "\n"
        return text
    log.write_text(record(1, "accuracy", 0, 10) + record(2, "compile", 1, 4)
                   + record(3, "compile", 2, 5) + record(4, "compile", 8))
    rows = [dict(row, request_id="j") for row in _read_phase_lines(log, identity)]
    _nest_compiles(rows)
    assert rows[0]["compile_wall_s"] == 4
    assert rows[1]["inside_phase"] == rows[2]["inside_phase"] == "accuracy"
    assert rows[3]["status"] == "end_unknown" and rows[3]["duration_s"] is None
    log.write_text("HARNESS_COMPILE_OBSERVATION_V1 " + json.dumps(dict(identity, reason="info_disabled")))
    gap, = _read_phase_lines(log, identity)
    assert (gap["status"], gap["reason"], gap["duration_s"]) == ("unobserved", "info_disabled", None)
