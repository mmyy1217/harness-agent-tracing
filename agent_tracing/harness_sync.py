"""Idempotent adapter syncing an Operator Harness project (`.workspace/<project>`) into a white-box trace.

Supports upstream contracts from `tile-ai/tilelang-mlir-ascend` (`harness` branch):
- `operator-harness/project@1` (`project.json`)
- `operator-harness/search@1` & `operator-harness/search@2` (`search/tree.json`)
- `operator-harness/node-task@4`, `operator-harness/node-result@4`, `operator-harness/candidate@2`
  (plus legacy `@1`–`@3` when explicitly marked `legacy: true` on a run)
- `operator-harness/evaluation-plan@1`, `validation@1`, `accuracy@1`, `performance@1`, `process-receipt@1`

Key invariants:
- Explicit `--project-dir` required; never guesses across parallel worktrees.
- Reads facts from `search/tree.json` and verified artifacts — never treats `STATE.md` as source of truth.
- Keeps candidate revisions (Attempts) separate from execution runs (items/results).
- Never fabricates timestamps or phase durations when upstream receipts lack real timing.
- Preserves Harness coordinator promotion (`promoted_attempt_id` + reason) distinctly from both
  tracing's fastest primary-metric candidate (`best_attempt_id`) and explicit delivery selection
  (`selected_attempt_id`).
- Strictly idempotent via stable upstream-derived `event_id`s: repeat sync with no upstream change
  appends 0 events.
"""

from contextlib import contextmanager
from datetime import datetime
try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX (e.g. Windows)
    fcntl = None  # type: ignore[assignment]
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import threading
from typing import Any, Dict, List, Optional, Set, Tuple

from .checker import load_render_state, record_render_state
from .graph import build_dag
from .renderer import VIEWER_ASSETS_SIG, render_html, write_html_atomic
from .store import TraceStore, atomic_write_json, sha256_file, utc_now


SYNC_STATE_FILE = "harness_sync_state.json"
SUPPORTED_SEARCH_SCHEMAS = {"operator-harness/search@1", "operator-harness/search@2"}
SUPPORTED_PROJECT_SCHEMA = "operator-harness/project@1"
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
    resolved = raw.resolve()
    parent = resolved.parent
    _require(
        parent.name == ".workspace" and not parent.is_symlink(),
        f"project_dir must reside directly under '.workspace/<project_id>', got: {resolved}",
    )
    workspace_root = parent.parent.resolve()
    return resolved, workspace_root


def find_harness_managed_trace_conflict(
    base_dir: Path,
    trace_id: str,
    *,
    workspace_root: Optional[Path] = None,
) -> Optional[Dict[str, str]]:
    """Return project metadata if `(base_dir, trace_id)` is reserved by an enabled Operator Harness project.

    Inspects enclosing/nearby `project.json` manifests (and sibling `.workspace/*/project.json`
    under enclosing roots of both `base_dir` and `workspace_root`) without raising on unrelated
    or malformed manifests.
    """
    resolved_base = Path(base_dir).expanduser().resolve()
    target_tid = str(trace_id or "").strip()
    if not target_tid:
        return None

    candidate_manifests: List[Path] = []
    seen_manifests: Set[Path] = set()

    def _add_manifest(p: Path) -> None:
        try:
            if not p.exists() or p.is_symlink() or not p.is_file():
                return
            rp = p.resolve()
        except OSError:
            return
        if rp not in seen_manifests:
            seen_manifests.add(rp)
            candidate_manifests.append(rp)

    scan_roots: List[Path] = [resolved_base]
    if workspace_root is not None:
        try:
            ws_resolved = Path(workspace_root).expanduser().resolve()
            if ws_resolved != resolved_base:
                scan_roots.append(ws_resolved)
        except (OSError, RuntimeError):
            pass

    visited_dirs: Set[Path] = set()
    for start_dir in scan_roots:
        cur = start_dir
        while True:
            if cur in visited_dirs:
                break
            visited_dirs.add(cur)
            _add_manifest(cur / "project.json")
            ws_dir = cur / ".workspace"
            try:
                if ws_dir.exists() and not ws_dir.is_symlink() and ws_dir.is_dir():
                    for child in sorted(ws_dir.iterdir()):
                        if child.is_dir() and not child.is_symlink():
                            _add_manifest(child / "project.json")
            except OSError:
                pass
            if cur.parent == cur:
                break
            cur = cur.parent

    for pjson in candidate_manifests:
        try:
            data = json.loads(pjson.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict) or data.get("schema") != "operator-harness/project@1":
            continue
        tracing = data.get("tracing")
        if not isinstance(tracing, dict) or tracing.get("enabled") is not True:
            continue
        proj_dir = pjson.parent.resolve()
        proj_id = str(data.get("id") or proj_dir.name).strip()
        if not proj_id:
            continue
        configured_tid = str(tracing.get("trace_id") or f"harness-{proj_id}").strip()
        if configured_tid != target_tid:
            continue
        ws_root = proj_dir.parent.parent.resolve() if proj_dir.parent.name == ".workspace" else proj_dir
        raw_store_dir = tracing.get("store_dir")
        try:
            if isinstance(raw_store_dir, str) and raw_store_dir.strip():
                sd = Path(raw_store_dir.strip()).expanduser()
                configured_store = sd.resolve() if sd.is_absolute() else (ws_root / sd).resolve()
            else:
                configured_store = (proj_dir / "tracing").resolve()
        except (OSError, RuntimeError):
            continue
        if configured_store == resolved_base:
            return {
                "project_id": proj_id,
                "project_dir": str(proj_dir),
                "store_dir": str(configured_store),
                "trace_id": configured_tid,
            }
    return None


def get_harness_trace_binding(trace_store: TraceStore) -> Optional[Dict[str, str]]:
    """Return `{project_id, project_dir}` if `trace_store` is bound to an Operator Harness project.

    Recognizes both `meta.json["harness_source"]` and legacy sidecar `harness_sync_state.json`.
    Propagates read/parse errors when `meta.json` is unreadable or corrupt so callers never
    misclassify an unreadable Harness trace as manual.
    """
    if not trace_store.trace_id:
        return None
    meta_path = trace_store.meta_path
    if not meta_path.exists():
        return None
    try:
        meta = trace_store.load_meta()
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Failed to read trace metadata {meta_path}: {exc}") from exc
    if not isinstance(meta, dict):
        raise ValueError(f"Invalid trace metadata (expected JSON object): {meta_path}")
    hs = meta.get("harness_source")
    if isinstance(hs, dict):
        pdir = hs.get("project_dir")
        if isinstance(pdir, str) and pdir.strip():
            return {
                "project_id": str(hs.get("project_id") or Path(pdir.strip()).name),
                "project_dir": pdir.strip(),
            }
    sync_state = _read_sync_state(trace_store)
    if isinstance(sync_state, dict):
        pdir = sync_state.get("project_dir")
        if isinstance(pdir, str) and pdir.strip():
            return {
                "project_id": str(sync_state.get("project_id") or Path(pdir.strip()).name),
                "project_dir": pdir.strip(),
            }
    return None


def _safe_local_path(workspace_root: Path, project_dir: Path, rel_path: str) -> Path:
    _require(isinstance(rel_path, str) and bool(rel_path.strip()), "expected non-empty relative path")
    p = Path(rel_path)
    _require(not p.is_absolute(), f"expected workspace-relative path, got absolute: {rel_path}")
    resolved = (workspace_root / p).resolve()
    try:
        resolved.relative_to(workspace_root)
    except ValueError as exc:
        raise HarnessContractError(f"path escapes workspace_root: {rel_path}") from exc
    ws_dir = (workspace_root / ".workspace").resolve()
    env_dir = (ws_dir / "environments").resolve()
    if resolved == ws_dir or ws_dir in resolved.parents:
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
    prefix_re = re.compile(
        r"^\.workspace/" + re.escape(project_id) + r"/(?:runs|candidates)/[^/]+/(.+)$"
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


_SYNC_THREAD_LOCKS_GUARD = threading.Lock()
_SYNC_THREAD_LOCKS: Dict[str, threading.RLock] = {}


@contextmanager
def _sync_trace_lock(trace_dir: Path):
    """Serialize an entire sync (upstream read -> projection -> viewer & watermark write) per destination trace."""
    key = str(trace_dir.resolve())
    with _SYNC_THREAD_LOCKS_GUARD:
        tlock = _SYNC_THREAD_LOCKS.setdefault(key, threading.RLock())
    with tlock:
        trace_dir.mkdir(parents=True, exist_ok=True)
        if fcntl is None:
            yield
            return
        lock_path = trace_dir / ".sync.lock"
        with lock_path.open("a", encoding="utf-8") as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _extract_receipt_timing(
    workspace_root: Path,
    project_dir: Path,
    receipts: List[Any],
    project_id: Optional[str] = None,
    run_id: Optional[str] = None,
) -> Tuple[Optional[float], Optional[str], Optional[str]]:
    """Extract real execution duration and paired start/end timestamps from process receipts.

    Never fabricates timestamps or cross-receipt intervals from unpaired endpoints, compares
    multi-receipt endpoints as parsed instants, and surfaces schema/identity/integrity errors.
    """
    total_elapsed = 0.0
    has_elapsed = False
    starts: List[Tuple[float, str]] = []
    ends: List[Tuple[float, str]] = []
    for item in receipts:
        rec = _load_item_or_ref(workspace_root, project_dir, item, "execution-receipt")
        _require(
            rec.get("schema") == "operator-harness/execution-receipt@1",
            f"unsupported execution-receipt schema: {rec.get('schema')!r}",
        )
        proc_ref = rec.get("process")
        if proc_ref is None:
            continue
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
        has_pair = s_ep is not None and e_ep is not None and e_ep >= s_ep
        if has_pair and s_raw is not None and e_raw is not None:
            starts.append((s_ep, s_raw))
            ends.append((e_ep, e_raw))
        el = proc.get("elapsed_seconds")
        if isinstance(el, (int, float)) and not isinstance(el, bool) and math.isfinite(el) and el >= 0:
            total_elapsed += float(el)
            has_elapsed = True
        elif has_pair and s_ep is not None and e_ep is not None:
            total_elapsed += e_ep - s_ep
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
        ex = plan_data.get("execution") or {}
        backend = ex.get("backend")
        metric = ex.get("metric") or BACKEND_METRICS.get(backend)
        if isinstance(metric, str) and metric:
            return metric, (str(backend) if backend else None)
    return None, None


def _compute_comparison_identity(plan_data: Dict[str, Any]) -> Optional[str]:
    """Mirror upstream `evidence.comparison_identity(data)` for `@4` evaluation plans."""
    if not isinstance(plan_data, dict):
        return None
    cases = plan_data.get("cases")
    perf_kind = plan_data.get("performance_kind")
    statistic = plan_data.get("statistic")
    execution = plan_data.get("execution")
    if not (isinstance(cases, list) and isinstance(perf_kind, str) and perf_kind and isinstance(statistic, str) and statistic and isinstance(execution, dict)):
        return None
    backend = execution.get("backend")
    metric = execution.get("metric") or BACKEND_METRICS.get(backend)
    if not isinstance(backend, str) or not backend or not isinstance(metric, str) or not metric:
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
        "measurement": {"backend": backend, "metric": metric},
    }
    return hashlib.sha256(json.dumps(comparison, sort_keys=True).encode("utf-8")).hexdigest()


def _previous_comparison_identity(plan_data: Dict[str, Any]) -> Optional[str]:
    """Mirror upstream `evidence.previous_comparison_identity(data)` for historical `best` matching."""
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
    return hashlib.sha256(json.dumps(comparison, sort_keys=True).encode("utf-8")).hexdigest()


