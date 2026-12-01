"""Read explicitly attributed, unaccepted benchmark evidence for display only."""
import json
import math
from pathlib import Path

from .contracts import HarnessContractError, _safe_local_path, _verify_ref, parse_harness_markdown


COPY_LIMIT = 2 * 1024 * 1024
TEXT_UNITS = {"ns", "us", "µs", "μs", "ms", "s", "cycles", "GB/s", "TFLOPS"}


def _rows(path):
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict):
        data = data.get("measurements", [data])
    items = text.splitlines() if data is None else data
    if not isinstance(items, list):
        return []
    rows = []
    for item in items:
        if isinstance(item, str):
            try:
                item = json.loads(item)
            except ValueError:
                parts = item.split()
                if len(parts) != 4 or parts[3] not in TEXT_UNITS:
                    continue
                item = dict(zip(("case", "variant", "value", "unit"), parts))
        if not isinstance(item, dict) or not all(isinstance(item.get(k), str) and item[k].strip()
                                                  for k in ("case", "variant", "unit")):
            continue
        try:
            value = float(item["value"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(value) and not isinstance(item["value"], bool):
            rows.append(dict(case=item["case"], variant=item["variant"], value=value, unit=item["unit"]))
    return rows


def collect_measurements(workspace, project, candidates, runs, events, store, warnings):
    def attach(candidate, rid, path, label):
        artifact = store.reference_artifact(str(path), kind="measurement", copy_if_small=True,
                                            max_copy_bytes=COPY_LIMIT)
        if artifact.get("missing"):
            return
        batches = candidate.setdefault("unaccepted_measurements", [])
        if any(b["sha256"] == artifact["sha256"] and b["run_id"] == rid for b in batches):
            return
        snapshot = artifact.get("snapshot")
        rows = _rows(store.artifacts_dir / snapshot) if snapshot else []
        batches.append(dict(run_id=rid, source=label, sha256=artifact["sha256"],
                            snapshot=snapshot, rows=rows))

    for cid, candidate in candidates.items():
        rid = candidate.get("producer_run")
        if not rid or Path(rid).name != rid or (runs.get(rid) or {}).get("result"):
            continue
        directory = project / "runs" / rid
        report = directory / "RESULT.md"
        if report.resolve() != report or not report.is_file():
            continue
        try:
            fields, _ = parse_harness_markdown(report.read_text(encoding="utf-8", errors="replace"))
            if fields.get("run_id") != rid or fields.get("project_id") != project.name:
                continue
            if not fields.get("candidate_manifest") or not fields.get("performance_evidence"):
                continue
            manifest = _safe_local_path(workspace, project, fields["candidate_manifest"])
            path = _safe_local_path(workspace, project, fields["performance_evidence"])
            if (manifest == (workspace / candidate["manifest_path"]).resolve() and directory in path.parents
                    and path.is_file() and path.suffix.lower() in (".json", ".jsonl", ".log", ".txt")):
                attach(candidate, rid, path, fields["performance_evidence"])
        except (HarnessContractError, OSError) as exc:
            warnings.append(dict(severity="warning", kind="measurement_evidence", run_id=rid, message=str(exc)))

    for event in events:
        op = event.get("operation") or {}
        if op.get("op") != "record-measurements" or op.get("candidate_id") not in candidates:
            continue
        candidate = candidates[op["candidate_id"]]
        rid = op.get("run_id")
        if not isinstance(rid, str) or Path(rid).name != rid:
            continue
        if rid != candidate.get("producer_run") and (runs.get(rid) or {}).get("candidate_id") != op["candidate_id"]:
            continue
        try:
            source = _safe_local_path(workspace, project, op.get("source"))
            if project / "runs" / rid not in source.parents:
                continue
            path = _verify_ref(workspace, project, op.get("evidence"), "measurement")
            if path != project / "knowledge/evidence" / (op["evidence"]["sha256"] + ".snapshot"):
                continue
            attach(candidate, rid, path, op["source"])
        except (HarnessContractError, OSError) as exc:
            warnings.append(dict(severity="warning", kind="measurement_evidence", run_id=rid, message=str(exc)))
