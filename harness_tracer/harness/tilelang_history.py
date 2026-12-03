"""Project local TileLang benchmark observations onto registered Harness runs."""

import json
import math
import re
from statistics import median

from .contracts import parse_aware_iso_instant


_OPERATIONS = {"bench_phase_start", "bench_phase_end"}
_PHASES = {"accuracy", "fallback", "benchmark", "profile"}
_ENDS = {"completed", "failed", "interrupted"}
_UUID = re.compile(r"[0-9a-f]{32}\Z")
_RUN_SLUG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,63}\Z")


def _is_id(value):
    return isinstance(value, str) and _UUID.fullmatch(value) is not None


def _phase_record(record):
    if not isinstance(record, dict) or record.get("schema") != "tilelang-harness/history@1":
        return None
    arguments = record.get("arguments")
    response = record.get("response")
    if not isinstance(arguments, dict) or not isinstance(response, dict):
        return None
    operation = arguments.get("operation")
    if not isinstance(operation, str) or operation not in _OPERATIONS:
        return None
    evaluation = response.get("evaluation_id")
    span = response.get("span_id")
    kind = response.get("evaluation_kind")
    phase = response.get("phase")
    case = response.get("case")
    start = response.get("started_at")
    if (response.get("operation") != operation or not _is_id(evaluation) or not _is_id(span)
            or kind not in ("bench", "freeze") or not isinstance(phase, str) or phase not in _PHASES
            or (case is not None and not isinstance(case, str)) or parse_aware_iso_instant(start) is None):
        raise ValueError("invalid bench phase identity or start")
    row = dict(evaluation_id=evaluation, evaluation_kind=kind, span_id=span, phase=phase,
               case_id=case, started_at=start, ended_at=None, duration_s=None, status="end_unknown",
               source="tilelang_bench")
    if operation == "bench_phase_end":
        end, duration, status = (response.get(k) for k in ("ended_at", "duration_s", "status"))
        if (parse_aware_iso_instant(end) is None or type(duration) not in (int, float)
                or duration < 0 or not math.isfinite(duration) or not isinstance(status, str) or status not in _ENDS):
            raise ValueError("invalid bench phase end")
        row.update(ended_at=end, duration_s=duration, status=status)
    return row


def _positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _paired_rows(cases):
    rows = {}
    for name, data in cases.items():
        if not isinstance(data, dict):
            continue
        base, measured = data.get("baseline_ms"), data.get("candidate_ms")
        if not all(isinstance(series, list) and series and all(map(_positive, series))
                   for series in (base, measured)):
            continue
        ratio = data.get("ratio")
        if len(base) == len(measured) and _positive(ratio) and math.isfinite(1 / ratio):
            rows[name] = [median(base), median(measured), 1 / ratio]
    return rows


def _collect_bench_result(record, run, candidates):
    if not isinstance(record, dict) or record.get("schema") != "tilelang-harness/history@1":
        return
    args = record.get("arguments")
    result = record.get("response")
    if not isinstance(args, dict) or args.get("operation") != "bench" or not isinstance(result, dict):
        return
    files, cases = result.get("candidate_files"), result.get("cases")
    if result.get("run") != run["run_id"] or not isinstance(files, dict) or not isinstance(cases, dict):
        return
    roles = set(run.get("produced_candidate_ids", []))
    roles.update((run.get("input_candidate_id"), run.get("evaluated_candidate_id")))
    for cid in roles:
        candidate = candidates.get(cid, {})
        digest = candidate.get("source_sha256")
        if digest and files.get(candidate.get("declared_source")) == digest:
            rows = _paired_rows(cases)
            if rows:
                candidate.setdefault("bench_results", []).append(dict(run=run["run_id"], cases=rows))


def _read_phases(path, run, candidates):
    spans, conflicts, invalid_count = {}, set(), 0
    with path.open("rb") as stream:
        for raw in stream:
            # The append-only writer may still be writing its last line.
            if not raw.endswith(b"\n"):
                break
            if not raw.strip():
                continue
            try:
                record = json.loads(raw)
                _collect_bench_result(record, run, candidates)
                row = _phase_record(record)
            except (ValueError, OverflowError, RecursionError):
                invalid_count += 1
                continue
            if row is None:
                continue
            key = row["evaluation_id"], row["span_id"]
            if key in conflicts:
                continue
            prev = spans.get(key)
            if prev is not None:
                fields = ("evaluation_kind", "phase", "case_id", "started_at")
                if (any(prev[field] != row[field] for field in fields)
                        or (prev["ended_at"] is not None and row["ended_at"] is not None and prev != row)):
                    conflicts.add(key)
                    del spans[key]
                    invalid_count += 1
                    continue
                if row["ended_at"] is None:
                    continue
            spans[key] = row
    return spans.values(), invalid_count


def add_tilelang_bench_phases(project_dir, execution_timeline, *, checked_at, candidates=None):
    """Attach local observations without modifying acceptance or receipt data."""
    warnings = []
    if project_dir.parent.name != ".tilelang-harness":
        return warnings
    for run in execution_timeline["runs"]:
        run_id = run["run_id"]
        if not isinstance(run_id, str) or ".." in run_id or not _RUN_SLUG.fullmatch(run_id):
            continue
        path = project_dir / "runs" / run_id / "history.jsonl"
        source_path = path.relative_to(project_dir.parent.parent).as_posix()
        try:
            if path.resolve() != path or not path.is_file():
                continue
            observations, invalid_count = _read_phases(path, run, candidates or {})
            if invalid_count:
                warnings.append(dict(kind="bench_phase_invalid", severity="warning", run_id=run_id,
                                     target=source_path, message=f"Skipped {invalid_count} invalid history records"))
        except (OSError, RuntimeError) as exc:
            warnings.append(dict(kind="bench_history_unavailable", severity="warning", run_id=run_id,
                                 target=source_path, message=f"Cannot read benchmark history ({type(exc).__name__})"))
            continue
        lo = parse_aware_iso_instant(run.get("admitted_at"))
        hi = parse_aware_iso_instant(checked_at if run.get("open") else run.get("ended_at"))
        for row in observations:
            start = parse_aware_iso_instant(row["started_at"])
            end = parse_aware_iso_instant(row["ended_at"]) if row["ended_at"] is not None else start
            duration = row["duration_s"]
            aligned = (lo is not None and hi is not None and lo <= start <= end <= hi
                       and (duration is None or abs(end - start - duration) < 1))
            run["phase_spans"].append(dict(row, aligned=aligned, source_path=source_path))
    return warnings
