"""Tests for `harness-tracer sync-harness --project-dir` (Operator Harness @4/@2 adapter)."""

import contextlib
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess

from harness_tracer.cli import main as cli_main
from harness_tracer.exporters import format_summary
from harness_tracer.graph import build_dag
from harness_tracer.store import TraceStore


def _run_cli(argv):
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli_main(argv)
    return rc, out.getvalue(), err.getvalue()


def _write_file(ws: Path, rel: str, content: str) -> dict:
    path = ws / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode("utf-8")
    path.write_bytes(data)
    return {"path": rel, "sha256": hashlib.sha256(data).hexdigest()}


def _write_json(ws: Path, rel: str, obj: dict) -> dict:
    return _write_file(ws, rel, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def _md(title: str, fields: dict, body: str = "") -> str:
    meta = "\n".join(f"- {k}: {v}" for k, v in fields.items())
    return f"# {title}\n\n<!-- harness-metadata -->\n{meta}\n<!-- /harness-metadata -->\n\n{body}\n"


def _build_harness_project(ws: Path, project_id: str = "topk", *, state_dir: str = ".workspace") -> Path:
    proj_dir = ws / state_dir / project_id
    proj_rel = f"{state_dir}/{project_id}"

    _write_json(
        ws,
        f"{proj_rel}/project.json",
        {
            "schema": "operator-harness/project@1",
            "id": project_id,
            "title": "TopK Operator Harness Project",
            "status": "active",
            "owner": "coordinator-1",
            "repositories": {},
            "events": [{"sequence": 1, "at": "2026-11-27T01:00:00+00:00", "action": "init", "owner": "coordinator-1"}],
        },
    )

    # Frozen evaluation plan inputs
    req_ref = _write_file(ws, f"{proj_rel}/REQUIREMENTS.md", "TopK FP32 bit-exact\n")
    ref_ref = _write_file(ws, f"{proj_rel}/ref.py", "def ref(x): return x\n")
    cmp_ref = _write_file(ws, f"{proj_rel}/cmp.py", "def cmp(a, b): return True\n")
    cases_ref = _write_json(ws, f"{proj_rel}/cases.json", {"cases": ["small", "primary"]})
    proto_ref = _write_file(ws, f"{proj_rel}/protocol.md", "warmup 30 repeat 50\n")
    env_ref = _write_file(ws, f"{state_dir}/environments/a5.md", "Ascend950PR\n")
    adapter_ref = _write_file(ws, f"{proj_rel}/adapter.py", "def run(): pass\n")

    plan_ref = _write_json(
        ws,
        f"{proj_rel}/plan.json",
        {
            "schema": "operator-harness/evaluation-plan@1",
            "project_id": project_id,
            "performance_kind": "measured",
            "statistic": "mean",
            "inputs": {
                "requirements": req_ref,
                "reference": ref_ref,
                "comparator": cmp_ref,
                "cases": cases_ref,
                "protocol": proto_ref,
                "environment": env_ref,
            },
            "execution": {
                "adapter": adapter_ref,
                "backend": "torch_npu",
                "metric": "mean_device_busy_union_ms",
                "timeout_seconds": 120,
            },
            "cases": [
                {"id": "small", "outputs": ["values", "indices"], "min_samples": 2, "max_latency_ms": 0.1},
                {"id": "primary", "outputs": ["values", "indices"], "min_samples": 2, "max_latency_ms": 0.3},
            ],
        },
    )

    # Candidate C1 (faster mean: small=0.055, primary=0.245 -> mean=0.150)
    src_c1 = _write_file(ws, f"{proj_rel}/runs/r1/src/topk.py", "def topk(x):\n    buffer = 'double'\n    return buffer\n")
    bld_c1 = _write_json(ws, f"{proj_rel}/runs/r1/build.json", {"flags": ["-O2"]})
    lch_c1 = _write_json(ws, f"{proj_rel}/runs/r1/launch.json", {"grid": [64]})
    cand_c1 = _write_file(
        ws,
        f"{proj_rel}/runs/r1/CANDIDATE.md",
        _md(
            "候选 C1",
            {
                "contract": "operator-harness/candidate@2",
                "project_id": project_id,
                "search_node_id": "N0",
                "candidate_id": "C1",
                "producer_run": "r1",
                "parent_candidate": "not_applicable",
                "task_contract": f"{proj_rel}/REQUIREMENTS.md",
                "source_sha256": src_c1["sha256"],
                "build_sha256": bld_c1["sha256"],
                "launch_sha256": lch_c1["sha256"],
                "source": src_c1["path"],
                "build": bld_c1["path"],
                "launch": lch_c1["path"],
            },
            body="1) 初始双缓冲 Warp 实现，对大形状主用例最优。",
        ),
    )

    # Run r1_fail: closed failed compile attempt on C1 (tests multiple runs per candidate)
    r1f_task = _write_file(
        ws,
        f"{proj_rel}/runs/r1_fail/TASK.md",
        _md(
            "节点任务",
            {
                "contract": "operator-harness/node-task@4",
                "search_node_id": "N0",
                "run_id": "r1_fail",
                "node": "develop",
                "operation": "implement-and-validate",
                "project_id": project_id,
            },
        ),
    )
    r1f_ckpt = _write_file(ws, f"{proj_rel}/runs/r1_fail/RESULT.md", "compile failed\n")
    r1f_cl = _write_json(ws, f"{proj_rel}/runs/r1_fail/closure.json", {"schema": "operator-harness/run-closure@1", "summary": "syntax error"})

    # Run r1: accepted validation of C1 WITH real process receipt elapsed_seconds
    r1_task = _write_file(
        ws,
        f"{proj_rel}/runs/r1/TASK.md",
        _md(
            "节点任务",
            {
                "contract": "operator-harness/node-task@4",
                "search_node_id": "N0",
                "run_id": "r1",
                "node": "develop",
                "operation": "initial-and-validate",
                "project_id": project_id,
                "performance_required": "true",
                "evaluation_plan": plan_ref["path"],
            },
        ),
    )
    r1_proc = _write_json(
        ws,
        f"{proj_rel}/runs/r1/jobs/req1/process-receipt.json",
        {
            "schema": "operator-harness/process-receipt@1",
            "project_id": project_id,
            "run_id": "r1",
            "request_id": "req1",
            "status": "exited",
            "exit_codes": {"process": 0},
            "elapsed_seconds": 42.5,
            "started_at": "2026-11-27T01:05:00+00:00",
            "ended_at": "2026-11-27T01:05:42.500000+00:00",
        },
    )
    r1_val = _write_json(
        ws,
        f"{proj_rel}/runs/r1/validation.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": project_id,
            "run_id": "r1",
            "candidate_id": "C1",
            "candidate": cand_c1,
            "evaluation_plan": plan_ref,
            "artifacts": {"source": src_c1, "build": bld_c1, "launch": lch_c1},
            "receipts": [{"schema": "operator-harness/execution-receipt@1", "request_id": "req1", "process": r1_proc}],
            "cases": [
                {
                    "id": "small",
                    "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"values": True, "indices": True}},
                    "performance": {"schema": "operator-harness/performance@1", "metric": "mean_device_busy_union_ms", "samples_ms": [0.054, 0.056]},
                },
                {
                    "id": "primary",
                    "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"values": True, "indices": True}},
                    "performance": {"schema": "operator-harness/performance@1", "metric": "mean_device_busy_union_ms", "samples_ms": [0.244, 0.246]},
                },
            ],
            "diagnostics": [],
        },
    )
    r1_res = _write_file(
        ws,
        f"{proj_rel}/runs/r1/RESULT.md",
        _md(
            "节点结果",
            {
                "contract": "operator-harness/node-result@4",
                "project_id": project_id,
                "search_node_id": "N0",
                "run_id": "r1",
                "node": "develop",
                "status": "completed",
                "updated_at": "2026-11-27T01:06:00+00:00",
                "accuracy_status": "passed",
                "performance_status": "passed",
                "candidate_manifest": cand_c1["path"],
                "validation_evidence": r1_val["path"],
            },
            body="C1 全量精度通过，主形状 0.245ms，小形状 0.055ms。",
        ),
    )

    # Standalone analysis run (no candidate produced)
    ra_task = _write_file(
        ws,
        f"{proj_rel}/runs/ra1/TASK.md",
        _md(
            "分析任务",
            {
                "contract": "operator-harness/node-task@4",
                "search_node_id": "N1",
                "run_id": "ra1",
                "node": "analysis",
                "operation": "diagnose",
                "project_id": project_id,
            },
        ),
    )
    ra_res = _write_file(
        ws,
        f"{proj_rel}/runs/ra1/RESULT.md",
        _md(
            "分析结果",
            {
                "contract": "operator-harness/node-result@4",
                "project_id": project_id,
                "search_node_id": "N1",
                "run_id": "ra1",
                "node": "analysis",
                "status": "completed",
                "updated_at": "2026-11-27T01:08:00+00:00",
            },
            body="小形状单行块不需要双缓冲，关闭双缓冲可明显降小形状延迟。",
        ),
    )

    # Candidate C2 (derived from C1; slightly slower mean 0.151 due to primary=0.252, but small=0.050 much better)
    src_c2 = _write_file(ws, f"{proj_rel}/runs/r2/src/topk.py", "def topk(x):\n    buffer = 'single_for_small'\n    return buffer\n")
    bld_c2 = _write_json(ws, f"{proj_rel}/runs/r2/build.json", {"flags": ["-O2"]})
    lch_c2 = _write_json(ws, f"{proj_rel}/runs/r2/launch.json", {"grid": [64]})
    cand_c2 = _write_file(
        ws,
        f"{proj_rel}/runs/r2/CANDIDATE.md",
        _md(
            "候选 C2",
            {
                "contract": "operator-harness/candidate@2",
                "project_id": project_id,
                "search_node_id": "N1",
                "candidate_id": "C2",
                "producer_run": "r2",
                "parent_candidate": "C1",
                "task_contract": f"{proj_rel}/REQUIREMENTS.md",
                "source_sha256": src_c2["sha256"],
                "build_sha256": bld_c2["sha256"],
                "launch_sha256": lch_c2["sha256"],
                "source": src_c2["path"],
                "build": bld_c2["path"],
                "launch": lch_c2["path"],
            },
            body="1) 单行块关闭双缓冲；2) 保持多行块原路径。",
        ),
    )
    # Run r2: accepted validation of C2 WITHOUT receipt timing (timing must stay unknown!)
    r2_task = _write_file(
        ws,
        f"{proj_rel}/runs/r2/TASK.md",
        _md(
            "节点任务",
            {
                "contract": "operator-harness/node-task@4",
                "search_node_id": "N1",
                "run_id": "r2",
                "node": "develop",
                "operation": "implement-and-validate",
                "project_id": project_id,
                "performance_required": "true",
                "evaluation_plan": plan_ref["path"],
            },
        ),
    )
    r2_val = _write_json(
        ws,
        f"{proj_rel}/runs/r2/validation.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": project_id,
            "run_id": "r2",
            "candidate_id": "C2",
            "candidate": cand_c2,
            "evaluation_plan": plan_ref,
            "artifacts": {"source": src_c2, "build": bld_c2, "launch": lch_c2},
            "receipts": [],
            "cases": [
                {
                    "id": "small",
                    "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"values": True, "indices": True}},
                    "performance": {"schema": "operator-harness/performance@1", "metric": "mean_device_busy_union_ms", "samples_ms": [0.049, 0.051]},
                },
                {
                    "id": "primary",
                    "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"values": True, "indices": True}},
                    "performance": {"schema": "operator-harness/performance@1", "metric": "mean_device_busy_union_ms", "samples_ms": [0.251, 0.253]},
                },
            ],
            "diagnostics": [],
        },
    )
    r2_res = _write_file(
        ws,
        f"{proj_rel}/runs/r2/RESULT.md",
        _md(
            "节点结果",
            {
                "contract": "operator-harness/node-result@4",
                "project_id": project_id,
                "search_node_id": "N1",
                "run_id": "r2",
                "node": "develop",
                "status": "completed",
                "updated_at": "2026-11-27T01:12:00+00:00",
                "accuracy_status": "passed",
                "performance_status": "passed",
                "candidate_manifest": cand_c2["path"],
                "validation_evidence": r2_val["path"],
            },
            body="C2 全部精度通过，小形状降至 0.050ms，主形状 0.252ms。",
        ),
    )

    tree = {
        "schema": "operator-harness/search@2",
        "project_id": project_id,
        "operator": "topk",
        "task_contract": f"{proj_rel}/REQUIREMENTS.md",
        "current_node": "N1",
        "nodes": {
            "N0": {"parent": None, "hypothesis": "建立双缓冲 Warp TopK 基线", "scope": "all shapes", "status": "open"},
            "N1": {"parent": "N0", "hypothesis": "单行块关闭双缓冲以优化小形状", "scope": "small shapes", "status": "open"},
        },
        "candidates": {
            "C1": {"search_node_id": "N0", "parent_candidate": None, "manifest": cand_c1},
            "C2": {"search_node_id": "N1", "parent_candidate": "C1", "manifest": cand_c2},
        },
        "runs": {
            "r1_fail": {
                "search_node_id": "N0",
                "stage": "develop",
                "candidate_id": "C1",
                "task": r1f_task,
                "result": None,
                "evaluator": {},
                "closure": {"disposition": "abandoned", "reason": "初版编译语法错误", "checkpoint": r1f_ckpt, "evidence": r1f_cl, "successor": None},
            },
            "r1": {
                "search_node_id": "N0",
                "stage": "develop",
                "candidate_id": None,
                "task": r1_task,
                "result": r1_res,
                "evaluator": {},
                "evaluation_plan": plan_ref,
                "acceptance": {
                    "validation": {
                        "manifest": r1_val,
                        "candidate": cand_c1,
                        "candidate_id": "C1",
                        "comparison": {"backend": "torch_npu", "metric": "mean_device_busy_union_ms"},
                        "eligible": True,
                    }
                },
            },
            "ra1": {
                "search_node_id": "N1",
                "stage": "analysis",
                "candidate_id": None,
                "task": ra_task,
                "result": ra_res,
                "evaluator": {},
            },
            "r2": {
                "search_node_id": "N1",
                "stage": "develop",
                "candidate_id": "C1",
                "task": r2_task,
                "result": r2_res,
                "evaluator": {},
                "evaluation_plan": plan_ref,
                "acceptance": {
                    "validation": {
                        "manifest": r2_val,
                        "candidate": cand_c2,
                        "candidate_id": "C2",
                        "comparison": {"backend": "torch_npu", "metric": "mean_device_busy_union_ms"},
                        "eligible": True,
                    }
                },
            },
        },
        "best": {
            "candidate_id": "C1",
            "run_id": "r1",
            "comparison": {"backend": "torch_npu", "metric": "mean_device_busy_union_ms"},
            "reason": "C1 为首个全量达标候选",
        },
        "hot": {},
        "cooled_inputs": [],
        "events": [
            {"at": "2026-11-27T01:04:00+00:00", "operation": {"event_id": "ev-cand-c1", "op": "candidate", "id": "C1"}},
            {"at": "2026-11-27T01:04:30+00:00", "operation": {"event_id": "ev-close-r1f", "op": "close-run", "id": "r1_fail"}},
            {"at": "2026-11-27T01:06:00+00:00", "operation": {"event_id": "ev-acc-r1", "op": "accept", "id": "r1"}},
            {"at": "2026-11-27T01:06:05+00:00", "operation": {"event_id": "ev-prom-c1", "op": "promote-candidate", "run_id": "r1", "reason": "C1 为首个全量达标候选"}},
            {"at": "2026-11-27T01:08:00+00:00", "operation": {"event_id": "ev-acc-ra1", "op": "accept", "id": "ra1"}},
            {"at": "2026-11-27T01:10:00+00:00", "operation": {"event_id": "ev-cand-c2", "op": "candidate", "id": "C2"}},
            {"at": "2026-11-27T01:12:00+00:00", "operation": {"event_id": "ev-acc-r2", "op": "accept", "id": "r2"}},
        ],
    }
    _write_json(ws, f"{proj_rel}/search/tree.json", tree)
    return proj_dir


