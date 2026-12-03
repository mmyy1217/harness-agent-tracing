"""Compatibility regressions for native TileLang Harness projects and frozen backends."""

import hashlib
import json
from pathlib import Path

import pytest

from harness_tracer.graph import build_dag
from harness_tracer.harness.contracts import HarnessContractError, _logical_code_path, _safe_local_path
from harness_tracer.harness_sync import find_harness_managed_trace_conflict
from harness_tracer.store import TraceStore
from test_operator_harness_sync import _build_harness_project, _run_cli, _write_json


def test_native_sync_uses_frozen_backend_and_keeps_receipt_policies_separate(tmp_path):
    project = _build_harness_project(tmp_path, state_dir=".tilelang-harness")
    relative = project.relative_to(tmp_path).as_posix()
    tree_path = project / "search/tree.json"
    tree = json.loads(tree_path.read_text(encoding="utf-8"))
    plan = json.loads((project / "plan.json").read_text(encoding="utf-8"))
    plan["execution"]["backend"] = "custom-target"
    plan["execution"].pop("metric")
    plan_ref = _write_json(tmp_path, f"{relative}/plan.json", plan)
    for run_id, required in (("r1", False), ("r2", True)):
        run = tree["runs"][run_id]
        run["evaluation_plan"] = plan_ref
        run["backend_spec"] = {"name": "custom-target", "metric": "elapsed_ms", "requires_device_receipt": required}
        accepted = run["acceptance"]["validation"]
        result = json.loads((tmp_path / accepted["manifest"]["path"]).read_text(encoding="utf-8"))
        result["evaluation_plan"] = plan_ref
        for case in result["cases"]:
            case["performance"]["metric"] = "elapsed_ms"
        for receipt in result["receipts"]:
            receipt.update(project_id=project.name, run_id=run_id, candidate_id=accepted["candidate_id"],
                           backend="custom-target", valid=True)
        accepted["manifest"] = _write_json(tmp_path, accepted["manifest"]["path"], result)
        contract = {key: plan[key] for key in ("cases", "performance_kind", "statistic")}
        contract["inputs"] = {key: ref["sha256"] for key, ref in plan["inputs"].items()}
        contract["measurement"] = {"backend": "custom-target", "metric": "elapsed_ms", "requires_device_receipt": required}
        accepted["comparison"] = hashlib.sha256(json.dumps(contract, sort_keys=True).encode()).hexdigest()
    tree_path.write_text(json.dumps(tree), encoding="utf-8")

    rc, out, err = _run_cli(["--json", "sync-harness", "--project-dir", str(project)])
    assert rc == 0, err
    summary = json.loads(out)
    store = TraceStore(base_dir=project / "tracing", workspace_root=tmp_path, trace_id=summary["trace_id"])
    assert Path(summary["viewer_path"]) == store.trace_dir / "index.html"
    assert store.load_meta()["primary_metric"] == "elapsed_ms"
    view = build_dag(store)["operator_harness"]
    groups = view["comparison_groups"]
    assert [g["comparison_identity"] for g in groups] == [
        tree["runs"][run_id]["acceptance"]["validation"]["comparison"] for run_id in ("r1", "r2")
    ]
    assert groups[0]["fastest_verified_candidate_id"] == "C1"
    assert groups[1]["fastest_verified_candidate_id"] is None   # No device receipt in the fixture.
    assert not any(w["kind"] == "comparison_identity_mismatch" for w in view["knowledge"]["warnings"])
    rc, out, err = _run_cli(["--json", "sync-harness", "--project-dir", str(project)])
    assert rc == 0, err
    assert json.loads(out)["added_events"] == 0


def test_native_managed_bindings_and_reference_isolation(tmp_path):
    project = tmp_path / ".tilelang-harness/demo"
    output = tmp_path / "reports/demo"
    _write_json(tmp_path, ".tilelang-harness/demo/project.json", {
        "schema": "operator-harness/project@1", "id": "demo",
        "tracing": {"enabled": True, "store_dir": "reports/demo"},
    })
    binding = find_harness_managed_trace_conflict(output, "harness-demo", workspace_root=tmp_path)
    assert binding and binding["project_dir"] == str(project)
    assert _safe_local_path(tmp_path, project, ".tilelang-harness/environments/shared.json") == (
        tmp_path / ".tilelang-harness/environments/shared.json"
    )
    for path in (".tilelang-harness/sibling/secret", ".workspace/demo/secret"):
        with pytest.raises(HarnessContractError, match="belongs to another project"):
            _safe_local_path(tmp_path, project, path)
    assert _logical_code_path(".tilelang-harness/demo/runs/r1/src/operator.py", "demo") == "src/operator.py"