def _extract_receipt_attestations(
    workspace_root: Path,
    project_dir: Path,
    receipts: List[Any],
    *,
    project_id: str,
    run_id: str,
    candidate_id: str,
) -> List[Dict[str, Any]]:
    """Summarize execution & optional device receipts, verifying identity bindings before attestation."""
    summaries: List[Dict[str, Any]] = []
    for item in receipts:
        if not isinstance(item, dict):
            continue
        rec = item
        if set(item) == {"path", "sha256"}:
            try:
                rec = _load_item_or_ref(workspace_root, project_dir, item, "execution receipt")
            except (HarnessContractError, OSError, ValueError):
                continue
        if not isinstance(rec, dict):
            continue
        req_id = str(rec.get("request_id") or "")
        rec_identity_ok = (
            rec.get("schema") == "operator-harness/execution-receipt@1"
            and rec.get("project_id") == project_id
            and rec.get("run_id") == run_id
            and rec.get("candidate_id") == candidate_id
            and bool(req_id)
        )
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
                        and dev_obj.get("project_id") == project_id
                        and dev_obj.get("run_id") == run_id
                        and dev_obj.get("candidate_id") == candidate_id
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
        summaries.append(
            {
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
        )
    return summaries


def _read_sync_state(store: TraceStore) -> Optional[Dict[str, Any]]:
    path = store.trace_dir / SYNC_STATE_FILE
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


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
    """Return candidate IDs ONLY when explicit evidence paths match verified candidate/output paths.

    Never guesses a candidate from a strategy node or by broad run-directory prefix matching.
    """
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


def sync_harness_project(
    project_dir: Path,
    store: Optional[TraceStore] = None,
    trace_id: Optional[str] = None,
    render: bool = True,
) -> Dict[str, Any]:
    """Idempotently sync an Operator Harness project into a trace store and render its viewer."""
    resolved_project_dir, workspace_root = _resolve_workspace_root(project_dir)
    eff_trace_id = trace_id or f"harness-{resolved_project_dir.name}"
    if store is None:
        trace_store = TraceStore(
            base_dir=workspace_root / ".agent-tracing",
            trace_id=eff_trace_id,
            workspace_root=workspace_root,
        )
    else:
        trace_store = TraceStore(
            base_dir=store.base_dir,
            trace_id=eff_trace_id,
            workspace_root=workspace_root,
        )
    with _sync_trace_lock(trace_store.trace_dir):
        return _sync_harness_project_locked(
            resolved_project_dir=resolved_project_dir,
            workspace_root=workspace_root,
            trace_store=trace_store,
            eff_trace_id=eff_trace_id,
            render=render,
        )


def _sync_harness_project_locked(
    resolved_project_dir: Path,
    workspace_root: Path,
    trace_store: TraceStore,
    eff_trace_id: str,
    render: bool = True,
) -> Dict[str, Any]:
    project_meta = _read_json(resolved_project_dir / "project.json", "project.json")
    _require(isinstance(project_meta, dict), "project.json must be a JSON object")
    _require(
        project_meta.get("schema") == SUPPORTED_PROJECT_SCHEMA,
        f"unsupported project schema: {project_meta.get('schema')!r}",
    )
    project_id = project_meta.get("id")
    _require(
        isinstance(project_id, str) and project_id == resolved_project_dir.name,
        f"project.json id ({project_id!r}) does not match directory name ({resolved_project_dir.name!r})",
    )

    tree_path = resolved_project_dir / "search" / "tree.json"
    tree = _read_json(tree_path, "search/tree.json")
    _require(isinstance(tree, dict), "search/tree.json must be a JSON object")
    tree_schema = tree.get("schema")
    _require(
        tree_schema in SUPPORTED_SEARCH_SCHEMAS,
        f"unsupported search tree schema: {tree_schema!r}",
    )
    _require(
        tree.get("project_id") == project_id,
        f"search/tree.json project_id ({tree.get('project_id')!r}) mismatches project.json ({project_id!r})",
    )

    upstream_events: List[Dict[str, Any]] = list(tree.get("events") or [])
    upstream_event_count = len(upstream_events)
    last_upstream_event_id: Optional[str] = None
    if upstream_events:
        last_op = upstream_events[-1].get("operation") if isinstance(upstream_events[-1], dict) else None
        if isinstance(last_op, dict) and isinstance(last_op.get("event_id"), str):
            last_upstream_event_id = last_op["event_id"]

    # Map upstream operation timestamps and chronological order without fabricating times.
    event_ts_by_op: Dict[Tuple[str, str], str] = {}
    cand_event_order: Dict[str, int] = {}
    run_event_order: Dict[str, int] = {}
    node_event_order: Dict[str, int] = {}
    select_reasons_by_node: Dict[str, List[Dict[str, Any]]] = {}
    node_status_reason: Dict[str, str] = {}
    promote_events: List[Tuple[str, Optional[str], Dict[str, Any]]] = []
    for ev_idx, up_ev in enumerate(upstream_events):
        if not isinstance(up_ev, dict):
            continue
        at_ts = up_ev.get("at") if isinstance(up_ev.get("at"), str) else None
        op = up_ev.get("operation")
        if not isinstance(op, dict):
            continue
        op_name = op.get("op")
        if isinstance(op_name, str) and at_ts:
            op_key = op.get("id") or op.get("run_id")
            if isinstance(op_key, str):
                event_ts_by_op[(op_name, op_key)] = at_ts
        if op_name == "add-node" and isinstance(op.get("id"), str):
            node_event_order.setdefault(op["id"], ev_idx)
        if op_name == "select" and isinstance(op.get("id"), str):
            select_reasons_by_node.setdefault(op["id"], []).append(
                {"at": at_ts, "reason": str(op.get("reason") or "")}
            )
        if op_name == "node-status" and isinstance(op.get("id"), str) and isinstance(op.get("reason"), str):
            node_status_reason[op["id"]] = op["reason"]
        if op_name == "candidate" and isinstance(op.get("id"), str):
            cand_event_order.setdefault(op["id"], ev_idx)
        if op_name in ("accept", "close-run"):
            rk = op.get("id") or op.get("run_id")
            if isinstance(rk, str):
                run_event_order[rk] = ev_idx
        if op_name == "promote-candidate":
            ev_id = str(op.get("event_id") or "")
            promote_events.append((ev_id, at_ts, op))

    detected_metric, backend = _detect_primary_metric_and_backend(workspace_root, resolved_project_dir, tree)
    primary_metric = detected_metric or "latency_ms"
    operator_name = str(tree.get("operator") or project_id)
    project_title = str(project_meta.get("title") or f"{operator_name} ({project_id})")
    target_label = f"Operator Harness ({backend})" if backend else "Operator Harness"

    prev_oh: Optional[Dict[str, Any]] = None
    prev_oh_sig: Optional[str] = None
    meta_updated = False
    if trace_store.meta_path.exists():
        existing_meta = trace_store.load_meta()
        if isinstance(existing_meta.get("operator_harness"), dict):
            prev_oh = existing_meta["operator_harness"]
        if isinstance(existing_meta.get("operator_harness_sig"), str):
            prev_oh_sig = existing_meta["operator_harness_sig"]
        binding = get_harness_trace_binding(trace_store)
        bound_dir = binding["project_dir"] if binding is not None else None
        _require(
            isinstance(bound_dir, str) and bool(bound_dir.strip()),
            f"trace '{eff_trace_id}' at {trace_store.base_dir} already exists as a manual/non-Harness trace "
            f"(dual-track collision; not bound to Operator Harness project '{resolved_project_dir}'). "
            f"Pass --trace to use a distinct Harness trace ID, or archive the manual trace first",
        )
        _require(
            Path(bound_dir).resolve() == resolved_project_dir,
            f"trace '{eff_trace_id}' is bound to Operator Harness project '{bound_dir}', "
            f"not '{resolved_project_dir}'; pass --trace to use a distinct trace ID",
        )
        with trace_store._lock():
            meta = trace_store.load_meta()
            meta_changed = False
            if meta.get("timing_mode") != "explicit_spans_only":
                meta["timing_mode"] = "explicit_spans_only"
                meta_changed = True
            if not isinstance(meta.get("harness_source"), dict):
                meta["harness_source"] = {
                    "project_id": project_id,
                    "project_dir": str(resolved_project_dir),
                    "workspace_root": str(workspace_root),
                }
                meta_changed = True
            if detected_metric is not None:
                need_metric_update = not meta.get("primary_metric_from_plan") and meta.get("primary_metric") != detected_metric
                need_target_update = bool(backend) and meta.get("target") == "Operator Harness"
                if need_metric_update:
                    meta["primary_metric"] = detected_metric
                    meta_updated = True
                    meta_changed = True
                if need_target_update:
                    meta["target"] = target_label
                    meta_updated = True
                    meta_changed = True
                if not meta.get("primary_metric_from_plan"):
                    meta["primary_metric_from_plan"] = True
                    meta_changed = True
            if meta_changed:
                atomic_write_json(trace_store.meta_path, meta)
    else:
        trace_store.init_trace(
            title=project_title,
            trace_id=eff_trace_id,
            operator=operator_name,
            target=target_label,
            primary_metric=primary_metric,
            lower_is_better=True,
            description=f"Synced from Operator Harness project '{project_id}' ({tree_schema}).",
            language="zh-CN",
            set_active=False,
        )
        with trace_store._lock():
            meta = trace_store.load_meta()
            meta["timing_mode"] = "explicit_spans_only"
            meta["harness_source"] = {
                "project_id": project_id,
                "project_dir": str(resolved_project_dir),
                "workspace_root": str(workspace_root),
            }
            if detected_metric is not None:
                meta["primary_metric_from_plan"] = True
            atomic_write_json(trace_store.meta_path, meta)

    existing_events = trace_store.load_events()
    manual_events = [
        ev for ev in existing_events
        if not str(ev.get("event_id") or "").startswith("oh:")
        and ev.get("type") != "usage_recorded"
    ]
    if manual_events:
        raise HarnessContractError(
            f"trace '{eff_trace_id}' contains {len(manual_events)} non-Harness manual event(s) "
            f"(first event_id={manual_events[0].get('event_id')!r}, type={manual_events[0].get('type')!r}); "
            f"refusing to mix manual events with Operator Harness sync. Pass --trace to use a clean Harness trace ID"
        )
    existing_ids: Set[str] = {str(e["event_id"]) for e in existing_events if e.get("event_id")}
    current_source_rev: Dict[str, str] = {}
    current_source_target: Dict[str, Optional[str]] = {}
    source_rev_counts: Dict[str, int] = {}
    for ev in existing_events:
        sk = ev.get("source_key")
        sr = ev.get("source_revision")
        if isinstance(sk, str) and sk and isinstance(sr, str) and sr:
            if current_source_rev.get(sk) != sr:
                source_rev_counts[sk] = source_rev_counts.get(sk, 0) + 1
            current_source_rev[sk] = sr
            if ev.get("attempt_id"):
                current_source_target[sk] = str(ev["attempt_id"])
    before_count = len(existing_events)

    nodes: Dict[str, Dict[str, Any]] = tree.get("nodes") or {}
    candidates: Dict[str, Dict[str, Any]] = tree.get("candidates") or {}
    runs: Dict[str, Dict[str, Any]] = tree.get("runs") or {}
    owner_actor = str(project_meta.get("owner") or "harness")

    # Identify candidates explicitly authorized as legacy via upstream `legacy: true` on the candidate or its producing run.
    legacy_authorized_cands: Set[str] = set()
    for cid, cinfo in candidates.items():
        if isinstance(cinfo, dict) and "legacy" in cinfo:
            _require(isinstance(cinfo["legacy"], bool), f"candidate {cid} legacy field must be a boolean")
            if cinfo["legacy"] is True:
                legacy_authorized_cands.add(cid)
    for rid, rinfo in runs.items():
        if isinstance(rinfo, dict) and rinfo.get("legacy") is True:
            vc = ((rinfo.get("acceptance") or {}).get("validation") or {}).get("candidate_id")
            if isinstance(vc, str) and vc:
                legacy_authorized_cands.add(vc)

    ordered_candidates = sorted(
        candidates.items(),
        key=lambda kv: (0, cand_event_order[kv[0]], kv[0]) if kv[0] in cand_event_order else (1, 0, kv[0]),
    )
    ordered_runs = sorted(
        runs.items(),
        key=lambda kv: (0, run_event_order[kv[0]], kv[0]) if kv[0] in run_event_order else (1, 0, kv[0]),
    )

    # Track candidates per search node in upstream candidate registration order (independent of JSON key sorting).
    cands_by_node: Dict[str, List[str]] = {}
    for cid, cinfo in ordered_candidates:
        nid = str(cinfo.get("search_node_id") or "")
        cands_by_node.setdefault(nid, []).append(cid)

    revised_cands: Set[str] = set()
    cand_manifest_sha: Dict[str, str] = {}
    verified_cand_evidence_paths: Dict[str, str] = {}
    cand_source_sha: Dict[str, str] = {}
    standalone_runs: List[Dict[str, Any]] = []
    standalone_runs_by_node: Dict[str, List[str]] = {}
    sync_checked_at = utc_now()
    knowledge_warnings: List[Dict[str, Any]] = []
    comparison_group_order: List[str] = []
    comparison_group_meta: Dict[str, Dict[str, Any]] = {}
    comparison_group_runs: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
    run_to_group_key: Dict[str, str] = {}
    run_to_target_cand: Dict[str, str] = {}

    with trace_store.batch():
        # 1. Sync registered candidates -> Attempts (distinct from execution runs!)
        for cand_id, cinfo in ordered_candidates:
            manifest_ref = cinfo.get("manifest")
            manifest_path = _verify_ref(workspace_root, resolved_project_dir, manifest_ref, f"candidate {cand_id}")
            cand_manifest_sha[cand_id] = str(manifest_ref["sha256"])
            verified_cand_evidence_paths[_norm_ws_rel(manifest_ref["path"])] = cand_id
            cand_fields, cand_body = parse_harness_markdown(manifest_path.read_text(encoding="utf-8"))
            is_legacy_cand = cand_id in legacy_authorized_cands
            _check_contract_version(cand_fields, "operator-harness/candidate", 2, is_legacy_cand, f"candidate {cand_id}")
            _check_doc_identity(cand_fields, project_id, None, is_legacy_cand, f"candidate {cand_id}")
            _require(
                cand_fields.get("candidate_id") == cand_id,
                f"candidate manifest candidate_id mismatch for {cand_id}",
            )
            if cand_fields.get("source_sha256") and str(cand_fields["source_sha256"]).lower() not in {"not_applicable", "none"}:
                cand_source_sha[cand_id] = str(cand_fields["source_sha256"]).strip()

            node_id = str(cinfo.get("search_node_id") or "")
            node_info = nodes.get(node_id) or {}
            node_hyp = str(node_info.get("hypothesis") or "").strip()
            node_scope = str(node_info.get("scope") or "").strip()
            idea_parts = [p for p in (node_hyp, f"范围: {node_scope}" if node_scope else "") if p]
            cand_idea = "\n".join(idea_parts)
            cand_title = node_hyp[:72] if node_hyp else f"{cand_id} ({node_id})"
            cand_ts = event_ts_by_op.get(("candidate", cand_id))
            cand_ts_unknown = cand_ts is None

            cand_ev_id = f"oh:cand:{cand_id}"
            if cand_ev_id not in existing_ids:
                trace_store.add_attempt(
                    title=cand_title,
                    hypothesis=cand_idea,
                    attempt_id=cand_id,
                    actor=owner_actor,
                    capture_git=False,
                    tags=[t for t in (node_id, node_info.get("mechanism_id")) if t],
                    ts=cand_ts,
                    event_id=cand_ev_id,
                    ts_unknown=cand_ts_unknown,
                )
                existing_ids.add(cand_ev_id)

            parent_cand = cinfo.get("parent_candidate")
            if isinstance(parent_cand, str) and parent_cand in candidates:
                edge_ev_id = f"oh:edge:code:{parent_cand}->{cand_id}"
                if edge_ev_id not in existing_ids:
                    trace_store.add_edge(
                        source=parent_cand,
                        target=cand_id,
                        edge_type="code_from",
                        reason=f"Derived from parent candidate {parent_cand}",
                        actor=owner_actor,
                        ts=cand_ts,
                        event_id=edge_ev_id,
                        ts_unknown=cand_ts_unknown,
                    )
                    existing_ids.add(edge_ev_id)

            parent_node = node_info.get("parent")
            if isinstance(parent_node, str) and parent_node in cands_by_node and cand_id in cand_event_order:
                cur_order = cand_event_order[cand_id]
                prior_node_cands = [
                    c
                    for c in cands_by_node[parent_node]
                    if c != cand_id and c in cand_event_order and cand_event_order[c] < cur_order
                ]
                if prior_node_cands:
                    ref_cand = max(prior_node_cands, key=lambda c: cand_event_order[c])
                    if ref_cand != parent_cand:
                        piv_ev_id = f"oh:edge:node:{cand_id}"
                        if piv_ev_id not in existing_ids:
                            edge_kind = "pivoted_from" if nodes.get(parent_node, {}).get("status") in {"parked", "closed"} else "motivated_by"
                            trace_store.add_edge(
                                source=ref_cand,
                                target=cand_id,
                                edge_type=edge_kind,
                                reason=node_hyp or f"Search node {node_id} branched from {parent_node}",
                                actor=owner_actor,
                                ts=cand_ts,
                                event_id=piv_ev_id,
                                ts_unknown=cand_ts_unknown,
                            )
                            existing_ids.add(piv_ev_id)

            # Candidate source snapshot + walkthrough detail -> Code Changes tab & auto parent-child Diff!
            # Track active manifest revision via `source_key` so A -> B -> A reverts cleanly and deleted files drop out.
            src_files = _extract_source_files(
                workspace_root,
                resolved_project_dir,
                cand_fields.get("source"),
                expected_sha256=cand_fields.get("source_sha256"),
                require_sha256=not is_legacy_cand,
                label=f"candidate {cand_id} source",
            )
            src_source_key = f"oh:cand-src:{cand_id}"
            declared_src_sha = (cand_fields.get("source_sha256") or "").strip()
            if declared_src_sha and declared_src_sha.lower() not in {"not_applicable", "none"}:
                src_content_sig = declared_src_sha
            else:
                src_content_sig = ",".join(
                    f"{p}:{sha256_file(_safe_local_path(workspace_root, resolved_project_dir, p))}"
                    for p in src_files
                )
            src_rev = _short_digest(f"{src_content_sig}:{manifest_ref['sha256']}")
            cur_src_active = current_source_rev.get(src_source_key)
            cur_src_base = cur_src_active.split("#", 1)[0] if cur_src_active else None
            if cur_src_base != src_rev:
                src_seq = source_rev_counts.get(src_source_key, 0) + 1
                active_src_rev = src_rev if f"oh:cand-src:{cand_id}:{src_rev}" not in existing_ids else f"{src_rev}#{src_seq}"
                source_rev_counts[src_source_key] = src_seq
                current_source_rev[src_source_key] = active_src_rev
                src_ev_id = f"oh:cand-src:{cand_id}:{active_src_rev}"
                arts = []
                for p in src_files:
                    art = trace_store.reference_artifact(
                        p, kind="code_snapshot", copy_if_small=True, max_copy_bytes=MAX_CODE_SNAPSHOT_BYTES
                    )
                    logical = _logical_code_path(p, project_id)
                    if logical != art.get("path"):
                        art["source_path"] = art.get("path")
                        art["path"] = logical
                    arts.append(art)
                arts.append(
                    trace_store.reference_artifact(
                        manifest_ref["path"], kind="candidate_manifest", copy_if_small=True
                    )
                )
                cand_prose = _extract_prose_summary(cand_body)
                trace_store.add_action(
                    primitive="write_kernel",
                    title=f"候选 {cand_id} 源码清单",
                    attempt_id=cand_id,
                    target=src_files[0] if src_files else manifest_ref["path"],
                    detail=cand_prose or node_hyp,
                    status="ok",
                    artifacts=arts,
                    actor=owner_actor,
                    ts=cand_ts,
                    event_id=src_ev_id,
                    ts_unknown=cand_ts_unknown,
                    source_key=src_source_key,
                    source_revision=active_src_rev,
                )
                existing_ids.add(src_ev_id)

        # 2. Sync execution runs in upstream acceptance/closure order (accepted validations, closed failures, analysis)
        for run_id, run in ordered_runs:
            raw_legacy = run.get("legacy", False)
            _require(isinstance(raw_legacy, bool), f"run {run_id} legacy field must be a boolean, got {raw_legacy!r}")
            is_legacy_run = raw_legacy is True
            task_ref = run.get("task")
            task_path = _verify_ref(workspace_root, resolved_project_dir, task_ref, f"run {run_id} task")
            task_fields, _ = parse_harness_markdown(task_path.read_text(encoding="utf-8"))
            _check_contract_version(task_fields, "operator-harness/node-task", 4, is_legacy_run, f"run {run_id} TASK")
            _check_doc_identity(task_fields, project_id, run_id, is_legacy_run, f"run {run_id} TASK")

            stage = str(run.get("stage") or task_fields.get("node") or "develop")
            operation = str(task_fields.get("operation") or "")
            run_node_id = str(run.get("search_node_id") or task_fields.get("search_node_id") or "")
            raw_in_cand = run.get("candidate_id")
            if raw_in_cand is not None and str(raw_in_cand).strip() != "":
                _require(
                    raw_in_cand in candidates,
                    f"run {run_id} references unknown input candidate_id: {raw_in_cand!r}",
                )
                input_cand_id: Optional[str] = str(raw_in_cand)
            else:
                input_cand_id = None

            # Closed / rejected / abandoned / superseded run — record administrative closure as evidence
            # so abandoned or superseded runs do not fabricate compile counts or mark candidates failed.
            closure = run.get("closure")
            if isinstance(closure, dict):
                verified_cl_refs: List[Dict[str, Any]] = []
                for ref_key in ("checkpoint", "evidence"):
                    ref_obj = closure.get(ref_key)
                    if ref_obj is not None:
                        _verify_ref(workspace_root, resolved_project_dir, ref_obj, f"run {run_id} closure {ref_key}")
                        verified_cl_refs.append(ref_obj)
                cl_ev_ref = closure.get("evidence")
                cl_sha = str((cl_ev_ref or {}).get("sha256") or _short_digest(json.dumps(closure, sort_keys=True)))[:12]
                cl_ev_id = f"oh:run:{run_id}:closed:{cl_sha}"
                cl_arts: List[Dict[str, Any]] = [
                    trace_store.reference_artifact(ref_obj["path"], copy_if_small=True)
                    for ref_obj in verified_cl_refs
                ]
                disp = str(closure.get("disposition") or "abandoned")
                cl_ts = event_ts_by_op.get(("close-run", run_id))
                cl_reason = str(closure.get("reason") or f"Run closed with disposition={disp}")
                if cl_ev_id not in existing_ids:
                    trace_store.add_evidence(
                        title=f"[{stage}] {run_id} (closed: {disp})",
                        primitive="analyze",
                        attempt_id=input_cand_id,
                        source=task_ref["path"],
                        summary=cl_reason,
                        artifacts=cl_arts,
                        actor=owner_actor,
                        ts=cl_ts,
                        event_id=cl_ev_id,
                        ts_unknown=cl_ts is None,
                    )
                    existing_ids.add(cl_ev_id)
                standalone_runs.append(
                    {
                        "run_id": run_id,
                        "search_node_id": run_node_id,
                        "stage": stage,
                        "operation": operation,
                        "input_candidate_id": input_cand_id,
                        "status": "closed",
                        "disposition": disp,
                        "summary": cl_reason,
                        "task_path": task_ref["path"],
                        "result_path": None,
                        "closure_reason": cl_reason,
                        "accepted_at": cl_ts,
                        "artifacts": cl_arts,
                    }
                )
                standalone_runs_by_node.setdefault(run_node_id, []).append(run_id)
                continue

            # Unsettled (in-flight) runs: expose strictly as in_flight under their strategy node without fabricating results.
            result_ref = run.get("result")
            if not isinstance(result_ref, dict):
                standalone_runs.append(
                    {
                        "run_id": run_id,
                        "search_node_id": run_node_id,
                        "stage": stage,
                        "operation": operation,
                        "input_candidate_id": input_cand_id,
                        "status": "in_flight",
                        "disposition": None,
                        "summary": f"进行中的 {stage} 任务（尚未接收或关闭）",
                        "task_path": task_ref["path"],
                        "result_path": None,
                        "closure_reason": None,
                        "accepted_at": event_ts_by_op.get(("run", run_id)),
                        "artifacts": [],
                    }
                )
                standalone_runs_by_node.setdefault(run_node_id, []).append(run_id)
                continue
            res_path = _verify_ref(workspace_root, resolved_project_dir, result_ref, f"run {run_id} result")
            res_fields, res_body = parse_harness_markdown(res_path.read_text(encoding="utf-8"))
            _check_contract_version(res_fields, "operator-harness/node-result", 4, is_legacy_run, f"run {run_id} RESULT")
            _check_doc_identity(res_fields, project_id, run_id, is_legacy_run, f"run {run_id} RESULT")
            res_sha = result_ref["sha256"][:12]
            accept_ts = event_ts_by_op.get(("accept", run_id)) or res_fields.get("updated_at")
            accept_ts_unknown = accept_ts is None
            res_prose = _extract_prose_summary(res_body, max_chars=500)

            validation_meta = (run.get("acceptance") or {}).get("validation")
            if isinstance(validation_meta, dict) and validation_meta.get("manifest"):
                val_ref = validation_meta["manifest"]
                val_path = _verify_ref(workspace_root, resolved_project_dir, val_ref, f"run {run_id} validation")
                val_data = _read_json(val_path, f"run {run_id} validation")
                _require(
                    isinstance(val_data, dict) and val_data.get("schema") == "operator-harness/validation@1",
                    f"run {run_id} unsupported validation schema: "
                    f"{val_data.get('schema') if isinstance(val_data, dict) else type(val_data).__name__!r}",
                )
                if val_data.get("project_id") is not None:
                    _require(
                        val_data.get("project_id") == project_id,
                        f"run {run_id} validation project_id ({val_data.get('project_id')!r}) mismatches project ({project_id!r})",
                    )
                elif not is_legacy_run:
                    raise HarnessContractError(f"run {run_id} validation missing project_id")
                if val_data.get("run_id") is not None:
                    _require(
                        val_data.get("run_id") == run_id,
                        f"run {run_id} validation run_id ({val_data.get('run_id')!r}) mismatches run ({run_id!r})",
                    )
                elif not is_legacy_run:
                    raise HarnessContractError(f"run {run_id} validation missing run_id")

                out_cand_raw = validation_meta.get("candidate_id")
                val_cand_raw = val_data.get("candidate_id")
                out_cand_str = str(out_cand_raw).strip() if out_cand_raw is not None else ""
                val_cand_str = str(val_cand_raw).strip() if val_cand_raw is not None else ""
                if out_cand_str and val_cand_str:
                    _require(
                        out_cand_str == val_cand_str,
                        f"run {run_id} validation candidate_id ({val_cand_str!r}) disagrees with acceptance ({out_cand_str!r})",
                    )
                explicit_out = out_cand_str or val_cand_str
                if explicit_out:
                    _require(
                        explicit_out in candidates,
                        f"run {run_id} validation references unknown candidate_id: {explicit_out!r}",
                    )
                    target_cand: Optional[str] = explicit_out
                else:
                    target_cand = input_cand_id
                if target_cand:
                    verified_cand_evidence_paths[_norm_ws_rel(result_ref["path"])] = target_cand
                    verified_cand_evidence_paths[_norm_ws_rel(val_ref["path"])] = target_cand
                    for extra_k in ("analysis_data", "diagnostic_evidence"):
                        ep = (res_fields.get(extra_k) or "").strip()
                        if ep and ep.lower() not in {"not_applicable", "none"}:
                            verified_cand_evidence_paths[_norm_ws_rel(ep)] = target_cand

                # Bind validation manifest's candidate, source artifact, and evaluation_plan digests to the
                # candidate and plan used for projection so stale results cannot rank untested code or thresholds.
                if target_cand:
                    acc_cand_ref = validation_meta.get("candidate")
                    if acc_cand_ref is not None:
                        _verify_ref(workspace_root, resolved_project_dir, acc_cand_ref, f"run {run_id} acceptance candidate")
                        _require(
                            acc_cand_ref["sha256"] == cand_manifest_sha.get(target_cand),
                            f"run {run_id} acceptance candidate digest mismatches candidate {target_cand} manifest",
                        )
                    val_cand_ref = val_data.get("candidate")
                    if val_cand_ref is not None:
                        _verify_ref(workspace_root, resolved_project_dir, val_cand_ref, f"run {run_id} validation candidate")
                        _require(
                            val_cand_ref["sha256"] == cand_manifest_sha.get(target_cand),
                            f"run {run_id} validation candidate digest mismatches candidate {target_cand} manifest",
                        )
                    val_arts = val_data.get("artifacts")
                    if isinstance(val_arts, dict) and val_arts.get("source") is not None:
                        val_src_ref = val_arts["source"]
                        _verify_ref(workspace_root, resolved_project_dir, val_src_ref, f"run {run_id} validation source artifact")
                        expected_src_sha = cand_source_sha.get(target_cand)
                        if expected_src_sha:
                            _require(
                                val_src_ref["sha256"] == expected_src_sha,
                                f"run {run_id} validation source artifact digest mismatches candidate {target_cand} source",
                            )

                plan_ref = run.get("evaluation_plan")
                val_plan_ref = val_data.get("evaluation_plan")
                if val_plan_ref is not None:
                    _verify_ref(workspace_root, resolved_project_dir, val_plan_ref, f"run {run_id} validation evaluation_plan")
                    if plan_ref is not None:
                        _verify_ref(workspace_root, resolved_project_dir, plan_ref, f"run {run_id} plan")
                        _require(
                            val_plan_ref["sha256"] == plan_ref["sha256"],
                            f"run {run_id} validation evaluation_plan digest disagrees with run evaluation_plan",
                        )
                    else:
                        plan_ref = val_plan_ref

                plan_data: Dict[str, Any] = {}
                if plan_ref is not None:
                    plan_path = _verify_ref(workspace_root, resolved_project_dir, plan_ref, f"run {run_id} plan")
                    plan_data = _read_json(plan_path, f"run {run_id} plan")
                    _require(
                        isinstance(plan_data, dict) and plan_data.get("schema") == "operator-harness/evaluation-plan@1",
                        f"run {run_id} unsupported evaluation-plan schema: "
                        f"{plan_data.get('schema') if isinstance(plan_data, dict) else type(plan_data).__name__!r}",
                    )
                    if plan_data.get("project_id") is not None:
                        _require(
                            plan_data.get("project_id") == project_id,
                            f"run {run_id} evaluation-plan project_id ({plan_data.get('project_id')!r}) mismatches project ({project_id!r})",
                        )

                raw_eligible = validation_meta.get("eligible", False)
                _require(
                    isinstance(raw_eligible, bool),
                    f"run {run_id} acceptance validation eligible field must be a boolean, got {raw_eligible!r}",
                )
                eligible = raw_eligible is True
                ev_rev = _short_digest(
                    f"{result_ref['sha256']}:{val_ref['sha256']}:{(plan_ref or {}).get('sha256', '')}"
                    f":eligible={int(eligible)}:target={target_cand or ''}"
                )
                run_source_key = f"oh:run:{run_id}"
                cur_active_rev = current_source_rev.get(run_source_key)
                cur_base_rev = cur_active_rev.split("#", 1)[0] if cur_active_rev else None
                measured = plan_data.get("performance_kind", "none") != "none"
                stat_name = str(plan_data.get("statistic") or "median")
                if measured:
                    _require(
                        stat_name in {"mean", "median"},
                        f"run {run_id} unsupported evaluation-plan performance statistic: {stat_name!r}",
                    )
                plan_cases = {c["id"]: c for c in (plan_data.get("cases") or []) if isinstance(c, dict) and c.get("id")}
                ex_backend = (plan_data.get("execution") or {}).get("backend")
                run_metric_key = (plan_data.get("execution") or {}).get("metric") or BACKEND_METRICS.get(ex_backend) or primary_metric

                dur_s, rec_start, rec_end = _extract_receipt_timing(
                    workspace_root,
                    resolved_project_dir,
                    list(val_data.get("receipts") or []),
                    project_id=project_id,
                    run_id=run_id,
                )

                # Parse per-case accuracy and performance reports with strict schema, metric & coverage checks
                acc_case_summaries: List[str] = []
                acc_observed_passed_outputs: Dict[str, Set[str]] = {}
                acc_any_failed = False
                acc_has_non_bool = False
                perf_rows: List[Dict[str, Any]] = []
                perf_complete_vals: Dict[str, float] = {}
                perf_all_passed = True
                matrix_cases: Dict[str, Dict[str, Any]] = {}
                for pcid, pcase in plan_cases.items():
                    matrix_cases[pcid] = {
                        "outputs": {},
                        "required_outputs": [str(o) for o in (pcase.get("outputs") or [])],
                        "missing_outputs": [str(o) for o in (pcase.get("outputs") or [])],
                        "accuracy_passed": None,
                        "stat_value": None,
                        "min_ms": None,
                        "max_ms": None,
                        "samples": 0,
                        "min_samples": pcase.get("min_samples"),
                        "samples_sufficient": False,
                        "max_latency_ms": pcase.get("max_latency_ms"),
                        "threshold_passed": None,
                        "perf_passed": None,
                    }

                for crow in val_data.get("cases") or []:
                    cid = str(crow.get("id") or "")
                    if not cid:
                        continue
                    pcase = plan_cases.get(cid) or {}
                    mcell = matrix_cases.setdefault(
                        cid,
                        {
                            "outputs": {},
                            "required_outputs": [str(o) for o in (pcase.get("outputs") or [])],
                            "missing_outputs": [str(o) for o in (pcase.get("outputs") or [])],
                            "accuracy_passed": None,
                            "stat_value": None,
                            "min_ms": None,
                            "max_ms": None,
                            "samples": 0,
                            "min_samples": pcase.get("min_samples"),
                            "samples_sufficient": False,
                            "max_latency_ms": pcase.get("max_latency_ms"),
                            "threshold_passed": None,
                            "perf_passed": None,
                        },
                    )
                    if "accuracy" in crow:
                        acc_raw = _load_item_or_ref(workspace_root, resolved_project_dir, crow["accuracy"], f"{run_id}/{cid} accuracy")
                        _require(
                            acc_raw.get("schema") == "operator-harness/accuracy@1",
                            f"{run_id}/{cid} unsupported accuracy schema: {acc_raw.get('schema')!r}",
                        )
                        outputs = acc_raw.get("outputs")
                        if not isinstance(outputs, dict) or not outputs:
                            acc_any_failed = True
                            acc_observed_passed_outputs[cid] = set()
                            acc_case_summaries.append(f"{cid}(empty:fail)")
                            mcell["outputs"] = {}
                            mcell["accuracy_passed"] = False
                        else:
                            passed_outs: Set[str] = set()
                            case_failed = False
                            case_non_bool = False
                            obs_out_map: Dict[str, Any] = {}
                            for out_k, out_v in outputs.items():
                                obs_out_map[str(out_k)] = out_v
                                if out_v is True:
                                    passed_outs.add(str(out_k))
                                elif out_v is False:
                                    case_failed = True
                                    acc_any_failed = True
                                else:
                                    case_non_bool = True
                                    acc_has_non_bool = True
                            acc_observed_passed_outputs[cid] = passed_outs
                            req_outs = [str(o) for o in (pcase.get("outputs") or [])]
                            case_complete = (not case_failed) and (not case_non_bool) and (
                                all(ro in passed_outs for ro in req_outs) if req_outs else bool(passed_outs)
                            )
                            out_names = ",".join(sorted(str(k) for k in outputs.keys()))
                            case_tag = "fail" if case_failed else ("pass" if case_complete else "incomplete")
                            acc_case_summaries.append(f"{cid}({out_names}:{case_tag})")
                            mcell["outputs"] = obs_out_map
                            mcell["missing_outputs"] = [ro for ro in req_outs if ro not in obs_out_map]
                            mcell["accuracy_passed"] = False if case_failed else (True if case_complete else None)
                    if measured and "performance" in crow:
                        perf_raw = _load_item_or_ref(workspace_root, resolved_project_dir, crow["performance"], f"{run_id}/{cid} performance")
                        _require(
                            perf_raw.get("schema") == "operator-harness/performance@1",
                            f"{run_id}/{cid} unsupported performance schema: {perf_raw.get('schema')!r}",
                        )
                        reported_metric = perf_raw.get("metric")
                        _require(
                            isinstance(reported_metric, str) and reported_metric == run_metric_key,
                            f"{run_id}/{cid} performance metric ({reported_metric!r}) mismatches evaluation plan metric ({run_metric_key!r})",
                        )
                        samples = perf_raw.get("samples_ms") or []
                        _require(isinstance(samples, list), f"{run_id}/{cid} performance samples_ms must be a list")
                        valid_samples: List[float] = []
                        for x in samples:
                            _require(
                                isinstance(x, (int, float))
                                and not isinstance(x, bool)
                                and math.isfinite(x)
                                and x >= 0,
                                f"{run_id}/{cid} invalid negative or non-finite latency sample: {x!r}",
                            )
                            valid_samples.append(float(x))
                        min_samples_raw = pcase.get("min_samples")
                        min_samples_req = (
                            int(min_samples_raw)
                            if isinstance(min_samples_raw, int) and not isinstance(min_samples_raw, bool) and min_samples_raw > 0
                            else 1
                        )
                        samples_ok = len(valid_samples) >= min_samples_req
                        if valid_samples:
                            raw_stat_val = (
                                statistics.mean(valid_samples)
                                if stat_name == "mean"
                                else statistics.median(valid_samples)
                            )
                            max_lat = pcase.get("max_latency_ms")
                            case_perf_ok = True if max_lat is None else (raw_stat_val <= float(max_lat))
                            perf_all_passed = perf_all_passed and case_perf_ok
                            stat_val = round(raw_stat_val, 6)
                            min_val = round(min(valid_samples), 6)
                            max_val = round(max(valid_samples), 6)
                            if samples_ok:
                                perf_complete_vals[cid] = stat_val
                            row_obj: Dict[str, Any] = {
                                "case": cid,
                                run_metric_key: stat_val,
                                "statistic": stat_name,
                                "samples": len(valid_samples),
                                "min_ms": min_val,
                                "max_ms": max_val,
                            }
                            if min_samples_raw is not None:
                                row_obj["min_samples"] = min_samples_req
                                row_obj["samples_sufficient"] = samples_ok
                            if max_lat is not None:
                                row_obj["max_latency_ms"] = max_lat
                                row_obj["passed"] = case_perf_ok and samples_ok
                            perf_rows.append(row_obj)
                            mcell["stat_value"] = stat_val
                            mcell["min_ms"] = min_val
                            mcell["max_ms"] = max_val
                            mcell["samples"] = len(valid_samples)
                            mcell["min_samples"] = min_samples_req if min_samples_raw is not None else None
                            mcell["samples_sufficient"] = samples_ok
                            mcell["max_latency_ms"] = max_lat
                            mcell["threshold_passed"] = case_perf_ok if max_lat is not None else None
                            mcell["perf_passed"] = (case_perf_ok and samples_ok) if max_lat is not None else samples_ok

                # 2a. Accuracy & performance statuses + comparable matrix entry (recorded BEFORE no-op skip so
                #     incremental syncs always materialize the complete comparable matrix across all runs).
                if plan_cases:
                    acc_complete = (not acc_any_failed) and (not acc_has_non_bool)
                    for pcid, pcase in plan_cases.items():
                        if pcid not in acc_observed_passed_outputs:
                            acc_complete = False
                            break
                        req_outs = [str(o) for o in (pcase.get("outputs") or [])]
                        passed_set = acc_observed_passed_outputs[pcid]
                        if req_outs:
                            if any(ro not in passed_set for ro in req_outs):
                                acc_complete = False
                                break
                        elif not passed_set:
                            acc_complete = False
                            break
                else:
                    acc_complete = (
                        bool(acc_observed_passed_outputs)
                        and (not acc_any_failed)
                        and (not acc_has_non_bool)
                        and all(bool(v) for v in acc_observed_passed_outputs.values())
                    )

                raw_acc_status = (res_fields.get("accuracy_status") or "").strip().lower()
                if acc_any_failed or raw_acc_status == "failed":
                    acc_status: Optional[str] = "failed"
                elif acc_complete:
                    acc_status = "passed"
                elif is_legacy_run and raw_acc_status == "passed":
                    acc_status = "passed"
                else:
                    acc_status = None

                if plan_cases:
                    perf_complete = all(pcid in perf_complete_vals for pcid in plan_cases)
                else:
                    perf_complete = bool(perf_rows) and len(perf_complete_vals) == len(perf_rows)

                raw_perf_status = (res_fields.get("performance_status") or "").strip().lower()
                if not measured:
                    perf_status = "not_applicable"
                elif not perf_all_passed or raw_perf_status == "failed":
                    perf_status = "failed"
                elif perf_complete:
                    perf_status = "passed"
                else:
                    perf_status = "incomplete"

                agg_val_computed: Optional[float] = None
                if measured and perf_complete and perf_complete_vals:
                    vals_for_agg = (
                        [perf_complete_vals[pcid] for pcid in plan_cases]
                        if plan_cases
                        else list(perf_complete_vals.values())
                    )
                    agg_val_computed = round(
                        statistics.mean(vals_for_agg) if stat_name == "mean" else statistics.median(vals_for_agg),
                        6,
                    )

                if target_cand:
                    computed_comp = _compute_comparison_identity(plan_data)
                    prev_comp = _previous_comparison_identity(plan_data)
                    raw_comp = validation_meta.get("comparison")
                    raw_comp_s = raw_comp.strip() if isinstance(raw_comp, str) and raw_comp.strip() else ""
                    declared_comp_mismatch = False
                    if computed_comp:
                        # Namespace plan-computed keys separately from declared-only and unscoped runs so
                        # matching declared text alone can never merge into a frozen-plan comparison group.
                        group_key = f"plan:{computed_comp}"
                        display_comp_id = computed_comp
                        comp_source = "plan"
                        comparable_contract = True
                        if raw_comp_s and raw_comp_s not in {computed_comp, prev_comp}:
                            declared_comp_mismatch = True
                            knowledge_warnings.append(
                                {
                                    "severity": "warning",
                                    "kind": "comparison_identity_mismatch",
                                    "target": f"run:{run_id}",
                                    "search_node_id": run_node_id,
                                    "message": (
                                        f"run {run_id} 声明的 comparison ({raw_comp_s[:12]}) 与冻结评测计划计算的 "
                                        f"comparison_identity ({computed_comp[:12]}) 不一致，已按冻结计划隔离分组"
                                    ),
                                    "checked_at": sync_checked_at,
                                }
                            )
                    elif raw_comp_s:
                        group_key = f"declared:{raw_comp_s}"
                        display_comp_id = raw_comp_s
                        comp_source = "declared"
                        comparable_contract = False
                    else:
                        # Isolate unscoped legacy runs individually and suppress comparative rankings/deltas.
                        group_key = f"unscoped:{run_id}"
                        display_comp_id = group_key
                        comp_source = "unscoped"
                        comparable_contract = False
                    run_to_group_key[run_id] = group_key
                    run_to_target_cand[run_id] = target_cand
                    if group_key not in comparison_group_meta:
                        comparison_group_order.append(group_key)
                        plan_inputs = plan_data.get("inputs") if isinstance(plan_data.get("inputs"), dict) else {}
                        attested_inputs: Dict[str, Dict[str, str]] = {}
                        for ik in ("environment", "protocol", "cases", "requirements"):
                            iref = plan_inputs.get(ik)
                            if isinstance(iref, dict) and isinstance(iref.get("path"), str):
                                attested_inputs[ik] = {
                                    "path": iref["path"],
                                    "sha256": str(iref.get("sha256") or "")[:12],
                                }
                        ordered_case_specs = [
                            {
                                "id": pcid,
                                "outputs": [str(o) for o in (pcase.get("outputs") or [])],
                                "min_samples": pcase.get("min_samples"),
                                "max_latency_ms": pcase.get("max_latency_ms"),
                            }
                            for pcid, pcase in plan_cases.items()
                        ]
                        for cid_extra in matrix_cases:
                            if cid_extra not in plan_cases:
                                ordered_case_specs.append(
                                    {
                                        "id": cid_extra,
                                        "outputs": list(matrix_cases[cid_extra].get("required_outputs") or []),
                                        "min_samples": matrix_cases[cid_extra].get("min_samples"),
                                        "max_latency_ms": matrix_cases[cid_extra].get("max_latency_ms"),
                                    }
                                )
                        comparison_group_meta[group_key] = {
                            "comparison_identity": display_comp_id,
                            "comparison_source": comp_source,
                            "previous_comparison_identity": prev_comp,
                            "comparable_contract": comparable_contract,
                            "backend": str(ex_backend or ""),
                            "metric": run_metric_key,
                            "statistic": stat_name,
                            "performance_kind": str(plan_data.get("performance_kind") or "none"),
                            "cases": ordered_case_specs,
                            "attested_inputs": attested_inputs,
                        }
                    else:
                        # Merge any newly observed extra case IDs if plan_cases was empty.
                        existing_cids = {c["id"] for c in comparison_group_meta[group_key]["cases"]}
                        for cid_extra in matrix_cases:
                            if cid_extra not in existing_cids:
                                comparison_group_meta[group_key]["cases"].append(
                                    {
                                        "id": cid_extra,
                                        "outputs": list(matrix_cases[cid_extra].get("required_outputs") or []),
                                        "min_samples": matrix_cases[cid_extra].get("min_samples"),
                                        "max_latency_ms": matrix_cases[cid_extra].get("max_latency_ms"),
                                    }
                                )
                                existing_cids.add(cid_extra)

                    comparison_group_runs.setdefault(group_key, {}).setdefault(target_cand, []).append(
                        {
                            "candidate_id": target_cand,
                            "parent_candidate": candidates.get(target_cand, {}).get("parent_candidate"),
                            "search_node_id": str(candidates.get(target_cand, {}).get("search_node_id") or run_node_id),
                            "run_id": run_id,
                            "eligible": eligible,
                            "declared_comparison_mismatch": declared_comp_mismatch,
                            "accuracy_status": acc_status or "unknown",
                            "performance_status": perf_status,
                            "aggregate_metric": agg_val_computed,
                            "device_receipts": _extract_receipt_attestations(
                                workspace_root,
                                resolved_project_dir,
                                list(val_data.get("receipts") or []),
                                project_id=project_id,
                                run_id=run_id,
                                candidate_id=target_cand,
                            ),
                            "cases": matrix_cases,
                        }
                    )

                need_reorder = bool(target_cand and target_cand in revised_cands)
                if cur_base_rev == ev_rev and not need_reorder:
                    # All referenced artifacts verified and current projected revision already matches -> no-op!
                    continue
                if cur_base_rev != ev_rev:
                    prev_target = current_source_target.get(run_source_key)
                    if prev_target:
                        revised_cands.add(prev_target)
                    if target_cand:
                        revised_cands.add(target_cand)
                rev_seq = source_rev_counts.get(run_source_key, 0) + 1
                active_rev = (
                    ev_rev
                    if (
                        f"oh:run:{run_id}:st:{ev_rev}" not in existing_ids
                        and f"oh:run:{run_id}:acc:{ev_rev}" not in existing_ids
                        and f"oh:run:{run_id}:perf:{ev_rev}" not in existing_ids
                    )
                    else f"{ev_rev}#{rev_seq}"
                )
                source_rev_counts[run_source_key] = rev_seq
                current_source_rev[run_source_key] = active_rev
                if target_cand:
                    current_source_target[run_source_key] = target_cand

                emit_perf = measured and bool(perf_rows)
                if acc_status in ("passed", "failed"):
                    acc_ev_id = f"oh:run:{run_id}:acc:{active_rev}"
                    if acc_ev_id not in existing_ids:
                        acc_arts = [
                            trace_store.reference_artifact(val_ref["path"], kind="validation_json", copy_if_small=True),
                            trace_store.reference_artifact(result_ref["path"], kind="node_result", copy_if_small=True),
                        ]
                        # Attach real receipt timing to accuracy when no perf item will be emitted, so accuracy-only
                        # runs preserve real execution duration without double-counting on perf runs.
                        acc_dur = None if emit_perf else dur_s
                        acc_start = None if emit_perf else rec_start
                        acc_end = None if emit_perf else rec_end
                        trace_store.add_result(
                            title=f"[{run_id}] 正确性校验 ({len(acc_case_summaries)} cases)",
                            status=acc_status,
                            attempt_id=target_cand,
                            primitive="eval_accuracy",
                            target=val_ref["path"],
                            summary="; ".join(acc_case_summaries) or f"accuracy_status={acc_status}",
                            artifacts=acc_arts,
                            phase="eval_accuracy",
                            duration_s=acc_dur,
                            started_at=acc_start,
                            ended_at=acc_end,
                            actor=owner_actor,
                            ts=accept_ts,
                            event_id=acc_ev_id,
                            ts_unknown=accept_ts_unknown,
                            source_key=run_source_key,
                            source_revision=active_rev,
                        )
                        existing_ids.add(acc_ev_id)

                # 2b. Performance result item — reuse precomputed `perf_complete`, `perf_status`, and `agg_val_computed`.
                agg_metrics: Dict[str, Any] = {}
                if emit_perf:
                    if agg_val_computed is not None:
                        agg_metrics[run_metric_key] = agg_val_computed
                        perf_summary = f"{len(perf_rows)} cases ({stat_name}); {run_metric_key}={agg_val_computed}"
                        perf_item_status = "passed" if perf_status == "passed" else "regressed"
                    else:
                        total_req = len(plan_cases) if plan_cases else len(perf_rows)
                        perf_summary = (
                            f"incomplete performance evidence ({len(perf_complete_vals)}/{total_req} complete cases); "
                            f"aggregate omitted from ranking"
                        )
                        perf_item_status = "regressed" if not perf_all_passed else "incomplete"
                    perf_ev_id = f"oh:run:{run_id}:perf:{active_rev}"
                    if perf_ev_id not in existing_ids:
                        perf_arts = [
                            trace_store.reference_artifact(val_ref["path"], kind="validation_json", copy_if_small=True),
                            trace_store.reference_artifact(result_ref["path"], kind="node_result", copy_if_small=True),
                        ]
                        trace_store.add_result(
                            title=f"[{run_id}] 性能测量 ({len(perf_rows)} cases, {stat_name})",
                            status=perf_item_status,
                            attempt_id=target_cand,
                            primitive="eval_perf",
                            target=val_ref["path"],
                            metrics=agg_metrics,
                            measurements=perf_rows,
                            summary=perf_summary,
                            artifacts=perf_arts,
                            phase="eval_perf",
                            duration_s=dur_s,
                            started_at=rec_start,
                            ended_at=rec_end,
                            actor=owner_actor,
                            ts=accept_ts,
                            event_id=perf_ev_id,
                            ts_unknown=accept_ts_unknown,
                            source_key=run_source_key,
                            source_revision=active_rev,
                        )
                        existing_ids.add(perf_ev_id)

                # 2c. Update candidate attempt outcome from accepted validation (always emits source_revision
                #     so superseding a previously complete run with an incomplete one clears stale rankings/checks).
                if target_cand:
                    st_ev_id = f"oh:run:{run_id}:st:{active_rev}"
                    if st_ev_id not in existing_ids:
                        att_status: Optional[str]
                        if acc_status == "failed":
                            att_status = "failed"
                        elif perf_status == "failed":
                            att_status = "regressed"
                        elif eligible and measured and perf_complete and acc_status == "passed":
                            att_status = "improved"
                        elif acc_status == "passed" or (measured and perf_complete and perf_status == "passed"):
                            att_status = "passed"
                        else:
                            att_status = None
                        summary_line = res_prose or (
                            f"run {run_id}: accuracy={acc_status or 'unknown'}, performance={perf_status}"
                        )
                        trace_store.update_attempt(
                            attempt_id=target_cand,
                            status=att_status,
                            summary=summary_line,
                            metrics=agg_metrics or None,
                            actor=owner_actor,
                            ts=accept_ts,
                            event_id=st_ev_id,
                            ts_unknown=accept_ts_unknown,
                            source_key=run_source_key,
                            source_revision=active_rev,
                        )
                        existing_ids.add(st_ev_id)
            else:
                # Non-validation accepted run (e.g. analysis, establish-baseline, code-only, collect-only)
                ev_id = f"oh:run:{run_id}:note:{res_sha}"
                ev_arts = [
                    trace_store.reference_artifact(result_ref["path"], kind="node_result", copy_if_small=True)
                ]
                for extra_key in ("analysis_data", "diagnostic_evidence"):
                    extra_p = (res_fields.get(extra_key) or "").strip()
                    if extra_p and extra_p.lower() not in {"not_applicable", "none"}:
                        fp = _safe_local_path(workspace_root, resolved_project_dir, extra_p)
                        raw_fp = workspace_root / Path(extra_p)
                        _require(not raw_fp.is_symlink(), f"{run_id} {extra_key} must not be a symlink: {extra_p}")
                        if fp.is_file():
                            ev_arts.append(trace_store.reference_artifact(extra_p, copy_if_small=True))
                if ev_id not in existing_ids:
                    prim = "run_profiler" if operation == "collect-only" else "analyze"
                    trace_store.add_evidence(
                        title=f"[{stage}] {run_id}" + (f" ({operation})" if operation else ""),
                        primitive=prim,
                        attempt_id=input_cand_id,
                        source=result_ref["path"],
                        summary=res_prose or f"Accepted {stage} run {run_id}",
                        artifacts=ev_arts,
                        actor=owner_actor,
                        ts=accept_ts,
                        event_id=ev_id,
                        ts_unknown=accept_ts_unknown,
                    )
                    existing_ids.add(ev_id)
                standalone_runs.append(
                    {
                        "run_id": run_id,
                        "search_node_id": run_node_id,
                        "stage": stage,
                        "operation": operation,
                        "input_candidate_id": input_cand_id,
                        "status": str(res_fields.get("status") or "completed"),
                        "disposition": None,
                        "summary": res_prose or f"Accepted {stage} run {run_id}",
                        "task_path": task_ref["path"],
                        "result_path": result_ref["path"],
                        "closure_reason": None,
                        "accepted_at": accept_ts,
                        "artifacts": ev_arts,
                    }
                )
                standalone_runs_by_node.setdefault(run_node_id, []).append(run_id)

        # 3. Sync hot knowledge & cooled knowledge inputs with exact strategy attribution
        #    (NEVER guess a candidate from `cands_by_node[nid][-1]`; preserve last verified content on post-sync drift).
        prev_hot_revs: Dict[Tuple[str, int, str, str], Dict[str, Any]] = {}
        prev_cooled_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
        prev_plans_map: Dict[str, Dict[str, Any]] = {}
        if isinstance(prev_oh, dict):
            prev_kn = prev_oh.get("knowledge") if isinstance(prev_oh.get("knowledge"), dict) else {}
            for ph in prev_kn.get("hot") or []:
                if not isinstance(ph, dict):
                    continue
                ph_id = str(ph.get("id") or "")
                for pr in ph.get("revisions") or []:
                    if (
                        isinstance(pr, dict)
                        and (pr.get("has_verified_content") is True or pr.get("verified") is True or bool(pr.get("verified_at")))
                        and isinstance(pr.get("path"), str)
                        and isinstance(pr.get("sha256"), str)
                    ):
                        prev_hot_revs[(ph_id, int(pr.get("revision") or 0), pr["path"], pr["sha256"])] = pr
            for pc in prev_kn.get("cooled") or []:
                if (
                    isinstance(pc, dict)
                    and (pc.get("has_verified_content") is True or pc.get("verified") is True or bool(pc.get("verified_at")))
                    and isinstance(pc.get("path"), str)
                    and isinstance(pc.get("sha256"), str)
                ):
                    prev_cooled_map[(pc["path"], pc["sha256"])] = pc
            for pn in prev_oh.get("strategy_nodes") or []:
                if (
                    isinstance(pn, dict)
                    and isinstance(pn.get("id"), str)
                    and isinstance(pn.get("plan"), dict)
                    and (
                        pn["plan"].get("has_verified_content") is True
                        or pn["plan"].get("verified") is True
                        or bool(pn["plan"].get("verified_at"))
                    )
                ):
                    prev_plans_map[pn["id"]] = pn["plan"]

        hot_records: List[Dict[str, Any]] = []
        hot_ids_by_node: Dict[str, List[str]] = {}
        for hot_id, revisions in (tree.get("hot") or {}).items():
            rev_entries: List[Dict[str, Any]] = []
            for rev_idx, ref in enumerate(revisions or [], start=1):
                r_path_str = str(ref.get("path") or "") if isinstance(ref, dict) else ""
                r_sha = str(ref.get("sha256") or "") if isinstance(ref, dict) else ""
                prev_rev = prev_hot_revs.get((hot_id, rev_idx, r_path_str, r_sha))
                try:
                    hot_path = _verify_ref(workspace_root, resolved_project_dir, ref, f"hot {hot_id} r{rev_idx}")
                    hot_data = _read_json(hot_path, f"hot {hot_id} r{rev_idx}")
                    _require(isinstance(hot_data, dict), f"hot {hot_id} r{rev_idx} must be a JSON object")
                except (HarnessContractError, OSError, ValueError) as exc:
                    if prev_rev is not None:
                        drift_kind = "missing" if "missing referenced file" in str(exc) else "drifted"
                        preserved = dict(prev_rev)
                        preserved["has_verified_content"] = True
                        preserved["verified"] = False
                        preserved["drift_status"] = drift_kind
                        preserved["drift_error"] = str(exc)
                        preserved["checked_at"] = sync_checked_at
                        rev_entries.append(preserved)
                        knowledge_warnings.append(
                            {
                                "severity": "warning",
                                "kind": f"hot_{drift_kind}",
                                "target": r_path_str,
                                "hot_id": hot_id,
                                "revision": rev_idx,
                                "search_node_ids": list(preserved.get("nodes") or []),
                                "message": f"Hot 知识 {hot_id} r{rev_idx} 发生漂移（保留上次已验证内容）: {exc}",
                                "checked_at": sync_checked_at,
                            }
                        )
                        continue
                    raise

                hot_nodes = [str(n) for n in (hot_data.get("nodes") or []) if isinstance(n, str) and n]
                ev_sources = [str(s) for s in (hot_data.get("evidence_sources") or []) if isinstance(s, str) and s]
                ev_cands = _resolve_evidence_candidates(ev_sources, verified_cand_evidence_paths)

                # Audit immutable evidence snapshots without crashing sync if historical snapshot drifted.
                ev_snaps: List[Dict[str, Any]] = []
                any_snap_drifted = False
                for snap_idx, snap_ref in enumerate(hot_data.get("evidence") or []):
                    if not isinstance(snap_ref, dict):
                        continue
                    sp_path = str(snap_ref.get("path") or "")
                    sp_sha = str(snap_ref.get("sha256") or "")
                    try:
                        _verify_ref(workspace_root, resolved_project_dir, snap_ref, f"hot {hot_id} r{rev_idx} evidence[{snap_idx}]")
                        ev_snaps.append({"path": sp_path, "sha256": sp_sha, "verified": True, "drift_error": None})
                    except (HarnessContractError, OSError, ValueError) as snap_exc:
                        any_snap_drifted = True
                        ev_snaps.append({"path": sp_path, "sha256": sp_sha, "verified": False, "drift_error": str(snap_exc)})
                        knowledge_warnings.append(
                            {
                                "severity": "warning",
                                "kind": "hot_evidence_drifted",
                                "target": sp_path,
                                "hot_id": hot_id,
                                "revision": rev_idx,
                                "search_node_ids": hot_nodes,
                                "message": f"Hot 知识 {hot_id} r{rev_idx} 证据快照校验异常: {snap_exc}",
                                "checked_at": sync_checked_at,
                            }
                        )

                rev_entries.append(
                    {
                        "revision": rev_idx,
                        "path": r_path_str,
                        "sha256": r_sha,
                        "kind": str(hot_data.get("kind") or "observation"),
                        "statement": str(hot_data.get("statement") or ""),
                        "applicability": str(hot_data.get("applicability") or ""),
                        "limitations": str(hot_data.get("limitations") or ""),
                        "nodes": hot_nodes,
                        "evidence_sources": ev_sources,
                        "evidence_snapshots": ev_snaps,
                        "evidence_candidate_ids": ev_cands,
                        "has_verified_content": True,
                        "verified": not any_snap_drifted,
                        "drift_status": "snapshot_drifted" if any_snap_drifted else "ok",
                        "drift_error": "one or more evidence snapshots drifted" if any_snap_drifted else None,
                        "verified_at": sync_checked_at,
                        "checked_at": sync_checked_at,
                    }
                )

                hot_ev_id = f"oh:hot:{hot_id}:r{rev_idx}"
                if hot_ev_id not in existing_ids:
                    nodes_lbl = ", ".join(hot_nodes) if hot_nodes else "未绑定策略"
                    trace_store.add_action(
                        primitive="produce_hot_knowledge",
                        title=f"Hot 知识 {hot_id} (r{rev_idx}, {nodes_lbl}): {hot_data.get('kind', 'observation')}",
                        attempt_id=None,
                        target=ref["path"],
                        detail=str(hot_data.get("statement") or ""),
                        artifacts=[trace_store.reference_artifact(ref["path"], copy_if_small=True)],
                        actor=owner_actor,
                        event_id=hot_ev_id,
                        ts_unknown=True,
                    )
                    existing_ids.add(hot_ev_id)

            if rev_entries:
                latest = rev_entries[-1]
                all_hot_nodes: List[str] = []
                for re_item in rev_entries:
                    for nid in re_item.get("nodes") or []:
                        if nid not in all_hot_nodes:
                            all_hot_nodes.append(nid)
                for nid in all_hot_nodes:
                    hot_ids_by_node.setdefault(nid, []).append(hot_id)
                latest_ev_cands = list(latest.get("evidence_candidate_ids") or [])
                has_material = bool(
                    (latest.get("statement") or "").strip()
                    and (latest.get("applicability") or "").strip()
                    and (latest.get("limitations") or "").strip()
                    and (latest.get("evidence_snapshots") or latest.get("evidence_sources"))
                )
                if latest.get("drift_status") != "ok":
                    readiness_label = "存在快照漂移"
                elif has_material:
                    readiness_label = "材料齐全，待人工审阅"
                else:
                    readiness_label = "待补充材料"
                hot_records.append(
                    {
                        "id": hot_id,
                        "latest_revision": latest["revision"],
                        "nodes": list(latest.get("nodes") or []),
                        "all_nodes": all_hot_nodes,
                        "evidence_candidate_ids": latest_ev_cands,
                        "readiness_label": readiness_label,
                        "drift_status": latest.get("drift_status", "ok"),
                        "revisions": rev_entries,
                    }
                )

        cooled_records: List[Dict[str, Any]] = []
        cooled_keys_by_node: Dict[str, List[str]] = {}
        cooled_dir_cache: Dict[Path, Tuple[Dict[str, List[Dict[str, Any]]], List[Dict[str, Any]]]] = {}
        seen_collection_notices: Set[Tuple[str, str]] = set()
        for idx, binding in enumerate(tree.get("cooled_inputs") or []):
            if not isinstance(binding, dict):
                continue
            art_ref = binding.get("artifact")
            if art_ref is None:
                continue
            art_path_str = str(art_ref.get("path") or "") if isinstance(art_ref, dict) else ""
            art_sha = str(art_ref.get("sha256") or "") if isinstance(art_ref, dict) else ""
            nid = str(binding.get("search_node_id") or "")
            bind_reason = str(binding.get("reason") or "")
            cool_key = f"{idx}:{art_sha[:12]}"
            prev_cooled = prev_cooled_map.get((art_path_str, art_sha))

            try:
                art_path = _verify_ref(workspace_root, resolved_project_dir, art_ref, f"cooled_input {idx}")
            except (HarnessContractError, OSError, ValueError) as exc:
                if prev_cooled is not None:
                    drift_kind = "missing" if "missing referenced file" in str(exc) else "drifted"
                    preserved = dict(prev_cooled)
                    preserved.update(
                        {
                            "key": cool_key,
                            "index": idx,
                            "search_node_id": nid,
                            "reason": bind_reason,
                            "has_verified_content": True,
                            "verified": False,
                            "drift_status": drift_kind,
                            "drift_error": str(exc),
                            "checked_at": sync_checked_at,
                        }
                    )
                    cooled_records.append(preserved)
                    cooled_keys_by_node.setdefault(nid, []).append(cool_key)
                    knowledge_warnings.append(
                        {
                            "severity": "warning",
                            "kind": f"cooled_{drift_kind}",
                            "target": art_path_str,
                            "search_node_id": nid,
                            "message": f"沉淀知识引用 ({nid}) 发生漂移（保留上次已验证内容）: {exc}",
                            "checked_at": sync_checked_at,
                        }
                    )
                    continue
                raise

            raw_text = art_path.read_text(encoding="utf-8", errors="replace")
            cooled_json: Optional[Dict[str, Any]] = None
            try:
                parsed = json.loads(raw_text)
                if isinstance(parsed, dict) and parsed.get("schema") == "operator-harness/cooled@1":
                    cooled_json = parsed
            except json.JSONDecodeError:
                cooled_json = None

            dir_successors, sibling_notices = _index_cooled_directory(
                workspace_root, art_path.parent, cooled_dir_cache
            )
            matching_successors = list(dir_successors.get(art_sha) or [])
            successor = matching_successors[0] if matching_successors else None
            for sn in sibling_notices:
                nk = (sn["artifact"], sn["reason"])
                if nk not in seen_collection_notices:
                    seen_collection_notices.add(nk)
                    knowledge_warnings.append(
                        {
                            "severity": "warning",
                            "kind": "cooled_collection_notice",
                            "target": sn["artifact"],
                            "search_node_id": nid,
                            "message": f"沉淀知识目录存在不可读文件 {sn['artifact']}: {sn['reason']}",
                            "checked_at": sync_checked_at,
                        }
                    )

            c_status = str((cooled_json or {}).get("status") or "active")
            if matching_successors:
                for succ in matching_successors:
                    knowledge_warnings.append(
                        {
                            "severity": "warning",
                            "kind": "cooled_successor",
                            "target": art_path_str,
                            "search_node_id": nid,
                            "successor": succ,
                            "message": (
                                f"策略 {nid} 引用的沉淀知识已被后继版本 {succ['version']} "
                                f"标记为 {succ['status']}: {succ['reason']}"
                            ),
                            "checked_at": sync_checked_at,
                        }
                    )
            elif c_status in ("needs_revalidation", "superseded"):
                knowledge_warnings.append(
                    {
                        "severity": "warning",
                        "kind": "cooled_invalidated",
                        "target": art_path_str,
                        "search_node_id": nid,
                        "message": f"策略 {nid} 引用的沉淀知识当前状态为 {c_status}",
                        "checked_at": sync_checked_at,
                    }
                )

            cooled_entry: Dict[str, Any] = {
                "key": cool_key,
                "index": idx,
                "search_node_id": nid,
                "reason": bind_reason,
                "path": art_path_str,
                "sha256": art_sha,
                "id": str((cooled_json or {}).get("id") or Path(art_path_str).stem),
                "version": str((cooled_json or {}).get("version") or ""),
                "status": c_status,
                "kind": str((cooled_json or {}).get("kind") or "reference"),
                "statement": str((cooled_json or {}).get("statement") or _extract_prose_summary(raw_text, max_chars=400)),
                "applicability": str((cooled_json or {}).get("applicability") or ""),
                "limitations": str((cooled_json or {}).get("limitations") or ""),
                "evidence_summary": str((cooled_json or {}).get("evidence_summary") or ""),
                "provenance": (cooled_json or {}).get("provenance") if isinstance((cooled_json or {}).get("provenance"), dict) else None,
                "review": (cooled_json or {}).get("review") if isinstance((cooled_json or {}).get("review"), dict) else None,
                "approval_sha256": (cooled_json or {}).get("approval_sha256"),
                "successor": successor,
                "successors": matching_successors,
                "has_verified_content": True,
                "verified": True,
                "drift_status": "ok",
                "drift_error": None,
                "verified_at": sync_checked_at,
                "checked_at": sync_checked_at,
            }
            cooled_records.append(cooled_entry)
            cooled_keys_by_node.setdefault(nid, []).append(cool_key)

            cool_sha = art_sha[:12]
            cool_ev_id = f"oh:cooled:{idx}:{cool_sha}"
            if cool_ev_id not in existing_ids:
                trace_store.add_action(
                    primitive="cite_knowledge",
                    title=f"引用沉淀知识 ({nid}): {cooled_entry['id']}",
                    attempt_id=None,
                    target=art_ref["path"],
                    detail=bind_reason,
                    artifacts=[trace_store.reference_artifact(art_ref["path"], copy_if_small=True)],
                    actor=owner_actor,
                    event_id=cool_ev_id,
                    ts_unknown=True,
                )
                existing_ids.add(cool_ev_id)

        # Build canonical strategy tree (`tree["nodes"]`) linking plans, candidates, standalone runs, hot & cooled.
        ordered_node_ids = sorted(
            nodes.keys(),
            key=lambda nid: (
                0 if nodes[nid].get("parent") is None else 1,
                node_event_order.get(nid, 10**9),
                nid,
            ),
        )
        current_node_id = str(tree.get("current_node") or "")
        strategy_nodes_out: List[Dict[str, Any]] = []
        for nid in ordered_node_ids:
            ninfo = nodes.get(nid) or {}
            plan_obj = _load_strategy_plan(
                workspace_root=workspace_root,
                resolved_project_dir=resolved_project_dir,
                project_id=project_id,
                node_id=nid,
                plan_ref=ninfo.get("plan"),
                prev_plan=prev_plans_map.get(nid),
                checked_at=sync_checked_at,
                warnings_out=knowledge_warnings,
            )
            mech_id = ninfo.get("mechanism_id") or ((plan_obj or {}).get("mechanism_id") or None)
            strategy_nodes_out.append(
                {
                    "id": nid,
                    "parent": ninfo.get("parent"),
                    "status": str(ninfo.get("status") or "open"),
                    "is_current": nid == current_node_id,
                    "hypothesis": str(ninfo.get("hypothesis") or ""),
                    "scope": str(ninfo.get("scope") or ""),
                    "mechanism_id": str(mech_id) if mech_id else None,
                    "status_reason": node_status_reason.get(nid),
                    "select_reasons": select_reasons_by_node.get(nid, []),
                    "plan": plan_obj,
                    "candidate_ids": list(cands_by_node.get(nid) or []),
                    "standalone_run_ids": list(standalone_runs_by_node.get(nid) or []),
                    "hot_ids": list(hot_ids_by_node.get(nid) or []),
                    "cooled_keys": list(cooled_keys_by_node.get(nid) or []),
                }
            )

        # 4. Sync coordinator promotions (`promote-candidate` + authoritative `tree["best"]` reconciliation)
        #    Kept strictly separate from tracing's `best_attempt_id` and `selected_attempt_id`.
        for up_ev_id, up_ts, op in promote_events:
            pr_run_id = str(op.get("run_id") or "")
            pr_reason = str(op.get("reason") or "")
            pr_run = runs.get(pr_run_id) or {}
            pr_cand = ((pr_run.get("acceptance") or {}).get("validation") or {}).get("candidate_id")
            if not pr_cand or pr_cand not in candidates:
                continue
            ev_key = up_ev_id or _short_digest(f"{pr_cand}:{pr_run_id}:{pr_reason}")
            pr_ev_id = f"oh:promote:{ev_key}"
            if pr_ev_id not in existing_ids:
                trace_store.update_attempt(
                    attempt_id=pr_cand,
                    actor=owner_actor,
                    ts=up_ts,
                    event_id=pr_ev_id,
                    promoted=True,
                    promotion_reason=pr_reason,
                    promotion_run_id=pr_run_id,
                    ts_unknown=up_ts is None,
                )
                existing_ids.add(pr_ev_id)

        # Reconcile snapshot-only `tree["best"]` (including A -> B -> A and clearing `best`)
        # against the currently projected promotion state in the trace.
        tree_best = tree.get("best")
        desired_prom: Optional[Tuple[str, str, str]] = None
        if tree_best is not None:
            _require(isinstance(tree_best, dict), "tree.best must be an object or null")
            tb_cand_raw = tree_best.get("candidate_id")
            if tb_cand_raw is not None and str(tb_cand_raw).strip() != "":
                _require(
                    tb_cand_raw in candidates,
                    f"tree.best references unknown candidate_id: {tb_cand_raw!r}",
                )
                desired_prom = (
                    str(tb_cand_raw),
                    str(tree_best.get("run_id") or ""),
                    str(tree_best.get("reason") or ""),
                )

        current_prom: Optional[Tuple[str, str, str]] = None
        sync_prom_seq = 0
        for ev in trace_store._load_events_unlocked():
            if str(ev.get("event_id") or "").startswith("oh:promote-sync:"):
                sync_prom_seq += 1
            if ev.get("type") == "attempt_updated" and "promoted" in ev:
                ev_aid = str(ev.get("attempt_id") or "")
                if ev["promoted"] is True:
                    current_prom = (
                        ev_aid,
                        str(ev.get("promotion_run_id") or ""),
                        str(ev.get("promotion_reason") or ""),
                    )
                elif ev["promoted"] is False and current_prom is not None and current_prom[0] == ev_aid:
                    current_prom = None

        if desired_prom != current_prom:
            if desired_prom is None and current_prom is not None:
                clear_ev_id = f"oh:promote-sync:{sync_prom_seq + 1}:clear:{current_prom[0]}"
                trace_store.update_attempt(
                    attempt_id=current_prom[0],
                    actor=owner_actor,
                    event_id=clear_ev_id,
                    promoted=False,
                    ts_unknown=True,
                )
                existing_ids.add(clear_ev_id)
            elif desired_prom is not None:
                set_ev_id = f"oh:promote-sync:{sync_prom_seq + 1}:set:{desired_prom[0]}"
                trace_store.update_attempt(
                    attempt_id=desired_prom[0],
                    actor=owner_actor,
                    event_id=set_ev_id,
                    promoted=True,
                    promotion_run_id=desired_prom[1],
                    promotion_reason=desired_prom[2],
                    ts_unknown=True,
                )
                existing_ids.add(set_ev_id)

    after_events = trace_store.load_events()
    added_events = len(after_events) - before_count

    # Build strictly isolated per-comparison_identity groups (with same-group parent delta & within-group fastest).
    cand_order_idx = {cid: i for i, (cid, _) in enumerate(ordered_candidates)}
    tree_best_comp = tree_best.get("comparison") if isinstance(tree_best, dict) and isinstance(tree_best.get("comparison"), str) else None

    # Resolve coordinator promotion to AT MOST ONE comparison group:
    # - When `tree.best` names a `run_id`, require an exact match (never attribute promotion to a different run).
    # - Group-based fallback (exact plan -> unique historical hash -> declared-only -> single group) applies ONLY
    #   when `tree.best` omits `run_id`.
    promoted_group_key: Optional[str] = None
    if desired_prom is not None:
        prom_cid, prom_run_id, _ = desired_prom
        if prom_run_id:
            if prom_run_id in run_to_group_key and run_to_target_cand.get(prom_run_id) == prom_cid:
                promoted_group_key = run_to_group_key[prom_run_id]
        else:
            if tree_best_comp is not None:
                plan_key = f"plan:{tree_best_comp}"
                decl_key = f"declared:{tree_best_comp}"
                if plan_key in comparison_group_meta and prom_cid in (comparison_group_runs.get(plan_key) or {}):
                    promoted_group_key = plan_key
                else:
                    hist_matches = [
                        gk
                        for gk in comparison_group_order
                        if comparison_group_meta[gk].get("comparison_source") == "plan"
                        and comparison_group_meta[gk].get("previous_comparison_identity") == tree_best_comp
                        and prom_cid in (comparison_group_runs.get(gk) or {})
                    ]
                    if len(hist_matches) == 1:
                        promoted_group_key = hist_matches[0]
                    elif not hist_matches and decl_key in comparison_group_meta and prom_cid in (comparison_group_runs.get(decl_key) or {}):
                        promoted_group_key = decl_key
            elif len(comparison_group_order) == 1:
                only_gk = comparison_group_order[0]
                if prom_cid in (comparison_group_runs.get(only_gk) or {}):
                    promoted_group_key = only_gk

    comparison_groups_out: List[Dict[str, Any]] = []
    for g_idx, group_key in enumerate(comparison_group_order, start=1):
        gmeta = comparison_group_meta[group_key]
        is_comparable = gmeta.get("comparable_contract") is True
        raw_runs_by_cand = comparison_group_runs.get(group_key) or {}
        if not raw_runs_by_cand:
            continue
        sorted_cids = sorted(raw_runs_by_cand.keys(), key=lambda c: (cand_order_idx.get(c, 10**9), c))

        # Project one authoritative run per candidate in this group: if a candidate is promoted in this group
        # via a specific `run_id`, ALWAYS preserve that exact promoted run's evidence even if later retries ran!
        selected_entries: Dict[str, Dict[str, Any]] = {}
        for cid in sorted_cids:
            cand_runs = raw_runs_by_cand[cid]
            is_prom = bool(
                desired_prom is not None
                and desired_prom[0] == cid
                and group_key == promoted_group_key
            )
            chosen = cand_runs[-1]
            if is_prom and desired_prom is not None and desired_prom[1]:
                matched_prom = next((r for r in cand_runs if r["run_id"] == desired_prom[1]), None)
                if matched_prom is not None:
                    chosen = matched_prom
            entry = dict(chosen)
            entry["promoted"] = is_prom
            entry["promotion_reason"] = desired_prom[2] if (is_prom and desired_prom is not None) else None
            entry["run_count"] = len(cand_runs)
            if cand_runs[-1]["run_id"] != entry["run_id"]:
                entry["latest_run_id"] = cand_runs[-1]["run_id"]
            selected_entries[cid] = entry

        entries_out: List[Dict[str, Any]] = []
        fastest_cid: Optional[str] = None
        fastest_val: Optional[float] = None
        fastest_ver_cid: Optional[str] = None
        fastest_ver_val: Optional[float] = None
        promoted_in_group: Optional[str] = None

        for cid in sorted_cids:
            entry = selected_entries[cid]
            if entry["promoted"]:
                promoted_in_group = cid

            # Compute per-case delta strictly against parent_candidate in the SAME comparable contract group!
            parent_cid = entry.get("parent_candidate")
            parent_entry = selected_entries.get(parent_cid) if (is_comparable and isinstance(parent_cid, str)) else None
            cases_copy: Dict[str, Dict[str, Any]] = {}
            for case_id, cell in (entry.get("cases") or {}).items():
                cc = dict(cell)
                cc["delta_vs_parent_pct"] = None
                cc["regressed_vs_parent"] = False
                if parent_entry is not None:
                    pcell = (parent_entry.get("cases") or {}).get(case_id) or {}
                    cur_v = cc.get("stat_value")
                    par_v = pcell.get("stat_value")
                    if isinstance(cur_v, (int, float)) and isinstance(par_v, (int, float)) and par_v > 0:
                        dpct = round(((cur_v - par_v) / par_v) * 100.0, 2)
                        cc["delta_vs_parent_pct"] = dpct
                        cc["regressed_vs_parent"] = cur_v > par_v
                cases_copy[case_id] = cc
            entry["cases"] = cases_copy
            entries_out.append(entry)

            agg_v = entry.get("aggregate_metric")
            if is_comparable and isinstance(agg_v, (int, float)) and gmeta.get("performance_kind") != "none":
                if fastest_val is None or agg_v < fastest_val:
                    fastest_val = float(agg_v)
                    fastest_cid = cid
                if (
                    entry.get("eligible") is True
                    and entry.get("accuracy_status") == "passed"
                    and entry.get("performance_status") == "passed"
                    and (fastest_ver_val is None or agg_v < fastest_ver_val)
                ):
                    fastest_ver_val = float(agg_v)
                    fastest_ver_cid = cid

        gmeta_pub = {k: v for k, v in gmeta.items() if k != "previous_comparison_identity"}
        comparison_groups_out.append(
            {
                "group_id": f"G{g_idx}",
                **gmeta_pub,
                "fastest_candidate_id": fastest_cid,
                "fastest_verified_candidate_id": fastest_ver_cid,
                "promoted_candidate_id": promoted_in_group,
                "candidates": entries_out,
            }
        )

    operator_harness_view: Dict[str, Any] = {
        "schema": "agent-tracing/operator-harness-view@1",
        "project": {
            "project_id": project_id,
            "title": project_title,
            "operator": operator_name,
            "task_contract": str(tree.get("task_contract") or ""),
            "status": str(project_meta.get("status") or "active"),
            "owner": owner_actor,
            "tree_schema": str(tree_schema),
            "current_node": current_node_id,
            "promoted_candidate_id": desired_prom[0] if desired_prom else None,
            "promoted_reason": desired_prom[2] if desired_prom else None,
            "upstream_event_count": upstream_event_count,
            "last_upstream_event_id": last_upstream_event_id,
            "synced_at": sync_checked_at,
        },
        "strategy_nodes": strategy_nodes_out,
        "standalone_runs": standalone_runs,
        "knowledge": {
            "checked_at": sync_checked_at,
            "hot": hot_records,
            "cooled": cooled_records,
            "warnings": knowledge_warnings,
        },
        "comparison_groups": comparison_groups_out,
    }
    oh_content_sig = _short_digest(
        json.dumps(_strip_volatile_timestamps(operator_harness_view), sort_keys=True, ensure_ascii=False)
    )
    oh_changed = (prev_oh is None) or (oh_content_sig != prev_oh_sig)
    if oh_changed:
        with trace_store._lock():
            meta = trace_store.load_meta()
            meta["operator_harness"] = operator_harness_view
            meta["operator_harness_sig"] = oh_content_sig
            atomic_write_json(trace_store.meta_path, meta)
        meta_updated = True

    dag = build_dag(trace_store)

    viewer_path = trace_store.trace_dir / "index.html"
    viewer_resolved = str(viewer_path.resolve())
    prev_sync = _read_sync_state(trace_store)
    rstate = load_render_state(trace_store)
    current_meta_sig = (
        f"{dag.get('meta', {}).get('primary_metric')}|{dag.get('meta', {}).get('target')}"
        f"|{oh_content_sig}|{VIEWER_ASSETS_SIG}"
    )

    watermark_changed = (
        prev_sync is None
        or prev_sync.get("upstream_event_count") != upstream_event_count
        or prev_sync.get("last_upstream_event_id") != last_upstream_event_id
        or prev_sync.get("promoted_candidate_id") != dag.get("promoted_attempt_id")
    )
    rstate_ev_count = rstate.get("event_count") if isinstance(rstate, dict) else None
    render_stale = (
        not viewer_path.is_file()
        or rstate is None
        or rstate.get("output") != viewer_resolved
        or not isinstance(rstate_ev_count, int)
        or isinstance(rstate_ev_count, bool)
        or rstate_ev_count != len(after_events)
        or (prev_sync is not None and prev_sync.get("rendered_meta_sig") != current_meta_sig)
    )

    rendered = False
    if render and (added_events > 0 or watermark_changed or meta_updated or render_stale):
        html = render_html(dag)
        write_html_atomic(viewer_path, html)
        record_render_state(trace_store, viewer_path, dag)
        rendered = True

    rendered_meta_sig = (
        current_meta_sig
        if rendered
        else (prev_sync.get("rendered_meta_sig") if prev_sync else None)
    )
    sync_state = {
        "schema": "agent-tracing/harness-sync@1",
        "project_id": project_id,
        "project_dir": str(resolved_project_dir),
        "workspace_root": str(workspace_root),
        "trace_id": eff_trace_id,
        "tree_schema": tree_schema,
        "upstream_event_count": upstream_event_count,
        "last_upstream_event_id": last_upstream_event_id,
        "promoted_candidate_id": dag.get("promoted_attempt_id"),
        "promoted_reason": (dag.get("promoted_info") or {}).get("reason"),
        "best_attempt_id": dag.get("best_attempt_id"),
        "selected_attempt_id": dag.get("selected_attempt_id"),
        "rendered_meta_sig": rendered_meta_sig,
        "oh_content_sig": oh_content_sig,
        "warning_count": len(knowledge_warnings),
        "viewer_path": viewer_resolved,
        "synced_at": sync_checked_at,
    }
    if added_events > 0 or watermark_changed or meta_updated or rendered or prev_sync is None:
        with trace_store._lock():
            atomic_write_json(trace_store.trace_dir / SYNC_STATE_FILE, sync_state)

    return {
        "project_id": project_id,
        "project_dir": str(resolved_project_dir),
        "trace_id": eff_trace_id,
        "added_events": added_events,
        "total_events": len(after_events),
        "upstream_event_count": upstream_event_count,
        "last_upstream_event_id": last_upstream_event_id,
        "promoted_candidate_id": dag.get("promoted_attempt_id"),
        "promoted_reason": (dag.get("promoted_info") or {}).get("reason"),
        "best_attempt_id": dag.get("best_attempt_id"),
        "selected_attempt_id": dag.get("selected_attempt_id"),
        "strategy_node_count": len(strategy_nodes_out),
        "hot_count": len(hot_records),
        "cooled_count": len(cooled_records),
        "warning_count": len(knowledge_warnings),
        "rendered": rendered,
        "viewer_path": str(viewer_path.resolve()),
        "sync_state_path": str((trace_store.trace_dir / SYNC_STATE_FILE).resolve()),
    }