def test_sync_harness_three_step_golden_acceptance(tmp_path: Path):
    proj_dir = _build_harness_project(tmp_path, "topk")
    tree_path = proj_dir / "search" / "tree.json"

    # Snapshot all upstream project file hashes to confirm sync-harness NEVER mutates .workspace/topk
    before_proj_hashes = {
        str(p.relative_to(proj_dir)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(proj_dir.rglob("*"))
        if p.is_file()
    }

    # --- STEP 1: Sync after accepting C1 & C2 measurements (C1 currently promoted) ---
    rc1, out1, err1 = _run_cli(["--json", "sync-harness", "--project-dir", str(proj_dir)])
    assert rc1 == 0, err1
    res1 = json.loads(out1)
    assert res1["project_id"] == "topk"
    assert res1["trace_id"] == "harness-topk"
    assert res1["added_events"] > 0
    assert res1["upstream_event_count"] == 7
    assert res1["last_upstream_event_id"] == "ev-acc-r2"
    assert res1["best_attempt_id"] == "C1"
    assert res1["promoted_candidate_id"] == "C1"
    assert res1["selected_attempt_id"] is None
    assert res1["rendered"] is True
    assert Path(res1["viewer_path"]).is_file()

    store = TraceStore(base_dir=tmp_path / ".agent-tracing", trace_id="harness-topk", workspace_root=tmp_path)
    dag1 = build_dag(store)
    by_id1 = {a["id"]: a for a in dag1["attempts"]}
    assert set(by_id1) == {"C1", "C2"}

    # C1 retains its administrative closure evidence AND accepted accuracy/perf runs + real timing (42.5s),
    # without fabricating a compile failure count from the abandoned run!
    c1_items = by_id1["C1"]["items"]
    assert any(it["kind"] == "evidence" and "r1_fail" in it["title"] and "abandoned" in it["title"] for it in c1_items)
    assert by_id1["C1"]["stats"]["compile_count"] == 0
    assert any(it["primitive"] == "eval_accuracy" and it["status"] == "passed" for it in c1_items)
    assert any(it["primitive"] == "eval_perf" for it in c1_items)
    assert by_id1["C1"]["phase_summary"] == {"eval_perf": 42.5}
    assert by_id1["C1"]["stats"]["total_duration_s"] == 42.5
    assert by_id1["C1"]["timeline"][0]["duration_s"] == 42.5
    assert len(by_id1["C1"]["measurements"]) == 2

    # C2 has NO process-receipt timing -> timeline stays empty & no fabricated unattributed time!
    assert by_id1["C2"]["timeline"] == []
    assert by_id1["C2"]["phase_summary"] == {}
    assert by_id1["C2"]["stats"]["total_duration_s"] == 0.0
    assert len(by_id1["C2"]["measurements"]) == 2
    assert by_id1["C2"]["measurements"][0]["case"] == "small"
    assert by_id1["C2"]["measurements"][0]["mean_device_busy_union_ms"] == 0.05

    # Standalone analysis run (ra1) without candidate is preserved as a global evidence item
    assert any("ra1" in it["title"] for it in dag1["global_items"])

    # Code snapshot diff C1 -> C2 works automatically via code_from edge
    c2_cc = by_id1["C2"]["code_changes"]
    assert c2_cc["base_attempt_id"] == "C1"
    assert len(c2_cc["files"]) == 1
    assert "-    buffer = 'double'" in c2_cc["files"][0]["diff"]
    assert "+    buffer = 'single_for_small'" in c2_cc["files"][0]["diff"]

    # --- STEP 2: Coordinator separately promotes C2 (no new benchmark!) -> re-sync ---
    tree = json.loads(tree_path.read_text(encoding="utf-8"))
    tree["best"] = {
        "candidate_id": "C2",
        "run_id": "r2",
        "comparison": {"backend": "torch_npu", "metric": "mean_device_busy_union_ms"},
        "reason": "C2 修复小形状回退，按业务权重晋升",
    }
    tree["events"].append(
        {
            "at": "2026-11-27T01:15:00+00:00",
            "operation": {
                "event_id": "ev-prom-c2",
                "op": "promote-candidate",
                "run_id": "r2",
                "reason": "C2 修复小形状回退，按业务权重晋升",
            },
        }
    )
    tree_path.write_text(json.dumps(tree, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    rc2, out2, err2 = _run_cli(["--json", "sync-harness", "--project-dir", str(proj_dir)])
    assert rc2 == 0, err2
    res2 = json.loads(out2)
    assert res2["added_events"] == 1
    assert res2["upstream_event_count"] == 8
    assert res2["last_upstream_event_id"] == "ev-prom-c2"
    # Tracing fastest remains C1; Harness promoted is now C2; selected remains None!
    assert res2["best_attempt_id"] == "C1"
    assert res2["promoted_candidate_id"] == "C2"
    assert res2["promoted_reason"] == "C2 修复小形状回退，按业务权重晋升"
    assert res2["selected_attempt_id"] is None
    assert res2["rendered"] is True

    dag2 = build_dag(store)
    summary_txt = format_summary(dag2)
    assert "Best: C1" in summary_txt
    assert "Promoted: C2" in summary_txt
    assert "C2 修复小形状回退，按业务权重晋升" in summary_txt
    html = Path(res2["viewer_path"]).read_text(encoding="utf-8")
    assert "协调者晋升依据" in html
    assert "C2 修复小形状回退，按业务权重晋升" in html

    # --- STEP 3: Repeat sync with no upstream changes -> strictly 0 new events ---
    rc3, out3, err3 = _run_cli(["--json", "sync-harness", "--project-dir", str(proj_dir)])
    assert rc3 == 0, err3
    res3 = json.loads(out3)
    assert res3["added_events"] == 0
    assert res3["total_events"] == res2["total_events"]
    assert res3["rendered"] is False
    sync_state = json.loads(Path(res3["sync_state_path"]).read_text(encoding="utf-8"))
    assert sync_state["upstream_event_count"] == 8
    assert sync_state["promoted_candidate_id"] == "C2"

    # Verify upstream project files were untouched (excluding our explicit Step 2 tree.json edit)
    after_proj_hashes = {
        str(p.relative_to(proj_dir)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(proj_dir.rglob("*"))
        if p.is_file()
    }
    for rel, h in before_proj_hashes.items():
        if rel != "search/tree.json":
            assert after_proj_hashes[rel] == h


def test_sync_harness_rejects_bad_contracts_and_tampered_hashes(tmp_path: Path):
    proj_dir = _build_harness_project(tmp_path, "badproj")

    # 1) Reject directory outside `.workspace/<id>`
    wrong_dir = tmp_path / "not_workspace" / "badproj"
    wrong_dir.mkdir(parents=True)
    rc_bad, _, err_bad = _run_cli(["sync-harness", "--project-dir", str(wrong_dir)])
    assert rc_bad != 0
    assert ".workspace" in err_bad

    # 2) Reject tampered referenced validation.json (sha256 mismatch)
    val_file = proj_dir / "runs" / "r1" / "validation.json"
    orig_bytes = val_file.read_bytes()
    val_file.write_bytes(orig_bytes + b"\n")
    rc_tamper, _, err_tamper = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc_tamper != 0
    assert "sha256 mismatch" in err_tamper
    val_file.write_bytes(orig_bytes)

    # 3) Reject unsupported search tree schema version
    tree_path = proj_dir / "search" / "tree.json"
    tree = json.loads(tree_path.read_text(encoding="utf-8"))
    tree["schema"] = "operator-harness/search@99"
    tree_path.write_text(json.dumps(tree), encoding="utf-8")
    rc_ver, _, err_ver = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc_ver != 0
    assert "unsupported search tree schema" in err_ver


def test_sync_harness_integrity_guards_and_incremental_edge_cases(tmp_path: Path):
    """Covers Codex review findings: closure/cooled/source/receipt verification, metric refresh, --no-render, accuracy, lineage."""
    # --- A. Closure & cooled-input absolute/tampered refs & source/receipt digest checks ---
    proj_dir = _build_harness_project(tmp_path, "guardproj")
    tree_path = proj_dir / "search" / "tree.json"
    secret = tmp_path / "outside_secret.txt"
    secret.write_text("do-not-leak\n", encoding="utf-8")

    # A1) Closure ref pointing to absolute path outside project must fail
    orig_tree = json.loads(tree_path.read_text(encoding="utf-8"))
    bad_tree = json.loads(json.dumps(orig_tree))
    bad_tree["runs"]["r1_fail"]["closure"]["evidence"] = {
        "path": str(secret),
        "sha256": hashlib.sha256(secret.read_bytes()).hexdigest(),
    }
    tree_path.write_text(json.dumps(bad_tree), encoding="utf-8")
    rc, _, err = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc != 0 and "workspace-relative" in err

    # A2) Cooled input with tampered sha256 must fail
    cool_ref = _write_file(tmp_path, ".workspace/guardproj/knowledge/cool.md", "cooled lesson\n")
    bad_tree = json.loads(json.dumps(orig_tree))
    bad_tree["cooled_inputs"] = [{"search_node_id": "N0", "reason": "reuse", "artifact": {"path": cool_ref["path"], "sha256": "0" * 64}}]
    tree_path.write_text(json.dumps(bad_tree), encoding="utf-8")
    rc, _, err = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc != 0 and "sha256 mismatch" in err
    tree_path.write_text(json.dumps(orig_tree), encoding="utf-8")

    # A3) Tampered candidate source file must fail before recording a wrong snapshot
    src_c1_file = proj_dir / "runs" / "r1" / "src" / "topk.py"
    orig_src = src_c1_file.read_bytes()
    src_c1_file.write_bytes(orig_src + b"# mutated\n")
    rc, _, err = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc != 0 and "sha256 mismatch" in err
    src_c1_file.write_bytes(orig_src)

    # A4) Tampered process receipt must fail instead of silently dropping timing
    rec_file = proj_dir / "runs" / "r1" / "jobs" / "req1" / "process-receipt.json"
    orig_rec = rec_file.read_bytes()
    rec_file.write_bytes(orig_rec + b"\n")
    rc, _, err = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc != 0 and "sha256 mismatch" in err
    # Verify rollback: no events persisted from failed sync
    store_g = TraceStore(base_dir=tmp_path / ".agent-tracing", trace_id="harness-guardproj", workspace_root=tmp_path)
    assert store_g.load_events() == []
    # Restoring receipt succeeds with real timing
    rec_file.write_bytes(orig_rec)
    rc, out, err = _run_cli(["--json", "sync-harness", "--project-dir", str(proj_dir)])
    assert rc == 0, err
    assert build_dag(store_g)["attempts"][0]["phase_summary"]["eval_perf"] == 42.5

    # --- B. --no-render followed by ordinary sync must refresh stale index.html ---
    tree_b = json.loads(tree_path.read_text(encoding="utf-8"))
    tree_b["best"] = {"candidate_id": "C2", "run_id": "r2", "comparison": {}, "reason": "延迟重新渲染验证"}
    tree_b["events"].append(
        {"at": "2026-11-27T01:20:00+00:00", "operation": {"event_id": "ev-prom-b", "op": "promote-candidate", "run_id": "r2", "reason": "延迟重新渲染验证"}}
    )
    tree_path.write_text(json.dumps(tree_b), encoding="utf-8")

    rc_nr, out_nr, err_nr = _run_cli(["--json", "sync-harness", "--project-dir", str(proj_dir), "--no-render"])
    assert rc_nr == 0, err_nr
    res_nr = json.loads(out_nr)
    assert res_nr["added_events"] == 1
    assert res_nr["rendered"] is False
    assert "延迟重新渲染验证" not in Path(res_nr["viewer_path"]).read_text(encoding="utf-8")

    rc_r, out_r, err_r = _run_cli(["--json", "sync-harness", "--project-dir", str(proj_dir)])
    assert rc_r == 0, err_r
    res_r = json.loads(out_r)
    assert res_r["added_events"] == 0
    assert res_r["rendered"] is True
    assert "延迟重新渲染验证" in Path(res_r["viewer_path"]).read_text(encoding="utf-8")

    # Subsequent repeat sync skips render cleanly
    rc_r2, out_r2, _ = _run_cli(["--json", "sync-harness", "--project-dir", str(proj_dir)])
    assert rc_r2 == 0 and json.loads(out_r2)["rendered"] is False


def test_sync_harness_deferred_plan_metric_unverified_accuracy_and_stable_node_lineage(tmp_path: Path):
    """Covers deferred evaluation-plan metric refresh, missing accuracy evidence, and stable node lineage."""
    project_id = "deferred"
    proj_rel = f".workspace/{project_id}"
    proj_dir = tmp_path / ".workspace" / project_id

    _write_json(
        tmp_path,
        f"{proj_rel}/project.json",
        {
            "schema": "operator-harness/project@1",
            "id": project_id,
            "title": "Deferred Metric Project",
            "status": "active",
            "owner": "coord",
            "repositories": {},
            "events": [],
        },
    )

    # Step 1: Sync BEFORE any evaluation_plan exists (only C1 on N0 and C2 on N1 without parent_candidate)
    src1 = _write_file(tmp_path, f"{proj_rel}/runs/r1/src/op.py", "x = 1\n")
    cand1 = _write_file(
        tmp_path,
        f"{proj_rel}/runs/r1/CANDIDATE.md",
        _md(
            "C1",
            {
                "contract": "operator-harness/candidate@2",
                "project_id": project_id,
                "search_node_id": "N0",
                "candidate_id": "C1",
                "source": src1["path"],
                "source_sha256": src1["sha256"],
            },
        ),
    )
    src2 = _write_file(tmp_path, f"{proj_rel}/runs/r2/src/op.py", "x = 2\n")
    cand2 = _write_file(
        tmp_path,
        f"{proj_rel}/runs/r2/CANDIDATE.md",
        _md(
            "C2",
            {
                "contract": "operator-harness/candidate@2",
                "project_id": project_id,
                "search_node_id": "N1",
                "candidate_id": "C2",
                "source": src2["path"],
                "source_sha256": src2["sha256"],
            },
        ),
    )
    tree = {
        "schema": "operator-harness/search@2",
        "project_id": project_id,
        "operator": "vecadd",
        "nodes": {
            "N0": {"parent": None, "hypothesis": "Root"},
            "N1": {"parent": "N0", "hypothesis": "Branch without code parent"},
        },
        "candidates": {
            "C1": {"search_node_id": "N0", "parent_candidate": None, "manifest": cand1},
            "C2": {"search_node_id": "N1", "parent_candidate": None, "manifest": cand2},
        },
        "runs": {},
        "best": None,
        "hot": {},
        "cooled_inputs": [],
        "events": [
            {"at": "2026-11-27T02:00:00+00:00", "operation": {"event_id": "e1", "op": "candidate", "id": "C1"}},
            {"at": "2026-11-27T02:01:00+00:00", "operation": {"event_id": "e2", "op": "candidate", "id": "C2"}},
        ],
    }
    _write_json(tmp_path, f"{proj_rel}/search/tree.json", tree)

    rc1, out1, err1 = _run_cli(["--json", "sync-harness", "--project-dir", str(proj_dir)])
    assert rc1 == 0, err1
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", trace_id=f"harness-{project_id}", workspace_root=tmp_path)
    assert store.load_meta()["primary_metric"] == "latency_ms"

    # Step 2: Evaluation plan (cpu -> cpu_wall_ms) arrives with perf-only validation (NO accuracy evidence!)
    #         AND a new candidate C3 is registered on N0 AFTER C2!
    plan = _write_json(
        tmp_path,
        f"{proj_rel}/plan.json",
        {
            "schema": "operator-harness/evaluation-plan@1",
            "project_id": project_id,
            "performance_kind": "measured",
            "statistic": "median",
            "execution": {"backend": "cpu", "metric": "cpu_wall_ms"},
            "cases": [{"id": "c0", "outputs": ["out"], "min_samples": 1}],
        },
    )
    r2_task = _write_file(
        tmp_path,
        f"{proj_rel}/runs/r2/TASK.md",
        _md("T", {"contract": "operator-harness/node-task@4", "project_id": project_id, "run_id": "r2", "node": "develop"}),
    )
    r2_val = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r2/validation.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": project_id,
            "run_id": "r2",
            "candidate_id": "C2",
            "receipts": [],
            "cases": [
                {
                    "id": "c0",
                    "performance": {"schema": "operator-harness/performance@1", "metric": "cpu_wall_ms", "samples_ms": [1.25]},
                }
            ],
        },
    )
    # RESULT omits accuracy_status and validation has NO accuracy reports!
    r2_res = _write_file(
        tmp_path,
        f"{proj_rel}/runs/r2/RESULT.md",
        _md(
            "R",
            {
                "contract": "operator-harness/node-result@4",
                "project_id": project_id,
                "run_id": "r2",
                "node": "develop",
                "status": "completed",
                "performance_status": "passed",
            },
        ),
    )
    src3 = _write_file(tmp_path, f"{proj_rel}/runs/r3/src/op.py", "x = 3\n")
    cand3 = _write_file(
        tmp_path,
        f"{proj_rel}/runs/r3/CANDIDATE.md",
        _md(
            "C3",
            {
                "contract": "operator-harness/candidate@2",
                "project_id": project_id,
                "search_node_id": "N0",
                "candidate_id": "C3",
                "source": src3["path"],
                "source_sha256": src3["sha256"],
            },
        ),
    )
    tree["candidates"]["C3"] = {"search_node_id": "N0", "parent_candidate": None, "manifest": cand3}
    tree["runs"]["r2"] = {
        "search_node_id": "N1",
        "stage": "develop",
        "candidate_id": "C2",
        "task": r2_task,
        "result": r2_res,
        "evaluator": {},
        "evaluation_plan": plan,
        "acceptance": {"validation": {"manifest": r2_val, "candidate_id": "C2", "eligible": True}},
    }
    tree["events"].extend(
        [
            {"at": "2026-11-27T02:02:00+00:00", "operation": {"event_id": "e3", "op": "accept", "id": "r2"}},
            {"at": "2026-11-27T02:03:00+00:00", "operation": {"event_id": "e4", "op": "candidate", "id": "C3"}},
        ]
    )
    _write_json(tmp_path, f"{proj_rel}/search/tree.json", tree)

    rc2, out2, err2 = _run_cli(["--json", "sync-harness", "--project-dir", str(proj_dir)])
    assert rc2 == 0, err2
    dag2 = build_dag(store)

    # 1) Primary metric refreshed from fallback latency_ms -> cpu_wall_ms, so best_attempt_id resolves to C2!
    assert dag2["meta"]["primary_metric"] == "cpu_wall_ms"
    assert dag2["meta"]["target"] == "Operator Harness (cpu)"
    assert dag2["best_attempt_id"] == "C2"

    # 2) Missing accuracy evidence leaves C2 unverified (NOT falsely passed!)
    by_id = {a["id"]: a for a in dag2["attempts"]}
    assert by_id["C2"]["accuracy_status"] == "unverified"
    assert dag2["best_verified_attempt_id"] is None
    assert not any(it["primitive"] == "eval_accuracy" for it in by_id["C2"]["items"])

    # 3) Node-level lineage edge to C2 stayed pinned to C1 (NEVER added a spurious C3 -> C2 edge!)
    edges_to_c2 = [(e["source"], e["target"], e["type"]) for e in dag2["edges"] if e["target"] == "C2"]
    assert edges_to_c2 == [("C1", "C2", "motivated_by")]


def test_sync_harness_strict_verification_binding_timestamps_and_snapshot_promotions(tmp_path: Path):
    """Covers second-pass Codex review findings:
    1. Partial accuracy outputs/cases and non-boolean truthy values cannot mark verified.
    2. Insufficient performance samples / missing cases keep evidence but omit aggregate metric from ranking.
    3. Unknown validation output candidate_id is rejected instead of falling back to input candidate.
    4. Shared `--dir` rejects conflicting project_dir bound to the same trace ID.
    5. Native attempts without phase spans still preserve unattributed time.
    6. Legacy mode requires explicit boolean `legacy: true` (rejects string/implicit fallback).
    7. Missing upstream timestamps stay `None` (ts_unknown=True) rather than stamping sync wall clock.
    8. Snapshot-only `tree["best"]` transitions A -> B -> A -> None reconcile cleanly.
    """
    # --- 1. Native attempt without phase spans preserves unattributed time ---
    native_store = TraceStore(base_dir=tmp_path / "native-store", trace_id="native-1", workspace_root=tmp_path)
    native_store.init_trace("Native trace", trace_id="native-1")
    native_store.add_attempt("Untimed native", attempt_id="A1", capture_git=False, ts="2026-11-27T01:00:00+00:00")
    native_store.add_result("Done", "passed", attempt_id="A1", ts="2026-11-27T01:01:00+00:00")
    native_dag = build_dag(native_store)
    assert native_dag["attempts"][0]["phase_summary"]["unattributed"] == 60.0

    # --- 2. Partial accuracy / insufficient perf samples / missing timestamps / snapshot promotions A->B->A->None ---
    ws1 = tmp_path / "wt1"
    proj_rel = ".workspace/topk"
    proj1 = ws1 / ".workspace" / "topk"
    _write_json(
        ws1,
        f"{proj_rel}/project.json",
        {"schema": "operator-harness/project@1", "id": "topk", "title": "WT1", "status": "active", "owner": "c", "repositories": {}, "events": []},
    )
    plan = _write_json(
        ws1,
        f"{proj_rel}/plan.json",
        {
            "schema": "operator-harness/evaluation-plan@1",
            "project_id": "topk",
            "performance_kind": "measured",
            "statistic": "mean",
            "execution": {"backend": "cpu", "metric": "cpu_wall_ms"},
            "cases": [
                {"id": "small", "outputs": ["values", "indices"], "min_samples": 2},
                {"id": "large", "outputs": ["values", "indices"], "min_samples": 2},
            ],
        },
    )
    src1 = _write_file(ws1, f"{proj_rel}/runs/r1/src/op.py", "a = 1\n")
    cand1 = _write_file(
        ws1,
        f"{proj_rel}/runs/r1/CANDIDATE.md",
        _md("C1", {"contract": "operator-harness/candidate@2", "project_id": "topk", "search_node_id": "N0", "candidate_id": "C1", "source": src1["path"], "source_sha256": src1["sha256"]}),
    )
    src2 = _write_file(ws1, f"{proj_rel}/runs/r2/src/op.py", "a = 2\n")
    cand2 = _write_file(
        ws1,
        f"{proj_rel}/runs/r2/CANDIDATE.md",
        _md("C2", {"contract": "operator-harness/candidate@2", "project_id": "topk", "search_node_id": "N0", "candidate_id": "C2", "source": src2["path"], "source_sha256": src2["sha256"]}),
    )
    r1_task = _write_file(ws1, f"{proj_rel}/runs/r1/TASK.md", _md("T1", {"contract": "operator-harness/node-task@4", "project_id": "topk", "run_id": "r1", "node": "develop"}))
    # r1: FULL accuracy (both cases, both outputs boolean True) and FULL samples (2 each), slower (2.0ms)
    r1_val = _write_json(
        ws1,
        f"{proj_rel}/runs/r1/validation.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": "topk",
            "run_id": "r1",
            "candidate_id": "C1",
            "receipts": [],
            "cases": [
                {
                    "id": "small",
                    "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"values": True, "indices": True}},
                    "performance": {"schema": "operator-harness/performance@1", "metric": "cpu_wall_ms", "samples_ms": [1.0, 1.0]},
                },
                {
                    "id": "large",
                    "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"values": True, "indices": True}},
                    "performance": {"schema": "operator-harness/performance@1", "metric": "cpu_wall_ms", "samples_ms": [3.0, 3.0]},
                },
            ],
        },
    )
    r1_res = _write_file(
        ws1,
        f"{proj_rel}/runs/r1/RESULT.md",
        _md("R1", {"contract": "operator-harness/node-result@4", "project_id": "topk", "run_id": "r1", "node": "develop", "status": "completed", "accuracy_status": "passed", "performance_status": "passed", "updated_at": "2026-11-27T01:05:00+00:00"}),
    )

    r2_task = _write_file(ws1, f"{proj_rel}/runs/r2/TASK.md", _md("T2", {"contract": "operator-harness/node-task@4", "project_id": "topk", "run_id": "r2", "node": "develop"}))
    # r2: INCOMPLETE accuracy (only `values: True`, missing `indices` and missing `large` case)
    #     AND INCOMPLETE performance (only 1 sample for `small` when min_samples=2, missing `large`) — much faster 0.01ms!
    r2_val = _write_json(
        ws1,
        f"{proj_rel}/runs/r2/validation.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": "topk",
            "run_id": "r2",
            "candidate_id": "C2",
            "receipts": [],
            "cases": [
                {
                    "id": "small",
                    "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"values": True}},
                    "performance": {"schema": "operator-harness/performance@1", "metric": "cpu_wall_ms", "samples_ms": [0.01]},
                },
            ],
        },
    )
    r2_res = _write_file(
        ws1,
        f"{proj_rel}/runs/r2/RESULT.md",
        _md("R2", {"contract": "operator-harness/node-result@4", "project_id": "topk", "run_id": "r2", "node": "develop", "status": "completed", "accuracy_status": "passed", "performance_status": "passed"}),
    )

    tree = {
        "schema": "operator-harness/search@2",
        "project_id": "topk",
        "operator": "topk",
        "nodes": {"N0": {"parent": None, "hypothesis": "Root"}},
        "candidates": {
            "C1": {"search_node_id": "N0", "parent_candidate": None, "manifest": cand1},
            "C2": {"search_node_id": "N0", "parent_candidate": "C1", "manifest": cand2},
        },
        "runs": {
            "r1": {"search_node_id": "N0", "stage": "develop", "candidate_id": None, "task": r1_task, "result": r1_res, "evaluation_plan": plan, "acceptance": {"validation": {"manifest": r1_val, "candidate_id": "C1", "eligible": True}}},
            "r2": {"search_node_id": "N0", "stage": "develop", "candidate_id": "C1", "task": r2_task, "result": r2_res, "evaluation_plan": plan, "acceptance": {"validation": {"manifest": r2_val, "candidate_id": "C2", "eligible": True}}},
        },
        "best": {"candidate_id": "C1", "run_id": "r1", "reason": "snap-A"},
        "hot": {},
        "cooled_inputs": [],
        "events": [],  # Intentionally empty -> C1/C2 have NO candidate registration timestamps!
    }
    _write_json(ws1, f"{proj_rel}/search/tree.json", tree)

    shared_dir = tmp_path / "shared-traces"
    rc, out, err = _run_cli(["--dir", str(shared_dir), "--json", "sync-harness", "--project-dir", str(proj1)])
    assert rc == 0, err
    store_shared = TraceStore(base_dir=shared_dir, trace_id="harness-topk", workspace_root=ws1)
    dag = build_dag(store_shared)
    by_id = {a["id"]: a for a in dag["attempts"]}

    # C2 incomplete accuracy & insufficient samples: must stay unverified, keep raw measurements as evidence,
    # omit comparable aggregate metric, and NOT steal best_attempt_id from C1!
    assert by_id["C1"]["accuracy_status"] == "passed"
    assert by_id["C2"]["accuracy_status"] == "unverified"
    assert by_id["C2"]["metrics"] == {}
    assert len(by_id["C2"]["measurements"]) == 1
    assert by_id["C2"]["measurements"][0]["samples_sufficient"] is False
    assert dag["best_attempt_id"] == "C1"
    assert dag["best_verified_attempt_id"] == "C1"

    # Missing upstream candidate timestamps must stay None (NOT stamped with today's sync time!)
    assert by_id["C1"]["created_at"] is None
    assert by_id["C2"]["created_at"] is None

    # Snapshot-only promotion transitions: C1 -> C2 -> C1 -> None (and repeat is 0 events)
    assert dag["promoted_attempt_id"] == "C1"
    for next_best, expected_prom in [
        ({"candidate_id": "C2", "run_id": "r2", "reason": "snap-B"}, "C2"),
        ({"candidate_id": "C1", "run_id": "r1", "reason": "snap-A"}, "C1"),
        (None, None),
    ]:
        tree["best"] = next_best
        _write_json(ws1, f"{proj_rel}/search/tree.json", tree)
        rc_p, out_p, err_p = _run_cli(["--dir", str(shared_dir), "--json", "sync-harness", "--project-dir", str(proj1)])
        assert rc_p == 0, err_p
        res_p = json.loads(out_p)
        assert res_p["added_events"] == 1
        assert res_p["promoted_candidate_id"] == expected_prom
        # Repeat with same snapshot appends 0 events
        rc_rep, out_rep, _ = _run_cli(["--dir", str(shared_dir), "--json", "sync-harness", "--project-dir", str(proj1)])
        assert rc_rep == 0 and json.loads(out_rep)["added_events"] == 0

    # --- 3. Reject unknown output candidate_id instead of misattributing to input candidate ---
    bad_tree = json.loads(json.dumps(tree))
    bad_tree["runs"]["r2"]["acceptance"]["validation"]["candidate_id"] = "C_UNKNOWN"
    _write_json(ws1, f"{proj_rel}/search/tree.json", bad_tree)
    rc_unk, _, err_unk = _run_cli(["--dir", str(shared_dir), "sync-harness", "--project-dir", str(proj1)])
    assert rc_unk != 0 and ("disagrees with acceptance" in err_unk or "unknown candidate_id" in err_unk)

    # --- 4. Reject non-boolean / implicit legacy run mode ---
    bad_legacy = json.loads(json.dumps(tree))
    bad_legacy["runs"]["r2"]["legacy"] = "false"
    _write_json(ws1, f"{proj_rel}/search/tree.json", bad_legacy)
    rc_leg, _, err_leg = _run_cli(["--dir", str(shared_dir), "sync-harness", "--project-dir", str(proj1)])
    assert rc_leg != 0 and "legacy field must be a boolean" in err_leg

    # Also verify omitted `evaluator` does NOT auto-enable legacy mode on a @3 task!
    old_task = _write_file(ws1, f"{proj_rel}/runs/r2/TASK.md", _md("T2", {"contract": "operator-harness/node-task@3", "project_id": "topk", "run_id": "r2", "node": "develop"}))
    bad_ver = json.loads(json.dumps(tree))
    bad_ver["runs"]["r2"]["task"] = old_task
    _write_json(ws1, f"{proj_rel}/search/tree.json", bad_ver)
    rc_v3, _, err_v3 = _run_cli(["--dir", str(shared_dir), "sync-harness", "--project-dir", str(proj1)])
    assert rc_v3 != 0 and "unsupported contract version" in err_v3

    # --- 5. Shared `--dir` rejects a second worktree with the same project name colliding on trace ID ---
    ws2 = tmp_path / "wt2"
    proj2 = _build_harness_project(ws2, "topk")
    rc_col, _, err_col = _run_cli(["--dir", str(shared_dir), "sync-harness", "--project-dir", str(proj2)])
    assert rc_col != 0 and "bound to Operator Harness project" in err_col
    # Passing an explicit distinct --trace succeeds cleanly!
    rc_ok2, _, err_ok2 = _run_cli(["--dir", str(shared_dir), "--trace", "harness-topk-wt2", "sync-harness", "--project-dir", str(proj2)])
    assert rc_ok2 == 0, err_ok2


