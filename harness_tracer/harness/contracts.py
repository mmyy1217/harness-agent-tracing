"""Operator Harness artifact verification, schema validation, and receipt decoding.

Every helper here reads/verifies immutable upstream files or transforms decoded data
without mutating trace stores, locks, or sync watermarks.
"""

from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from ..store import sha256_file


SUPPORTED_SEARCH_SCHEMAS = {"operator-harness/search@1", "operator-harness/search@2"}
SUPPORTED_PROJECT_SCHEMA = "operator-harness/project@1"
PROJECT_STATE_DIRS = (".workspace", ".tilelang-harness")
BACKEND_METRICS = {"cpu": "cpu_wall_ms", "torch_npu": "mean_device_busy_union_ms"}
MAX_CODE_SNAPSHOT_BYTES = 512 * 1024

_META_START = "<!-- harness-metadata -->"
_META_END = "<!-- /harness-metadata -->"
_LEGACY_SECTIONS = (
    "实现与验证约定",
    "并行成员",
    "实现与验证接收判定",
    "Develop 退化判定",
    "结构化验证",
    "结构化验收",
    "结构化验证身份",
    "标杆移植约定",
    "标杆移植接收",
)


class HarnessContractError(ValueError):
    """Raised when an Operator Harness project fails schema, identity, or integrity checks."""


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise HarnessContractError(msg)