def test_sync_harness_validation_identity_metric_threshold_revision_and_accuracy_timing(tmp_path: Path):
    """Covers third-pass Codex findings:
    1. Validation manifest project_id/run_id/candidate_id agreement checks.
    2. Performance artifact metric must match plan metric.
    3. Measured latency exceeding max_latency_ms stays regressed even if RESULT claims passed.
    4. Unsupported validation/performance/accuracy schemas are rejected.
    5. Updating validation.json with unchanged RESULT.md produces new revision events.
    6. Accuracy-only validation runs preserve real process-receipt timing.
    """
    proj_dir = _build_harness_project(tmp_path, "strict")
    proj_rel = ".workspace/strict"
    tree_path = proj_dir / "search" / "tree.json"

    # A) Initial sync succeeds
    rc, _, err = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc == 0, err

    # B) Revised validation.json (unchanged RESULT.md!) where C2 exceeds max_latency_ms (0.3ms -> 0.5ms)
    #    even though RESULT.md still says `performance_status: passed`: must record new revision AND mark regressed!
    r2_val_new = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r2/validation.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": "strict",
            "run_id": "r2",
            "candidate_id": "C2",
            "receipts": [],
            "cases": [
                {
                    "id": "small",
                    "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"values": True, "indices": True}},
                    "performance": {"schema": "operator-harness/performance@1", "metric": "mean_device_busy_union_ms", "samples_ms": [0.05, 0.05]},
                },
                {
                    "id": "primary",
                    "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"values": True, "indices": True}},
                    "performance": {"schema": "operator-harness/performance@1", "metric": "mean_device_busy_union_ms", "samples_ms": [0.50, 0.50]},
                },
            ],
        },
    )
    tree = json.loads(tree_path.read_text(encoding="utf-8"))
    tree["runs"]["r2"]["acceptance"]["validation"]["manifest"] = r2_val_new
    tree_path.write_text(json.dumps(tree), encoding="utf-8")
    rc2, out2, err2 = _run_cli(["--json", "sync-harness", "--project-dir", str(proj_dir)])
    assert rc2 == 0, err2
    assert json.loads(out2)["added_events"] > 0
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", trace_id="harness-strict", workspace_root=tmp_path)
    by_id = {a["id"]: a for a in build_dag(store)["attempts"]}
    assert by_id["C2"]["status"] == "regressed"
    assert by_id["C2"]["metrics"]["mean_device_busy_union_ms"] == 0.275

    # C) Accuracy-only run preserves process-receipt timing on eval_accuracy!
    acc_plan = _write_json(
        tmp_path,
        f"{proj_rel}/plan_acc.json",
        {
            "schema": "operator-harness/evaluation-plan@1",
            "project_id": "strict",
            "performance_kind": "none",
            "execution": {"backend": "torch_npu", "metric": "mean_device_busy_union_ms"},
            "cases": [{"id": "small", "outputs": ["values", "indices"]}],
        },
    )
    ra_proc = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r2_acc/proc.json",
        {
            "schema": "operator-harness/process-receipt@1",
            "project_id": "strict",
            "run_id": "r2_acc",
            "elapsed_seconds": 17.25,
            "started_at": "2026-11-27T01:20:00+00:00",
            "ended_at": "2026-11-27T01:20:17.250000+00:00",
        },
    )
    ra_task = _write_file(tmp_path, f"{proj_rel}/runs/r2_acc/TASK.md", _md("TA", {"contract": "operator-harness/node-task@4", "project_id": "strict", "run_id": "r2_acc", "node": "develop"}))
    ra_val = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r2_acc/validation.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": "strict",
            "run_id": "r2_acc",
            "candidate_id": "C2",
            "receipts": [{"schema": "operator-harness/execution-receipt@1", "process": ra_proc}],
            "cases": [{"id": "small", "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"values": True, "indices": True}}}],
        },
    )
    ra_res = _write_file(tmp_path, f"{proj_rel}/runs/r2_acc/RESULT.md", _md("RA", {"contract": "operator-harness/node-result@4", "project_id": "strict", "run_id": "r2_acc", "node": "develop", "status": "completed", "accuracy_status": "passed"}))
    tree["runs"]["r2_acc"] = {
        "search_node_id": "N1",
        "stage": "develop",
        "candidate_id": "C2",
        "task": ra_task,
        "result": ra_res,
        "evaluation_plan": acc_plan,
        "acceptance": {"validation": {"manifest": ra_val, "candidate_id": "C2", "eligible": False}},
    }
    tree_path.write_text(json.dumps(tree), encoding="utf-8")
    rc3, _, err3 = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc3 == 0, err3
    c2_after = {a["id"]: a for a in build_dag(store)["attempts"]}["C2"]
    assert c2_after["phase_summary"]["eval_accuracy"] == 17.25

    # D) Reject metric mismatch (cpu_wall_ms artifact under torch_npu plan)
    bad_metric_val = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r2/validation_bad_metric.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": "strict",
            "run_id": "r2",
            "candidate_id": "C2",
            "receipts": [],
            "cases": [
                {
                    "id": "small",
                    "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"values": True, "indices": True}},
                    "performance": {"schema": "operator-harness/performance@1", "metric": "cpu_wall_ms", "samples_ms": [0.05, 0.05]},
                }
            ],
        },
    )
    bad_t = json.loads(json.dumps(tree))
    bad_t["runs"]["r2"]["acceptance"]["validation"]["manifest"] = bad_metric_val
    tree_path.write_text(json.dumps(bad_t), encoding="utf-8")
    rc_m, _, err_m = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc_m != 0 and "mismatches evaluation plan metric" in err_m

    # E) Reject validation candidate_id disagreeing with acceptance candidate_id
    bad_cand_val = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r2/validation_wrong_cand.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": "strict",
            "run_id": "r2",
            "candidate_id": "C1",
            "receipts": [],
            "cases": [],
        },
    )
    bad_t = json.loads(json.dumps(tree))
    bad_t["runs"]["r2"]["acceptance"]["validation"]["manifest"] = bad_cand_val
    tree_path.write_text(json.dumps(bad_t), encoding="utf-8")
    rc_c, _, err_c = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc_c != 0 and "disagrees with acceptance" in err_c

    # F) Reject unsupported validation schema version
    bad_schema_val = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r2/validation_v99.json",
        {
            "schema": "operator-harness/validation@99",
            "project_id": "strict",
            "run_id": "r2",
            "candidate_id": "C2",
            "receipts": [],
            "cases": [],
        },
    )
    bad_t = json.loads(json.dumps(tree))
    bad_t["runs"]["r2"]["acceptance"]["validation"]["manifest"] = bad_schema_val
    tree_path.write_text(json.dumps(bad_t), encoding="utf-8")
    rc_s, _, err_s = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc_s != 0 and "unsupported validation schema" in err_s


def test_sync_harness_doc_identity_accept_order_elapsed_only_negative_samples_and_manifest_edit(tmp_path: Path):
    """Covers fourth-pass Codex findings:
    1. TASK/RESULT project_id and run_id header mismatches are rejected.
    2. Multiple accepted runs on the same candidate apply in upstream accept-event order regardless of dict key order.
    3. Elapsed-only process receipts keep real duration in phase_summary without anchoring onto accept timestamp.
    4. Negative latency samples are rejected before ranking.
    5. Editing CANDIDATE.md walkthrough prose with unchanged source bytes updates the synced action.
    """
    project_id = "ordproj"
    proj_rel = f".workspace/{project_id}"
    proj_dir = tmp_path / ".workspace" / project_id

    _write_json(
        tmp_path,
        f"{proj_rel}/project.json",
        {"schema": "operator-harness/project@1", "id": project_id, "title": "Order Test", "status": "active", "owner": "c", "repositories": {}, "events": []},
    )
    plan = _write_json(
        tmp_path,
        f"{proj_rel}/plan.json",
        {
            "schema": "operator-harness/evaluation-plan@1",
            "project_id": project_id,
            "performance_kind": "measured",
            "statistic": "mean",
            "execution": {"backend": "cpu", "metric": "cpu_wall_ms"},
            "cases": [{"id": "c0", "outputs": ["out"], "min_samples": 1}],
        },
    )
    src1 = _write_file(tmp_path, f"{proj_rel}/runs/r_first/src/op.py", "def f(): return 1\n")
    cand1 = _write_file(
        tmp_path,
        f"{proj_rel}/runs/r_first/CANDIDATE.md",
        _md(
            "C1",
            {"contract": "operator-harness/candidate@2", "project_id": project_id, "search_node_id": "N0", "candidate_id": "C1", "source": src1["path"], "source_sha256": src1["sha256"]},
            body="初版说明 v1",
        ),
    )

    # Create TWO accepted runs on C1:
    # - `r_z_early` accepted FIRST (event 1): slow 9.0ms
    # - `r_a_late` accepted SECOND (event 2): fast 1.5ms, with ELAPSED-ONLY receipt (no started_at/ended_at)
    # Put `r_a_late` BEFORE `r_z_early` in `tree["runs"]` dict so dict order contradicts acceptance order!
    ra_proc = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r_a_late/proc.json",
        {"schema": "operator-harness/process-receipt@1", "project_id": project_id, "run_id": "r_a_late", "elapsed_seconds": 12.5},
    )
    ra_task = _write_file(tmp_path, f"{proj_rel}/runs/r_a_late/TASK.md", _md("TA", {"contract": "operator-harness/node-task@4", "project_id": project_id, "run_id": "r_a_late", "node": "develop"}))
    ra_val = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r_a_late/validation.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": project_id,
            "run_id": "r_a_late",
            "candidate_id": "C1",
            "receipts": [{"schema": "operator-harness/execution-receipt@1", "process": ra_proc}],
            "cases": [{"id": "c0", "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"out": True}}, "performance": {"schema": "operator-harness/performance@1", "metric": "cpu_wall_ms", "samples_ms": [1.5]}}],
        },
    )
    ra_res = _write_file(tmp_path, f"{proj_rel}/runs/r_a_late/RESULT.md", _md("RA", {"contract": "operator-harness/node-result@4", "project_id": project_id, "run_id": "r_a_late", "node": "develop", "status": "completed", "accuracy_status": "passed", "performance_status": "passed"}, body="复测最终结果 1.5ms"))

    rz_task = _write_file(tmp_path, f"{proj_rel}/runs/r_z_early/TASK.md", _md("TZ", {"contract": "operator-harness/node-task@4", "project_id": project_id, "run_id": "r_z_early", "node": "develop"}))
    rz_val = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r_z_early/validation.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": project_id,
            "run_id": "r_z_early",
            "candidate_id": "C1",
            "receipts": [],
            "cases": [{"id": "c0", "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"out": True}}, "performance": {"schema": "operator-harness/performance@1", "metric": "cpu_wall_ms", "samples_ms": [9.0]}}],
        },
    )
    rz_res = _write_file(tmp_path, f"{proj_rel}/runs/r_z_early/RESULT.md", _md("RZ", {"contract": "operator-harness/node-result@4", "project_id": project_id, "run_id": "r_z_early", "node": "develop", "status": "completed", "accuracy_status": "passed", "performance_status": "passed"}, body="较早结果 9.0ms"))

    tree = {
        "schema": "operator-harness/search@2",
        "project_id": project_id,
        "operator": "op",
        "nodes": {"N0": {"parent": None, "hypothesis": "Root"}},
        "candidates": {"C1": {"search_node_id": "N0", "parent_candidate": None, "manifest": cand1}},
        "runs": {
            # Dict order puts late run FIRST and early run SECOND!
            "r_a_late": {"search_node_id": "N0", "stage": "develop", "candidate_id": "C1", "task": ra_task, "result": ra_res, "evaluation_plan": plan, "acceptance": {"validation": {"manifest": ra_val, "candidate_id": "C1", "eligible": True}}},
            "r_z_early": {"search_node_id": "N0", "stage": "develop", "candidate_id": "C1", "task": rz_task, "result": rz_res, "evaluation_plan": plan, "acceptance": {"validation": {"manifest": rz_val, "candidate_id": "C1", "eligible": True}}},
        },
        "best": None,
        "hot": {},
        "cooled_inputs": [],
        "events": [
            {"at": "2026-11-27T03:00:00+00:00", "operation": {"event_id": "e1", "op": "candidate", "id": "C1"}},
            {"at": "2026-11-27T03:01:00+00:00", "operation": {"event_id": "e2", "op": "accept", "id": "r_z_early"}},
            {"at": "2026-11-27T03:10:00+00:00", "operation": {"event_id": "e3", "op": "accept", "id": "r_a_late"}},
        ],
    }
    _write_json(tmp_path, f"{proj_rel}/search/tree.json", tree)

    rc, _, err = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc == 0, err
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", trace_id=f"harness-{project_id}", workspace_root=tmp_path)
    c1 = build_dag(store)["attempts"][0]

    # 1) Latest accepted run (`r_a_late`, 1.5ms) wins over earlier run (`r_z_early`, 9.0ms) despite reverse dict order!
    assert c1["metrics"]["cpu_wall_ms"] == 1.5
    assert "复测最终结果" in c1["summary"]

    # 2) Elapsed-only receipt retains 12.5s in phase_summary/total_duration_s WITHOUT anchoring onto accept timestamp!
    assert c1["phase_summary"] == {"eval_perf": 12.5}
    assert c1["stats"]["total_duration_s"] == 12.5
    assert len(c1["timeline"]) == 1
    assert c1["timeline"][0]["started_at"] is None
    assert c1["timeline"][0]["ended_at"] is None

    # 3) Editing CANDIDATE.md walkthrough prose with unchanged source bytes updates the synced action!
    cand1_v2 = _write_file(
        tmp_path,
        f"{proj_rel}/runs/r_first/CANDIDATE.md",
        _md(
            "C1",
            {"contract": "operator-harness/candidate@2", "project_id": project_id, "search_node_id": "N0", "candidate_id": "C1", "source": src1["path"], "source_sha256": src1["sha256"]},
            body="修订后的详细说明 v2",
        ),
    )
    tree["candidates"]["C1"]["manifest"] = cand1_v2
    _write_json(tmp_path, f"{proj_rel}/search/tree.json", tree)
    rc_m, out_m, err_m = _run_cli(["--json", "sync-harness", "--project-dir", str(proj_dir)])
    assert rc_m == 0, err_m
    assert json.loads(out_m)["added_events"] == 1
    c1_v2 = build_dag(store)["attempts"][0]
    assert any("修订后的详细说明 v2" in n["detail"] for n in c1_v2["code_changes"]["notes"])

    # 4) Reject negative latency samples
    neg_val = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r_a_late/val_neg.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": project_id,
            "run_id": "r_a_late",
            "candidate_id": "C1",
            "receipts": [],
            "cases": [{"id": "c0", "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"out": True}}, "performance": {"schema": "operator-harness/performance@1", "metric": "cpu_wall_ms", "samples_ms": [-0.5]}}],
        },
    )
    bad_neg = json.loads(json.dumps(tree))
    bad_neg["runs"]["r_a_late"]["acceptance"]["validation"]["manifest"] = neg_val
    _write_json(tmp_path, f"{proj_rel}/search/tree.json", bad_neg)
    rc_neg, _, err_neg = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc_neg != 0 and "invalid negative" in err_neg

    # 5) Reject swapped RESULT run_id header
    bad_swap = json.loads(json.dumps(tree))
    bad_swap["runs"]["r_a_late"]["result"] = rz_res  # run_id=r_z_early attached to r_a_late!
    _write_json(tmp_path, f"{proj_rel}/search/tree.json", bad_swap)
    rc_sw, _, err_sw = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc_sw != 0 and "mismatches run" in err_sw


def test_sync_harness_superseding_revisions_eligibility_legacy_cand_and_utc_offsets(tmp_path: Path):
    """Covers fifth-pass Codex findings:
    1. Revising a run from complete -> incomplete supersedes old accuracy/metrics/duration (no 2x receipt timing)
       and matches a fresh import of the exact same tree.
    2. Flipping acceptance `eligible` updates candidate status (improved <-> passed) without changing files.
    3. Candidate manifest declaring `candidate@1` without explicit upstream `legacy: true` is rejected.
    4. Multi-receipt start/end timestamps with mixed UTC offsets compare as real instants, not strings.
    """
    proj_dir = _build_harness_project(tmp_path, "revproj")
    proj_rel = ".workspace/revproj"
    tree_path = proj_dir / "search" / "tree.json"

    # Initial sync: C1 is complete, eligible=True -> status="improved", accuracy="passed", eval_perf=42.5s
    rc1, _, err1 = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc1 == 0, err1
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", trace_id="harness-revproj", workspace_root=tmp_path)
    c1_init = {a["id"]: a for a in build_dag(store)["attempts"]}["C1"]
    assert c1_init["status"] == "improved"
    assert c1_init["accuracy_status"] == "passed"
    assert c1_init["phase_summary"] == {"eval_perf": 42.5}

    # 1) Flip `eligible` False -> status updates to `passed` without changing any referenced files,
    #    and receipt duration stays 42.5s (NOT 85.0s!).
    tree = json.loads(tree_path.read_text(encoding="utf-8"))
    tree["runs"]["r1"]["acceptance"]["validation"]["eligible"] = False
    tree_path.write_text(json.dumps(tree), encoding="utf-8")
    rc2, out2, err2 = _run_cli(["--json", "sync-harness", "--project-dir", str(proj_dir)])
    assert rc2 == 0, err2
    assert json.loads(out2)["added_events"] > 0
    c1_elig_false = {a["id"]: a for a in build_dag(store)["attempts"]}["C1"]
    assert c1_elig_false["status"] == "passed"
    assert c1_elig_false["phase_summary"] == {"eval_perf": 42.5}

    # 2) Revise r1 validation from complete -> incomplete (keeping the SAME 42.5s process receipt!):
    #    must supersede old accuracy pass and old metrics AND NOT double-count 42.5s!
    r1_proc_ref = json.loads((proj_dir / "runs" / "r1" / "validation.json").read_text(encoding="utf-8"))["receipts"][0]
    r1_val_inc = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r1/validation_inc.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": "revproj",
            "run_id": "r1",
            "candidate_id": "C1",
            "receipts": [r1_proc_ref],
            "cases": [
                {
                    "id": "small",
                    "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"values": True}},
                    "performance": {"schema": "operator-harness/performance@1", "metric": "mean_device_busy_union_ms", "samples_ms": [0.05]},
                }
            ],
        },
    )
    tree["runs"]["r1"]["acceptance"]["validation"]["manifest"] = r1_val_inc
    tree_path.write_text(json.dumps(tree), encoding="utf-8")
    rc3, _, err3 = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc3 == 0, err3

    # Compare incremental sync against a brand-new fresh import of the exact same tree!
    rc_fresh, _, err_fresh = _run_cli(["--trace", "fresh-revproj", "sync-harness", "--project-dir", str(proj_dir)])
    assert rc_fresh == 0, err_fresh
    fresh_store = TraceStore(base_dir=tmp_path / ".agent-tracing", trace_id="fresh-revproj", workspace_root=tmp_path)

    dag_inc = build_dag(store)
    dag_fresh = build_dag(fresh_store)
    c1_inc = {a["id"]: a for a in dag_inc["attempts"]}["C1"]
    c1_fresh = {a["id"]: a for a in dag_fresh["attempts"]}["C1"]

    assert c1_inc["accuracy_status"] == c1_fresh["accuracy_status"] == "unverified"
    assert c1_inc["metrics"] == c1_fresh["metrics"] == {}
    # An incomplete validation has no live job in either reconstruction.
    assert c1_inc["status"] == c1_fresh["status"] == "awaiting_validation"
    assert c1_inc["phase_summary"] == c1_fresh["phase_summary"] == {"eval_perf": 42.5}
    assert dag_inc["best_attempt_id"] == dag_fresh["best_attempt_id"] == "C2"
    assert dag_inc["best_verified_attempt_id"] == dag_fresh["best_verified_attempt_id"] == "C2"

    # 3) Multi-receipt timestamps with mixed UTC offsets:
    #    - recA: 09:00:00+08:00 == 01:00:00Z (EARLIER instant, though string "09:00" > "02:00"!)
    #    - recB: 02:00:00+00:00 == 02:00:00Z .. 02:00:10+00:00
    rec_a = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r2/rec_a.json",
        {
            "schema": "operator-harness/process-receipt@1",
            "project_id": "revproj",
            "run_id": "r2",
            "elapsed_seconds": 5.0,
            "started_at": "2026-11-27T09:00:00+08:00",
            "ended_at": "2026-11-27T09:00:05+08:00",
        },
    )
    rec_b = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r2/rec_b.json",
        {
            "schema": "operator-harness/process-receipt@1",
            "project_id": "revproj",
            "run_id": "r2",
            "elapsed_seconds": 10.0,
            "started_at": "2026-11-27T02:00:00+00:00",
            "ended_at": "2026-11-27T02:00:10+00:00",
        },
    )
    r2_val_tz = json.loads((proj_dir / "runs" / "r2" / "validation.json").read_text(encoding="utf-8"))
    r2_val_tz["receipts"] = [
        {"schema": "operator-harness/execution-receipt@1", "process": rec_b},
        {"schema": "operator-harness/execution-receipt@1", "process": rec_a},
    ]
    r2_val_tz_ref = _write_json(tmp_path, f"{proj_rel}/runs/r2/validation_tz.json", r2_val_tz)
    tree["runs"]["r2"]["acceptance"]["validation"]["manifest"] = r2_val_tz_ref
    tree_path.write_text(json.dumps(tree), encoding="utf-8")
    rc4, _, err4 = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc4 == 0, err4
    c2_tz = {a["id"]: a for a in build_dag(store)["attempts"]}["C2"]
    assert c2_tz["timeline"][0]["started_at"] == "2026-11-27T09:00:00+08:00"
    assert c2_tz["timeline"][0]["ended_at"] == "2026-11-27T02:00:10+00:00"
    assert c2_tz["phase_summary"] == {"eval_perf": 15.0}

    # 4) Reject candidate manifest self-declaring `candidate@1` without upstream `legacy: true`!
    cand_v1 = _write_file(
        tmp_path,
        f"{proj_rel}/runs/r1/CANDIDATE_v1.md",
        _md("C1 legacy", {"contract": "operator-harness/candidate@1", "candidate_id": "C1"}),
    )
    bad_tree = json.loads(json.dumps(tree))
    bad_tree["candidates"]["C1"]["manifest"] = cand_v1
    tree_path.write_text(json.dumps(bad_tree), encoding="utf-8")
    rc_c1, _, err_c1 = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc_c1 != 0 and "unsupported contract version" in err_c1


def test_sync_harness_revised_older_run_order_receipt_idle_gaps_hot_reverify_and_target_change(tmp_path: Path):
    """Covers sixth-pass Codex findings:
    1. Revising an OLDER accepted run on a candidate preserves acceptance order (newer run stays authoritative!).
    2. Timestamp-only receipts separated by idle time sum per-receipt durations without counting the idle gap.
    3. Repeat syncs still verify hot-knowledge refs and reject tampered files.
    4. Knowledge attribution uses candidate registration order independent of JSON key ordering.
    5. Changing fallback target candidate on a validation without changing files supersedes old attribution.
    """
    project_id = "invproj"
    proj_rel = f".workspace/{project_id}"
    proj_dir = tmp_path / ".workspace" / project_id

    _write_json(
        tmp_path,
        f"{proj_rel}/project.json",
        {"schema": "operator-harness/project@1", "id": project_id, "title": "Invariance", "status": "active", "owner": "c", "repositories": {}, "events": []},
    )
    plan = _write_json(
        tmp_path,
        f"{proj_rel}/plan.json",
        {
            "schema": "operator-harness/evaluation-plan@1",
            "project_id": project_id,
            "performance_kind": "measured",
            "statistic": "mean",
            "execution": {"backend": "cpu", "metric": "cpu_wall_ms"},
            "cases": [{"id": "c0", "outputs": ["out"], "min_samples": 1}],
        },
    )
    src1 = _write_file(tmp_path, f"{proj_rel}/runs/r1/src/op.py", "v = 1\n")
    cand1 = _write_file(
        tmp_path,
        f"{proj_rel}/runs/r1/CANDIDATE.md",
        _md("C1", {"contract": "operator-harness/candidate@2", "project_id": project_id, "search_node_id": "N0", "candidate_id": "C1", "source": src1["path"], "source_sha256": src1["sha256"]}),
    )
    src2 = _write_file(tmp_path, f"{proj_rel}/runs/r2/src/op.py", "v = 2\n")
    cand2 = _write_file(
        tmp_path,
        f"{proj_rel}/runs/r2/CANDIDATE.md",
        _md("C2", {"contract": "operator-harness/candidate@2", "project_id": project_id, "search_node_id": "N0", "candidate_id": "C2", "source": src2["path"], "source_sha256": src2["sha256"]}),
    )

    # Two timestamp-only receipts separated by 1h idle gap: 10s + 15s = 25s (NOT 3615s!)
    rec1 = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r_old/rec1.json",
        {"schema": "operator-harness/process-receipt@1", "project_id": project_id, "run_id": "r_old", "started_at": "2026-11-27T01:00:00+00:00", "ended_at": "2026-11-27T01:00:10+00:00"},
    )
    rec2 = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r_old/rec2.json",
        {"schema": "operator-harness/process-receipt@1", "project_id": project_id, "run_id": "r_old", "started_at": "2026-11-27T02:00:00+00:00", "ended_at": "2026-11-27T02:00:15+00:00"},
    )
    ro_task = _write_file(tmp_path, f"{proj_rel}/runs/r_old/TASK.md", _md("TO", {"contract": "operator-harness/node-task@4", "project_id": project_id, "run_id": "r_old", "node": "develop"}))
    ro_val = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r_old/validation.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": project_id,
            "run_id": "r_old",
            "candidate_id": "C1",
            "receipts": [
                {"schema": "operator-harness/execution-receipt@1", "process": rec1},
                {"schema": "operator-harness/execution-receipt@1", "process": rec2},
            ],
            "cases": [{"id": "c0", "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"out": True}}, "performance": {"schema": "operator-harness/performance@1", "metric": "cpu_wall_ms", "samples_ms": [8.0]}}],
        },
    )
    ro_res = _write_file(tmp_path, f"{proj_rel}/runs/r_old/RESULT.md", _md("RO", {"contract": "operator-harness/node-result@4", "project_id": project_id, "run_id": "r_old", "node": "develop", "status": "completed", "accuracy_status": "passed", "performance_status": "passed"}, body="old 8.0ms"))

    rn_task = _write_file(tmp_path, f"{proj_rel}/runs/r_new/TASK.md", _md("TN", {"contract": "operator-harness/node-task@4", "project_id": project_id, "run_id": "r_new", "node": "develop"}))
    rn_val = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r_new/validation.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": project_id,
            "run_id": "r_new",
            "candidate_id": "C1",
            "receipts": [],
            "cases": [{"id": "c0", "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"out": True}}, "performance": {"schema": "operator-harness/performance@1", "metric": "cpu_wall_ms", "samples_ms": [2.0]}}],
        },
    )
    rn_res = _write_file(tmp_path, f"{proj_rel}/runs/r_new/RESULT.md", _md("RN", {"contract": "operator-harness/node-result@4", "project_id": project_id, "run_id": "r_new", "node": "develop", "status": "completed", "accuracy_status": "passed", "performance_status": "passed"}, body="new 2.0ms"))

    # Run `r_fb` has NO candidate_id in validation/acceptance -> falls back to run["candidate_id"]!
    rf_task = _write_file(tmp_path, f"{proj_rel}/runs/r_fb/TASK.md", _md("TF", {"contract": "operator-harness/node-task@4", "project_id": project_id, "run_id": "r_fb", "node": "develop"}))
    rf_val = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r_fb/validation.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": project_id,
            "run_id": "r_fb",
            "receipts": [],
            "cases": [{"id": "c0", "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"out": True}}, "performance": {"schema": "operator-harness/performance@1", "metric": "cpu_wall_ms", "samples_ms": [5.0]}}],
        },
    )
    rf_res = _write_file(tmp_path, f"{proj_rel}/runs/r_fb/RESULT.md", _md("RF", {"contract": "operator-harness/node-result@4", "project_id": project_id, "run_id": "r_fb", "node": "develop", "status": "completed", "accuracy_status": "passed", "performance_status": "passed"}))

    hot_ref = _write_json(tmp_path, f"{proj_rel}/knowledge/h1.json", {"kind": "observation", "nodes": ["N0"], "statement": "hot insight"})

    # Put C2 BEFORE C1 in JSON dict, while events register C2 FIRST then C1 SECOND -> latest registered on N0 is C1!
    tree = {
        "schema": "operator-harness/search@2",
        "project_id": project_id,
        "operator": "op",
        "nodes": {"N0": {"parent": None, "hypothesis": "Root"}},
        "candidates": {
            "C1": {"search_node_id": "N0", "parent_candidate": None, "manifest": cand1},
            "C2": {"search_node_id": "N0", "parent_candidate": None, "manifest": cand2},
        },
        "runs": {
            "r_old": {"search_node_id": "N0", "stage": "develop", "candidate_id": "C1", "task": ro_task, "result": ro_res, "evaluation_plan": plan, "acceptance": {"validation": {"manifest": ro_val, "candidate_id": "C1", "eligible": True}}},
            "r_new": {"search_node_id": "N0", "stage": "develop", "candidate_id": "C1", "task": rn_task, "result": rn_res, "evaluation_plan": plan, "acceptance": {"validation": {"manifest": rn_val, "candidate_id": "C1", "eligible": True}}},
            "r_fb": {"search_node_id": "N0", "stage": "develop", "candidate_id": "C2", "task": rf_task, "result": rf_res, "evaluation_plan": plan, "acceptance": {"validation": {"manifest": rf_val, "eligible": True}}},
        },
        "best": None,
        "hot": {"H1": [hot_ref]},
        "cooled_inputs": [],
        "events": [
            {"at": "2026-11-27T01:00:00+00:00", "operation": {"event_id": "e0", "op": "candidate", "id": "C2"}},
            {"at": "2026-11-27T01:01:00+00:00", "operation": {"event_id": "e1", "op": "candidate", "id": "C1"}},
            {"at": "2026-11-27T01:02:00+00:00", "operation": {"event_id": "e2", "op": "accept", "id": "r_old"}},
            {"at": "2026-11-27T01:03:00+00:00", "operation": {"event_id": "e3", "op": "accept", "id": "r_new"}},
            {"at": "2026-11-27T01:04:00+00:00", "operation": {"event_id": "e4", "op": "accept", "id": "r_fb"}},
        ],
    }
    _write_json(tmp_path, f"{proj_rel}/search/tree.json", tree)

    rc1, _, err1 = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc1 == 0, err1
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", trace_id=f"harness-{project_id}", workspace_root=tmp_path)
    dag1 = build_dag(store)
    by_id1 = {a["id"]: a for a in dag1["attempts"]}

    # Per-receipt duration sum is 25.0s (NOT 3615s!).
    # Strategy node N0 records candidates in registration order ["C2", "C1"] (NOT JSON key order),
    # and H1 stays strictly bound to strategy N0 (NEVER falsely attached to C1 or C2!).
    assert by_id1["C1"]["phase_summary"] == {"eval_perf": 25.0}
    assert by_id1["C1"]["metrics"]["cpu_wall_ms"] == 2.0
    assert not any(it["primitive"] == "produce_hot_knowledge" for it in by_id1["C1"]["items"])
    assert not any(it["primitive"] == "produce_hot_knowledge" for it in by_id1["C2"]["items"])
    oh1 = dag1["operator_harness"]
    n0 = next(n for n in oh1["strategy_nodes"] if n["id"] == "N0")
    assert n0["candidate_ids"] == ["C2", "C1"]
    assert n0["hot_ids"] == ["H1"]
    assert oh1["knowledge"]["hot"][0]["evidence_candidate_ids"] == []

    # 1) Revise OLDER run `r_old` (8.0ms -> 7.5ms): newer run `r_new` (2.0ms) MUST stay authoritative!
    ro_val_v2 = _write_json(
        tmp_path,
        f"{proj_rel}/runs/r_old/validation_v2.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": project_id,
            "run_id": "r_old",
            "candidate_id": "C1",
            "receipts": [
                {"schema": "operator-harness/execution-receipt@1", "process": rec1},
                {"schema": "operator-harness/execution-receipt@1", "process": rec2},
            ],
            "cases": [{"id": "c0", "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"out": True}}, "performance": {"schema": "operator-harness/performance@1", "metric": "cpu_wall_ms", "samples_ms": [7.5]}}],
        },
    )
    tree["runs"]["r_old"]["acceptance"]["validation"]["manifest"] = ro_val_v2
    _write_json(tmp_path, f"{proj_rel}/search/tree.json", tree)
    rc2, _, err2 = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc2 == 0, err2
    by_id2 = {a["id"]: a for a in build_dag(store)["attempts"]}
    assert by_id2["C1"]["metrics"]["cpu_wall_ms"] == 2.0
    assert "new 2.0ms" in by_id2["C1"]["summary"]
    assert by_id2["C1"]["phase_summary"] == {"eval_perf": 25.0}

    # Repeat sync immediately adds 0 events
    rc2_rep, out2_rep, _ = _run_cli(["--json", "sync-harness", "--project-dir", str(proj_dir)])
    assert rc2_rep == 0 and json.loads(out2_rep)["added_events"] == 0

    # 2) Change fallback target candidate on `r_fb` from C2 -> C1 without changing any files:
    #    C2 loses the superseded 5.0ms metric and C1 gets the latest run `r_fb` (5.0ms), matching a fresh import!
    tree["runs"]["r_fb"]["candidate_id"] = "C1"
    _write_json(tmp_path, f"{proj_rel}/search/tree.json", tree)
    rc3, _, err3 = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc3 == 0, err3
    rc_fr, _, err_fr = _run_cli(["--trace", "fresh-inv", "sync-harness", "--project-dir", str(proj_dir)])
    assert rc_fr == 0, err_fr
    fresh_store = TraceStore(base_dir=tmp_path / ".agent-tracing", trace_id="fresh-inv", workspace_root=tmp_path)
    inc_by_id = {a["id"]: a for a in build_dag(store)["attempts"]}
    fr_by_id = {a["id"]: a for a in build_dag(fresh_store)["attempts"]}
    assert inc_by_id["C2"]["metrics"] == fr_by_id["C2"]["metrics"] == {}
    assert inc_by_id["C1"]["metrics"] == fr_by_id["C1"]["metrics"] == {"cpu_wall_ms": 5.0}

    # 3) Tampering a previously verified hot-knowledge file AFTER initial import MUST preserve
    #    the last verified statement and surface a drift warning (with checked_at) instead of bricking sync!
    #    (First-time unseen tampered hot files still fail integrity verification.)
    hot_file = proj_dir / "knowledge" / "h1.json"
    hot_file.write_bytes(hot_file.read_bytes() + b"\n")
    rc_hot, out_hot, err_hot = _run_cli(["--json", "sync-harness", "--project-dir", str(proj_dir)])
    assert rc_hot == 0, err_hot
    hot_summary = json.loads(out_hot)
    assert hot_summary["warning_count"] >= 1
    dag_drifted = build_dag(store)
    h1_drifted = dag_drifted["operator_harness"]["knowledge"]["hot"][0]
    assert h1_drifted["drift_status"] == "drifted"
    assert h1_drifted["revisions"][0]["statement"] == "hot insight"
    assert "sha256 mismatch" in (h1_drifted["revisions"][0]["drift_error"] or "")
    assert any(w["kind"] == "hot_drifted" for w in dag_drifted["operator_harness"]["knowledge"]["warnings"])

    # Unseen tampered hot file on a fresh trace STILL fails with sha256 mismatch!
    rc_fresh_bad, _, err_fresh_bad = _run_cli(["--trace", "fresh-bad-hot", "sync-harness", "--project-dir", str(proj_dir)])
    assert rc_fresh_bad != 0 and "sha256 mismatch" in err_fresh_bad


def test_sync_harness_validation_bindings_source_reverts_and_unpaired_receipts(tmp_path: Path):
    """Covers seventh-pass Codex findings:
    1. Validation manifest `candidate`, `artifacts.source`, and `evaluation_plan` digests must match projected target & plan.
    2. Candidate source manifest revisions A -> B -> A revert cleanly and dropped files disappear from Code Changes.
    3. Unpaired start-only + end-only receipts across separate processes do NOT fabricate execution duration.
    """
    proj_dir = _build_harness_project(tmp_path, "bindproj")
    proj_rel = ".workspace/bindproj"
    tree_path = proj_dir / "search" / "tree.json"

    # A) Reject validation whose `evaluation_plan` digest disagrees with run's `evaluation_plan`
    tree = json.loads(tree_path.read_text(encoding="utf-8"))
    other_plan = _write_json(
        tmp_path,
        f"{proj_rel}/plan_other.json",
        {
            "schema": "operator-harness/evaluation-plan@1",
            "project_id": "bindproj",
            "performance_kind": "measured",
            "statistic": "mean",
            "execution": {"backend": "torch_npu", "metric": "mean_device_busy_union_ms"},
            "cases": [{"id": "small", "outputs": ["values", "indices"], "min_samples": 2, "max_latency_ms": 99.0}],
        },
    )
    bad_plan_tree = json.loads(json.dumps(tree))
    bad_plan_tree["runs"]["r1"]["evaluation_plan"] = other_plan
    tree_path.write_text(json.dumps(bad_plan_tree), encoding="utf-8")
    rc_p, _, err_p = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc_p != 0 and "evaluation_plan digest disagrees" in err_p

    # B) Reject validation whose `candidate` manifest digest disagrees with updated candidate manifest under same ID
    cand_c1_mut = _write_file(
        tmp_path,
        f"{proj_rel}/runs/r1/CANDIDATE_mut.md",
        _md(
            "候选 C1 (modified)",
            {
                "contract": "operator-harness/candidate@2",
                "project_id": "bindproj",
                "search_node_id": "N0",
                "candidate_id": "C1",
                "source": f"{proj_rel}/runs/r1/src/topk.py",
                "source_sha256": hashlib.sha256((proj_dir / "runs" / "r1" / "src" / "topk.py").read_bytes()).hexdigest(),
            },
            body="modified manifest not tested by r1",
        ),
    )
    bad_cand_tree = json.loads(json.dumps(tree))
    bad_cand_tree["candidates"]["C1"]["manifest"] = cand_c1_mut
    tree_path.write_text(json.dumps(bad_cand_tree), encoding="utf-8")
    rc_c, _, err_c = _run_cli(["sync-harness", "--project-dir", str(proj_dir)])
    assert rc_c != 0 and "candidate digest mismatches" in err_c

    # C) Candidate source manifest A -> B (drops file) -> A (reverts back to A) + unpaired start/end receipts!
    tree_path.write_text(json.dumps(tree), encoding="utf-8")
    # Build a clean project for A -> B -> A manifest test & unpaired receipt test
    ws = tmp_path / "src_rev_ws"
    p_rel = ".workspace/srev"
    p_dir = ws / ".workspace" / "srev"
    _write_json(ws, f"{p_rel}/project.json", {"schema": "operator-harness/project@1", "id": "srev", "title": "SRev", "status": "active", "owner": "c", "repositories": {}, "events": []})
    plan = _write_json(
        ws,
        f"{p_rel}/plan.json",
        {
            "schema": "operator-harness/evaluation-plan@1",
            "project_id": "srev",
            "performance_kind": "measured",
            "statistic": "mean",
            "execution": {"backend": "cpu", "metric": "cpu_wall_ms"},
            "cases": [{"id": "c0", "outputs": ["out"], "min_samples": 1}],
        },
    )
    fa = _write_file(ws, f"{p_rel}/runs/r1/src/a.py", "a = 1\n")
    fb = _write_file(ws, f"{p_rel}/runs/r1/src/b.py", "b = 2\n")
    idx_a = _write_json(ws, f"{p_rel}/runs/r1/idx_a.json", {"schema": "operator-harness/artifact-index@1", "files": [fa, fb]})
    idx_b = _write_json(ws, f"{p_rel}/runs/r1/idx_b.json", {"schema": "operator-harness/artifact-index@1", "files": [fa]})
    cand_a = _write_file(
        ws,
        f"{p_rel}/runs/r1/CANDIDATE_A.md",
        _md("A", {"contract": "operator-harness/candidate@2", "project_id": "srev", "search_node_id": "N0", "candidate_id": "C1", "source": idx_a["path"], "source_sha256": idx_a["sha256"]}, body="Rev A"),
    )
    cand_b = _write_file(
        ws,
        f"{p_rel}/runs/r1/CANDIDATE_B.md",
        _md("B", {"contract": "operator-harness/candidate@2", "project_id": "srev", "search_node_id": "N0", "candidate_id": "C1", "source": idx_b["path"], "source_sha256": idx_b["sha256"]}, body="Rev B"),
    )
    # Two unrelated receipts: one with ONLY started_at, another with ONLY ended_at (must NOT pair into a fake duration!)
    rec_start_only = _write_json(ws, f"{p_rel}/runs/r1/rs.json", {"schema": "operator-harness/process-receipt@1", "project_id": "srev", "run_id": "r1", "started_at": "2026-11-27T01:00:00+00:00"})
    rec_end_only = _write_json(ws, f"{p_rel}/runs/r1/re.json", {"schema": "operator-harness/process-receipt@1", "project_id": "srev", "run_id": "r1", "ended_at": "2026-11-27T02:00:00+00:00"})
    rt = _write_file(ws, f"{p_rel}/runs/r1/TASK.md", _md("T", {"contract": "operator-harness/node-task@4", "project_id": "srev", "run_id": "r1", "node": "develop"}))
    rv = _write_json(
        ws,
        f"{p_rel}/runs/r1/validation.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": "srev",
            "run_id": "r1",
            "candidate_id": "C1",
            "receipts": [
                {"schema": "operator-harness/execution-receipt@1", "process": rec_start_only},
                {"schema": "operator-harness/execution-receipt@1", "process": rec_end_only},
            ],
            "cases": [{"id": "c0", "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"out": True}}, "performance": {"schema": "operator-harness/performance@1", "metric": "cpu_wall_ms", "samples_ms": [1.0]}}],
        },
    )
    rr = _write_file(ws, f"{p_rel}/runs/r1/RESULT.md", _md("R", {"contract": "operator-harness/node-result@4", "project_id": "srev", "run_id": "r1", "node": "develop", "status": "completed", "accuracy_status": "passed", "performance_status": "passed"}))

    stree = {
        "schema": "operator-harness/search@2",
        "project_id": "srev",
        "operator": "op",
        "nodes": {"N0": {"parent": None, "hypothesis": "Root"}},
        "candidates": {"C1": {"search_node_id": "N0", "parent_candidate": None, "manifest": cand_a}},
        "runs": {"r1": {"search_node_id": "N0", "stage": "develop", "candidate_id": "C1", "task": rt, "result": rr, "evaluation_plan": plan, "acceptance": {"validation": {"manifest": rv, "candidate_id": "C1", "eligible": True}}}},
        "best": None,
        "hot": {},
        "cooled_inputs": [],
        "events": [],
    }
    _write_json(ws, f"{p_rel}/search/tree.json", stree)
    assert _run_cli(["sync-harness", "--project-dir", str(p_dir)])[0] == 0
    sstore = TraceStore(base_dir=ws / ".agent-tracing", trace_id="harness-srev", workspace_root=ws)
    c1_a = build_dag(sstore)["attempts"][0]
    # Unpaired start/end receipts must leave timeline empty and phase_summary empty!
    assert c1_a["timeline"] == []
    assert c1_a["phase_summary"] == {}
    assert {f["path"] for f in c1_a["code_changes"]["files"]} == {"src/a.py", "src/b.py"}

    # Switch manifest A -> B (drops src/b.py)
    stree["candidates"]["C1"]["manifest"] = cand_b
    _write_json(ws, f"{p_rel}/search/tree.json", stree)
    assert _run_cli(["sync-harness", "--project-dir", str(p_dir)])[0] == 0
    c1_b = build_dag(sstore)["attempts"][0]
    assert {f["path"] for f in c1_b["code_changes"]["files"]} == {"src/a.py"}

    # Revert manifest B -> A (must restore src/b.py and Rev A prose!)
    stree["candidates"]["C1"]["manifest"] = cand_a
    _write_json(ws, f"{p_rel}/search/tree.json", stree)
    assert _run_cli(["sync-harness", "--project-dir", str(p_dir)])[0] == 0
    c1_a2 = build_dag(sstore)["attempts"][0]
    assert {f["path"] for f in c1_a2["code_changes"]["files"]} == {"src/a.py", "src/b.py"}
    assert [n["detail"] for n in c1_a2["code_changes"]["notes"]] == ["Rev A"]


def test_sync_harness_preserves_active_trace_thresholds_stats_eligible_and_zero_event_watermark(tmp_path: Path):
    """Covers eighth-pass Codex findings:
    1. First sync does NOT hijack an existing active workspace trace (`set_active=False`).
    2. Newly initialized project with 0 events does NOT perpetually re-render on repeat sync.
    3. Legacy candidate without `source_sha256` updates snapshot when source file changes in place.
    4. Unsupported evaluation-plan statistic (e.g. `p95`) is rejected.
    5. Latency threshold comparison happens BEFORE 6-decimal rounding (`1.0000004 > 1.0` fails).
    6. Non-boolean `eligible` (e.g. `"false"`) is rejected.
    7. Viewer HTML separates superseded results into history and marks them clearly.
    """
    ws = tmp_path / "edge_ws"
    p_rel = ".workspace/edge"
    p_dir = ws / ".workspace" / "edge"
    # Pre-create an active native trace in this workspace
    native = TraceStore(base_dir=ws / ".agent-tracing", workspace_root=ws)
    native.init_trace("My Active Native Trace", trace_id="native-active", set_active=True)

    _write_json(ws, f"{p_rel}/project.json", {"schema": "operator-harness/project@1", "id": "edge", "title": "Edge", "status": "active", "owner": "c", "repositories": {}, "events": []})
    empty_tree = {
        "schema": "operator-harness/search@2",
        "project_id": "edge",
        "operator": "op",
        "nodes": {},
        "candidates": {},
        "runs": {},
        "best": None,
        "hot": {},
        "cooled_inputs": [],
        "events": [],
    }
    _write_json(ws, f"{p_rel}/search/tree.json", empty_tree)

    # 1) First sync on 0-event project renders once, preserves active native trace, and repeat sync skips render!
    rc1, out1, err1 = _run_cli(["--json", "sync-harness", "--project-dir", str(p_dir)])
    assert rc1 == 0, err1
    res1 = json.loads(out1)
    assert res1["total_events"] == 0 and res1["rendered"] is True
    assert (ws / ".agent-tracing" / "current").read_text(encoding="utf-8").strip() == "native-active"

    rc2, out2, err2 = _run_cli(["--json", "sync-harness", "--project-dir", str(p_dir)])
    assert rc2 == 0, err2
    assert json.loads(out2)["rendered"] is False

    # 2) Legacy candidate without source_sha256 detects in-place source file edits!
    src_file = _write_file(ws, f"{p_rel}/runs/r1/src/op.py", "val = 1\n")
    cand_leg = _write_file(
        ws,
        f"{p_rel}/runs/r1/CANDIDATE.md",
        _md("Legacy", {"contract": "operator-harness/candidate@1", "candidate_id": "C1", "source": src_file["path"]}),
    )
    empty_tree["nodes"] = {"N0": {"parent": None, "hypothesis": "Root"}}
    empty_tree["candidates"] = {"C1": {"search_node_id": "N0", "parent_candidate": None, "legacy": True, "manifest": cand_leg}}
    _write_json(ws, f"{p_rel}/search/tree.json", empty_tree)
    assert _run_cli(["sync-harness", "--project-dir", str(p_dir)])[0] == 0
    store = TraceStore(base_dir=ws / ".agent-tracing", trace_id="harness-edge", workspace_root=ws)
    assert "val = 1" in build_dag(store)["attempts"][0]["code_changes"]["files"][0]["content"]

    # Edit source file in place WITHOUT touching CANDIDATE.md
    _write_file(ws, f"{p_rel}/runs/r1/src/op.py", "val = 2\n")
    rc_edit, out_edit, err_edit = _run_cli(["--json", "sync-harness", "--project-dir", str(p_dir)])
    assert rc_edit == 0, err_edit
    assert json.loads(out_edit)["added_events"] == 1
    assert "val = 2" in build_dag(store)["attempts"][0]["code_changes"]["files"][0]["content"]
    # Viewer HTML renders superseded history marker cleanly
    html = Path(json.loads(out_edit)["viewer_path"]).read_text(encoding="utf-8")
    assert "历史修订记录" in html

    # 3) Latency threshold compared BEFORE 6-decimal rounding (1.0000004 > 1.0 -> regressed!)
    plan_thresh = _write_json(
        ws,
        f"{p_rel}/plan.json",
        {
            "schema": "operator-harness/evaluation-plan@1",
            "project_id": "edge",
            "performance_kind": "measured",
            "statistic": "mean",
            "execution": {"backend": "cpu", "metric": "cpu_wall_ms"},
            "cases": [{"id": "c0", "outputs": ["out"], "min_samples": 1, "max_latency_ms": 1.0}],
        },
    )
    rt = _write_file(ws, f"{p_rel}/runs/r1/TASK.md", _md("T", {"contract": "operator-harness/node-task@4", "project_id": "edge", "run_id": "r1", "node": "develop"}))
    rv = _write_json(
        ws,
        f"{p_rel}/runs/r1/validation.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": "edge",
            "run_id": "r1",
            "candidate_id": "C1",
            "receipts": [],
            "cases": [{"id": "c0", "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"out": True}}, "performance": {"schema": "operator-harness/performance@1", "metric": "cpu_wall_ms", "samples_ms": [1.0000004]}}],
        },
    )
    rr = _write_file(ws, f"{p_rel}/runs/r1/RESULT.md", _md("R", {"contract": "operator-harness/node-result@4", "project_id": "edge", "run_id": "r1", "node": "develop", "status": "completed", "accuracy_status": "passed", "performance_status": "passed"}))
    empty_tree["runs"] = {"r1": {"search_node_id": "N0", "stage": "develop", "candidate_id": "C1", "task": rt, "result": rr, "evaluation_plan": plan_thresh, "acceptance": {"validation": {"manifest": rv, "candidate_id": "C1", "eligible": True}}}}
    _write_json(ws, f"{p_rel}/search/tree.json", empty_tree)
    assert _run_cli(["sync-harness", "--project-dir", str(p_dir)])[0] == 0
    assert build_dag(store)["attempts"][0]["status"] == "regressed"

    # 4) Reject non-boolean eligible string ("false")
    bad_el = json.loads(json.dumps(empty_tree))
    bad_el["runs"]["r1"]["acceptance"]["validation"]["eligible"] = "false"
    _write_json(ws, f"{p_rel}/search/tree.json", bad_el)
    rc_el, _, err_el = _run_cli(["sync-harness", "--project-dir", str(p_dir)])
    assert rc_el != 0 and "eligible field must be a boolean" in err_el

    # 5) Reject unsupported performance statistic ("p95")
    plan_p95 = _write_json(
        ws,
        f"{p_rel}/plan_p95.json",
        {
            "schema": "operator-harness/evaluation-plan@1",
            "project_id": "edge",
            "performance_kind": "measured",
            "statistic": "p95",
            "execution": {"backend": "cpu", "metric": "cpu_wall_ms"},
            "cases": [{"id": "c0", "outputs": ["out"], "min_samples": 1}],
        },
    )
    bad_st = json.loads(json.dumps(empty_tree))
    bad_st["runs"]["r1"]["evaluation_plan"] = plan_p95
    _write_json(ws, f"{p_rel}/search/tree.json", bad_st)
    rc_st, _, err_st = _run_cli(["sync-harness", "--project-dir", str(p_dir)])
    assert rc_st != 0 and "unsupported evaluation-plan performance statistic" in err_st


def test_batch1_strategy_tree_knowledge_attribution_standalone_runs_and_drift(tmp_path: Path):
    """Batch 1 acceptance criteria:
    1. Empty root-only project (like groupedgemm: N0 only, 0 cands/runs/events) syncs & renders cleanly.
    2. Single strategy with 3 candidates (C1, C2, C3), search-plan@1, standalone analysis run (no candidate),
       and an in-flight run — every entity resolves to its exact source.
    3. Multi-strategy Hot knowledge (2 revisions spanning N1 & N2) is NEVER falsely attached to C3 (last candidate);
       explicit evidence pointing to r1 attaches C1 ONLY in `evidence_candidate_ids`; readiness label is
       '材料齐全，待人工审阅' (never 'approved').
    4. Cooled citations stay bound to search_node_id (never candidates), expose review/provenance, and detect
       sibling `needs_revalidation` invalidation successors + post-sync file drift while preserving last verified content.
    5. Repeat sync with no upstream changes is strictly idempotent (added_events == 0, rendered == False).
    """
    # --- Part A: Empty root-only project (groupedgemm shape) ---
    empty_dir = tmp_path / ".workspace" / "emptyop"
    _write_json(
        tmp_path,
        ".workspace/emptyop/project.json",
        {"schema": "operator-harness/project@1", "id": "emptyop", "title": "Empty GroupedGEMM", "status": "active", "owner": "s0", "repositories": {}, "events": []},
    )
    _write_json(
        tmp_path,
        ".workspace/emptyop/search/tree.json",
        {
            "schema": "operator-harness/search@2",
            "project_id": "emptyop",
            "operator": "groupedgemm",
            "task_contract": "req-v1",
            "current_node": "N0",
            "nodes": {"N0": {"parent": None, "hypothesis": "初始方案", "scope": "all", "status": "open"}},
            "candidates": {},
            "runs": {},
            "best": None,
            "hot": {},
            "cooled_inputs": [],
            "events": [],
        },
    )
    rc_e, out_e, err_e = _run_cli(["--json", "sync-harness", "--project-dir", str(empty_dir)])
    assert rc_e == 0, err_e
    e_sum = json.loads(out_e)
    assert e_sum["strategy_node_count"] == 1
    assert e_sum["rendered"] is True
    assert Path(e_sum["viewer_path"]).is_file()
    empty_store = TraceStore(base_dir=tmp_path / ".agent-tracing", trace_id="harness-emptyop", workspace_root=tmp_path)
    empty_dag = build_dag(empty_store)
    assert len(empty_dag["operator_harness"]["strategy_nodes"]) == 1
    assert empty_dag["operator_harness"]["strategy_nodes"][0]["id"] == "N0"

    # --- Part B: Rich multi-strategy project ---
    pid = "stratproj"
    prel = f".workspace/{pid}"
    pdir = tmp_path / ".workspace" / pid
    _write_json(
        tmp_path,
        f"{prel}/project.json",
        {"schema": "operator-harness/project@1", "id": pid, "title": "Strategy & Knowledge Acceptance", "status": "active", "owner": "coord", "repositories": {}, "events": []},
    )
    plan_eval = _write_json(
        tmp_path,
        f"{prel}/eval_plan.json",
        {
            "schema": "operator-harness/evaluation-plan@1",
            "project_id": pid,
            "performance_kind": "measured",
            "statistic": "median",
            "execution": {"backend": "cpu", "metric": "cpu_wall_ms"},
            "cases": [{"id": "c0", "outputs": ["out"], "min_samples": 2, "max_latency_ms": 5.0}],
        },
    )
    search_plan_n1 = _write_json(
        tmp_path,
        f"{prel}/plans/n1.json",
        {
            "schema": "operator-harness/search-plan@1",
            "project_id": pid,
            "mechanism_id": "l1-ring-double-buf",
            "expected": "Hide MTE2 load latency behind Cube compute",
            "falsifier": "MTE2 wait ratio fails to drop below 25%",
            "keep": "Median latency improves >= 15% with all cases passing",
            "discard": "Accuracy fails or latency regresses > 2%",
            "simplification": "Keep single-stage barrier if gain < 3%",
            "prior_nodes": ["N0"],
            "changed_conditions": "Switched to 2-slot L1 ring",
            "new_evidence": [{"path": f"{prel}/runs/ra1/RESULT.md", "sha256": "a" * 64}],
        },
    )

    # 3 candidates under the SAME strategy node N1: C1 -> C2 -> C3
    cands = {}
    for cid, parent_cid, ver in (("C1", None, 1), ("C2", "C1", 2), ("C3", "C2", 3)):
        src = _write_file(tmp_path, f"{prel}/runs/r_{cid}/src/op.py", f"def k(): return {ver}\n")
        cands[cid] = _write_file(
            tmp_path,
            f"{prel}/candidates/{cid}.md",
            _md(
                cid,
                {
                    "contract": "operator-harness/candidate@2",
                    "project_id": pid,
                    "candidate_id": cid,
                    "search_node_id": "N1",
                    "parent_candidate": parent_cid or "not_applicable",
                    "source": src["path"],
                    "source_sha256": src["sha256"],
                },
            ),
        )

    # Validated run r1 producing C1 (explicit evidence source for H1 r2)
    r1_task = _write_file(tmp_path, f"{prel}/runs/r1/TASK.md", _md("T1", {"contract": "operator-harness/node-task@4", "project_id": pid, "run_id": "r1", "node": "develop", "search_node_id": "N1"}))
    r1_val = _write_json(
        tmp_path,
        f"{prel}/runs/r1/validation.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": pid,
            "run_id": "r1",
            "candidate_id": "C1",
            "receipts": [],
            "cases": [{"id": "c0", "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"out": True}}, "performance": {"schema": "operator-harness/performance@1", "metric": "cpu_wall_ms", "samples_ms": [2.1, 2.3]}}],
        },
    )
    r1_res = _write_file(tmp_path, f"{prel}/runs/r1/RESULT.md", _md("R1", {"contract": "operator-harness/node-result@4", "project_id": pid, "run_id": "r1", "node": "develop", "search_node_id": "N1", "status": "completed", "accuracy_status": "passed", "performance_status": "passed"}, body="C1 measured 2.2ms"))

    # Standalone candidate-less analysis run ra1 on N1
    ra1_task = _write_file(tmp_path, f"{prel}/runs/ra1/TASK.md", _md("TA1", {"contract": "operator-harness/node-task@4", "project_id": pid, "run_id": "ra1", "node": "analysis", "search_node_id": "N1"}))
    ra1_res = _write_file(tmp_path, f"{prel}/runs/ra1/RESULT.md", _md("RA1", {"contract": "operator-harness/node-result@4", "project_id": pid, "run_id": "ra1", "node": "analysis", "search_node_id": "N1", "status": "completed"}, body="Roofline shows MTE2 bottleneck"))

    # In-flight run ri1 on N2 (no result, no closure)
    ri1_task = _write_file(tmp_path, f"{prel}/runs/ri1/TASK.md", _md("TI1", {"contract": "operator-harness/node-task@4", "project_id": pid, "run_id": "ri1", "node": "analysis", "search_node_id": "N2"}))

    # Hot H1: 2 revisions spanning BOTH N1 and N2; r2 cites r1/RESULT.md (C1), NOT C3!
    snap_r1 = _write_file(tmp_path, f"{prel}/knowledge/evidence/snap_r1.snapshot", "C1 measured 2.2ms\n")
    h1_r1 = _write_json(
        tmp_path,
        f"{prel}/knowledge/hot/H1/r1.json",
        {
            "id": "H1",
            "revision": 1,
            "kind": "observation",
            "statement": "Initial L1 ring hides MTE2 stalls on large shapes",
            "applicability": "N >= 1024, fp16",
            "limitations": "Small shapes not yet tested",
            "nodes": ["N1"],
            "evidence": [snap_r1],
            "evidence_sources": [r1_res["path"]],
        },
    )
    h1_r2 = _write_json(
        tmp_path,
        f"{prel}/knowledge/hot/H1/r2.json",
        {
            "id": "H1",
            "revision": 2,
            "kind": "conclusion",
            "statement": "2-slot L1 ring generalizes across N1 and N2 for large shapes",
            "applicability": "N >= 1024, fp16, cpu mock",
            "limitations": "Small N < 128 regresses due to prologue overhead",
            "nodes": ["N1", "N2"],
            "evidence": [snap_r1],
            "evidence_sources": [r1_res["path"]],
        },
    )
    # Hot H2: strategy-only observation (no candidate evidence source)
    snap_ra1 = _write_file(tmp_path, f"{prel}/knowledge/evidence/snap_ra1.snapshot", "Roofline shows MTE2 bottleneck\n")
    h2_r1 = _write_json(
        tmp_path,
        f"{prel}/knowledge/hot/H2/r1.json",
        {
            "id": "H2",
            "revision": 1,
            "kind": "hypothesis",
            "statement": "Prefetching weights into L1 reduces stalls",
            "applicability": "GEMM-like workloads",
            "limitations": "Unverified on device",
            "nodes": ["N1"],
            "evidence": [snap_ra1],
            "evidence_sources": [ra1_res["path"]],
        },
    )

    # Two Cooled knowledge artifacts outside .workspace (one active on N1, one on N2 to be invalidated later)
    cooled_n1 = _write_json(
        tmp_path,
        "knowledge/cooled/shared/K1--rev1.json",
        {
            "schema": "operator-harness/cooled@1",
            "id": "K1",
            "version": "rev1",
            "status": "active",
            "kind": "conclusion",
            "statement": "Double-buffered L1 ring avoids bank conflicts on 128x128 tiles",
            "applicability": "Ascend950 fp16",
            "limitations": "Requires >= 256KB L1",
            "evidence_summary": "Verified across 5 shapes with 1.35x speedup",
            "provenance": {"operator": "gemm", "task_contract": "req", "hot_id": "K1", "revision": 1, "hot_sha256": "b" * 64, "nodes": ["N0"], "evidence_sha256": ["c" * 64]},
            "review": {"id": "rev1", "reviewer": "alice", "reviewed_at": "2026-11-20T00:00:00Z", "delivery": "d0"},
            "approval_sha256": "d" * 64,
        },
    )
    cooled_n2 = _write_json(
        tmp_path,
        "knowledge/cooled/exp/K2--rev1.json",
        {
            "schema": "operator-harness/cooled@1",
            "id": "K2",
            "version": "rev1",
            "status": "active",
            "kind": "observation",
            "statement": "Split-K helps skinny M",
            "applicability": "M <= 32",
            "limitations": "Atomic write overhead on large M",
            "evidence_summary": "Measured on prior toolchain v1",
            "provenance": {"operator": "gemm", "task_contract": "req", "hot_id": "K2", "revision": 1, "hot_sha256": "e" * 64, "nodes": ["N0"], "evidence_sha256": ["f" * 64]},
            "review": {"id": "rev1", "reviewer": "bob", "reviewed_at": "2026-11-21T00:00:00Z", "delivery": "d0"},
            "approval_sha256": "1" * 64,
        },
    )

    tree = {
        "schema": "operator-harness/search@2",
        "project_id": pid,
        "operator": "matmul",
        "task_contract": "req-v1",
        "current_node": "N1",
        "nodes": {
            "N0": {"parent": None, "hypothesis": "Baseline", "scope": "all", "status": "open"},
            "N1": {"parent": "N0", "hypothesis": "L1 ring double buffer", "scope": "large", "status": "open", "mechanism_id": "l1-ring-double-buf", "plan": search_plan_n1},
            "N2": {"parent": "N1", "hypothesis": "Split-K exploration", "scope": "skinny", "status": "parked"},
        },
        "candidates": {
            "C1": {"search_node_id": "N1", "parent_candidate": None, "manifest": cands["C1"]},
            "C2": {"search_node_id": "N1", "parent_candidate": "C1", "manifest": cands["C2"]},
            "C3": {"search_node_id": "N1", "parent_candidate": "C2", "manifest": cands["C3"]},
        },
        "runs": {
            "r1": {"search_node_id": "N1", "stage": "develop", "candidate_id": None, "task": r1_task, "result": r1_res, "evaluation_plan": plan_eval, "acceptance": {"validation": {"manifest": r1_val, "candidate_id": "C1", "eligible": True}}},
            "ra1": {"search_node_id": "N1", "stage": "analysis", "candidate_id": None, "task": ra1_task, "result": ra1_res},
            "ri1": {"search_node_id": "N2", "stage": "analysis", "candidate_id": None, "task": ri1_task, "result": None},
        },
        "best": None,
        "hot": {"H1": [h1_r1, h1_r2], "H2": [h2_r1]},
        "cooled_inputs": [
            {"search_node_id": "N1", "artifact": cooled_n1, "reason": "Matching tile geometry"},
            {"search_node_id": "N2", "artifact": cooled_n2, "reason": "Testing skinny M regime"},
        ],
        "events": [
            {"at": "2026-11-27T01:00:00+00:00", "operation": {"event_id": "e1", "op": "add-node", "id": "N1", "parent": "N0"}},
            {"at": "2026-11-27T01:01:00+00:00", "operation": {"event_id": "e2", "op": "select", "id": "N1", "reason": "Prioritize MTE2 hiding"}},
            {"at": "2026-11-27T01:02:00+00:00", "operation": {"event_id": "e3", "op": "candidate", "id": "C1"}},
            {"at": "2026-11-27T01:03:00+00:00", "operation": {"event_id": "e4", "op": "candidate", "id": "C2"}},
            {"at": "2026-11-27T01:04:00+00:00", "operation": {"event_id": "e5", "op": "candidate", "id": "C3"}},
            {"at": "2026-11-27T01:05:00+00:00", "operation": {"event_id": "e6", "op": "accept", "id": "r1"}},
            {"at": "2026-11-27T01:06:00+00:00", "operation": {"event_id": "e7", "op": "accept", "id": "ra1"}},
            {"at": "2026-11-27T01:07:00+00:00", "operation": {"event_id": "e8", "op": "add-node", "id": "N2", "parent": "N1"}},
            {"at": "2026-11-27T01:08:00+00:00", "operation": {"event_id": "e9", "op": "node-status", "id": "N2", "status": "parked", "reason": "Waiting on toolchain fix"}},
        ],
    }
    _write_json(tmp_path, f"{prel}/search/tree.json", tree)

    rc1, out1, err1 = _run_cli(["--json", "sync-harness", "--project-dir", str(pdir)])
    assert rc1 == 0, err1
    s1 = json.loads(out1)
    assert s1["strategy_node_count"] == 3
    assert s1["hot_count"] == 2
    assert s1["cooled_count"] == 2
    assert s1["warning_count"] == 0
    assert s1["rendered"] is True

    store = TraceStore(base_dir=tmp_path / ".agent-tracing", trace_id=f"harness-{pid}", workspace_root=tmp_path)
    dag = build_dag(store)
    oh = dag["operator_harness"]
    by_att = {a["id"]: a for a in dag["attempts"]}
    by_sn = {n["id"]: n for n in oh["strategy_nodes"]}
    by_hot = {h["id"]: h for h in oh["knowledge"]["hot"]}
    by_srun = {r["run_id"]: r for r in oh["standalone_runs"]}

    # ZERO Hot/Cooled items falsely attached to C3 (or any candidate's action stream)!
    for cid in ("C1", "C2", "C3"):
        assert not any(it["primitive"] in ("produce_hot_knowledge", "cite_knowledge") for it in by_att[cid]["items"])

    # Strategy N1 links all 3 candidates, its search-plan@1, standalone run ra1, both H1 & H2, and cooled K1
    assert by_sn["N1"]["candidate_ids"] == ["C1", "C2", "C3"]
    assert by_sn["N1"]["plan"]["falsifier"] == "MTE2 wait ratio fails to drop below 25%"
    assert by_sn["N1"]["select_reasons"][0]["reason"] == "Prioritize MTE2 hiding"
    assert by_sn["N1"]["standalone_run_ids"] == ["ra1"]
    assert set(by_sn["N1"]["hot_ids"]) == {"H1", "H2"}
    assert len(by_sn["N1"]["cooled_keys"]) == 1

    # Strategy N2 shows parked status reason, in-flight run ri1, cross-strategy H1, and cooled K2
    assert by_sn["N2"]["status"] == "parked"
    assert by_sn["N2"]["status_reason"] == "Waiting on toolchain fix"
    assert by_sn["N2"]["standalone_run_ids"] == ["ri1"]
    assert by_srun["ri1"]["status"] == "in_flight"
    assert by_srun["ra1"]["input_candidate_id"] is None
    assert by_sn["N2"]["hot_ids"] == ["H1"]

    # Hot H1 spans N1 & N2, explicitly links C1 via r1/RESULT.md (NOT C3!), readiness is review-pending
    assert by_hot["H1"]["all_nodes"] == ["N1", "N2"]
    assert len(by_hot["H1"]["revisions"]) == 2
    assert by_hot["H1"]["evidence_candidate_ids"] == ["C1"]
    assert by_hot["H1"]["readiness_label"] == "材料齐全，待人工审阅"
    # Hot H2 has strategy-only evidence -> evidence_candidate_ids is empty
    assert by_hot["H2"]["evidence_candidate_ids"] == []

    # Idempotency check: second sync with zero upstream changes appends 0 events & does NOT re-render
    rc_rep, out_rep, err_rep = _run_cli(["--json", "sync-harness", "--project-dir", str(pdir)])
    assert rc_rep == 0, err_rep
    s_rep = json.loads(out_rep)
    assert s_rep["added_events"] == 0
    assert s_rep["rendered"] is False

    # Invalidate cooled K2 by creating immutable sibling successor (`needs_revalidation`) + delete K1 on disk!
    _write_json(
        tmp_path,
        "knowledge/cooled/exp/K2--reval2.json",
        {
            "schema": "operator-harness/cooled@1",
            "id": "K2",
            "version": "reval2",
            "status": "needs_revalidation",
            "supersedes_sha256": cooled_n2["sha256"],
            "reason": "Toolchain upgraded to CANN 8.5",
            "kind": "observation",
            "statement": "Split-K helps skinny M",
            "applicability": "M <= 32",
            "limitations": "Atomic write overhead on large M",
            "evidence_summary": "Measured on prior toolchain v1",
            "provenance": {"operator": "gemm", "task_contract": "req", "hot_id": "K2", "revision": 1, "hot_sha256": "e" * 64, "nodes": ["N0"], "evidence_sha256": ["f" * 64]},
            "review": {"id": "rev1", "reviewer": "bob", "reviewed_at": "2026-11-21T00:00:00Z", "delivery": "d0"},
            "approval_sha256": "1" * 64,
        },
    )
    (tmp_path / cooled_n1["path"]).unlink()

    rc2, out2, err2 = _run_cli(["--json", "sync-harness", "--project-dir", str(pdir)])
    assert rc2 == 0, err2
    s2 = json.loads(out2)
    assert s2["warning_count"] == 2
    assert s2["rendered"] is True
    dag2 = build_dag(store)
    cooled_list = dag2["operator_harness"]["knowledge"]["cooled"]
    k1_after = next(c for c in cooled_list if c["id"] == "K1")
    k2_after = next(c for c in cooled_list if c["id"] == "K2")
    # K1 preserved last verified statement & reviewer despite file deletion!
    assert k1_after["drift_status"] == "missing"
    assert k1_after["statement"] == "Double-buffered L1 ring avoids bank conflicts on 128x128 tiles"
    assert k1_after["review"]["reviewer"] == "alice"
    # K2 detected sibling successor invalidation!
    assert k2_after["successor"]["status"] == "needs_revalidation"
    assert k2_after["successor"]["version"] == "reval2"
    warn_kinds = {w["kind"] for w in dag2["operator_harness"]["knowledge"]["warnings"]}
    assert warn_kinds == {"cooled_missing", "cooled_successor"}

    # Consecutive sync while K1 STILL remains missing MUST NOT crash (preserves last verified content
    # across repeated syncs!) and remains idempotent when nothing else changed!
    rc2_again, out2_again, err2_again = _run_cli(["--json", "sync-harness", "--project-dir", str(pdir)])
    assert rc2_again == 0, err2_again
    s2_again = json.loads(out2_again)
    assert s2_again["added_events"] == 0
    assert s2_again["rendered"] is False
    assert s2_again["warning_count"] == 2
    dag2_again = build_dag(store)
    k1_again = next(c for c in dag2_again["operator_harness"]["knowledge"]["cooled"] if c["id"] == "K1")
    assert k1_again["drift_status"] == "missing"
    assert k1_again["statement"] == "Double-buffered L1 ring avoids bank conflicts on 128x128 tiles"

    # Invalid UTF-8 sibling JSON in cooled directory MUST produce a collection notice, NOT abort sync!
    (tmp_path / "knowledge/cooled/exp/corrupt_utf8.json").write_bytes(b"\xff\xfe\x80invalid")
    # Unrelated non-cooled JSON containing `supersedes_sha256` MUST NOT be mistaken for a cooled successor!
    _write_json(
        tmp_path,
        "knowledge/cooled/exp/unrelated_note.json",
        {"schema": "other/note@1", "supersedes_sha256": cooled_n2["sha256"], "status": "superseded", "version": "fake"},
    )
    rc3, out3, err3 = _run_cli(["--json", "sync-harness", "--project-dir", str(pdir)])
    assert rc3 == 0, err3
    s3 = json.loads(out3)
    assert s3["warning_count"] == 3
    dag3 = build_dag(store)
    k2_v3 = next(c for c in dag3["operator_harness"]["knowledge"]["cooled"] if c["id"] == "K2")
    assert [sc["version"] for sc in k2_v3["successors"]] == ["reval2"]
    assert any(w["kind"] == "cooled_collection_notice" for w in dag3["operator_harness"]["knowledge"]["warnings"])

    # Upgrading a legacy v1 trace whose `oh:hot:*` / `oh:cooled:*` events previously stored `attempt_id="C3"`
    # MUST project those items out of C3's items into global_items (matching a fresh import)!
    ev_lines = store.events_path.read_text(encoding="utf-8").splitlines()
    mutated = []
    for ln in ev_lines:
        obj = json.loads(ln)
        if str(obj.get("event_id") or "").startswith(("oh:hot:", "oh:cooled:")):
            obj["attempt_id"] = "C3"
        mutated.append(json.dumps(obj, ensure_ascii=False))
    store.events_path.write_text("\n".join(mutated) + "\n", encoding="utf-8")
    dag_upgraded = build_dag(store)
    up_by_att = {a["id"]: a for a in dag_upgraded["attempts"]}
    assert not any(it["primitive"] in ("produce_hot_knowledge", "cite_knowledge") for it in up_by_att["C3"]["items"])
    assert any(it["primitive"] == "produce_hot_knowledge" for it in dag_upgraded["global_items"])

    # Hot citing r1/TASK.md (input task, NOT verified output result/validation) MUST NOT attribute to C1!
    h3_r1 = _write_json(
        tmp_path,
        f"{prel}/knowledge/hot/H3/r1.json",
        {
            "id": "H3",
            "revision": 1,
            "kind": "observation",
            "statement": "Task-level note only",
            "applicability": "all",
            "limitations": "none",
            "nodes": ["N1"],
            "evidence": [snap_ra1],
            "evidence_sources": [r1_task["path"]],
        },
    )
    tree["hot"]["H3"] = [h3_r1]
    _write_json(tmp_path, f"{prel}/search/tree.json", tree)
    rc4, _, err4 = _run_cli(["sync-harness", "--project-dir", str(pdir)])
    assert rc4 == 0, err4
    h3_out = next(h for h in build_dag(store)["operator_harness"]["knowledge"]["hot"] if h["id"] == "H3")
    assert h3_out["evidence_candidate_ids"] == []

    # Changing a Hot revision's path to an unverified missing path with the SAME sha256 MUST fail (not hit drift cache!)
    bad_path_tree = json.loads(json.dumps(tree))
    bad_path_tree["hot"]["H3"] = [{"path": f"{prel}/knowledge/hot/H3/never_existed.json", "sha256": h3_r1["sha256"]}]
    _write_json(tmp_path, f"{prel}/search/tree.json", bad_path_tree)
    rc_bp, _, err_bp = _run_cli(["sync-harness", "--project-dir", str(pdir)])
    assert rc_bp != 0 and "missing referenced file" in err_bp

    # Validate rendered HTML contains unified compound strategy+candidate graph JS and passes `node --check`
    html_text = Path(s2["viewer_path"]).read_text(encoding="utf-8")
    assert "renderUnifiedHarnessDag" in html_text
    assert "dag-mode-tabs" not in html_text
    assert "截至上次同步" in html_text
    assert "材料齐全，待人工审阅" in html_text
    if shutil.which("node"):
        m = re.search(r"<script>(.*)</script>", html_text, re.DOTALL)
        assert m is not None
        js_file = tmp_path / "check_batch1.js"
        js_file.write_text(m.group(1), encoding="utf-8")
        proc = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr


def test_batch2_comparable_matrix_group_isolation_thresholds_and_promotions(tmp_path: Path):
    """Batch 2 acceptance:
    1. Two distinct `comparison_identity` groups (`G1` cpu/median vs `G2` torch_npu/mean) are strictly isolated —
       ZERO cross-group mixing in tables, ZERO cross-group parent deltas, and group-scoped header/DAG badges.
    2. Per-output boolean accuracy (`out_val`, `out_idx`), frozen statistic (`mean`/`median`) threshold pass/fail
       with `min/max` jitter (median <= threshold passes even when max_ms > threshold), and same-group regression delta.
    3. Raw fastest failing a frozen threshold cannot steal `fastest_verified_candidate_id`; coordinator promotion
       (`tree.best` + `reason`) stays distinct from fastest and scoped strictly to its matching group.
    4. Attested inputs (`environment`, `protocol`, `cases`, `requirements`) and per-candidate `device_receipt` status
       are surfaced separately from `comparison_identity`.
    5. Incremental repeat sync preserves complete `comparison_groups` while staying idempotent (`added_events == 0`,
       `rendered is False`), and newer accepted runs update group metrics + child parent-deltas accurately.
    """
    pid = "batch2proj"
    prel = f".workspace/{pid}"
    pdir = tmp_path / ".workspace" / pid

    _write_json(
        tmp_path,
        f"{prel}/project.json",
        {
            "schema": "operator-harness/project@1",
            "id": pid,
            "title": "Batch 2 Comparable Matrix",
            "status": "active",
            "owner": "coord",
            "repositories": {},
            "events": [],
        },
    )

    env_cpu = _write_file(tmp_path, f"{prel}/spec/env_cpu.json", '{"arch":"x86_64","driver":"cpu-sim"}\n')
    env_npu = _write_file(tmp_path, f"{prel}/spec/env_npu.json", '{"arch":"Ascend950","cann":"8.5"}\n')
    proto = _write_file(tmp_path, f"{prel}/spec/protocol.md", "# Protocol\nwarmup=5\n")
    cases_g1_doc = _write_file(tmp_path, f"{prel}/spec/cases_g1.json", '["small","large"]\n')
    cases_g2_doc = _write_file(tmp_path, f"{prel}/spec/cases_g2.json", '["small"]\n')
    req_doc = _write_file(tmp_path, f"{prel}/spec/requirements.md", "# Requirements\n")
    ref_doc = _write_file(tmp_path, f"{prel}/spec/ref.py", "def ref(x): return x\n")
    cmp_doc = _write_file(tmp_path, f"{prel}/spec/cmp.py", "def cmp(a,b): return True\n")
    adapter_doc = _write_file(tmp_path, f"{prel}/spec/adapter.py", "# adapter\n")

    plan_g1_obj = {
        "schema": "operator-harness/evaluation-plan@1",
        "project_id": pid,
        "performance_kind": "measured",
        "statistic": "median",
        "inputs": {
            "environment": env_cpu,
            "protocol": proto,
            "cases": cases_g1_doc,
            "requirements": req_doc,
            "reference": ref_doc,
            "comparator": cmp_doc,
        },
        "execution": {"backend": "cpu", "metric": "cpu_wall_ms", "adapter": adapter_doc, "timeout_seconds": 60},
        "cases": [
            {"id": "small", "outputs": ["out_val", "out_idx"], "min_samples": 3, "max_latency_ms": 1.0},
            {"id": "large", "outputs": ["out_val", "out_idx"], "min_samples": 3, "max_latency_ms": 2.5},
        ],
    }
    plan_g1 = _write_json(tmp_path, f"{prel}/plans/g1.json", plan_g1_obj)

    plan_g2_obj = {
        "schema": "operator-harness/evaluation-plan@1",
        "project_id": pid,
        "performance_kind": "measured",
        "statistic": "mean",
        "inputs": {
            "environment": env_npu,
            "protocol": proto,
            "cases": cases_g2_doc,
            "requirements": req_doc,
            "reference": ref_doc,
            "comparator": cmp_doc,
        },
        "execution": {"backend": "torch_npu", "metric": "mean_device_busy_union_ms", "adapter": adapter_doc, "timeout_seconds": 60},
        "cases": [
            {"id": "small", "outputs": ["out_val", "out_idx"], "min_samples": 3, "max_latency_ms": 0.5},
        ],
    }
    plan_g2 = _write_json(tmp_path, f"{prel}/plans/g2.json", plan_g2_obj)

    def _comp_id(pobj: dict) -> str:
        comp = {
            "cases": pobj["cases"],
            "performance_kind": pobj["performance_kind"],
            "statistic": pobj["statistic"],
            "inputs": {k: v["sha256"] for k, v in pobj["inputs"].items()},
            "measurement": {"backend": pobj["execution"]["backend"], "metric": pobj["execution"]["metric"]},
        }
        return hashlib.sha256(json.dumps(comp, sort_keys=True).encode("utf-8")).hexdigest()

    comp_g1 = _comp_id(plan_g1_obj)
    comp_g2 = _comp_id(plan_g2_obj)
    assert comp_g1 != comp_g2

    cands = {}
    for cid, parent_cid, ver in [
        ("C1", None, 1),
        ("C2", "C1", 2),
        ("C3", "C1", 3),
        ("C3_fast_fail", "C1", 4),
        ("C4", "C1", 5),
    ]:
        src = _write_file(tmp_path, f"{prel}/runs/r_{cid}/src/op.py", f"VER = {ver}\n")
        cands[cid] = _write_file(
            tmp_path,
            f"{prel}/runs/r_{cid}/CANDIDATE.md",
            _md(
                f"Candidate {cid}",
                {
                    "contract": "operator-harness/candidate@2",
                    "project_id": pid,
                    "search_node_id": "N0",
                    "candidate_id": cid,
                    "source": src["path"],
                    "source_sha256": src["sha256"],
                },
            ),
        )

    def _make_run(
        run_id: str,
        cid: str,
        plan_ref: dict,
        comp: str,
        metric: str,
        backend: str,
        case_specs: list,
        acc_st: str,
        perf_st: str,
        eligible: bool,
        with_device_receipt: bool = False,
    ) -> dict:
        t_ref = _write_file(
            tmp_path,
            f"{prel}/runs/{run_id}/TASK.md",
            _md(f"T {run_id}", {"contract": "operator-harness/node-task@4", "project_id": pid, "run_id": run_id, "node": "develop"}),
        )
        r_ref = _write_file(
            tmp_path,
            f"{prel}/runs/{run_id}/RESULT.md",
            _md(
                f"R {run_id}",
                {
                    "contract": "operator-harness/node-result@4",
                    "project_id": pid,
                    "run_id": run_id,
                    "node": "develop",
                    "status": "completed",
                    "accuracy_status": acc_st,
                    "performance_status": perf_st,
                },
                body=f"Validated {cid} on {backend}",
            ),
        )
        proc_rec = _write_json(
            tmp_path,
            f"{prel}/runs/{run_id}/proc.json",
            {
                "schema": "operator-harness/process-receipt@1",
                "project_id": pid,
                "run_id": run_id,
                "request_id": f"req-{run_id}",
                "status": "exited",
                "exit_codes": {"process": 0},
                "elapsed_seconds": 1.5,
            },
        )
        exec_rec: dict = {
            "schema": "operator-harness/execution-receipt@1",
            "project_id": pid,
            "run_id": run_id,
            "candidate_id": cid,
            "request_id": f"req-{run_id}",
            "backend": backend,
            "status": "exited",
            "valid": True,
            "process": proc_rec,
        }
        if with_device_receipt:
            dev_rec = _write_json(
                tmp_path,
                f"{prel}/runs/{run_id}/device_receipt.json",
                {
                    "schema": "operator-harness/device-receipt@1",
                    "project_id": pid,
                    "run_id": run_id,
                    "candidate_id": cid,
                    "request_id": f"req-{run_id}",
                    "status": "released",
                    "conflicts": [],
                    "exit_codes": {"guard": 0},
                    "resource_usage": {"pool": "npu0", "unit": "executions", "used": 1},
                },
            )
            exec_rec["device_receipt"] = dev_rec
        v_ref = _write_json(
            tmp_path,
            f"{prel}/runs/{run_id}/validation.json",
            {
                "schema": "operator-harness/validation@1",
                "project_id": pid,
                "run_id": run_id,
                "candidate_id": cid,
                "evaluation_plan": plan_ref,
                "receipts": [exec_rec],
                "cases": [
                    {
                        "id": cs_id,
                        "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": outs},
                        "performance": {"schema": "operator-harness/performance@1", "metric": metric, "samples_ms": samps},
                    }
                    for cs_id, outs, samps in case_specs
                ],
            },
        )
        return {
            "search_node_id": "N0",
            "stage": "develop",
            "candidate_id": cid,
            "task": t_ref,
            "result": r_ref,
            "evaluation_plan": plan_ref,
            "acceptance": {
                "validation": {
                    "manifest": v_ref,
                    "candidate_id": cid,
                    "comparison": comp,
                    "eligible": eligible,
                }
            },
        }

    runs = {
        # C1 in G1 (baseline, promoted): small median=0.80 <= 1.0 EVEN THOUGH max_ms=1.80 > 1.0! large median=2.40 <= 2.5 -> agg=1.60.
        "r1": _make_run(
            "r1", "C1", plan_g1, comp_g1, "cpu_wall_ms", "cpu",
            [
                ("small", {"out_val": True, "out_idx": True}, [0.70, 0.80, 1.80]),
                ("large", {"out_val": True, "out_idx": True}, [2.30, 2.40, 2.45]),
            ],
            "passed", "passed", True,
        ),
        # C2 in G1: small improves (-30%), large regresses (+75% > 2.50 threshold) AND out_idx fails!
        "r2": _make_run(
            "r2", "C2", plan_g1, comp_g1, "cpu_wall_ms", "cpu",
            [
                ("small", {"out_val": True, "out_idx": True}, [0.50, 0.56, 0.62]),
                ("large", {"out_val": True, "out_idx": False}, [4.10, 4.20, 4.40]),
            ],
            "failed", "failed", False,
        ),
        # C3 in G1: passes all outputs & frozen median thresholds (small=0.60, large=2.20 -> agg=1.40 < C1 1.60) -> fastest_verified!
        "r3": _make_run(
            "r3", "C3", plan_g1, comp_g1, "cpu_wall_ms", "cpu",
            [
                ("small", {"out_val": True, "out_idx": True}, [0.55, 0.60, 0.65]),
                ("large", {"out_val": True, "out_idx": True}, [2.10, 2.20, 2.28]),
            ],
            "passed", "passed", True,
        ),
        # C3_fast_fail in G1: accuracy passes & raw aggregate 1.325 < 1.40, BUT large=2.60 violates 2.50 threshold!
        "r3f": _make_run(
            "r3f", "C3_fast_fail", plan_g1, comp_g1, "cpu_wall_ms", "cpu",
            [
                ("small", {"out_val": True, "out_idx": True}, [0.04, 0.05, 0.06]),
                ("large", {"out_val": True, "out_idx": True}, [2.55, 2.60, 2.70]),
            ],
            "passed", "failed", False,
        ),
        # C4 in G2 (different comparison_identity, torch_npu mean, device_receipt attested, parent=C1 from G1!):
        # mean=0.10ms (numerically much smaller than G1, MUST stay isolated in G2 with NO cross-group delta vs C1!)
        "r4": _make_run(
            "r4", "C4", plan_g2, comp_g2, "mean_device_busy_union_ms", "torch_npu",
            [
                ("small", {"out_val": True, "out_idx": True}, [0.08, 0.10, 0.12]),
            ],
            "passed", "passed", True, with_device_receipt=True,
        ),
    }

    tree = {
        "schema": "operator-harness/search@2",
        "project_id": pid,
        "operator": "topk",
        "current_node": "N0",
        "nodes": {"N0": {"parent": None, "hypothesis": "Matrix test", "status": "open"}},
        "candidates": {
            "C1": {"search_node_id": "N0", "parent_candidate": None, "manifest": cands["C1"]},
            "C2": {"search_node_id": "N0", "parent_candidate": "C1", "manifest": cands["C2"]},
            "C3": {"search_node_id": "N0", "parent_candidate": "C1", "manifest": cands["C3"]},
            "C3_fast_fail": {"search_node_id": "N0", "parent_candidate": "C1", "manifest": cands["C3_fast_fail"]},
            "C4": {"search_node_id": "N0", "parent_candidate": "C1", "manifest": cands["C4"]},
        },
        "runs": runs,
        "best": {
            "candidate_id": "C1",
            "run_id": "r1",
            "comparison": comp_g1,
            "reason": "C1 全量必选 case 精度与延迟均达标，且大 shape 余量充足",
        },
        "hot": {},
        "cooled_inputs": [],
        "events": [
            {"at": "2026-11-27T01:00:00+00:00", "operation": {"event_id": "e1", "op": "candidate", "id": "C1"}},
            {"at": "2026-11-27T01:01:00+00:00", "operation": {"event_id": "e2", "op": "candidate", "id": "C2"}},
            {"at": "2026-11-27T01:02:00+00:00", "operation": {"event_id": "e3", "op": "candidate", "id": "C3"}},
            {"at": "2026-11-27T01:03:00+00:00", "operation": {"event_id": "e4", "op": "candidate", "id": "C3_fast_fail"}},
            {"at": "2026-11-27T01:04:00+00:00", "operation": {"event_id": "e5", "op": "candidate", "id": "C4"}},
            {"at": "2026-11-27T01:05:00+00:00", "operation": {"event_id": "e6", "op": "accept", "id": "r1"}},
            {"at": "2026-11-27T01:06:00+00:00", "operation": {"event_id": "e7", "op": "accept", "id": "r2"}},
            {"at": "2026-11-27T01:07:00+00:00", "operation": {"event_id": "e8", "op": "accept", "id": "r3"}},
            {"at": "2026-11-27T01:08:00+00:00", "operation": {"event_id": "e9", "op": "accept", "id": "r3f"}},
            {"at": "2026-11-27T01:09:00+00:00", "operation": {"event_id": "e10", "op": "accept", "id": "r4"}},
            {"at": "2026-11-27T01:10:00+00:00", "operation": {"event_id": "e11", "op": "promote-candidate", "run_id": "r1", "reason": "C1 全量必选 case 精度与延迟均达标，且大 shape 余量充足"}},
        ],
    }
    _write_json(tmp_path, f"{prel}/search/tree.json", tree)

    rc1, out1, err1 = _run_cli(["--json", "sync-harness", "--project-dir", str(pdir)])
    assert rc1 == 0, err1
    s1 = json.loads(out1)
    assert s1["rendered"] is True

    store = TraceStore(base_dir=tmp_path / ".agent-tracing", trace_id=f"harness-{pid}", workspace_root=tmp_path)
    dag = build_dag(store)
    groups = dag["operator_harness"]["comparison_groups"]
    assert len(groups) == 2

    g1, g2 = groups[0], groups[1]
    assert g1["group_id"] == "G1" and g1["comparison_identity"] == comp_g1
    assert g2["group_id"] == "G2" and g2["comparison_identity"] == comp_g2
    assert g1["statistic"] == "median" and g1["backend"] == "cpu"
    assert g2["statistic"] == "mean" and g2["backend"] == "torch_npu"

    # Strict group isolation: ZERO cross-group candidate mixing!
    assert [c["candidate_id"] for c in g1["candidates"]] == ["C1", "C2", "C3", "C3_fast_fail"]
    assert [c["candidate_id"] for c in g2["candidates"]] == ["C4"]

    # Attested inputs surfaced separately from comparison_identity
    assert g1["attested_inputs"]["environment"]["path"] == env_cpu["path"]
    assert g2["attested_inputs"]["environment"]["path"] == env_npu["path"]
    assert g1["attested_inputs"]["protocol"]["path"] == proto["path"]

    # Within-group fastest vs verified fastest vs coordinator promotion
    # C3_fast_fail has raw aggregate 1.325 < C3's 1.40, BUT violated large's 2.50 threshold so C3 wins verified fastest!
    # C1 is promoted by coordinator (kept distinct from fastest C3!).
    assert g1["fastest_candidate_id"] == "C3_fast_fail"
    assert g1["fastest_verified_candidate_id"] == "C3"
    assert g1["promoted_candidate_id"] == "C1"
    assert g2["fastest_verified_candidate_id"] == "C4"
    assert g2["promoted_candidate_id"] is None

    g1_by_c = {c["candidate_id"]: c for c in g1["candidates"]}
    g2_c4 = g2["candidates"][0]

    # C1: small median 0.80 <= 1.0 PASSES threshold despite max_ms=1.80 jitter!
    assert g1_by_c["C1"]["promoted"] is True
    assert "余量充足" in g1_by_c["C1"]["promotion_reason"]
    c1_small = g1_by_c["C1"]["cases"]["small"]
    assert c1_small["stat_value"] == 0.8 and c1_small["min_ms"] == 0.7 and c1_small["max_ms"] == 1.8
    assert c1_small["threshold_passed"] is True and c1_small["perf_passed"] is True

    # C2: small improved (-30%), large regressed (+75%, failed threshold AND out_idx=False!)
    c2_small = g1_by_c["C2"]["cases"]["small"]
    c2_large = g1_by_c["C2"]["cases"]["large"]
    assert c2_small["delta_vs_parent_pct"] == -30.0 and c2_small["regressed_vs_parent"] is False
    assert c2_large["delta_vs_parent_pct"] == 75.0 and c2_large["regressed_vs_parent"] is True
    assert c2_large["threshold_passed"] is False and c2_large["perf_passed"] is False
    assert c2_large["outputs"] == {"out_val": True, "out_idx": False}
    assert c2_large["accuracy_passed"] is False

    # C4 in G2: parent_candidate is C1 (in G1 only!) -> ZERO cross-group parent delta; device_receipt attested!
    assert g2_c4["cases"]["small"]["stat_value"] == 0.1
    assert g2_c4["cases"]["small"]["delta_vs_parent_pct"] is None
    assert g2_c4["cases"]["small"]["regressed_vs_parent"] is False
    assert g2_c4["device_receipts"][0]["has_device_receipt"] is True
    assert g2_c4["device_receipts"][0]["device_status"] == "released"
    assert g2_c4["device_receipts"][0]["device_conflicts"] == 0
    assert g2_c4["device_receipts"][0]["device_exits_ok"] is True

    # Incremental repeat sync MUST remain idempotent AND preserve full comparison_groups!
    rc_rep, out_rep, err_rep = _run_cli(["--json", "sync-harness", "--project-dir", str(pdir)])
    assert rc_rep == 0, err_rep
    s_rep = json.loads(out_rep)
    assert s_rep["added_events"] == 0 and s_rep["rendered"] is False
    dag_rep = build_dag(store)
    assert len(dag_rep["operator_harness"]["comparison_groups"]) == 2
    assert len(dag_rep["operator_harness"]["comparison_groups"][0]["candidates"]) == 4

    # Re-accept a newer run for C1 in G1 (`r1_v2`: small=0.40, large=1.60) and promote it ->
    # updates C1 AND recomputes C3's delta!
    tree["runs"]["r1_v2"] = _make_run(
        "r1_v2", "C1", plan_g1, comp_g1, "cpu_wall_ms", "cpu",
        [
            ("small", {"out_val": True, "out_idx": True}, [0.38, 0.40, 0.42]),
            ("large", {"out_val": True, "out_idx": True}, [1.55, 1.60, 1.65]),
        ],
        "passed", "passed", True,
    )
    tree["best"]["run_id"] = "r1_v2"
    tree["events"].append({"at": "2026-11-27T01:15:00+00:00", "operation": {"event_id": "e12", "op": "accept", "id": "r1_v2"}})
    _write_json(tmp_path, f"{prel}/search/tree.json", tree)
    rc_up, out_up, err_up = _run_cli(["--json", "sync-harness", "--project-dir", str(pdir)])
    assert rc_up == 0, err_up
    dag_up = build_dag(store)
    g1_up = dag_up["operator_harness"]["comparison_groups"][0]
    g1_up_by_c = {c["candidate_id"]: c for c in g1_up["candidates"]}
    assert g1_up_by_c["C1"]["run_id"] == "r1_v2"
    assert g1_up["fastest_verified_candidate_id"] == "C1"
    # C3 (large=2.20) vs updated C1 (large=1.60) is now +37.5% regression!
    assert g1_up_by_c["C3"]["cases"]["large"]["delta_vs_parent_pct"] == 37.5
    assert g1_up_by_c["C3"]["cases"]["large"]["regressed_vs_parent"] is True

    # A subsequent FAILED retry `r1_retry_fail` for promoted C1 MUST NOT overwrite promoted run `r1_v2`'s evidence!
    tree["runs"]["r1_retry_fail"] = _make_run(
        "r1_retry_fail", "C1", plan_g1, comp_g1, "cpu_wall_ms", "cpu",
        [
            ("small", {"out_val": False, "out_idx": False}, [5.0, 5.1, 5.2]),
            ("large", {"out_val": False, "out_idx": False}, [9.0, 9.1, 9.2]),
        ],
        "failed", "failed", False,
    )
    tree["events"].append({"at": "2026-11-27T01:20:00+00:00", "operation": {"event_id": "e13", "op": "accept", "id": "r1_retry_fail"}})
    _write_json(tmp_path, f"{prel}/search/tree.json", tree)
    rc_retry, _, err_retry = _run_cli(["--json", "sync-harness", "--project-dir", str(pdir)])
    assert rc_retry == 0, err_retry
    g1_retry = build_dag(store)["operator_harness"]["comparison_groups"][0]
    c1_retry = next(c for c in g1_retry["candidates"] if c["candidate_id"] == "C1")
    assert c1_retry["promoted"] is True
    assert c1_retry["run_id"] == "r1_v2"
    assert c1_retry["latest_run_id"] == "r1_retry_fail"
    assert c1_retry["accuracy_status"] == "passed"
    assert c1_retry["cases"]["small"]["stat_value"] == 0.4

    # Rendered HTML includes matrix UI, isolation banner & valid JS syntax (`node --check`)
    html_text = Path(json.loads(out_up)["viewer_path"]).read_text(encoding="utf-8")
    assert "renderMatrix" in html_text
    assert "同口径对照" in html_text
    assert "comparison_identity 不含物理设备编号" in html_text
    if shutil.which("node"):
        m = re.search(r"<script>(.*)</script>", html_text, re.DOTALL)
        assert m is not None
        js_file = tmp_path / "check_batch2.js"
        js_file.write_text(m.group(1), encoding="utf-8")
        proc = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr


def test_batch2_codex_review_edge_cases(tmp_path: Path):
    """Covers all 5 Batch 2 Codex review findings:
    1. [P1] Conflicting declared `comparison` strings cannot merge runs with different frozen evaluation plans
       (always grouped by computed plan identity + emits `comparison_identity_mismatch` warning).
    2. [P1] Unscoped legacy runs (no evaluation plan / no comparison contract) are isolated individually and
       suppress comparative rankings (`fastest_* = None`) and parent deltas (`delta_vs_parent_pct = None`).
    3. [P2] Two groups differing only by backend/metric share `previous_comparison_identity`: historical `tree.best`
       with `run_id` resolves promotion strictly to that single group (and ambiguous hash without `run_id` never
       double-promotes both groups).
    4. [P2] A digest-valid `device_receipt` copied from another run/request fails identity verification
       (`device_identity_ok is False`, `device_status == "identity_mismatch"`).
    5. [P2] Non-boolean accuracy outputs (`None`) render as incomplete (`? out: 未判定`), not red `✗`.
    """
    pid = "b2edge"
    prel = f".workspace/{pid}"
    pdir = tmp_path / ".workspace" / pid
    _write_json(
        tmp_path,
        f"{prel}/project.json",
        {"schema": "operator-harness/project@1", "id": pid, "title": "B2 Edge", "status": "active", "owner": "c", "repositories": {}, "events": []},
    )
    env_doc = _write_file(tmp_path, f"{prel}/spec/env.json", "{}\n")
    proto_doc = _write_file(tmp_path, f"{prel}/spec/proto.md", "p\n")
    cases_doc = _write_file(tmp_path, f"{prel}/spec/cases.json", '["c0"]\n')
    req_doc = _write_file(tmp_path, f"{prel}/spec/req.md", "r\n")
    ref_doc = _write_file(tmp_path, f"{prel}/spec/ref.py", "x=1\n")
    cmp_doc = _write_file(tmp_path, f"{prel}/spec/cmp.py", "y=1\n")
    adapter = _write_file(tmp_path, f"{prel}/spec/ad.py", "z=1\n")
    shared_inputs = {
        "environment": env_doc,
        "protocol": proto_doc,
        "cases": cases_doc,
        "requirements": req_doc,
        "reference": ref_doc,
        "comparator": cmp_doc,
    }
    shared_cases = [{"id": "c0", "outputs": ["out"], "min_samples": 2, "max_latency_ms": 5.0}]

    # Two plans identical EXCEPT backend/metric -> SAME previous_comparison_identity, DIFFERENT comparison_identity!
    plan_cpu_obj = {
        "schema": "operator-harness/evaluation-plan@1",
        "project_id": pid,
        "performance_kind": "measured",
        "statistic": "mean",
        "inputs": shared_inputs,
        "execution": {"backend": "cpu", "metric": "cpu_wall_ms", "adapter": adapter, "timeout_seconds": 30},
        "cases": shared_cases,
    }
    plan_npu_obj = {
        "schema": "operator-harness/evaluation-plan@1",
        "project_id": pid,
        "performance_kind": "measured",
        "statistic": "mean",
        "inputs": shared_inputs,
        "execution": {"backend": "torch_npu", "metric": "mean_device_busy_union_ms", "adapter": adapter, "timeout_seconds": 30},
        "cases": shared_cases,
    }
    plan_cpu = _write_json(tmp_path, f"{prel}/plans/cpu.json", plan_cpu_obj)
    plan_npu = _write_json(tmp_path, f"{prel}/plans/npu.json", plan_npu_obj)

    prev_hash = hashlib.sha256(
        json.dumps(
            {
                "cases": shared_cases,
                "performance_kind": "measured",
                "statistic": "mean",
                "inputs": {k: v["sha256"] for k, v in shared_inputs.items()},
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()

    src1 = _write_file(tmp_path, f"{prel}/runs/r1/src/op.py", "v = 1\n")
    cand1 = _write_file(
        tmp_path,
        f"{prel}/runs/r1/CANDIDATE.md",
        _md("C1", {"contract": "operator-harness/candidate@2", "project_id": pid, "search_node_id": "N0", "candidate_id": "C1", "source": src1["path"], "source_sha256": src1["sha256"]}),
    )
    src2 = _write_file(tmp_path, f"{prel}/runs/r2/src/op.py", "v = 2\n")
    cand2 = _write_file(
        tmp_path,
        f"{prel}/runs/r2/CANDIDATE.md",
        _md("C2", {"contract": "operator-harness/candidate@2", "project_id": pid, "search_node_id": "N0", "candidate_id": "C2", "source": src2["path"], "source_sha256": src2["sha256"]}),
    )

    # r_cpu: C1 on cpu plan, declares historical prev_hash
    rc_t = _write_file(tmp_path, f"{prel}/runs/r_cpu/TASK.md", _md("TC", {"contract": "operator-harness/node-task@4", "project_id": pid, "run_id": "r_cpu", "node": "develop"}))
    rc_r = _write_file(tmp_path, f"{prel}/runs/r_cpu/RESULT.md", _md("RC", {"contract": "operator-harness/node-result@4", "project_id": pid, "run_id": "r_cpu", "node": "develop", "status": "completed", "accuracy_status": "passed", "performance_status": "passed"}))
    rc_v = _write_json(
        tmp_path,
        f"{prel}/runs/r_cpu/val.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": pid,
            "run_id": "r_cpu",
            "candidate_id": "C1",
            "evaluation_plan": plan_cpu,
            "receipts": [],
            "cases": [{"id": "c0", "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"out": True}}, "performance": {"schema": "operator-harness/performance@1", "metric": "cpu_wall_ms", "samples_ms": [2.0, 2.0]}}],
        },
    )

    # r_npu: C1 on torch_npu plan, BUT (a) falsely declares spoofed comparison="same-fake-id",
    # AND (b) attaches a digest-valid device_receipt from a DIFFERENT run (`r_other` / `req_other`)!
    rn_t = _write_file(tmp_path, f"{prel}/runs/r_npu/TASK.md", _md("TN", {"contract": "operator-harness/node-task@4", "project_id": pid, "run_id": "r_npu", "node": "develop"}))
    rn_r = _write_file(tmp_path, f"{prel}/runs/r_npu/RESULT.md", _md("RN", {"contract": "operator-harness/node-result@4", "project_id": pid, "run_id": "r_npu", "node": "develop", "status": "completed", "accuracy_status": "passed", "performance_status": "passed"}))
    rn_proc = _write_json(
        tmp_path,
        f"{prel}/runs/r_npu/proc.json",
        {"schema": "operator-harness/process-receipt@1", "project_id": pid, "run_id": "r_npu", "request_id": "req-npu", "status": "exited", "exit_codes": {"process": 0}, "elapsed_seconds": 1.0},
    )
    foreign_dev_rec = _write_json(
        tmp_path,
        f"{prel}/runs/r_npu/foreign_dev.json",
        {
            "schema": "operator-harness/device-receipt@1",
            "project_id": pid,
            "run_id": "r_OTHER_RUN",
            "candidate_id": "C1",
            "request_id": "req-OTHER",
            "status": "released",
            "conflicts": [],
            "exit_codes": {"guard": 0},
        },
    )
    rn_v = _write_json(
        tmp_path,
        f"{prel}/runs/r_npu/val.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": pid,
            "run_id": "r_npu",
            "candidate_id": "C1",
            "evaluation_plan": plan_npu,
            "receipts": [
                {
                    "schema": "operator-harness/execution-receipt@1",
                    "project_id": pid,
                    "run_id": "r_npu",
                    "candidate_id": "C1",
                    "request_id": "req-npu",
                    "backend": "torch_npu",
                    "status": "exited",
                    "valid": True,
                    "process": rn_proc,
                    "device_receipt": foreign_dev_rec,
                }
            ],
            "cases": [{"id": "c0", "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"out": None}}, "performance": {"schema": "operator-harness/performance@1", "metric": "mean_device_busy_union_ms", "samples_ms": [0.5, 0.5]}}],
        },
    )

    # Two unscoped legacy runs (NO evaluation_plan, NO comparison) on C1 and child C2:
    # MUST NOT merge into one group, MUST NOT compute fastest_* or parent deltas!
    ru1_t = _write_file(tmp_path, f"{prel}/runs/r_leg1/TASK.md", _md("TL1", {"contract": "operator-harness/node-task@3", "project_id": pid, "run_id": "r_leg1", "node": "develop"}))
    ru1_r = _write_file(tmp_path, f"{prel}/runs/r_leg1/RESULT.md", _md("RL1", {"contract": "operator-harness/node-result@3", "project_id": pid, "run_id": "r_leg1", "node": "develop", "status": "completed", "accuracy_status": "passed", "performance_status": "passed"}))
    ru1_v = _write_json(
        tmp_path,
        f"{prel}/runs/r_leg1/val.json",
        {"schema": "operator-harness/validation@1", "project_id": pid, "run_id": "r_leg1", "candidate_id": "C1", "receipts": [], "cases": [{"id": "c0", "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"out": True}}}]},
    )
    ru2_t = _write_file(tmp_path, f"{prel}/runs/r_leg2/TASK.md", _md("TL2", {"contract": "operator-harness/node-task@3", "project_id": pid, "run_id": "r_leg2", "node": "develop"}))
    ru2_r = _write_file(tmp_path, f"{prel}/runs/r_leg2/RESULT.md", _md("RL2", {"contract": "operator-harness/node-result@3", "project_id": pid, "run_id": "r_leg2", "node": "develop", "status": "completed", "accuracy_status": "passed", "performance_status": "passed"}))
    ru2_v = _write_json(
        tmp_path,
        f"{prel}/runs/r_leg2/val.json",
        {"schema": "operator-harness/validation@1", "project_id": pid, "run_id": "r_leg2", "candidate_id": "C2", "receipts": [], "cases": [{"id": "c0", "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"out": True}}}]},
    )

    tree = {
        "schema": "operator-harness/search@2",
        "project_id": pid,
        "operator": "op",
        "current_node": "N0",
        "nodes": {"N0": {"parent": None, "hypothesis": "Edge", "status": "open"}},
        "candidates": {
            "C1": {"search_node_id": "N0", "parent_candidate": None, "manifest": cand1},
            "C2": {"search_node_id": "N0", "parent_candidate": "C1", "manifest": cand2},
        },
        "runs": {
            "r_cpu": {
                "search_node_id": "N0", "stage": "develop", "candidate_id": "C1",
                "task": rc_t, "result": rc_r, "evaluation_plan": plan_cpu,
                "acceptance": {"validation": {"manifest": rc_v, "candidate_id": "C1", "comparison": prev_hash, "eligible": True}},
            },
            "r_npu": {
                "search_node_id": "N0", "stage": "develop", "candidate_id": "C1",
                "task": rn_t, "result": rn_r, "evaluation_plan": plan_npu,
                "acceptance": {"validation": {"manifest": rn_v, "candidate_id": "C1", "comparison": "spoofed-shared-id", "eligible": True}},
            },
            "r_leg1": {
                "search_node_id": "N0", "stage": "develop", "candidate_id": "C1", "legacy": True,
                "task": ru1_t, "result": ru1_r,
                "acceptance": {"validation": {"manifest": ru1_v, "candidate_id": "C1", "eligible": True}},
            },
            "r_leg2": {
                "search_node_id": "N0", "stage": "develop", "candidate_id": "C2", "legacy": True,
                "task": ru2_t, "result": ru2_r,
                "acceptance": {"validation": {"manifest": ru2_v, "candidate_id": "C2", "eligible": True}},
            },
        },
        "best": {"candidate_id": "C1", "run_id": "r_cpu", "comparison": prev_hash, "reason": "Historical cpu promotion"},
        "hot": {},
        "cooled_inputs": [],
        "events": [
            {"at": "2026-11-27T01:00:00+00:00", "operation": {"event_id": "e1", "op": "candidate", "id": "C1"}},
            {"at": "2026-11-27T01:01:00+00:00", "operation": {"event_id": "e2", "op": "candidate", "id": "C2"}},
            {"at": "2026-11-27T01:02:00+00:00", "operation": {"event_id": "e3", "op": "accept", "id": "r_cpu"}},
            {"at": "2026-11-27T01:03:00+00:00", "operation": {"event_id": "e4", "op": "accept", "id": "r_npu"}},
            {"at": "2026-11-27T01:04:00+00:00", "operation": {"event_id": "e5", "op": "accept", "id": "r_leg1"}},
            {"at": "2026-11-27T01:05:00+00:00", "operation": {"event_id": "e6", "op": "accept", "id": "r_leg2"}},
        ],
    }
    _write_json(tmp_path, f"{prel}/search/tree.json", tree)

    rc, out, err = _run_cli(["--json", "sync-harness", "--project-dir", str(pdir)])
    assert rc == 0, err
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", trace_id=f"harness-{pid}", workspace_root=tmp_path)
    dag = build_dag(store)
    oh = dag["operator_harness"]
    groups = oh["comparison_groups"]

    # 1) 4 distinct groups: cpu plan, npu plan (NOT merged despite spoofed comparison), unscoped r_leg1, unscoped r_leg2
    assert len(groups) == 4
    g_cpu = next(g for g in groups if g["backend"] == "cpu" and g["comparable_contract"])
    g_npu = next(g for g in groups if g["backend"] == "torch_npu" and g["comparable_contract"])
    unscoped = [g for g in groups if not g["comparable_contract"]]
    assert len(unscoped) == 2
    assert g_cpu["comparison_identity"] != g_npu["comparison_identity"]
    assert g_npu["comparison_identity"] != "spoofed-shared-id"
    assert g_npu["candidates"][0]["declared_comparison_mismatch"] is True
    assert any(w["kind"] == "comparison_identity_mismatch" for w in oh["knowledge"]["warnings"])

    # 2) Unscoped runs stay separate with ZERO fastest badges and ZERO parent deltas
    for ug in unscoped:
        assert len(ug["candidates"]) == 1
        assert ug["fastest_candidate_id"] is None
        assert ug["fastest_verified_candidate_id"] is None
        assert ug["candidates"][0]["cases"]["c0"]["delta_vs_parent_pct"] is None

    # 3) Historical promotion with run_id="r_cpu" resolves ONLY to g_cpu (NOT g_npu despite shared prev_hash!)
    assert g_cpu["promoted_candidate_id"] == "C1"
    assert g_npu["promoted_candidate_id"] is None

    # 4) Foreign device_receipt fails identity verification -> NOT green attested!
    npu_rec = g_npu["candidates"][0]["device_receipts"][0]
    assert npu_rec["has_device_receipt"] is True
    assert npu_rec["device_identity_ok"] is False
    assert npu_rec["device_status"] == "identity_mismatch"
    assert npu_rec["device_exits_ok"] is False

    # 5) Non-boolean output (`None`) stays incomplete (None) & HTML renders incomplete marker rather than red fail
    assert g_npu["candidates"][0]["cases"]["c0"]["accuracy_passed"] is None
    html_text = Path(json.loads(out)["viewer_path"]).read_text(encoding="utf-8")
    assert "未判定" in html_text
    if shutil.which("node"):
        m = re.search(r"<script>(.*)</script>", html_text, re.DOTALL)
        assert m is not None
        js_file = tmp_path / "check_b2_edge.js"
        js_file.write_text(m.group(1), encoding="utf-8")
        proc = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr

    # 3b) Ambiguous historical hash WITHOUT run_id across cpu + npu -> NEVER double-promotes both groups!
    tree["best"] = {"candidate_id": "C1", "run_id": "", "comparison": prev_hash, "reason": "Ambiguous historical"}
    _write_json(tmp_path, f"{prel}/search/tree.json", tree)
    rc2, _, err2 = _run_cli(["sync-harness", "--project-dir", str(pdir)])
    assert rc2 == 0, err2
    groups2 = build_dag(store)["operator_harness"]["comparison_groups"]
    promoted_groups = [g["group_id"] for g in groups2 if g["promoted_candidate_id"] == "C1"]
    assert promoted_groups == []

    # 6) Declared-only run WITHOUT evaluation_plan declaring cpu group's exact hash MUST NOT merge into cpu group!
    #    AND malformed device_receipt (`conflicts: 1` or missing `conflicts`) MUST NOT crash sync or show green badge!
    cpu_hash = g_cpu["comparison_identity"]
    r_decl_t = _write_file(tmp_path, f"{prel}/runs/r_decl/TASK.md", _md("TD", {"contract": "operator-harness/node-task@3", "project_id": pid, "run_id": "r_decl", "node": "develop"}))
    r_decl_r = _write_file(tmp_path, f"{prel}/runs/r_decl/RESULT.md", _md("RD", {"contract": "operator-harness/node-result@3", "project_id": pid, "run_id": "r_decl", "node": "develop", "status": "completed", "accuracy_status": "passed", "performance_status": "passed"}))
    r_decl_proc = _write_json(
        tmp_path,
        f"{prel}/runs/r_decl/proc.json",
        {"schema": "operator-harness/process-receipt@1", "project_id": pid, "run_id": "r_decl", "request_id": "req-decl", "status": "exited", "exit_codes": {"process": 0}, "elapsed_seconds": 1.0},
    )
    bad_conflicts_dev = _write_json(
        tmp_path,
        f"{prel}/runs/r_decl/dev_bad.json",
        {
            "schema": "operator-harness/device-receipt@1",
            "project_id": pid,
            "run_id": "r_decl",
            "candidate_id": "C2",
            "request_id": "req-decl",
            "status": "released",
            "conflicts": 1,
            "exit_codes": {"guard": 0},
        },
    )
    missing_conflicts_dev = _write_json(
        tmp_path,
        f"{prel}/runs/r_decl/dev_missing.json",
        {
            "schema": "operator-harness/device-receipt@1",
            "project_id": pid,
            "run_id": "r_decl",
            "candidate_id": "C2",
            "request_id": "req-decl2",
            "status": "released",
            "exit_codes": {"guard": 0},
        },
    )
    r_decl_proc2 = _write_json(
        tmp_path,
        f"{prel}/runs/r_decl/proc2.json",
        {"schema": "operator-harness/process-receipt@1", "project_id": pid, "run_id": "r_decl", "request_id": "req-decl2", "status": "exited", "exit_codes": {"process": 0}, "elapsed_seconds": 1.0},
    )
    r_decl_v = _write_json(
        tmp_path,
        f"{prel}/runs/r_decl/val.json",
        {
            "schema": "operator-harness/validation@1",
            "project_id": pid,
            "run_id": "r_decl",
            "candidate_id": "C2",
            "receipts": [
                {
                    "schema": "operator-harness/execution-receipt@1",
                    "project_id": pid,
                    "run_id": "r_decl",
                    "candidate_id": "C2",
                    "request_id": "req-decl",
                    "backend": "torch_npu",
                    "status": "exited",
                    "valid": True,
                    "process": r_decl_proc,
                    "device_receipt": bad_conflicts_dev,
                },
                {
                    "schema": "operator-harness/execution-receipt@1",
                    "project_id": pid,
                    "run_id": "r_decl",
                    "candidate_id": "C2",
                    "request_id": "req-decl2",
                    "backend": "torch_npu",
                    "status": "exited",
                    "valid": True,
                    "process": r_decl_proc2,
                    "device_receipt": missing_conflicts_dev,
                },
            ],
            "cases": [{"id": "c0", "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"out": True}}}],
        },
    )
    tree["runs"]["r_decl"] = {
        "search_node_id": "N0", "stage": "develop", "candidate_id": "C2", "legacy": True,
        "task": r_decl_t, "result": r_decl_r,
        "acceptance": {"validation": {"manifest": r_decl_v, "candidate_id": "C2", "comparison": cpu_hash, "eligible": True}},
    }
    tree["events"].append({"at": "2026-11-27T01:06:00+00:00", "operation": {"event_id": "e7", "op": "accept", "id": "r_decl"}})
    _write_json(tmp_path, f"{prel}/search/tree.json", tree)

    rc3, _, err3 = _run_cli(["sync-harness", "--project-dir", str(pdir)])
    assert rc3 == 0, err3
    groups3 = build_dag(store)["operator_harness"]["comparison_groups"]
    g_cpu3 = next(g for g in groups3 if g["comparison_source"] == "plan" and g["backend"] == "cpu")
    g_decl3 = next(g for g in groups3 if g["comparison_source"] == "declared")
    assert [c["candidate_id"] for c in g_cpu3["candidates"]] == ["C1"]
    assert [c["candidate_id"] for c in g_decl3["candidates"]] == ["C2"]
    assert g_decl3["comparable_contract"] is False
    assert g_decl3["fastest_candidate_id"] is None
    for dr in g_decl3["candidates"][0]["device_receipts"]:
        assert dr["has_device_receipt"] is True
        assert dr["device_conflicts_valid"] is False
        assert dr["device_status"] == "malformed_conflicts"
        assert dr["device_exits_ok"] is False

    # 7) When `tree.best` names an explicit `run_id` that has NO matrix entry for C1, MUST NOT fall back to
    #    attaching promotion to a different run's evidence even when `comparison` matches!
    tree["best"] = {"candidate_id": "C1", "run_id": "r_nonexistent", "comparison": cpu_hash, "reason": "Named missing run"}
    _write_json(tmp_path, f"{prel}/search/tree.json", tree)
    rc4, _, err4 = _run_cli(["sync-harness", "--project-dir", str(pdir)])
    assert rc4 == 0, err4
    groups4 = build_dag(store)["operator_harness"]["comparison_groups"]
    assert all(g["promoted_candidate_id"] is None for g in groups4)


def test_dual_track_harness_trace_collision_guards(tmp_path: Path):
    """Prevents manual `harness-tracer` commands and `sync-harness` from silently mixing events
    on the same `(store_dir, trace_id)` (the exact `groupedgemm` dual-track collision failure mode)."""
    pid = "groupedgemm"
    prel = f".workspace/{pid}"
    pdir = tmp_path / ".workspace" / pid
    store_dir = pdir / "tracing"
    trace_id = f"harness-{pid}"

    _write_json(
        tmp_path,
        f"{prel}/project.json",
        {
            "schema": "operator-harness/project@1",
            "id": pid,
            "title": "GroupedGEMM",
            "status": "active",
            "owner": "coord",
            "repositories": {},
            "events": [],
            "tracing": {
                "schema": "operator-harness/tracing-config@1",
                "enabled": True,
                "command": "harness-tracer",
                "trace_id": trace_id,
                "store_dir": f"{prel}/tracing",
            },
        },
    )
    _write_json(
        tmp_path,
        f"{prel}/search/tree.json",
        {
            "schema": "operator-harness/search@2",
            "project_id": pid,
            "operator": "groupedgemm",
            "nodes": {"N0": {"parent": None, "hypothesis": "Root"}},
            "candidates": {},
            "runs": {},
            "best": None,
            "hot": {},
            "cooled_inputs": [],
            "events": [],
        },
    )

    # 1) Manual `init --id harness-groupedgemm` against Harness-reserved (store_dir, trace_id) MUST fail
    rc_init, _, err_init = _run_cli(
        ["--dir", str(store_dir), "init", "Manual Trace", "--id", trace_id]
    )
    assert rc_init != 0
    assert "reserved by Operator Harness" in err_init
    assert "sync-harness" in err_init

    # 2) Implicit slugified title matching `harness-groupedgemm` MUST also fail
    rc_slug, _, err_slug = _run_cli(["--dir", str(store_dir), "init", trace_id])
    assert rc_slug != 0
    assert "reserved by Operator Harness" in err_slug

    # 3) A separate scratch `--id` in the same store_dir IS allowed
    rc_scratch, _, err_scratch = _run_cli(
        ["--dir", str(store_dir), "init", "Scratch Trace", "--id", "scratch-1"]
    )
    assert rc_scratch == 0, err_scratch

    # 4) Official `sync-harness` initializes `harness-groupedgemm` cleanly (even with 0 candidates)
    rc_sync, _, err_sync = _run_cli(
        ["--dir", str(store_dir), "--trace", trace_id, "sync-harness", "--project-dir", str(pdir)]
    )
    assert rc_sync == 0, err_sync

    # 5) Manual write commands (`attempt`, `result`, `init`) on the Harness-managed trace MUST be refused,
    #    while read-only/render commands (`show`, `render`, `check`) remain allowed!
    rc_att, _, err_att = _run_cli(
        ["--dir", str(store_dir), "--trace", trace_id, "attempt", "Rogue manual A1", "--no-git"]
    )
    assert rc_att != 0
    assert "Refusing manual `harness-tracer attempt`" in err_att

    rc_res, _, err_res = _run_cli(
        ["--dir", str(store_dir), "--trace", trace_id, "result", "Rogue result", "--status", "passed", "--no-attempt"]
    )
    assert rc_res != 0
    assert "Refusing manual `harness-tracer result`" in err_res

    rc_show, _, err_show = _run_cli(["--dir", str(store_dir), "--trace", trace_id, "show"])
    assert rc_show == 0, err_show
    rc_render, _, err_render = _run_cli(["--dir", str(store_dir), "--trace", trace_id, "render"])
    assert rc_render == 0, err_render

    # 6) If a non-`oh:` manual event is injected via Python API into the Harness-bound trace,
    #    `sync-harness` refuses to silently mix manual events with Harness sync!
    tampered_store = TraceStore(base_dir=store_dir, trace_id=trace_id, workspace_root=tmp_path)
    tampered_store.add_attempt("Injected manual A1", capture_git=False)
    rc_mix, _, err_mix = _run_cli(
        ["--dir", str(store_dir), "--trace", trace_id, "sync-harness", "--project-dir", str(pdir)]
    )
    assert rc_mix != 0
    assert "non-Harness manual event" in err_mix

    # 7) Explicit `--force` allows manual overwrite; subsequent `sync-harness` detects manual/non-Harness trace!
    rc_force, _, err_force = _run_cli(
        ["--dir", str(store_dir), "init", "Forced Manual", "--id", trace_id, "--force"]
    )
    assert rc_force == 0, err_force
    rc_sync_collide, _, err_sync_collide = _run_cli(
        ["--dir", str(store_dir), "--trace", trace_id, "sync-harness", "--project-dir", str(pdir)]
    )
    assert rc_sync_collide != 0
    assert "dual-track collision" in err_sync_collide

    # 8) When `tracing.enabled` is False in project.json, manual `init` is NOT blocked
    _write_json(
        tmp_path,
        f"{prel}/project.json",
        {
            "schema": "operator-harness/project@1",
            "id": pid,
            "title": "GroupedGEMM",
            "status": "active",
            "owner": "coord",
            "repositories": {},
            "events": [],
            "tracing": {
                "schema": "operator-harness/tracing-config@1",
                "enabled": False,
                "command": "harness-tracer",
                "trace_id": "disabled-tid",
                "store_dir": f"{prel}/tracing",
            },
        },
    )
    rc_dis, _, err_dis = _run_cli(
        ["--dir", str(store_dir), "init", "Allowed Manual", "--id", "disabled-tid"]
    )
    assert rc_dis == 0, err_dis

    # 9) Regression checks for Item 6 review findings:
    #    - Canonical slugified `--id 'harness groupedgemm'` collides with reserved `harness-groupedgemm`
    #    - Non-UTF-8 sibling `project.json` does not crash conflict scan
    #    - Deeply nested configured `store_dir` (>6 levels under workspace) still detects enclosing `.workspace/`
    #    - Sidecar-bound legacy trace (`explicit_spans_only` + `harness_sync.json` without `harness_source`)
    #      AND corrupt `meta.json` both refuse manual writes
    bad_sibling = tmp_path / ".workspace" / "corrupt_sibling"
    bad_sibling.mkdir(parents=True)
    (bad_sibling / "project.json").write_bytes(b"\xff\xfe\x00invalid-utf8")

    deep_store = tmp_path / "a" / "b" / "c" / "d" / "e" / "f" / "g" / "tracing"
    _write_json(
        tmp_path,
        f"{prel}/project.json",
        {
            "schema": "operator-harness/project@1",
            "id": pid,
            "title": "GroupedGEMM",
            "status": "active",
            "owner": "coord",
            "repositories": {},
            "events": [],
            "tracing": {
                "schema": "operator-harness/tracing-config@1",
                "enabled": True,
                "command": "harness-tracer",
                "trace_id": trace_id,
                "store_dir": "a/b/c/d/e/f/g/tracing",
            },
        },
    )
    rc_canon, _, err_canon = _run_cli(
        ["--dir", str(deep_store), "init", "Manual", "--id", "harness groupedgemm"]
    )
    assert rc_canon != 0
    assert "reserved by Operator Harness" in err_canon

    # Sidecar-bound legacy Harness trace (no harness_source in meta.json, only timing_mode + harness_sync.json)
    sidecar_dir = tmp_path / "sidecar_store"
    rc_sc_sync, _, err_sc_sync = _run_cli(
        ["--dir", str(sidecar_dir), "--trace", "legacy-h", "sync-harness", "--project-dir", str(pdir)]
    )
    assert rc_sc_sync == 0, err_sc_sync
    sc_meta_path = sidecar_dir / "traces" / "legacy-h" / "meta.json"
    sc_meta = json.loads(sc_meta_path.read_text(encoding="utf-8"))
    sc_meta.pop("harness_source", None)
    sc_meta_path.write_text(json.dumps(sc_meta), encoding="utf-8")
    rc_sc_att, _, err_sc_att = _run_cli(
        ["--dir", str(sidecar_dir), "--trace", "legacy-h", "attempt", "Manual pollute", "--no-git"]
    )
    assert rc_sc_att != 0
    assert "Refusing manual `harness-tracer attempt`" in err_sc_att

    # Corrupt meta.json MUST NOT silently bypass the write guard
    sc_meta_path.write_text("{corrupt-json", encoding="utf-8")
    rc_corrupt, _, err_corrupt = _run_cli(
        ["--dir", str(sidecar_dir), "--trace", "legacy-h", "attempt", "Should fail", "--no-git"]
    )
    assert rc_corrupt != 0
    assert "Failed to read trace metadata" in err_corrupt

    # 10) Regression checks for Item 6 round-2 findings:
    #     - External absolute store_dir outside workspace still caught when invoked from workspace
    #     - Unrelated sibling with invalid ~nonexistent_user store_dir never breaks unrelated init
    #     - Legacy sidecar without timing_mode still recognized as Harness-managed
    #     - slugify is idempotent on 79-char + '-suffix' titles
    from harness_tracer.store import slugify
    long_title = ("a" * 79) + "-suffix"
    assert slugify(slugify(long_title)) == slugify(long_title)

    # Restore sc_meta_path without timing_mode AND without harness_source -> sidecar STILL protects it!
    sc_meta.pop("timing_mode", None)
    sc_meta_path.write_text(json.dumps(sc_meta), encoding="utf-8")
    rc_sc_notm, _, err_sc_notm = _run_cli(
        ["--dir", str(sidecar_dir), "--trace", "legacy-h", "attempt", "Still blocked", "--no-git"]
    )
    assert rc_sc_notm != 0
    assert "Refusing manual `harness-tracer attempt`" in err_sc_notm

    # Unrelated sibling with bad ~user store_dir + project with external absolute store_dir
    bad_tilde_proj = tmp_path / ".workspace" / "bad_tilde"
    _write_json(
        tmp_path,
        ".workspace/bad_tilde/project.json",
        {
            "schema": "operator-harness/project@1",
            "id": "bad_tilde",
            "tracing": {"enabled": True, "trace_id": "other-tid", "store_dir": "~nonexistent_account_xyz/tracing"},
        },
    )
    ext_ws = tmp_path / "external_root" / "ext_store"
    _write_json(
        tmp_path,
        f"{prel}/project.json",
        {
            "schema": "operator-harness/project@1",
            "id": pid,
            "tracing": {"enabled": True, "trace_id": trace_id, "store_dir": str(ext_ws)},
        },
    )
    import os
    old_cwd = os.getcwd()
    try:
        os.chdir(tmp_path)
        rc_ext, _, err_ext = _run_cli(["--dir", str(ext_ws), "init", "Manual", "--id", trace_id])
        assert rc_ext != 0
        assert "reserved by Operator Harness" in err_ext
        # Unrelated scratch trace still succeeds despite bad_tilde sibling
        rc_ok, _, err_ok = _run_cli(["--dir", str(ext_ws), "init", "Scratch", "--id", "ok-scratch"])
        assert rc_ok == 0, err_ok
    finally:
        os.chdir(old_cwd)


def test_delivery_record_independent_of_tree_promotion(tmp_path):
    project = _build_harness_project(tmp_path)
    batch = project / "deliveries" / "release"
    batch.mkdir(parents=True)
    report = batch / "DELIVERY.md"
    report.write_text(_md("Delivery", {"contract": "operator-harness/delivery@1",
                          "project_id": "topk", "delivery_id": "release",
                          "candidate_id": "C2", "readiness": "partial"}))
    args = ["--json", "sync-harness", "--project-dir", str(project)]
    rc, out, err = _run_cli(args)
    assert rc == 0, err
    assert json.loads(out)["promoted_candidate_id"] == "C1"
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", trace_id="harness-topk", workspace_root=tmp_path)
    delivery, = build_dag(store)["operator_harness"]["deliveries"]
    assert delivery["candidate_id"] == "C2"
    assert (store.artifacts_dir / delivery["snapshot"]).read_bytes() == report.read_bytes()
    assert json.loads(_run_cli(args)[1])["added_events"] == 0


def test_live_preview_survives_first_sync_on_the_same_url(tmp_path):
    import sys
    import time
    from urllib.request import urlopen

    project = _build_harness_project(tmp_path)
    base = project / "tracing"
    trace = "harness-topk"
    manifest = json.loads((project / "project.json").read_text())
    manifest["tracing"] = dict(enabled=True, trace_id=trace, store_dir=str(base.relative_to(tmp_path)))
    (project / "project.json").write_text(json.dumps(manifest))
    tree = project / "search/tree.json"
    tree_bytes = tree.read_bytes()
    tree.unlink()
    args = ["--dir", str(base), "--trace", trace]
    proc = subprocess.Popen([sys.executable, "-m", "harness_tracer", *args, "serve", "--port", "0"],
                            cwd=Path(__file__).resolve().parents[1])
    try:
        descriptor = base / "traces" / trace / "live-preview.json"
        deadline = time.monotonic() + 8
        while not descriptor.exists():
            assert proc.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        record = json.loads(descriptor.read_text())
        url = f"http://127.0.0.1:{record['port']}"
        def get(path):
            with urlopen(url + path, timeout=3) as response:
                return response.status, response.read()
        assert json.loads(get("/api/preview")[1]) == dict(project_dir=str(project), project_id="topk",
                                                         store_dir=str(base), trace_id=trace)
        shell = get("/")[1].decode()
        assert 'id="dag-viewport"' in shell and 'http-equiv="refresh"' not in shell
        code, data = get("/api/dag")
        pending = json.loads(data)
        assert code == 202 and pending["status"] == "awaiting_first_sync"
        assert pending["attempts"] == [] and pending["event_count"] == 0
        assert pending["operator_harness"]["project"]["project_id"] == "topk"
        (project / "PROJECT.md").write_text("Contract available before the first node")
        materials = json.loads(get("/api/dag")[1])["operator_harness"]["materials"]
        assert any(m.get("body") == "Contract available before the first node" for m in materials)
        assert not (descriptor.parent / "meta.json").exists()
        tree.write_bytes(tree_bytes)
        assert _run_cli([*args, "sync-harness", "--project-dir", str(project)])[0] == 0
        status, data = get("/api/dag")
        assert status == 200 and json.loads(data)["meta"]["trace_id"] == trace
        assert "/api/dag" in get("/")[1].decode()
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_missing_producer_and_incremental_sweep_evidence(tmp_path):
    project = _build_harness_project(tmp_path)
    tree_path = project / "search/tree.json"
    tree = json.loads(tree_path.read_text())
    del tree["runs"]["r2"]
    rid = "ra1"
    tree["runs"][rid]["candidate_id"] = "C2"
    raw = _write_json(tmp_path, ".workspace/topk/runs/r2/candidate.json", {"custom_format": 42})
    report = project / "runs/r2/RESULT.md"
    report.write_text(_md("Port result", dict(project_id="topk", run_id="r2",
                             candidate_manifest=tree["candidates"]["C2"]["manifest"]["path"],
                             performance_evidence=raw["path"])))
    tree_path.write_text(json.dumps(tree))
    args = ["--json", "sync-harness", "--project-dir", str(project)]
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", trace_id="harness-topk", workspace_root=tmp_path)
    def sync():
        rc, out, err = _run_cli(args)
        assert rc == 0, err
        dag = build_dag(store)
        cand = next(a for a in dag["attempts"] if a["id"] == "C2")
        assert cand["status"] == "missing_run" and not cand["metrics"]
        assert dag["best_verified_attempt_id"] == "C1"
        return dag["operator_harness"]["candidates"]["C2"]["unaccepted_measurements"]
    original, = sync()
    assert (store.artifacts_dir / original["snapshot"]).read_bytes() == (tmp_path / raw["path"]).read_bytes()
    data = "S5 o2 68.72 us\nnoise message 3 attempts\n"
    sha = hashlib.sha256(data.encode()).hexdigest()
    ref = _write_file(tmp_path, f".workspace/topk/knowledge/evidence/{sha}.snapshot", data)
    tree["events"].append(dict(at="2026-11-27T01:16:00+00:00", operation=dict(
        event_id="batch1", op="record-measurements", run_id=rid, candidate_id="C2",
        source=".workspace/topk/runs/ra1/sweep.log", evidence=ref)))
    tree_path.write_text(json.dumps(tree))
    previous, batch = sync()
    assert original == previous
    assert batch["rows"] == [dict(case="S5", variant="o2", value=68.72, unit="us")]
    assert sync() == [original, batch]
    (tmp_path / ref["path"]).write_text("modified")
    assert sync() == [original]


def test_preview_selfcheck_repairs_file_only_lag_and_reports_persistent_mismatch(tmp_path, monkeypatch):
    from harness_tracer.harness import live
    from harness_tracer.store import atomic_write_json

    project = _build_harness_project(tmp_path)
    base = project / "tracing"
    trace = "harness-topk"
    manifest = json.loads((project / "project.json").read_bytes())
    manifest["tracing"] = dict(enabled=True, trace_id=trace, store_dir=str(base.relative_to(tmp_path)))
    atomic_write_json(project / "project.json", manifest)
    store = TraceStore(base_dir=base, trace_id=trace, workspace_root=tmp_path)
    atomic_write_json(store.trace_dir / "live-preview.json", {"port": 6060})
    preview = live.HarnessPreview(store, {"project_dir": str(project)})
    assert preview.check(6060)["state"] == "current"
    before = (project / "search/tree.json").read_bytes()
    _write_file(tmp_path, ".workspace/topk/runs/orphan/RESULT.md", "only a result")
    assert preview.check(6060)["state"] == "current"
    assert build_dag(store)["operator_harness"]["execution_timeline"]["missing_timeline_runs"] == ["orphan"]
    with monkeypatch.context() as patch:
        def broken(s):
            dag = build_dag(s)
            dag["operator_harness"]["candidates"].pop("C1")
            return dag
        patch.setattr(live, "build_dag", broken)
        health = preview.check(6060, force=True)
        assert health["state"] == "projection_mismatch"
        report = json.loads(Path(health["report"]).read_bytes())
        assert {"field": "candidates", "expected": ["C1","C2"], "actual": ["C2"]} in report["issues"]
    assert preview.check(6060, force=True)["state"] == "current"
    assert (project / "search/tree.json").read_bytes() == before
    assert preview.check(6061)["state"] == "inactive"