def _read_json(path: Path, label: str) -> Any:
    _require(not path.is_symlink(), f"{label} must not be a symlink: {path}")
    _require(path.is_file(), f"{label} not found: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HarnessContractError(f"Failed to parse {label} '{path}': {exc}") from exc


def parse_harness_markdown(text: str) -> Tuple[Dict[str, str], str]:
    """Parse bounded `<!-- harness-metadata -->` fields and return `(fields, prose_body)`."""
    if _META_START in text:
        _require(
            text.count(_META_START) == 1
            and text.count(_META_END) == 1
            and text.index(_META_END) > text.index(_META_START),
            "ambiguous harness-metadata header",
        )
        head_part, rest = text.split(_META_START, 1)
        meta_block, tail_part = rest.split(_META_END, 1)
        body = (head_part.strip() + "\n\n" + tail_part.strip()).strip()
        bounded = True
        scan_text = meta_block
    else:
        bounded = False
        scan_text = text
        body = text.strip()

    fields: Dict[str, str] = {}
    active = True
    fence: Optional[str] = None
    for line in scan_text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            marker = stripped[:3]
            fence = None if fence == marker else (marker if fence is None else fence)
            continue
        if fence:
            continue
        if not bounded and line.startswith("## "):
            active = any(line[3:].startswith(sec) for sec in _LEGACY_SECTIONS)
        if not active:
            continue
        m = re.fullmatch(r"- ([A-Za-z_][A-Za-z_0-9]*): (.*)", line)
        if m:
            key, val = m.groups()
            _require(key not in fields, f"duplicate metadata field: {key}")
            fields[key] = val.strip()
    return fields, body


def _resolve_workspace_root(project_dir: Path) -> Tuple[Path, Path]:
    """Validate `--project-dir` and derive `(resolved_project_dir, workspace_root)`."""
    raw = Path(project_dir).expanduser()
    _require(not raw.is_symlink(), f"project_dir must not be a symlink: {raw}")
    _require(raw.exists() and raw.is_dir(), f"project_dir must be an existing directory: {raw}")
    parent = raw.absolute().parent
    _require(
        parent.name in PROJECT_STATE_DIRS and not parent.is_symlink(),
        f"project_dir must reside directly under '.workspace/' or '.tilelang-harness/', got: {raw}",
    )
    resolved = raw.resolve()
    return resolved, resolved.parent.parent


def _safe_local_path(workspace_root: Path, project_dir: Path, rel_path: str) -> Path:
    _require(isinstance(rel_path, str) and bool(rel_path.strip()), "expected non-empty relative path")
    p = Path(rel_path)
    _require(not p.is_absolute(), f"expected workspace-relative path, got absolute: {rel_path}")
    resolved = (workspace_root / p).resolve()
    try:
        relative = resolved.relative_to(workspace_root)
    except ValueError as exc:
        raise HarnessContractError(f"path escapes workspace_root: {rel_path}") from exc
    if relative.parts and relative.parts[0] in PROJECT_STATE_DIRS:
        env_dir = project_dir.parent / "environments"
        in_project = resolved == project_dir or project_dir in resolved.parents
        in_env = resolved == env_dir or env_dir in resolved.parents
        _require(in_project or in_env, f"path belongs to another project: {rel_path}")
    return resolved


def _verify_ref(workspace_root: Path, project_dir: Path, ref: Any, label: str) -> Path:
    _require(
        isinstance(ref, dict) and isinstance(ref.get("path"), str) and isinstance(ref.get("sha256"), str),
        f"invalid artifact reference for {label}",
    )
    path = _safe_local_path(workspace_root, project_dir, ref["path"])
    raw_path = workspace_root / Path(ref["path"])
    _require(not raw_path.is_symlink(), f"{label} must not be a symlink: {ref['path']}")
    _require(path.is_file(), f"missing referenced file for {label}: {ref['path']}")
    actual = sha256_file(path)
    _require(actual == ref["sha256"], f"sha256 mismatch for {label} ({ref['path']})")
    return path


def _load_item_or_ref(workspace_root: Path, project_dir: Path, item: Any, label: str) -> Dict[str, Any]:
    if isinstance(item, dict) and set(item) == {"path", "sha256"}:
        path = _verify_ref(workspace_root, project_dir, item, label)
        obj = _read_json(path, label)
        _require(isinstance(obj, dict), f"expected JSON object in {label}")
        return obj
    _require(isinstance(item, dict), f"expected object or reference for {label}")
    return item


def _check_contract_version(
    fields: Dict[str, str],
    prefix: str,
    expected_version: int,
    legacy: bool,
    label: str,
) -> None:
    contract = fields.get("contract")
    if not contract:
        _require(legacy, f"{label} missing contract header (expected {prefix}@{expected_version})")
        return
    m = re.fullmatch(re.escape(prefix) + r"@(\d+)", contract)
    _require(m is not None, f"{label} has unsupported contract '{contract}'")
    ver = int(m.group(1))
    if ver == expected_version:
        return
    _require(
        legacy and 1 <= ver < expected_version,
        f"{label} has unsupported contract version '{contract}' (expected {prefix}@{expected_version})",
    )


def _check_doc_identity(
    fields: Dict[str, str],
    project_id: str,
    run_id: Optional[str],
    legacy: bool,
    label: str,
) -> None:
    doc_proj = fields.get("project_id")
    if doc_proj is not None and doc_proj != "":
        _require(
            doc_proj == project_id,
            f"{label} project_id ({doc_proj!r}) mismatches project ({project_id!r})",
        )
    elif not legacy:
        raise HarnessContractError(f"{label} missing project_id header")
    if run_id is not None:
        doc_run = fields.get("run_id")
        if doc_run is not None and doc_run != "":
            _require(
                doc_run == run_id,
                f"{label} run_id ({doc_run!r}) mismatches run ({run_id!r})",
            )
        elif not legacy:
            raise HarnessContractError(f"{label} missing run_id header")


def _extract_prose_summary(body: str, max_chars: int = 800) -> str:
    """Extract clean human-readable prose from a Harness Markdown document, skipping boilerplate placeholders."""
    lines: List[str] = []
    for raw in body.splitlines():
        s = raw.strip()
        if not s:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        if s.startswith("# ") and not lines:
            continue
        if "{{" in s and "}}" in s:
            continue
        lines.append(raw.rstrip())
    text = "\n".join(lines).strip()
    if len(text) > max_chars:
        text = text[: max_chars - 3].rstrip() + "..."
    return text


def _short_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _logical_code_path(rel_path: str, project_id: str) -> str:
    """Normalize run/candidate-scoped source paths so parent/child candidate diffs align cleanly."""
    norm = rel_path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    roots = "|".join(map(re.escape, PROJECT_STATE_DIRS))
    prefix_re = re.compile(
        rf"^(?:{roots})/{re.escape(project_id)}/(?:runs|candidates)/[^/]+/(.+)$"
    )
    m = prefix_re.match(norm)
    return m.group(1) if m else norm


def _extract_source_files(
    workspace_root: Path,
    project_dir: Path,
    source_path_str: Optional[str],
    expected_sha256: Optional[str] = None,
    require_sha256: bool = False,
    label: str = "candidate source",
) -> List[str]:
    """Return verified workspace-relative source file paths from a file or `artifact-index@1` manifest."""
    if not source_path_str or not isinstance(source_path_str, str):
        return []
    rel = source_path_str.strip()
    if not rel or rel.lower() in {"not_applicable", "none"}:
        return []
    resolved = _safe_local_path(workspace_root, project_dir, rel)
    raw_path = workspace_root / Path(rel)
    _require(not raw_path.is_symlink(), f"{label} must not be a symlink: {rel}")
    _require(resolved.is_file(), f"missing {label}: {rel}")

    exp = (expected_sha256 or "").strip()
    if exp and exp.lower() not in {"not_applicable", "none"}:
        actual = sha256_file(resolved)
        _require(actual == exp, f"sha256 mismatch for {label} ({rel})")
    elif require_sha256:
        raise HarnessContractError(f"missing source_sha256 for {label} ({rel})")

    if resolved.suffix == ".json":
        try:
            idx = json.loads(resolved.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            idx = None
        if isinstance(idx, dict) and idx.get("schema") == "operator-harness/artifact-index@1":
            files = idx.get("files")
            _require(isinstance(files, list), f"invalid artifact-index files list in {label} ({rel})")
            out: List[str] = []
            for entry in files:
                _verify_ref(workspace_root, project_dir, entry, f"{label} index entry")
                out.append(entry["path"])
            return out
    return [rel]


def _parse_iso_instant(ts_str: str, label: str) -> float:
    try:
        dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HarnessContractError(f"invalid ISO timestamp in {label}: {ts_str!r}") from exc
    return dt.timestamp()


def parse_aware_iso_instant(ts_str: Optional[str]) -> Optional[float]:
    """Parse an offset-aware ISO-8601 timestamp into UTC epoch seconds, returning None if naive or invalid."""
    if not isinstance(ts_str, str):
        return None
    raw = ts_str.strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt.timestamp()


_PHASE_NAMES = {"setup", "cleanup", "prepare", "compile", "accuracy", "benchmark", "diagnostics", "transfer", "guard", "analysis", "edit", "report"}
_JIT_LOG = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\s+\[TileLang:tilelang\.jit\.kernel:INFO\].*?TileLang (begins|completes) to compile kernel `([^`]+)`")


def _phase_log(workspace_root, project_dir, proc_ref, process, identity):
    """Read only lines bound to the original process receipt. Legacy logs have no zone."""
    logs = process.get("logs")
    digest = logs.get("stdout.log") if isinstance(logs, dict) else None
    if not digest or not isinstance(proc_ref, dict) or not isinstance(proc_ref.get("path"), str):
        return []
    if any(process.get(k) != v for k, v in identity.items()):
        return []
    ref = {"path": str(Path(proc_ref["path"]).with_name("stdout.log")), "sha256": digest}
    path = _verify_ref(workspace_root, project_dir, ref, "phase timing stdout")
    return _read_phase_lines(path, identity)


def _read_phase_lines(path, identity):
    rows, legacy, pending = [], [], {}
    starts = {}
    compile_gap = None
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if line.startswith("HARNESS_PHASE_START_V1 "):
                try:
                    row = json.loads(line.split(" ", 1)[1])
                    if (isinstance(row, dict) and all(row.get(k) == v for k, v in identity.items())
                            and type(row.get("span_id")) is int and row.get("phase") in _PHASE_NAMES
                            and parse_aware_iso_instant(row.get("started_at")) is not None):
                        starts[row["span_id"]] = dict(phase=row["phase"], case_id=row.get("case_id"),
                            started_at=row["started_at"], ended_at=None, duration_s=None,
                            status="end_unknown", source="worker")
                except (ValueError, TypeError):
                    pass
            elif line.startswith("HARNESS_COMPILE_OBSERVATION_V1 "):
                try:
                    record = json.loads(line.split(" ", 1)[1])
                    if (isinstance(record, dict) and all(record.get(k) == v for k, v in identity.items())
                            and record.get("reason") in ("no_jit_boundary", "info_disabled")):
                        compile_gap = record["reason"]
                except ValueError:
                    pass
            elif line.startswith("HARNESS_PHASE_V1 "):
                try:
                    row = json.loads(line[len("HARNESS_PHASE_V1 "):])
                    if not isinstance(row, dict) or any(row.get(k) != v for k, v in identity.items()):
                        continue
                    phase = row.get("phase")
                    seconds = row.get("duration_s")
                    if phase not in _PHASE_NAMES or type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
                        continue
                    if row.get("status") not in ("completed", "interrupted"):
                        continue
                    start = parse_aware_iso_instant(row.get("started_at"))
                    end = parse_aware_iso_instant(row.get("ended_at"))
                    paired = start is not None and end is not None and abs(end - start - seconds) < 1 and end >= start
                    if type(row.get("span_id")) is int:
                        starts.pop(row["span_id"], None)
                    rows.append({"phase": phase, "duration_s": seconds, "status": row["status"],
                                 "case_id": row.get("case_id") if isinstance(row.get("case_id"), str) else None,
                                 "started_at": row.get("started_at") if paired else None,
                                 "ended_at": row.get("ended_at") if paired else None, "source": "worker"})
                except (TypeError, ValueError):
                    continue
            else:
                match = _JIT_LOG.match(line)
                if match:
                    stamp, action, kernel = match.groups()
                    try:
                        instant = datetime.fromisoformat(stamp)
                    except ValueError:
                        continue
                    if action == "begins":
                        # Concurrent same-name compiles in a legacy log are ambiguous.
                        depth, _ = pending.get(kernel, (0, None))
                        pending[kernel] = depth + 1, (instant if depth == 0 else None)
                    else:
                        depth, start = pending.pop(kernel, (0, None))
                        if depth > 1:
                            pending[kernel] = depth - 1, None
                        if start is not None and instant >= start:
                            legacy.append({"phase": "compile", "case_id": None, "source": "jit_log_seconds",
                                           "log_window": [kernel, start.isoformat(), instant.isoformat()],
                                           "duration_s": (instant - start).total_seconds(), "status": "completed",
                                           "started_at": None, "ended_at": None})
    rows.extend(starts.values())
    if compile_gap and not legacy and not any(r["phase"] == "compile" for r in rows):
        rows.append(dict(phase="compile", status="unobserved", reason=compile_gap, duration_s=None,
                         case_id=None, started_at=None, ended_at=None, source="worker"))
    return rows if any(r["phase"] == "compile" for r in rows) else rows + legacy


def decode_execution_receipts(
    workspace_root: Path,
    project_dir: Path,
    receipts: List[Any],
    *,
    project_id: Optional[str] = None,
    run_id: Optional[str] = None,
    candidate_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Decode execution, process, and optional device receipts once with strict integrity checks.

    Preserves strict `HarnessContractError` failures for invalid/tampered execution or process
    receipts while capturing non-fatal device-receipt attestation anomalies for display.
    """
    decoded: List[Dict[str, Any]] = []
    for item in receipts:
        rec = _load_item_or_ref(workspace_root, project_dir, item, "execution-receipt")
        _require(
            rec.get("schema") == "operator-harness/execution-receipt@1",
            f"unsupported execution-receipt schema: {rec.get('schema')!r}",
        )
        req_id = str(rec.get("request_id") or "")
        rec_proj = rec.get("project_id")
        rec_run = rec.get("run_id")
        rec_cand = rec.get("candidate_id")
        rec_identity_ok = (
            rec.get("schema") == "operator-harness/execution-receipt@1"
            and isinstance(rec_proj, str) and bool(rec_proj)
            and isinstance(rec_run, str) and bool(rec_run)
            and isinstance(rec_cand, str) and bool(rec_cand)
            and (project_id is None or rec_proj == project_id)
            and (run_id is None or rec_run == run_id)
            and (candidate_id is None or rec_cand == candidate_id)
            and bool(req_id)
        )

        # Decode strict process-receipt@1 timing when present
        elapsed_seconds: Optional[float] = None
        elapsed_source: Optional[str] = None
        started_at: Optional[str] = None
        ended_at: Optional[str] = None
        start_epoch: Optional[float] = None
        end_epoch: Optional[float] = None
        has_paired = False
        phase_spans = []
        phase_error = None
        proc_ref = rec.get("process")
        if proc_ref is not None:
            proc = _load_item_or_ref(workspace_root, project_dir, proc_ref, "process-receipt")
            _require(
                proc.get("schema") == "operator-harness/process-receipt@1",
                f"unsupported process-receipt schema: {proc.get('schema')!r}",
            )
            if project_id and proc.get("project_id") is not None:
                _require(
                    proc.get("project_id") == project_id,
                    f"process-receipt project_id ({proc.get('project_id')!r}) mismatches project ({project_id!r})",
                )
            if run_id and proc.get("run_id") is not None:
                _require(
                    proc.get("run_id") == run_id,
                    f"process-receipt run_id ({proc.get('run_id')!r}) mismatches run ({run_id!r})",
                )
            s_ep: Optional[float] = None
            s_raw: Optional[str] = None
            e_ep: Optional[float] = None
            e_raw: Optional[str] = None
            if isinstance(proc.get("started_at"), str) and proc["started_at"].strip():
                s_raw = proc["started_at"].strip()
                s_ep = _parse_iso_instant(s_raw, "process-receipt started_at")
            if isinstance(proc.get("ended_at"), str) and proc["ended_at"].strip():
                e_raw = proc["ended_at"].strip()
                e_ep = _parse_iso_instant(e_raw, "process-receipt ended_at")
            has_paired = s_ep is not None and e_ep is not None and e_ep >= s_ep
            if has_paired:
                started_at = s_raw
                ended_at = e_raw
                start_epoch = s_ep
                end_epoch = e_ep
            el = proc.get("elapsed_seconds")
            if isinstance(el, (int, float)) and not isinstance(el, bool) and math.isfinite(el) and el >= 0:
                elapsed_seconds = float(el)
                elapsed_source = "process_elapsed"
            elif has_paired and s_ep is not None and e_ep is not None:
                elapsed_seconds = e_ep - s_ep
                elapsed_source = "paired_endpoints"

            if rec_identity_ok:
                try:
                    phase_spans = _phase_log(workspace_root, project_dir, proc_ref, proc,
                                            dict(project_id=rec_proj, run_id=rec_run, request_id=req_id))
                except (HarnessContractError, OSError, ValueError) as exc:
                    phase_error = str(exc)

        # Decode optional device-receipt@1 attestation without crashing on unreadable device receipts
        dev_ref = rec.get("device_receipt")
        dev_info: Optional[Dict[str, Any]] = None
        if isinstance(dev_ref, dict):
            try:
                dev_obj = _load_item_or_ref(workspace_root, project_dir, dev_ref, "device receipt")
                if isinstance(dev_obj, dict):
                    dev_id_ok = (
                        rec_identity_ok
                        and rec.get("valid") is True
                        and dev_obj.get("schema") == "operator-harness/device-receipt@1"
                        and dev_obj.get("project_id") == rec_proj
                        and dev_obj.get("run_id") == rec_run
                        and dev_obj.get("candidate_id") == rec_cand
                        and (project_id is None or dev_obj.get("project_id") == project_id)
                        and (run_id is None or dev_obj.get("run_id") == run_id)
                        and (candidate_id is None or dev_obj.get("candidate_id") == candidate_id)
                        and dev_obj.get("request_id") == req_id
                    )
                    raw_conflicts = dev_obj.get("conflicts")
                    conflicts_valid = isinstance(raw_conflicts, list)
                    exits_raw = dev_obj.get("exit_codes")
                    exits_ok = (
                        isinstance(exits_raw, dict)
                        and "guard" in exits_raw
                        and all(type(v) is int and v == 0 for v in exits_raw.values())
                    )
                    if not dev_id_ok:
                        dev_status = "identity_mismatch"
                    elif not conflicts_valid:
                        dev_status = "malformed_conflicts"
                    else:
                        dev_status = str(dev_obj.get("status") or "")
                    if dev_id_ok and isinstance(dev_obj.get("raw_files"), list) and not any(
                            r["source"] == "worker" and r["phase"] == "compile" and r["duration_s"] is not None for r in phase_spans):
                        # A guard may replay the worker's stdout. Only import additional, distinct JIT windows.
                        seen = {tuple(r["log_window"]) for r in phase_spans if "log_window" in r}
                        for raw in dev_obj["raw_files"]:
                            if not isinstance(raw, dict) or not isinstance(raw.get("path"), str):
                                continue
                            if not re.search(r"(?:^|[-/])guard\.log$", raw["path"]):
                                continue
                            try:
                                log_path = _verify_ref(workspace_root, project_dir, raw, "device guard timing log")
                                guard_rows = _read_phase_lines(log_path, dict(project_id=rec_proj, run_id=rec_run, request_id=req_id))
                            except (OSError, ValueError) as exc:
                                phase_error = str(exc)
                                continue
                            for row in guard_rows:
                                if "log_window" in row and tuple(row["log_window"]) not in seen:
                                    phase_spans.append(dict(row, scope="guard"))
                                    seen.add(tuple(row["log_window"]))
                    dev_info = {
                        "identity_ok": dev_id_ok,
                        "conflicts_valid": conflicts_valid,
                        "status": dev_status,
                        "conflicts_count": len(raw_conflicts) if conflicts_valid else None,
                        "exits_ok": exits_ok if (dev_id_ok and conflicts_valid) else False,
                        "resource_usage": (
                            dev_obj.get("resource_usage")
                            if (dev_id_ok and conflicts_valid and isinstance(dev_obj.get("resource_usage"), dict))
                            else None
                        ),
                    }
            except (HarnessContractError, OSError, ValueError):
                dev_info = {
                    "identity_ok": False,
                    "conflicts_valid": False,
                    "status": "unreadable",
                    "conflicts_count": None,
                    "exits_ok": False,
                    "resource_usage": None,
                }

        attestation = {
            "request_id": req_id,
            "backend": str(rec.get("backend") or ""),
            "status": str(rec.get("status") or ""),
            "valid": rec.get("valid") is True,
            "identity_ok": rec_identity_ok,
            "has_device_receipt": dev_info is not None,
            "device_identity_ok": dev_info["identity_ok"] if dev_info else None,
            "device_conflicts_valid": dev_info["conflicts_valid"] if dev_info else None,
            "device_status": dev_info["status"] if dev_info else None,
            "device_conflicts": dev_info["conflicts_count"] if dev_info else None,
            "device_exits_ok": dev_info["exits_ok"] if dev_info else None,
            "resource_usage": dev_info["resource_usage"] if dev_info else None,
        }
        clock_domain = (
            "paired"
            if has_paired
            else ("elapsed_only" if elapsed_seconds is not None else "untimed")
        )
        decoded.append(
            {
                "project_id": rec.get("project_id"),
                "run_id": rec.get("run_id"),
                "candidate_id": rec.get("candidate_id"),
                "request_id": req_id,
                "backend": str(rec.get("backend") or ""),
                "status": str(rec.get("status") or ""),
                "valid": rec.get("valid") is True,
                "identity_ok": rec_identity_ok,
                "elapsed_seconds": elapsed_seconds,
                "elapsed_source": elapsed_source,
                "started_at": started_at,
                "ended_at": ended_at,
                "start_epoch": start_epoch,
                "end_epoch": end_epoch,
                "has_paired_endpoints": has_paired,
                "clock_domain": clock_domain,
                "phase_spans": phase_spans,
                "phase_error": phase_error,
                "attestation": attestation,
            }
        )
    return decoded


def summarize_receipt_timing(
    decoded_receipts: List[Dict[str, Any]],
) -> Tuple[Optional[float], Optional[str], Optional[str]]:
    """Derive legacy `(total_elapsed_s, min_started_at, max_ended_at)` from decoded receipts."""
    total_elapsed = 0.0
    has_elapsed = False
    starts: List[Tuple[float, str]] = []
    ends: List[Tuple[float, str]] = []
    for rec in decoded_receipts:
        if rec.get("has_paired_endpoints") and rec.get("started_at") and rec.get("ended_at"):
            starts.append((float(rec["start_epoch"]), str(rec["started_at"])))
            ends.append((float(rec["end_epoch"]), str(rec["ended_at"])))
        el = rec.get("elapsed_seconds")
        if isinstance(el, (int, float)) and not isinstance(el, bool) and math.isfinite(el) and el >= 0:
            total_elapsed += float(el)
            has_elapsed = True
    if not has_elapsed:
        return None, None, None
    dur = round(total_elapsed, 4)
    started_at = min(starts, key=lambda x: x[0])[1] if starts else None
    ended_at = max(ends, key=lambda x: x[0])[1] if ends else None
    return dur, started_at, ended_at


def _detect_primary_metric_and_backend(
    workspace_root: Path,
    project_dir: Path,
    tree: Dict[str, Any],
) -> Tuple[Optional[str], Optional[str]]:
    """Inspect evaluation plans in `tree['runs']` to find canonical metric name and backend."""
    for run_id, run in (tree.get("runs") or {}).items():
        if not isinstance(run, dict):
            continue
        plan_ref = run.get("evaluation_plan")
        if plan_ref is None:
            continue
        plan_path = _verify_ref(workspace_root, project_dir, plan_ref, f"run {run_id} evaluation_plan")
        plan_data = _read_json(plan_path, f"run {run_id} evaluation_plan")
        _require(
            isinstance(plan_data, dict) and plan_data.get("schema") == "operator-harness/evaluation-plan@1",
            f"run {run_id} unsupported evaluation-plan schema: "
            f"{plan_data.get('schema') if isinstance(plan_data, dict) else type(plan_data).__name__!r}",
        )
        measurement = _measurement_contract(plan_data, run.get("backend_spec"))
        if measurement is not None:
            return measurement["metric"], measurement["backend"]
    return None, None


def _measurement_contract(plan_data: Dict[str, Any], backend_spec: Any = None) -> Optional[Dict[str, Any]]:
    """Read the frozen backend, metric and receipt policy with legacy-plan defaults."""
    execution = plan_data.get("execution")
    if backend_spec is not None:
        _require(
            isinstance(backend_spec, dict) and set(backend_spec) == {"name", "metric", "requires_device_receipt"},
            "invalid frozen backend spec",
        )
        backend, metric, policy = (backend_spec[k] for k in ("name", "metric", "requires_device_receipt"))
        _require(
            isinstance(execution, dict)
            and isinstance(backend, str) and bool(backend.strip()) and execution.get("backend") == backend
            and isinstance(metric, str) and bool(metric.strip()) and execution.get("metric", metric) == metric
            and type(policy) is bool and execution.get("requires_device_receipt", policy) is policy,
            "frozen backend, metric or receipt policy mismatches evaluation plan",
        )
        return {"backend": backend, "metric": metric, "requires_device_receipt": policy}
    if not isinstance(execution, dict):
        return None
    backend = execution.get("backend")
    if not isinstance(backend, str) or not backend.strip():
        return None
    metric = execution.get("metric") or BACKEND_METRICS.get(backend)
    if not isinstance(metric, str) or not metric.strip():
        return None
    measurement = {"backend": backend, "metric": metric}
    if "requires_device_receipt" in execution:
        policy = execution["requires_device_receipt"]
        _require(type(policy) is bool, "invalid evaluation-plan receipt policy")
        measurement["requires_device_receipt"] = policy
    return measurement


def _comparison_digest(plan_data: Dict[str, Any], measurement: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Mirror the upstream comparison hash for the supplied measurement contract."""
    if not isinstance(plan_data, dict):
        return None
    cases = plan_data.get("cases")
    perf_kind = plan_data.get("performance_kind")
    statistic = plan_data.get("statistic")
    if not (isinstance(cases, list) and isinstance(perf_kind, str) and perf_kind and isinstance(statistic, str) and statistic):
        return None
    inputs_raw = plan_data.get("inputs")
    inputs_digests: Dict[str, str] = {}
    if isinstance(inputs_raw, dict):
        for k, ref in inputs_raw.items():
            if isinstance(ref, dict) and isinstance(ref.get("sha256"), str):
                inputs_digests[str(k)] = ref["sha256"]
    comparison = {
        "cases": cases,
        "performance_kind": perf_kind,
        "statistic": statistic,
        "inputs": inputs_digests,
    }
    if measurement is not None:
        comparison["measurement"] = measurement
    return hashlib.sha256(json.dumps(comparison, sort_keys=True).encode("utf-8")).hexdigest()


def _strip_volatile_timestamps(obj: Any) -> Any:
    """Remove check/sync wall-clock timestamps when computing idempotent content digests."""
    if isinstance(obj, dict):
        return {
            k: _strip_volatile_timestamps(v)
            for k, v in obj.items()
            if k not in {"synced_at", "checked_at", "verified_at"}
        }
    if isinstance(obj, list):
        return [_strip_volatile_timestamps(v) for v in obj]
    return obj


def _norm_ws_rel(path_str: str) -> str:
    norm = str(path_str or "").strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _resolve_evidence_candidates(
    evidence_sources: List[str],
    verified_cand_evidence_paths: Dict[str, str],
) -> List[str]:
    """Return candidate IDs ONLY when explicit evidence paths match verified candidate/output paths."""
    found: List[str] = []
    seen: Set[str] = set()
    for raw_src in evidence_sources:
        norm = _norm_ws_rel(raw_src)
        if not norm:
            continue
        matched_cand = verified_cand_evidence_paths.get(norm)
        if matched_cand and matched_cand not in seen:
            seen.add(matched_cand)
            found.append(matched_cand)
    return found


def _index_cooled_directory(
    workspace_root: Path,
    parent: Path,
    cache: Dict[Path, Tuple[Dict[str, List[Dict[str, Any]]], List[Dict[str, Any]]]],
) -> Tuple[Dict[str, List[Dict[str, Any]]], List[Dict[str, Any]]]:
    """Scan a cooled collection directory at most once per sync: return `(successors_by_sha, notices)`."""
    resolved_parent = parent.resolve()
    cached = cache.get(resolved_parent)
    if cached is not None:
        return cached
    successors: Dict[str, List[Dict[str, Any]]] = {}
    notices: List[Dict[str, Any]] = []
    if parent.is_dir():
        ws_resolved = workspace_root.resolve()
        for sibling in sorted(parent.glob("*.json")):
            if sibling.is_symlink():
                continue
            try:
                rel_sib = sibling.resolve().relative_to(ws_resolved).as_posix()
            except ValueError:
                rel_sib = sibling.name
            try:
                item = json.loads(sibling.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                notices.append({"artifact": rel_sib, "reason": str(exc)})
                continue
            if not isinstance(item, dict):
                notices.append({"artifact": rel_sib, "reason": "expected a JSON object"})
                continue
            if item.get("schema") != "operator-harness/cooled@1":
                continue
            status = item.get("status")
            if status not in ("active", "needs_revalidation", "superseded"):
                continue
            sup_sha = item.get("supersedes_sha256")
            if isinstance(sup_sha, str) and sup_sha:
                successors.setdefault(sup_sha, []).append(
                    {
                        "path": rel_sib,
                        "version": str(item.get("version") or ""),
                        "status": str(status),
                        "reason": str(item.get("reason") or ""),
                    }
                )
    result = (successors, notices)
    cache[resolved_parent] = result
    return result


def load_job_observations(
    workspace_root: Path,
    project_dir: Path,
    project_id: str,
    tree: Dict[str, Any],
    checked_at: str,
) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    """Load and verify optional `job-observation@1` files referenced by `tree.control.jobs`.

    Historical observation corruption or missing files never fail sync; anomalies are
    returned as non-fatal warnings and omitted from verified diagnostic summaries.
    """
    ctrl = tree.get("control")
    if not isinstance(ctrl, dict):
        return {}, []
    jobs = ctrl.get("jobs")
    if not isinstance(jobs, dict):
        return {}, []
    reservations = ctrl.get("reservations") if isinstance(ctrl.get("reservations"), dict) else {}

    verified: Dict[str, Dict[str, Any]] = {}
    warnings: List[Dict[str, Any]] = []
    for job_id in sorted(jobs.keys()):
        jinfo = jobs.get(job_id)
        if not isinstance(jinfo, dict):
            continue
        ev_ref = jinfo.get("evidence")
        if not isinstance(ev_ref, dict):
            continue
        ev_path_str = str(ev_ref.get("path") or "")
        res_id = str(jinfo.get("reservation_id") or "")
        linked_res = reservations.get(res_id) if (res_id and isinstance(reservations.get(res_id), dict)) else {}
        expected_run = str(jinfo.get("run_id") or linked_res.get("run_id") or "")
        expected_status = str(jinfo.get("status") or "")
        try:
            _require(bool(expected_run), f"control job {job_id} has no resolvable run_id ownership")
            obs_path = _verify_ref(workspace_root, project_dir, ev_ref, f"control job {job_id} observation")
            obs_data = _read_json(obs_path, f"control job {job_id} observation")
            _require(isinstance(obs_data, dict), f"control job {job_id} observation must be a JSON object")
            _require(
                obs_data.get("schema") == "operator-harness/job-observation@1",
                f"control job {job_id} unsupported observation schema: {obs_data.get('schema')!r}",
            )
            _require(
                obs_data.get("project_id") == project_id,
                f"control job {job_id} observation project_id mismatch",
            )
            _require(
                obs_data.get("run_id") == expected_run,
                f"control job {job_id} observation run_id mismatch",
            )
            _require(
                obs_data.get("request_id") == job_id,
                f"control job {job_id} observation request_id mismatch",
            )
            if expected_status:
                _require(
                    obs_data.get("status") == expected_status,
                    f"control job {job_id} observation status mismatch",
                )
        except (HarnessContractError, OSError, ValueError) as exc:
            kind = "job_observation_missing" if "missing referenced file" in str(exc) else "job_observation_invalid"
            warnings.append(
                {
                    "severity": "warning",
                    "kind": kind,
                    "target": ev_path_str or f"job:{job_id}",
                    "job_id": job_id,
                    "run_id": expected_run or None,
                    "message": f"控制作业 {job_id} 观测文件校验异常（时间线仍保留账本时间戳）: {exc}",
                    "checked_at": checked_at,
                }
            )
            continue

        def _opt_bool(val: Any) -> Optional[bool]:
            return val if isinstance(val, bool) else None

        def _opt_int(val: Any) -> Optional[int]:
            return val if (isinstance(val, int) and not isinstance(val, bool)) else None

        excerpt = ""
        env_log = obs_data.get("environment_log")
        if isinstance(env_log, str) and env_log.strip():
            first_line = next((ln.strip() for ln in env_log.splitlines() if ln.strip()), "")
            excerpt = first_line[:180]
        elif isinstance(obs_data.get("source"), str) and obs_data["source"].strip():
            excerpt = obs_data["source"].strip()[:180]

        verified_entry: Dict[str, Any] = {
            "path": ev_path_str,
            "observed_at": obs_data.get("observed_at") if isinstance(obs_data.get("observed_at"), str) else None,
            "device_guard_started": _opt_bool(obs_data.get("device_guard_started")),
            "device_worker_started": _opt_bool(obs_data.get("device_worker_started")),
            "guard_exit": _opt_int(obs_data.get("guard_exit")),
            "supervisor_exit": _opt_int(obs_data.get("supervisor_exit")),
            "query_exit": _opt_int(obs_data.get("query_exit")),
            "diagnostic_excerpt": excerpt,
            "purpose": obs_data["purpose"].strip()[:200] if isinstance(obs_data.get("purpose"), str) else None,
        }
        if isinstance(obs_data.get("conflicts"), list):
            verified_entry["conflicts_count"] = len(obs_data["conflicts"])
        proc_ref = obs_data.get("process_receipt")
        if proc_ref:
            try:
                proc = _load_item_or_ref(workspace_root, project_dir, proc_ref, "job process receipt")
                if proc.get("schema") == "operator-harness/process-receipt@1":
                    verified_entry["phase_spans"] = _phase_log(
                        workspace_root, project_dir, proc_ref, proc,
                        dict(project_id=project_id, run_id=expected_run, request_id=job_id))
            except (HarnessContractError, OSError, ValueError) as exc:
                verified_entry["phase_error"] = str(exc)
        verified[job_id] = verified_entry
    return verified, warnings


def _load_strategy_plan(
    workspace_root: Path,
    resolved_project_dir: Path,
    project_id: str,
    node_id: str,
    plan_ref: Any,
    prev_plan: Optional[Dict[str, Any]],
    checked_at: str,
    warnings_out: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    if not isinstance(plan_ref, dict):
        return None
    p_path_str = str(plan_ref.get("path") or "")
    p_sha = str(plan_ref.get("sha256") or "")
    try:
        plan_path = _verify_ref(workspace_root, resolved_project_dir, plan_ref, f"node {node_id} plan")
        plan_data = _read_json(plan_path, f"node {node_id} plan")
        _require(
            isinstance(plan_data, dict) and plan_data.get("schema") == "operator-harness/search-plan@1",
            f"node {node_id} unsupported search-plan schema",
        )
        if plan_data.get("project_id") is not None:
            _require(
                plan_data.get("project_id") == project_id,
                f"node {node_id} search-plan project_id mismatch",
            )
    except (HarnessContractError, OSError, ValueError) as exc:
        if prev_plan is not None and prev_plan.get("path") == p_path_str and prev_plan.get("sha256") == p_sha:
            drift_kind = "missing" if "missing referenced file" in str(exc) else "drifted"
            preserved = dict(prev_plan)
            preserved["has_verified_content"] = True
            preserved["verified"] = False
            preserved["drift_status"] = drift_kind
            preserved["drift_error"] = str(exc)
            preserved["checked_at"] = checked_at
            warnings_out.append(
                {
                    "severity": "warning",
                    "kind": f"plan_{drift_kind}",
                    "target": p_path_str,
                    "search_node_id": node_id,
                    "message": f"策略 {node_id} 机制计划文件发生漂移（保留上次已验证内容）: {exc}",
                    "checked_at": checked_at,
                }
            )
            return preserved
        raise
    new_ev_paths: List[str] = []
    for item in plan_data.get("new_evidence") or []:
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            new_ev_paths.append(item["path"])
        elif isinstance(item, str):
            new_ev_paths.append(item)
    return {
        "path": p_path_str,
        "sha256": p_sha,
        "mechanism_id": str(plan_data.get("mechanism_id") or ""),
        "expected": str(plan_data.get("expected") or ""),
        "falsifier": str(plan_data.get("falsifier") or ""),
        "keep": str(plan_data.get("keep") or ""),
        "discard": str(plan_data.get("discard") or ""),
        "simplification": str(plan_data.get("simplification") or ""),
        "prior_nodes": [str(x) for x in (plan_data.get("prior_nodes") or []) if isinstance(x, str)],
        "changed_conditions": str(plan_data.get("changed_conditions") or ""),
        "new_evidence": new_ev_paths,
        "has_verified_content": True,
        "verified": True,
        "drift_status": "ok",
        "drift_error": None,
        "verified_at": checked_at,
        "checked_at": checked_at,
    }
