"""Materialize an append-only event log into a structured DAG with phase profiling and blocks."""

from collections import defaultdict, deque
from datetime import datetime, timezone
import difflib
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from .primitives import PHASE_COLORS, VISUAL_CATEGORIES, PrimitiveRegistry, edge_meta, phase_color
from .store import TraceStore


def _parse_ts(ts: Optional[str]) -> Optional[float]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _is_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _merge_intervals(intervals: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
    if not intervals:
        return []
    ordered = sorted((s, e) for s, e in intervals if e > s)
    if not ordered:
        return []
    merged = [ordered[0]]
    for s, e in ordered[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


LONG_IDLE_PAUSE_S = 300.0
MAX_INLINE_CODE_CHARS = 32_768
MAX_INLINE_DIFF_CHARS = 32_768


def _norm_code_path(path: str, workspace_root: Optional[Path] = None) -> str:
    raw = (path or "").strip()
    if not raw:
        return ""
    if workspace_root is not None:
        try:
            ws = workspace_root.resolve()
            p = Path(raw)
            resolved = p.resolve() if p.is_absolute() else (ws / p).resolve()
            try:
                return resolved.relative_to(ws).as_posix()
            except ValueError:
                return resolved.as_posix()
        except OSError:
            pass
    norm = raw.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _count_unified_diff_lines(lines: List[str]) -> Tuple[int, int]:
    """Count added/removed payload lines inside diff hunks without confusing C++ `++i`/`--i` with headers."""
    added = 0
    removed = 0
    in_hunk = False
    n = len(lines)
    for i, ln in enumerate(lines):
        if ln.startswith("diff --git "):
            in_hunk = False
            continue
        if ln.startswith("--- ") and i + 1 < n and lines[i + 1].startswith("+++ "):
            in_hunk = False
            continue
        if ln.startswith("+++ ") and not in_hunk:
            continue
        if ln.startswith("@@ "):
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if ln.startswith("+"):
            added += 1
        elif ln.startswith("-"):
            removed += 1
    return added, removed


def _read_artifact_text(store: TraceStore, snap_name: Optional[str]) -> Optional[str]:
    if not snap_name or not store.trace_id:
        return None
    try:
        artifacts_root = store.artifacts_dir.resolve()
        snap_path = (store.artifacts_dir / str(snap_name)).resolve()
        if snap_path.parent != artifacts_root or not snap_path.is_file():
            return None
        raw = snap_path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:4096]:
        return None
    return raw.decode("utf-8", errors="replace")


def _truncate_text(text: str, limit: int) -> Tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def _find_ancestor_code_snapshot(
    attempt_id: str,
    norm_path: str,
    code_parents_by_att: Dict[str, List[str]],
    snapshots_by_att: Dict[str, Dict[str, Dict[str, Any]]],
    recorded_paths_by_att: Optional[Dict[str, Set[str]]] = None,
    basenames_by_att: Optional[Dict[str, Dict[str, List[str]]]] = None,
    *,
    allow_single_file_fallback: bool = False,
) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    direct_parents = code_parents_by_att.get(attempt_id, [])
    if not direct_parents:
        return None, None

    paths_by_att = recorded_paths_by_att if recorded_paths_by_att is not None else {
        aid: set(snaps.keys()) for aid, snaps in snapshots_by_att.items()
    }
    if basenames_by_att is None:
        basenames_by_att = {}
        for aid_k, pset in paths_by_att.items():
            idx: Dict[str, List[str]] = defaultdict(list)
            for p_item in pset:
                bname = Path(p_item).name
                if bname:
                    idx[bname].append(p_item)
            basenames_by_att[aid_k] = idx

    # Tier 1: exact normalized path match across `code_from` ancestors.
    visited: Set[str] = {attempt_id}
    queue: deque[str] = deque(direct_parents)
    while queue:
        parent_id = queue.popleft()
        if parent_id in visited:
            continue
        visited.add(parent_id)
        found = snapshots_by_att.get(parent_id, {}).get(norm_path)
        if found is not None:
            return parent_id, found
        if norm_path in paths_by_att.get(parent_id, set()):
            # Ancestor recorded this exact path without a current snapshot; do not fall through past it.
            continue
        for gp in code_parents_by_att.get(parent_id, []):
            if gp not in visited:
                queue.append(gp)

    # Tier 2: unique basename match at the nearest eligible depth across `code_from` ancestors.
    cur_paths = paths_by_att.get(attempt_id, set())
    cur_name = Path(norm_path).name
    same_name_in_cur = len(basenames_by_att.get(attempt_id, {}).get(cur_name, ())) if cur_name else 0
    if cur_name and same_name_in_cur == 1:
        visited = {attempt_id}
        level: List[str] = list(dict.fromkeys(direct_parents))
        while level:
            level_matches: List[Tuple[str, Dict[str, Any]]] = []
            level_ambiguous = False
            next_level: List[str] = []
            for parent_id in level:
                if parent_id in visited:
                    continue
                visited.add(parent_id)
                anc_snaps = snapshots_by_att.get(parent_id, {})
                name_paths = basenames_by_att.get(parent_id, {}).get(cur_name, ())
                if len(name_paths) == 1:
                    snap = anc_snaps.get(name_paths[0])
                    if snap is not None:
                        level_matches.append((parent_id, snap))
                    else:
                        # Ancestor recorded this exact basename without a copied snapshot; do not skip past it.
                        level_ambiguous = True
                    continue
                if len(name_paths) > 1:
                    level_ambiguous = True
                    continue
                for gp in code_parents_by_att.get(parent_id, []):
                    if gp not in visited and gp not in next_level:
                        next_level.append(gp)
            if level_matches or level_ambiguous:
                if not level_ambiguous and len(level_matches) == 1:
                    return level_matches[0]
                return None, None
            level = next_level

    # Tier 3: single-file cross-path fallback at the nearest eligible depth when both child and
    # ancestor recorded exactly one code file sharing a non-empty extension (e.g. groupedgemm.py -> a6.py).
    cur_suffix = Path(norm_path).suffix.lower()
    if allow_single_file_fallback and len(cur_paths) == 1 and cur_suffix:
        visited = {attempt_id}
        level = list(dict.fromkeys(direct_parents))
        while level:
            level_matches = []
            level_ambiguous = False
            next_level = []
            for parent_id in level:
                if parent_id in visited:
                    continue
                visited.add(parent_id)
                anc_paths = paths_by_att.get(parent_id, set())
                anc_snaps = snapshots_by_att.get(parent_id, {})
                if len(anc_paths) == 1:
                    only_norm_p = next(iter(anc_paths))
                    only_snap = anc_snaps.get(only_norm_p)
                    if Path(only_norm_p).suffix.lower() == cur_suffix:
                        if only_snap is not None:
                            level_matches.append((parent_id, only_snap))
                        else:
                            level_ambiguous = True
                    continue
                if len(anc_paths) > 1:
                    # Do not hop past a multi-file parent to guess against an older ancestor.
                    continue
                for gp in code_parents_by_att.get(parent_id, []):
                    if gp not in visited and gp not in next_level:
                        next_level.append(gp)
            if level_matches or level_ambiguous:
                if not level_ambiguous and len(level_matches) == 1:
                    return level_matches[0]
                return None, None
            level = next_level

    return None, None


def _uncovered_gaps(start: float, end: float, cuts: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
    """Return uncovered sub-intervals of [start, end] after subtracting merged `cuts`."""
    if end <= start:
        return []
    gaps: List[Tuple[float, float]] = []
    cursor = start
    for cs, ce in cuts:
        if ce <= cursor:
            continue
        if cs >= end:
            break
        if cs > cursor:
            gaps.append((cursor, min(cs, end)))
        cursor = max(cursor, min(ce, end))
        if cursor >= end:
            break
    if cursor < end:
        gaps.append((cursor, end))
    return gaps


def _subtract_intervals(start: float, end: float, cuts: List[Tuple[float, float]]) -> float:
    """Return total duration within [start, end] not covered by any interval in merged `cuts`."""
    return sum(ge - gs for gs, ge in _uncovered_gaps(start, end, cuts))


def _auto_fold_loops(items: List[Dict[str, Any]], explicit_item_ids: Set[str]) -> List[Dict[str, Any]]:
    """Detect consecutive ungrouped write/compile/eval fix cycles inside an attempt.

    Never mutates raw items; returns auto-detected loop blocks tagged with auto_grouped=True.
    """
    check_primitives = {"compile", "eval_accuracy", "eval_perf"}
    cycle_primitives = check_primitives | {"write_kernel"}
    bridge_primitives = {"wait_device", "run_profiler", "run_simulator"}
    runs: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    last_check = 0

    for item in items:
        if item["id"] not in explicit_item_ids:
            prim = item.get("primitive")
            is_evidence = item.get("kind") == "evidence"
            if not is_evidence and prim in cycle_primitives:
                current.append(item)
                if prim in check_primitives:
                    last_check = len(current)
                continue
            if is_evidence or prim in bridge_primitives:
                if current:
                    current.append(item)
                continue
        if last_check:
            runs.append(current[:last_check])
        current = []
        last_check = 0
    if last_check:
        runs.append(current[:last_check])

    auto_blocks: List[Dict[str, Any]] = []
    block_idx = 1
    for run in runs:
        # A write or compile after a check starts the next iteration.
        iterations: List[List[Dict[str, Any]]] = []
        cur_iter: List[Dict[str, Any]] = []
        seen_check = False
        for item in run:
            prim = item.get("primitive") if item.get("kind") != "evidence" else None
            if seen_check and prim in {"write_kernel", "compile"}:
                iterations.append(cur_iter)
                cur_iter = []
                seen_check = False
            cur_iter.append(item)
            if prim in check_primitives:
                seen_check = True
        iterations.append(cur_iter)
        if len(iterations) < 2:
            continue
        auto_blocks.append(
            {
                "id": f"AUTO-LOOP-{block_idx}",
                "kind": "loop",
                "title": f"编译/验证迭代 ({len(iterations)} 轮)",
                "auto_grouped": True,
                "summary": f"自动识别 {len(iterations)} 轮连续修改/编译/评测迭代",
                "iterations": [
                    {
                        "iteration": i + 1,
                        "status": _iteration_status(it),
                        "item_ids": [x["id"] for x in it],
                    }
                    for i, it in enumerate(iterations)
                ],
                "item_ids": [x["id"] for x in run],
            }
        )
        block_idx += 1
    return auto_blocks


def _wait_covered_by_perf(wait_case: str, perf_pass_cases: Set[str]) -> bool:
    """Return True if an optional `wait_device` on `wait_case` is covered by a passing `eval_perf`.

    A case-specific wait (`case="A"`) is only covered by a passing `eval_perf` on case `"A"`
    (or a case-less whole-suite `eval_perf`), never by a different case `"B"`.
    A whole-attempt wait (`case=""`) is covered once any `eval_perf` passed.
    """
    if wait_case == "":
        return bool(perf_pass_cases)
    return wait_case in perf_pass_cases or "" in perf_pass_cases


def _item_outcome_time(it: Dict[str, Any]) -> Optional[float]:
    """Return the calibrated execution epoch for resolving chronological check outcomes.

    Returns None when the item has no known execution time (e.g. `ts_unknown` without `ended_at`/`started_at`),
    so untimed records fall back deterministically to event order.
    """
    end_ep = _parse_ts(it.get("ended_at"))
    if end_ep is not None:
        return end_ep
    start_ep = _parse_ts(it.get("started_at"))
    if start_ep is not None:
        return start_ep
    if it.get("ts_unknown"):
        return None
    return _parse_ts(it.get("ts"))


def _is_newer_item(
    candidate: Dict[str, Any],
    existing: Dict[str, Any],
    *,
    preserve_order: bool = False,
) -> bool:
    """Return True if `candidate` should supersede `existing` for the same (primitive, case) check."""
    if preserve_order:
        return True
    cand_t = _item_outcome_time(candidate)
    prev_t = _item_outcome_time(existing)
    if cand_t is not None and prev_t is not None:
        return cand_t >= prev_t
    return True


def _iteration_status(items: List[Dict[str, Any]], *, preserve_order: bool = False) -> str:
    # Track the latest status per (primitive, case) using calibrated execution time so
    # historical out-of-order imports never overwrite a newer retry, while a passing
    # different case never clears another case's failure.
    core_checks = {"compile", "eval_accuracy", "eval_perf", "wait_device"}
    latest_item_by_check: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for x in items:
        st = x.get("status")
        if not st:
            continue
        if x.get("role") in {"reference", "control"}:
            continue
        prim = x.get("primitive")
        if prim in core_checks or x.get("kind") == "result":
            key = (prim or x.get("id", "result"), str(x.get("case") or ""))
            prev = latest_item_by_check.get(key)
            if prev is None or _is_newer_item(x, prev, preserve_order=preserve_order):
                latest_item_by_check[key] = x
    latest_by_check: Dict[Tuple[str, str], str] = {
        k: str(v.get("status") or "").lower() for k, v in latest_item_by_check.items()
    }

    if latest_by_check:
        perf_pass_cases = {
            k_case
            for (k_prim, k_case), v in latest_by_check.items()
            if k_prim == "eval_perf" and v in {"pass", "passed", "improved"}
        }
        fatal_fail = any(
            v in {"fail", "failed", "error"}
            and not (k_prim == "wait_device" and _wait_covered_by_perf(k_case, perf_pass_cases))
            for (k_prim, k_case), v in latest_by_check.items()
        )
        blocking_vals = [
            v for (k_prim, k_case), v in latest_by_check.items()
            if v in {"blocked", "timeout"}
            and not (k_prim == "wait_device" and _wait_covered_by_perf(k_case, perf_pass_cases))
        ]
        statuses = list(latest_by_check.values())
    else:
        statuses = [
            str(x.get("status")).lower()
            for x in items
            if x.get("status") and x.get("role") not in {"reference", "control"}
        ]
        fatal_fail = any(s in {"fail", "failed", "error"} for s in statuses)
        blocking_vals = [s for s in statuses if s in {"blocked", "timeout"}]

    if fatal_fail:
        return "failed"
    if blocking_vals:
        return "timeout" if all(v == "timeout" for v in blocking_vals) else "blocked"
    if any(s in {"pass", "passed", "improved", "ok"} for s in statuses):
        return "passed"
    if any(s == "regressed" for s in statuses):
        return "regressed"
    return "neutral"


def _compute_layout(attempt_ids: List[str], edges: List[Dict[str, Any]]) -> Dict[str, Dict[str, int]]:
    """Assign deterministic topological layers (column) and row order for DAG nodes."""
    id_set = set(attempt_ids)
    preds: Dict[str, List[str]] = {aid: [] for aid in attempt_ids}
    succs: Dict[str, List[str]] = {aid: [] for aid in attempt_ids}
    indeg: Dict[str, int] = {aid: 0 for aid in attempt_ids}

    for edge in edges:
        src, dst = edge["source"], edge["target"]
        if src in id_set and dst in id_set and src != dst:
            if src not in preds[dst]:
                preds[dst].append(src)
                succs[src].append(dst)
                indeg[dst] += 1

    layer: Dict[str, int] = {aid: 0 for aid in attempt_ids}
    q = deque([aid for aid in attempt_ids if indeg[aid] == 0])
    visited: Set[str] = set()
    while q:
        node = q.popleft()
        visited.add(node)
        for nxt in succs[node]:
            layer[nxt] = max(layer[nxt], layer[node] + 1)
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                q.append(nxt)

    # Handle any cycles gracefully by placing remaining nodes in order.
    for aid in attempt_ids:
        if aid not in visited:
            parent_layers = [layer[p] for p in preds[aid] if p in visited]
            layer[aid] = (max(parent_layers) + 1) if parent_layers else 0

    by_layer: Dict[int, List[str]] = defaultdict(list)
    for aid in attempt_ids:
        by_layer[layer[aid]].append(aid)

    layout: Dict[str, Dict[str, int]] = {}
    for col, nodes in sorted(by_layer.items()):
        for row, aid in enumerate(nodes):
            layout[aid] = {"layer": col, "order": row}
    return layout


_NON_VERIFIED_EVIDENCE_QUALITIES = {"diagnostic", "insufficient", "blocked"}
_NON_MEASURED_RESULT_STATUSES = {"blocked", "timeout", "skipped", "fail", "failed", "error", "unknown"}
_NON_PERF_METRIC_PRIMITIVES = {"compile", "eval_accuracy", "wait_device"}


def _latest_items_by_case(
    items_list: List[Dict[str, Any]],
    *,
    preserve_order: bool = False,
) -> List[Dict[str, Any]]:
    """Return the chronologically latest item per distinct `case` (empty string for case-less checks)."""
    latest: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for it in items_list:
        ck = str(it.get("case") or "")
        if ck not in latest:
            order.append(ck)
            latest[ck] = it
        elif _is_newer_item(it, latest[ck], preserve_order=preserve_order):
            latest[ck] = it
    return [latest[ck] for ck in order]


def _is_measured_metric_source(
    att: Dict[str, Any],
    metric_key: str,
    *,
    primary_metric: Optional[str] = None,
) -> bool:
    src = (att.get("metric_sources") or {}).get(metric_key) or {}
    if src.get("kind") in {"result", "action", "evidence"} and src.get("status") in _NON_MEASURED_RESULT_STATUSES:
        return False
    if (
        metric_key != primary_metric
        and src.get("kind") != "attempt_updated"
        and src.get("primitive") in _NON_PERF_METRIC_PRIMITIVES
    ):
        return False
    return True


def _select_best_attempt(
    attempts: List[Dict[str, Any]],
    primary_metric: Optional[str],
    lower_is_better: bool,
    require_accuracy: bool = False,
) -> Optional[str]:
    candidates = [a for a in attempts if a.get("status") in {"passed", "improved"}]
    if require_accuracy:
        candidates = [
            a for a in candidates
            if a.get("accuracy_status") == "passed"
            and (a.get("accuracy_summary") or {}).get("evidence_quality") not in _NON_VERIFIED_EVIDENCE_QUALITIES
            and a.get("evidence_quality") not in _NON_VERIFIED_EVIDENCE_QUALITIES
        ]
    if not candidates:
        return None
    metric_key = primary_metric
    if not metric_key:
        for guess, lower in (("latency_ms", True), ("time_ms", True), ("speedup", False), ("tflops", False)):
            if any(
                _is_number(a.get("metrics", {}).get(guess))
                and _is_measured_metric_source(a, guess, primary_metric=primary_metric)
                for a in candidates
            ):
                metric_key = guess
                lower_is_better = lower
                break
    if not metric_key:
        return None
    scored = [
        a for a in candidates
        if _is_number(a.get("metrics", {}).get(metric_key))
        and _is_measured_metric_source(a, metric_key, primary_metric=primary_metric)
        and (
            not require_accuracy
            or (a.get("metric_sources") or {}).get(metric_key, {}).get("evidence_quality")
            not in _NON_VERIFIED_EVIDENCE_QUALITIES
        )
    ]
    if not scored:
        return None
    best = min(scored, key=lambda a: a["metrics"][metric_key]) if lower_is_better else max(
        scored, key=lambda a: a["metrics"][metric_key]
    )
    return best["id"]


def _trace_ancestors(
    target_id: Optional[str],
    edges: List[Dict[str, Any]],
    causal_only: bool = True,
) -> List[str]:
    if not target_id:
        return []
    parents: Dict[str, List[str]] = defaultdict(list)
    for e in edges:
        if causal_only and e.get("kind") == "code":
            continue
        parents[e["target"]].append(e["source"])
    visited: Set[str] = set()
    stack = [target_id]
    while stack:
        cur = stack.pop()
        if cur in visited:
            continue
        visited.add(cur)
        for p in parents.get(cur, []):
            if p not in visited:
                stack.append(p)
    return sorted(visited)


def build_dag(store: TraceStore) -> Dict[str, Any]:
    """Materialize the trace event log into a full DAG + phase profiling model."""
    meta = store.load_meta()
    explicit_timing_only = meta.get("timing_mode") == "explicit_spans_only"
    events = store.load_events()

    registry = PrimitiveRegistry()
    attempts_map: Dict[str, Dict[str, Any]] = {}
    attempt_order: List[str] = []
    selected_attempt_id: Optional[str] = None
    promoted_attempt_id: Optional[str] = None
    promoted_info: Optional[Dict[str, Any]] = None
    item_to_attempt: Dict[str, Optional[str]] = {}
    global_items: List[Dict[str, Any]] = []
    raw_edges: List[Dict[str, Any]] = []

    # Track explicit blocks, phase spans, and token usage
    blocks_map: Dict[str, Dict[str, Any]] = {}
    phase_starts: Dict[str, Dict[str, Any]] = {}
    phase_spans: List[Dict[str, Any]] = []
    attempt_last_ts: Dict[str, Tuple[float, str]] = {}

    def _empty_usage() -> Dict[str, Any]:
        return {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "reasoning_tokens": 0,
            "total_tokens": 0,
            "cost_usd": 0.0,
            "calls": 0,
            "models": [],
        }

    def _accum_usage(target: Dict[str, Any], ev: Dict[str, Any]) -> None:
        target["input_tokens"] += int(ev.get("input_tokens") or 0)
        target["output_tokens"] += int(ev.get("output_tokens") or 0)
        target["cache_read_tokens"] += int(ev.get("cache_read_tokens") or 0)
        target["cache_write_tokens"] += int(ev.get("cache_write_tokens") or 0)
        target["reasoning_tokens"] += int(ev.get("reasoning_tokens") or 0)
        target["total_tokens"] += int(ev.get("total_tokens") or 0)
        if _is_number(ev.get("cost_usd")):
            target["cost_usd"] = round(target["cost_usd"] + float(ev["cost_usd"]), 6)
        target["calls"] += 1
        model = ev.get("model")
        if model and model not in target["models"]:
            target["models"].append(model)

    global_usage: Dict[str, Any] = _empty_usage()
    usage_by_model: Dict[str, Dict[str, Any]] = {}

    def _bump_attempt_ts(aid: Optional[str], ts: Optional[str]) -> None:
        if not aid or aid not in attempts_map or not ts:
            return
        ep = _parse_ts(ts)
        if ep is None:
            return
        prev = attempt_last_ts.get(aid)
        if prev is None or ep >= prev[0]:
            attempt_last_ts[aid] = (ep, ts)
            attempts_map[aid]["updated_at"] = ts

    def _activity_ts(ev: Dict[str, Any]) -> Optional[str]:
        return None if ev.get("ts_unknown") else ev.get("ts")

    # Track the latest active revision for each `source_key` so revised upstream runs
    # keep full append-only audit history while projecting only the current revision
    # into candidate rankings, checks, measurements, status, and timing totals.
    latest_rev_by_source: Dict[str, str] = {}
    for ev in events:
        sk = ev.get("source_key")
        sr = ev.get("source_revision")
        if isinstance(sk, str) and sk and isinstance(sr, str) and sr:
            latest_rev_by_source[sk] = sr

    def _is_superseded(ev: Dict[str, Any]) -> bool:
        sk = ev.get("source_key")
        sr = ev.get("source_revision")
        return bool(isinstance(sk, str) and sk and isinstance(sr, str) and sr and latest_rev_by_source.get(sk) != sr)

    for ev in events:
        etype = ev.get("type")
        ev_ts = _activity_ts(ev)
        superseded = _is_superseded(ev)
        if etype == "primitive_registered":
            registry.register(
                name=ev["name"],
                category=ev.get("category", "custom"),
                label=ev.get("label"),
                icon=ev.get("icon", "tag"),
                default_phase=ev.get("default_phase"),
                description=ev.get("description"),
            )
        elif etype == "attempt_created":
            aid = ev["attempt_id"]
            if aid in attempts_map:
                att = attempts_map[aid]
                if not att.get("title") and ev.get("title"):
                    att["title"] = ev["title"]
                if not att.get("hypothesis") and ev.get("hypothesis"):
                    att["hypothesis"] = ev["hypothesis"]
                if not att.get("git") and ev.get("git"):
                    att["git"] = ev["git"]
                for t in ev.get("tags") or []:
                    if t not in att["tags"]:
                        att["tags"].append(t)
                _bump_attempt_ts(aid, ev_ts)
            else:
                attempt_order.append(aid)
                attempts_map[aid] = {
                    "id": aid,
                    "title": ev.get("title", aid),
                    "hypothesis": ev.get("hypothesis", ""),
                    "status": "running",
                    "_explicit_status": False,
                    "_check_statuses": {},
                    "_check_items": {},
                    "_metric_items": {},
                    "summary": "",
                    "abandon_reason": "",
                    "evidence_quality": None,
                    "evidence_quality_inferred": False,
                    "evidence_quality_source": None,
                    "blocked_reason": "",
                    "blocked_events": [],
                    "actor": ev.get("actor", "main"),
                    "created_at": ev_ts,
                    "updated_at": ev_ts,
                    "tags": list(ev.get("tags") or []),
                    "git": ev.get("git"),
                    "metrics": {},
                    "metric_sources": {},
                    "items": [],
                    "explicit_blocks": [],
                    "timeline": [],
                    "phase_summary": {},
                    "usage": _empty_usage(),
                }
                _bump_attempt_ts(aid, ev_ts)
        elif etype == "attempt_updated":
            aid = ev.get("attempt_id")
            if aid in attempts_map and not superseded:
                att = attempts_map[aid]
                if "status" in ev:
                    att["status"] = ev["status"]
                    att["_explicit_status"] = True
                if "hypothesis" in ev:
                    att["hypothesis"] = ev["hypothesis"]
                if "summary" in ev:
                    att["summary"] = ev["summary"]
                if "abandon_reason" in ev:
                    att["abandon_reason"] = ev["abandon_reason"]
                if "evidence_quality" in ev:
                    att["evidence_quality"] = ev["evidence_quality"]
                    att["evidence_quality_inferred"] = False
                    att["evidence_quality_source"] = "attempt_updated"
                if "blocked_reason" in ev:
                    att["blocked_reason"] = ev["blocked_reason"]
                if "selected" in ev:
                    if ev["selected"] is True:
                        selected_attempt_id = aid
                    elif ev["selected"] is False and selected_attempt_id == aid:
                        selected_attempt_id = None
                if "promoted" in ev:
                    if ev["promoted"] is True:
                        promoted_attempt_id = aid
                        promoted_info = {
                            "attempt_id": aid,
                            "run_id": ev.get("promotion_run_id") or "",
                            "reason": ev.get("promotion_reason") or "",
                            "ts": ev_ts,
                        }
                    elif ev["promoted"] is False and promoted_attempt_id == aid:
                        promoted_attempt_id = None
                        promoted_info = None
                if ev.get("metrics"):
                    upd_cand = {"ts": ev_ts, "ts_unknown": bool(ev.get("ts_unknown"))}
                    for mk, mv in ev["metrics"].items():
                        prev_m = att["_metric_items"].get(mk)
                        if prev_m is None or _is_newer_item(upd_cand, prev_m, preserve_order=explicit_timing_only):
                            att["_metric_items"][mk] = upd_cand
                            att["metrics"][mk] = mv
                            src_info: Dict[str, Any] = {
                                "source": ev.get("event_id"),
                                "kind": "attempt_updated",
                                "ts": ev_ts,
                            }
                            if ev.get("evidence_quality"):
                                src_info["evidence_quality"] = ev["evidence_quality"]
                            att["metric_sources"][mk] = src_info
                _bump_attempt_ts(aid, ev_ts)
        elif etype in ("action_recorded", "evidence_recorded", "result_recorded"):
            kind_map = {
                "action_recorded": "action",
                "evidence_recorded": "evidence",
                "result_recorded": "result",
            }
            item_kind = kind_map[etype]
            prim_name = ev.get("primitive") or ("analyze" if item_kind == "evidence" else "eval_perf")
            prim_spec = registry.resolve(prim_name)
            aid = ev.get("attempt_id")
            # Operator Harness hot/cooled records belong to strategy nodes, never guessed candidates
            # (reconciles legacy v1 traces that previously attached `oh:hot:*` / `oh:cooled:*` to an attempt).
            if (
                isinstance(meta.get("operator_harness"), dict)
                and str(ev.get("event_id") or "").startswith(("oh:hot:", "oh:cooled:"))
                and prim_name in ("produce_hot_knowledge", "cite_knowledge")
            ):
                aid = None
            item = {
                "id": ev["item_id"],
                "kind": item_kind,
                "attempt_id": aid,
                "primitive": prim_name,
                "primitive_label": prim_spec["label"],
                "category": prim_spec["category"],
                "icon": prim_spec["icon"],
                "title": ev.get("title", ""),
                "target": ev.get("target") or ev.get("source") or "",
                "detail": ev.get("detail") or ev.get("summary") or "",
                "status": ev.get("status", "ok" if item_kind != "evidence" else "info"),
                "error": ev.get("error", ""),
                "metrics": ev.get("metrics") or {},
                "artifacts": ev.get("artifacts") or [],
                "phase": ev.get("phase") or prim_spec.get("default_phase"),
                "duration_s": ev.get("duration_s"),
                "started_at": ev.get("started_at"),
                "ended_at": ev.get("ended_at"),
                "block_id": ev.get("block_id"),
                "iteration": ev.get("iteration"),
                "branch": ev.get("branch"),
                "actor": ev.get("actor", "main"),
                "ts": ev_ts,
            }
            if ev.get("measurements"):
                item["measurements"] = ev["measurements"]
            if ev.get("evidence_quality"):
                item["evidence_quality"] = ev["evidence_quality"]
            if ev.get("case"):
                item["case"] = ev["case"]
            if ev.get("role"):
                item["role"] = ev["role"]
            if ev.get("ts_unknown"):
                item["ts_unknown"] = True
            if superseded:
                item["superseded"] = True
            is_ref_item = item.get("role") in {"reference", "control"}
            item_to_attempt[item["id"]] = aid
            if aid in attempts_map:
                att = attempts_map[aid]
                att["items"].append(item)
                if not superseded and not is_ref_item:
                    if not ev.get("ts_unknown") or ev.get("ended_at"):
                        _bump_attempt_ts(aid, ev.get("ended_at") or ev_ts)
                    if item["metrics"]:
                        for mk, mv in item["metrics"].items():
                            prev_m = att["_metric_items"].get(mk)
                            if prev_m is None or _is_newer_item(item, prev_m, preserve_order=explicit_timing_only):
                                att["_metric_items"][mk] = item
                                att["metrics"][mk] = mv
                                src_info = {
                                    "source": item["id"],
                                    "kind": item_kind,
                                    "primitive": item["primitive"],
                                    "status": str(item.get("status") or "").lower(),
                                    "ts": item["ts"],
                                }
                                if item.get("evidence_quality"):
                                    src_info["evidence_quality"] = item["evidence_quality"]
                                att["metric_sources"][mk] = src_info
                    if item_kind == "result":
                        st = str(item["status"] or "").lower()
                        checks = att["_check_statuses"]
                        check_items = att["_check_items"]
                        if prim_name in {"compile", "eval_accuracy", "eval_perf", "wait_device"}:
                            check_key: Any = (prim_name, str(item.get("case") or ""))
                        else:
                            check_key = item["id"]
                        prev_check_item = check_items.get(check_key)
                        if prev_check_item is None or _is_newer_item(item, prev_check_item, preserve_order=explicit_timing_only):
                            check_items[check_key] = item
                            checks[check_key] = st
                        if not att.get("_explicit_status"):
                            # An unresolved compile or accuracy failure/block (including on any distinct case)
                            # must never be masked by a passing benchmark or a different passing case;
                            # an optional wait_device only stays non-fatal when matching eval_perf passed.
                            perf_pass_cases = {
                                k[1]
                                for k, v in checks.items()
                                if isinstance(k, tuple) and k[0] == "eval_perf" and v in ("pass", "passed", "improved")
                            }
                            fatal_fail = any(
                                v in ("fail", "failed", "error")
                                and not (isinstance(k, tuple) and k[0] == "wait_device" and _wait_covered_by_perf(k[1], perf_pass_cases))
                                for k, v in checks.items()
                            )
                            blocking_vals = [
                                v for k, v in checks.items()
                                if v in ("blocked", "timeout")
                                and not (isinstance(k, tuple) and k[0] == "wait_device" and _wait_covered_by_perf(k[1], perf_pass_cases))
                            ]
                            if fatal_fail:
                                att["status"] = "failed"
                            elif blocking_vals:
                                att["status"] = "timeout" if all(v == "timeout" for v in blocking_vals) else "blocked"
                            elif any(v == "regressed" for v in checks.values()):
                                att["status"] = "regressed"
                            elif any(v == "improved" for v in checks.values()):
                                att["status"] = "improved"
                            elif any(v in ("pass", "passed") for v in checks.values()):
                                att["status"] = "passed"
            else:
                global_items.append(item)

            if superseded:
                continue

            # Record timed span if duration or start/end timestamps exist
            dur = item["duration_s"]
            s_ts = _parse_ts(item["started_at"])
            e_ts = _parse_ts(item["ended_at"])
            if dur is None and s_ts is not None and e_ts is not None and e_ts >= s_ts:
                dur = round(e_ts - s_ts, 4)
                item["duration_s"] = dur
            if dur is not None and dur >= 0:
                if (explicit_timing_only or ev.get("ts_unknown")) and (s_ts is None or e_ts is None):
                    # Elapsed-only receipt or unknown event timestamp: keep real duration for
                    # phase/attempt totals, but never anchor the execution bar onto import time.
                    start_epoch = s_ts
                    end_epoch = e_ts
                    inferred_start = False
                    started_str = item["started_at"]
                    ended_str = item["ended_at"]
                else:
                    end_epoch = e_ts if e_ts is not None else _parse_ts(item["ts"])
                    start_epoch = s_ts if s_ts is not None else (end_epoch - dur if end_epoch is not None else None)
                    inferred_start = s_ts is None
                    if item["started_at"]:
                        started_str = item["started_at"]
                    elif start_epoch is not None:
                        started_str = datetime.fromtimestamp(start_epoch, tz=timezone.utc).isoformat()
                    else:
                        started_str = item["ts"]
                    ended_str = item["ended_at"] or item["ts"]
                span_entry: Dict[str, Any] = {
                    "span_id": f"item-{item['id']}",
                    "attempt_id": aid,
                    "phase": item["phase"] or "other",
                    "label": item["title"] or item["primitive_label"],
                    "source": "item",
                    "item_id": item["id"],
                    "started_at": started_str,
                    "ended_at": ended_str,
                    "start_epoch": start_epoch,
                    "end_epoch": end_epoch,
                    "duration_s": round(float(dur), 4),
                    "actor": item["actor"],
                    "inferred_start": inferred_start,
                    "open": False,
                }
                if item.get("role"):
                    span_entry["role"] = item["role"]
                if item.get("case"):
                    span_entry["case"] = item["case"]
                phase_spans.append(span_entry)
        elif etype == "edge_added":
            raw_edges.append(
                {
                    "id": ev["event_id"],
                    "source": ev["source"],
                    "target": ev["target"],
                    "type": ev.get("edge_type", "motivated_by"),
                    "reason": ev.get("reason", ""),
                    "actor": ev.get("actor", "main"),
                    "ts": ev_ts,
                    "auto_inferred": False,
                }
            )
        elif etype == "phase_started":
            phase_starts[ev["span_id"]] = ev
            _bump_attempt_ts(ev.get("attempt_id"), ev.get("ts"))
        elif etype == "phase_ended":
            sid = ev.get("span_id")
            start_ev = phase_starts.pop(sid, None)
            if start_ev is not None:
                _bump_attempt_ts(start_ev.get("attempt_id"), ev.get("ts"))
                s_epoch = _parse_ts(start_ev.get("ts"))
                e_epoch = _parse_ts(ev.get("ts"))
                dur = round(max(0.0, e_epoch - s_epoch), 4) if (s_epoch is not None and e_epoch is not None) else 0.0
                phase_spans.append(
                    {
                        "span_id": sid,
                        "attempt_id": start_ev.get("attempt_id"),
                        "phase": start_ev.get("phase", "other"),
                        "label": start_ev.get("label") or start_ev.get("phase", "other"),
                        "source": "phase",
                        "started_at": start_ev.get("ts"),
                        "ended_at": ev.get("ts"),
                        "start_epoch": s_epoch,
                        "end_epoch": e_epoch,
                        "duration_s": dur,
                        "actor": start_ev.get("actor", "main"),
                        "auto_closed": bool(ev.get("auto_closed")),
                        "open": False,
                    }
                )
        elif etype == "block_started":
            bid = ev["block_id"]
            blk = {
                "id": bid,
                "kind": ev.get("kind", "loop"),
                "title": ev.get("title", bid),
                "attempt_id": ev.get("attempt_id"),
                "parent_block_id": ev.get("parent_block_id"),
                "branch": ev.get("branch"),
                "auto_grouped": False,
                "summary": "",
                "item_ids": [],
                "started_at": ev.get("ts"),
                "ended_at": None,
            }
            blocks_map[bid] = blk
            if blk["attempt_id"] in attempts_map:
                attempts_map[blk["attempt_id"]]["explicit_blocks"].append(blk)
        elif etype == "block_ended":
            bid = ev.get("block_id")
            if bid in blocks_map:
                blocks_map[bid]["summary"] = ev.get("summary", "")
                blocks_map[bid]["ended_at"] = ev.get("ts")
        elif etype == "usage_recorded":
            _accum_usage(global_usage, ev)
            mname = ev.get("model") or "unknown"
            if mname not in usage_by_model:
                usage_by_model[mname] = _empty_usage()
            _accum_usage(usage_by_model[mname], ev)
            aid = ev.get("attempt_id")
            if aid in attempts_map:
                _accum_usage(attempts_map[aid]["usage"], ev)

    # Materialize any still-open phase spans up to the latest observed timestamp for their attempt
    for sid, start_ev in phase_starts.items():
        aid = start_ev.get("attempt_id")
        s_epoch = _parse_ts(start_ev.get("ts"))
        last_info = attempt_last_ts.get(aid) if aid else None
        if s_epoch is not None and last_info is not None and last_info[0] >= s_epoch:
            e_epoch = last_info[0]
            ended_at = last_info[1]
            dur = round(max(0.0, e_epoch - s_epoch), 4)
        else:
            e_epoch = s_epoch
            ended_at = None
            dur = 0.0
        phase_spans.append(
            {
                "span_id": sid,
                "attempt_id": aid,
                "phase": start_ev.get("phase", "other"),
                "label": start_ev.get("label") or start_ev.get("phase", "other"),
                "source": "phase",
                "started_at": start_ev.get("ts"),
                "ended_at": ended_at,
                "start_epoch": s_epoch,
                "end_epoch": e_epoch,
                "duration_s": dur,
                "actor": start_ev.get("actor", "main"),
                "auto_closed": False,
                "open": True,
            }
        )

    # Resolve edges: normalize item-level references up to their owning Attempt for the Global Graph,
    # while keeping raw source/target refs for detail inspection.
    edges: List[Dict[str, Any]] = []
    seen_pairs: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for re_edge in raw_edges:
        raw_src = re_edge["source"]
        raw_dst = re_edge["target"]
        src_attempt = raw_src if raw_src in attempts_map else item_to_attempt.get(raw_src)
        dst_attempt = raw_dst if raw_dst in attempts_map else item_to_attempt.get(raw_dst)
        em = edge_meta(re_edge["type"])
        if src_attempt and dst_attempt and src_attempt != dst_attempt:
            key = (src_attempt, dst_attempt, re_edge["type"])
            if key in seen_pairs:
                new_reason = (re_edge.get("reason") or "").strip()
                if new_reason:
                    seen_pairs[key]["reason"] = re_edge["reason"]
                continue
            edge_obj = {
                "id": re_edge["id"],
                "source": src_attempt,
                "target": dst_attempt,
                "raw_source": raw_src,
                "raw_target": raw_dst,
                "type": re_edge["type"],
                "kind": em["kind"],
                "label": em["label"],
                "color": em["color"],
                "style": em["style"],
                "reason": re_edge["reason"],
                "auto_inferred": False,
            }
            seen_pairs[key] = edge_obj
            edges.append(edge_obj)

    # Auto-detect `code_from` edges ONLY from exact Git parent commit match (never timestamps!)
    commit_to_attempts: Dict[str, List[str]] = defaultdict(list)
    for aid in attempt_order:
        git = attempts_map[aid].get("git") or {}
        if git.get("commit"):
            commit_to_attempts[git["commit"]].append(aid)

    for aid in attempt_order:
        git = attempts_map[aid].get("git") or {}
        parent_commit = git.get("parent_commit")
        if not parent_commit or parent_commit == git.get("commit"):
            continue
        parent_attempts = commit_to_attempts.get(parent_commit, [])
        for paid in parent_attempts:
            if paid == aid:
                continue
            key = (paid, aid, "code_from")
            if key in seen_pairs:
                continue
            em = edge_meta("code_from")
            edge_obj = {
                "id": f"git-{paid}-{aid}",
                "source": paid,
                "target": aid,
                "raw_source": paid,
                "raw_target": aid,
                "type": "code_from",
                "kind": em["kind"],
                "label": em["label"],
                "color": em["color"],
                "style": em["style"],
                "reason": f"Git parent commit {parent_commit[:8]}",
                "auto_inferred": True,
            }
            seen_pairs[key] = edge_obj
            edges.append(edge_obj)

    spans_by_attempt: Dict[Optional[str], List[Dict[str, Any]]] = defaultdict(list)
    for sp in phase_spans:
        spans_by_attempt[sp.get("attempt_id")].append(sp)

    attempt_windows: Dict[str, Tuple[float, float]] = {}
    windows_by_actor: Dict[str, List[Tuple[str, float, float]]] = defaultdict(list)
    for aid, att in attempts_map.items():
        work_epochs = [_parse_ts(att["created_at"])]
        for item in att["items"]:
            if item.get("role") in {"reference", "control"}:
                continue
            item_end = _parse_ts(item["ended_at"])
            if item_end is not None:
                work_epochs.append(item_end)
            elif not item.get("ts_unknown"):
                work_epochs.append(_parse_ts(item["ts"]))
            work_epochs.append(_parse_ts(item["started_at"]))
        for sp in spans_by_attempt.get(aid, []):
            if sp.get("role") in {"reference", "control"}:
                continue
            work_epochs.append(sp["start_epoch"])
            # Open spans have an estimated end, which can come from a metadata update.
            if not sp["open"]:
                work_epochs.append(sp["end_epoch"])
        observed = [epoch for epoch in work_epochs if epoch is not None]
        if observed:
            start, end = min(observed), max(observed)
            attempt_windows[aid] = (start, end)
            if end > start:
                windows_by_actor[att["actor"]].append((aid, start, end))

    global_phase_totals: Dict[str, float] = defaultdict(float)
    global_measured_phase_totals: Dict[str, float] = defaultdict(float)
    unattributed_timed_attempts_s = 0.0
    unattributed_untimed_attempts_s = 0.0
    timed_attempt_count = 0
    untimed_attempt_count = 0

    for aid in attempt_order:
        att = attempts_map[aid]
        items = att["items"]

        # Map items into explicit blocks
        explicit_item_ids: Set[str] = set()
        for item in items:
            bid = item.get("block_id")
            if bid and bid in blocks_map:
                blocks_map[bid]["item_ids"].append(item["id"])
                explicit_item_ids.add(item["id"])

        # Structure explicit blocks (group by iteration for loops, by branch for trees)
        structured_blocks: List[Dict[str, Any]] = []
        item_lookup = {it["id"]: it for it in items}
        for blk in att["explicit_blocks"]:
            blk_items = [item_lookup[i] for i in blk["item_ids"] if i in item_lookup]
            entry = dict(blk)
            if blk["kind"] == "loop":
                by_iter: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
                for idx, it in enumerate(blk_items):
                    it_no = it.get("iteration") or 1
                    by_iter[int(it_no)].append(it)
                entry["iterations"] = [
                    {
                        "iteration": k,
                        "status": _iteration_status(v, preserve_order=explicit_timing_only),
                        "item_ids": [x["id"] for x in v],
                    }
                    for k, v in sorted(by_iter.items())
                ]
            elif blk["kind"] == "tree":
                by_branch: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
                for it in blk_items:
                    bname = it.get("branch") or "default"
                    by_branch[bname].append(it)
                entry["branches"] = [
                    {
                        "branch": k,
                        "status": _iteration_status(v, preserve_order=explicit_timing_only),
                        "item_ids": [x["id"] for x in v],
                    }
                    for k, v in by_branch.items()
                ]
            structured_blocks.append(entry)

        auto_blocks = _auto_fold_loops(items, explicit_item_ids)
        att["blocks"] = structured_blocks + auto_blocks
        del att["explicit_blocks"]

        # Category buckets for clean visual grouping
        buckets: Dict[str, List[str]] = defaultdict(list)
        for item in items:
            buckets[item["category"]].append(item["id"])
        att["category_buckets"] = dict(buckets)

        # Phase timing summary & unattributed gap computation.
        # Within the same actor, inner timed item spans (e.g. `run --phase compile`)
        # are subtracted from enclosing outer `phase` spans to avoid double-counting,
        # while distinct parallel actors preserve cumulative execution time.
        att_spans = sorted(
            spans_by_attempt.get(aid, []),
            key=lambda s: (s.get("start_epoch") or 0.0, s.get("span_id", "")),
        )
        item_intervals_by_actor: Dict[str, List[Tuple[float, float]]] = defaultdict(list)
        for sp in att_spans:
            if (
                sp.get("source") == "item"
                and sp.get("start_epoch") is not None
                and sp.get("end_epoch") is not None
                and sp["end_epoch"] > sp["start_epoch"]
            ):
                item_intervals_by_actor[sp.get("actor", "main")].append((sp["start_epoch"], sp["end_epoch"]))
        merged_items_by_actor = {
            act: _merge_intervals(ivs) for act, ivs in item_intervals_by_actor.items()
        }

        phase_totals: Dict[str, float] = defaultdict(float)
        intervals: List[Tuple[float, float]] = []
        for sp in att_spans:
            eff_dur = float(sp["duration_s"])
            if (
                sp.get("source") == "phase"
                and sp.get("start_epoch") is not None
                and sp.get("end_epoch") is not None
                and sp["end_epoch"] > sp["start_epoch"]
            ):
                cuts = merged_items_by_actor.get(sp.get("actor", "main"), [])
                eff_dur = round(_subtract_intervals(sp["start_epoch"], sp["end_epoch"], cuts), 4)
            phase_totals[sp["phase"]] += eff_dur
            if sp.get("start_epoch") is not None and sp.get("end_epoch") is not None:
                intervals.append((sp["start_epoch"], sp["end_epoch"]))

        start, end = attempt_windows.get(aid, (0.0, 0.0))
        wall_span = end - start
        # Work on another attempt by the same actor also covers gaps in this attempt.
        intervals.extend(
            (peer_start, peer_end)
            for peer_id, peer_start, peer_end in windows_by_actor[att["actor"]]
            if peer_id != aid and peer_start < end and peer_end > start
        )
        # Split uncovered gaps into short active-session unattributed gaps vs long human/handoff pauses (>5m).
        # Traces with `timing_mode == "explicit_spans_only"` (e.g. post-hoc Operator Harness imports) rely strictly
        # on explicit execution receipts and never infer unattributed gaps from coordinator registration timestamps.
        # Native live traces retain full unattributed and pause accounting even without phase spans.
        explicit_timing_only = meta.get("timing_mode") == "explicit_spans_only"
        unattributed = 0.0
        paused_s = 0.0
        measured_phase_totals = {k: round(v, 4) for k, v in phase_totals.items() if v > 0}
        inferred_unattr = 0.0
        if not explicit_timing_only:
            raw_gaps = _uncovered_gaps(start, end, _merge_intervals(intervals))
            unattributed_raw = 0.0
            paused_raw = 0.0
            for gs, ge in raw_gaps:
                gdur = ge - gs
                if gdur >= LONG_IDLE_PAUSE_S:
                    paused_raw += gdur
                else:
                    unattributed_raw += gdur
            unattributed = round(unattributed_raw, 4)
            paused_s = round(paused_raw, 4)
            if unattributed >= 0.05:
                inferred_unattr = unattributed
                phase_totals["unattributed"] += unattributed

        rounded_phases = {k: round(v, 4) for k, v in phase_totals.items() if v > 0}
        att["phase_summary"] = rounded_phases
        att["measured_phase_summary"] = measured_phase_totals
        att["timeline"] = [
            {
                "span_id": sp["span_id"],
                "phase": sp["phase"],
                "label": sp["label"],
                "source": sp["source"],
                "started_at": sp["started_at"],
                "ended_at": sp["ended_at"],
                "duration_s": sp["duration_s"],
                "open": bool(sp.get("open")),
                "color": phase_color(sp["phase"]),
                **({"role": sp["role"]} if sp.get("role") else {}),
                **({"case": sp["case"]} if sp.get("case") else {}),
            }
            for sp in att_spans
        ]
        has_measured_timing = bool(att_spans)
        measured_dur = round(sum(measured_phase_totals.values()), 4)
        unattr_dur = inferred_unattr
        if has_measured_timing:
            timed_attempt_count += 1
            unattributed_timed_attempts_s += unattr_dur
        else:
            untimed_attempt_count += 1
            unattributed_untimed_attempts_s += unattr_dur
        for pname, dur in rounded_phases.items():
            global_phase_totals[pname] += dur
        for pname, dur in measured_phase_totals.items():
            global_measured_phase_totals[pname] += dur

        # Summary stats for compact Global Graph card
        active_items = [it for it in items if not it.get("superseded")]
        primary_items = [it for it in active_items if it.get("role") not in {"reference", "control"}]
        reference_items = [it for it in active_items if it.get("role") in {"reference", "control"}]
        compile_count = sum(1 for it in primary_items if it.get("primitive") == "compile")
        eval_count = sum(
            1 for it in primary_items if it.get("primitive") in {"eval_accuracy", "eval_perf"}
        )
        acc_items = [it for it in primary_items if it["kind"] == "result" and it.get("primitive") == "eval_accuracy"]
        latest_acc_items = _latest_items_by_case(
            [it for it in acc_items if it.get("status")],
            preserve_order=explicit_timing_only,
        )
        latest_acc_statuses = [str(it.get("status") or "").lower() for it in latest_acc_items]
        latest_acc_eqs = [it.get("evidence_quality") for it in latest_acc_items if it.get("evidence_quality")]
        non_ver_acc_eqs = [q for q in latest_acc_eqs if q in _NON_VERIFIED_EVIDENCE_QUALITIES]
        last_acc_eq = non_ver_acc_eqs[-1] if non_ver_acc_eqs else (latest_acc_eqs[-1] if latest_acc_eqs else None)
        last_acc: Optional[Dict[str, Any]] = None
        if not latest_acc_statuses:
            accuracy_status = "unverified"
            last_acc_raw = None
        elif any(s in {"fail", "failed", "error"} for s in latest_acc_statuses):
            accuracy_status = "failed"
            last_acc = next(
                it for it in reversed(latest_acc_items)
                if str(it.get("status") or "").lower() in {"fail", "failed", "error"}
            )
            last_acc_raw = str(last_acc.get("status") or "").lower()
        elif any(s in {"blocked", "timeout"} for s in latest_acc_statuses):
            accuracy_status = "unverified"
            blk_acc_items = [
                it for it in latest_acc_items
                if str(it.get("status") or "").lower() in {"blocked", "timeout"}
            ]
            last_acc = blk_acc_items[-1]
            blk_statuses = [str(it.get("status") or "").lower() for it in blk_acc_items]
            last_acc_raw = "timeout" if all(s == "timeout" for s in blk_statuses) else "blocked"
        elif all(s in {"pass", "passed", "ok", "improved"} for s in latest_acc_statuses):
            accuracy_status = "passed"
            if non_ver_acc_eqs:
                last_acc = next(
                    it for it in reversed(latest_acc_items)
                    if it.get("evidence_quality") in _NON_VERIFIED_EVIDENCE_QUALITIES
                )
            else:
                last_acc = latest_acc_items[-1]
            last_acc_raw = str(last_acc.get("status") or "").lower()
        elif any(s == "skipped" for s in latest_acc_statuses):
            accuracy_status = "unverified"
            last_acc = next(
                it for it in reversed(latest_acc_items)
                if str(it.get("status") or "").lower() == "skipped"
            )
            last_acc_raw = "skipped"
        else:
            accuracy_status = "unverified"
            last_acc = next(
                (
                    it for it in reversed(latest_acc_items)
                    if str(it.get("status") or "").lower() not in {"pass", "passed", "ok", "improved"}
                ),
                latest_acc_items[-1],
            )
            last_acc_raw = str(last_acc.get("status") or "").lower()
        accuracy_verified = (
            accuracy_status == "passed"
            and last_acc_eq not in _NON_VERIFIED_EVIDENCE_QUALITIES
        )
        att["accuracy_status"] = accuracy_status
        if acc_items:
            rep_acc = last_acc or acc_items[-1]
            att["accuracy_summary"] = {
                "item_id": rep_acc["id"],
                "status": accuracy_status,
                "raw_status": str(rep_acc.get("status") or "").lower() or last_acc_raw,
                "evidence_quality": last_acc_eq,
                "title": rep_acc.get("title", ""),
                "detail": rep_acc.get("detail", ""),
                "target": rep_acc.get("target", ""),
                "ts": rep_acc.get("ts"),
                "run_count": len(acc_items),
            }
        else:
            att["accuracy_summary"] = None
        perf_meas_items = [
            it for it in primary_items
            if it.get("kind") == "result" and it.get("primitive") == "eval_perf" and it.get("measurements")
        ]
        any_meas_items = [
            it for it in primary_items
            if it.get("kind") == "result" and it.get("measurements")
        ]
        def _pick_latest_item(cands: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
            best_it: Optional[Dict[str, Any]] = None
            for cand in cands:
                if best_it is None or _is_newer_item(cand, best_it, preserve_order=explicit_timing_only):
                    best_it = cand
            return best_it

        latest_meas_item = _pick_latest_item(perf_meas_items) or _pick_latest_item(any_meas_items)
        if latest_meas_item is not None:
            att["measurements"] = latest_meas_item["measurements"]
            att["measurements_source"] = {
                "item_id": latest_meas_item["id"],
                "title": latest_meas_item.get("title", ""),
                "primitive": latest_meas_item.get("primitive", ""),
                "ts": latest_meas_item.get("ts"),
            }
        else:
            att["measurements"] = []
            att["measurements_source"] = None
        fail_count = sum(1 for it in primary_items if it.get("status") in {"fail", "failed", "error"})
        knowledge_count = sum(
            1 for it in primary_items if it.get("category") in {"knowledge_input", "knowledge_output"}
        )

        # First-class verification & evidence quality state: distinguish uncollected telemetry,
        # skipped-after-failure, diagnostic/non-exclusive evidence, and wait/timeout blocks.
        compile_items = [it for it in primary_items if it.get("primitive") == "compile"]
        latest_compile_items = _latest_items_by_case(compile_items, preserve_order=explicit_timing_only)
        compile_failed = any(
            str(it.get("status") or "").lower() in {"fail", "failed", "error"}
            for it in latest_compile_items
        )
        perf_items = [it for it in primary_items if it.get("kind") == "result" and it.get("primitive") == "eval_perf"]
        measured_perf_items = [
            it for it in perf_items
            if str(it.get("status") or "").lower() not in _NON_MEASURED_RESULT_STATUSES
        ]
        blocked_events = [
            {
                "item_id": it["id"],
                "primitive": it.get("primitive") or "",
                "phase": it.get("phase") or "",
                "status": str(it.get("status") or ""),
                "duration_s": it.get("duration_s"),
                "title": it.get("title") or "",
                "detail": it.get("detail") or "",
                "error": it.get("error") or "",
                "ts": it.get("ts"),
            }
            for it in primary_items
            if str(it.get("status") or "").lower() in {"blocked", "timeout"}
            or (
                it.get("primitive") == "wait_device"
                and str(it.get("status") or "").lower() in {"fail", "failed", "error", "blocked", "timeout"}
            )
        ]
        att["blocked_events"] = blocked_events
        if not att.get("blocked_reason") and blocked_events:
            last_blk = blocked_events[-1]
            att["blocked_reason"] = last_blk["error"] or last_blk["detail"] or last_blk["title"]

        primary_metric_key = meta.get("primary_metric")
        perf_metrics = {
            mk: mv
            for mk, mv in att["metrics"].items()
            if _is_measured_metric_source(att, mk, primary_metric=primary_metric_key)
        }
        perf_outcome_items = _latest_items_by_case(
            [
                it for it in primary_items
                if it.get("primitive") == "eval_perf" and it.get("status")
            ],
            preserve_order=explicit_timing_only,
        )
        latest_perf_statuses = [str(it.get("status") or "").lower() for it in perf_outcome_items]
        perf_failed = any(s in {"fail", "failed", "error"} for s in latest_perf_statuses)
        perf_blocked = any(s in {"blocked", "timeout"} for s in latest_perf_statuses)
        has_primary_metric = bool(primary_metric_key and _is_number(perf_metrics.get(primary_metric_key)))
        has_perf_measurement = bool(measured_perf_items) or bool(perf_metrics)

        ranked_metric_key: Optional[str] = None
        if has_primary_metric:
            ranked_metric_key = primary_metric_key
        elif not primary_metric_key:
            for guess in ("latency_ms", "time_ms", "speedup", "tflops"):
                if _is_number(perf_metrics.get(guess)):
                    ranked_metric_key = guess
                    break

        if att.get("evidence_quality") is None:
            if ranked_metric_key:
                ranked_eq = att["metric_sources"].get(ranked_metric_key, {}).get("evidence_quality")
                if ranked_eq:
                    att["evidence_quality"] = ranked_eq
                    att["evidence_quality_inferred"] = False
                    att["evidence_quality_source"] = "metric_source"
            elif primary_metric_key and perf_metrics and not has_primary_metric:
                explicit_non_primary_eq = [
                    att["metric_sources"].get(mk, {}).get("evidence_quality")
                    for mk in perf_metrics
                    if att["metric_sources"].get(mk, {}).get("evidence_quality")
                ]
                explicit_non_ver = [q for q in explicit_non_primary_eq if q in _NON_VERIFIED_EVIDENCE_QUALITIES]
                if explicit_non_ver:
                    att["evidence_quality"] = explicit_non_ver[-1]
                    att["evidence_quality_inferred"] = False
                    att["evidence_quality_source"] = "metric_source"
                else:
                    att["evidence_quality"] = "diagnostic"
                    att["evidence_quality_inferred"] = True
                    att["evidence_quality_source"] = "inferred"
            else:
                perf_eq = [it.get("evidence_quality") for it in measured_perf_items if it.get("evidence_quality")]
                if perf_eq:
                    att["evidence_quality"] = perf_eq[-1]
                    att["evidence_quality_inferred"] = False
                    att["evidence_quality_source"] = "result"
                elif att.get("status") in {"blocked", "timeout"}:
                    att["evidence_quality"] = "blocked"
                    att["evidence_quality_inferred"] = True
                    att["evidence_quality_source"] = "inferred"

        if compile_count > 0:
            compile_telemetry_status = "collected"
        elif (
            bool(acc_items)
            or has_perf_measurement
            or att.get("status") in {"passed", "improved", "measured", "regressed"}
        ):
            compile_telemetry_status = "uncollected"
        else:
            compile_telemetry_status = "none"

        latest_item_by_key: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for it in primary_items:
            st_val = str(it.get("status") or "").lower()
            if not st_val:
                continue
            prim_key = str(it.get("primitive") or it.get("id") or "")
            if prim_key:
                k_pair = (prim_key, str(it.get("case") or ""))
                prev_it = latest_item_by_key.get(k_pair)
                if prev_it is None or _is_newer_item(it, prev_it, preserve_order=explicit_timing_only):
                    latest_item_by_key[k_pair] = it
        has_unresolved_block = any(
            str(it.get("status") or "").lower() in {"blocked", "timeout"}
            or (k_prim == "wait_device" and str(it.get("status") or "").lower() in {"fail", "failed", "error"})
            for (k_prim, _), it in latest_item_by_key.items()
        )

        if accuracy_status == "passed":
            accuracy_state = last_acc_eq if last_acc_eq in _NON_VERIFIED_EVIDENCE_QUALITIES else "passed"
        elif accuracy_status == "failed":
            accuracy_state = "failed"
        elif last_acc_raw in {"blocked", "timeout"}:
            accuracy_state = last_acc_raw
        elif last_acc_raw == "skipped":
            accuracy_state = "skipped"
        elif acc_items:
            accuracy_state = "inconclusive"
        elif has_perf_measurement:
            accuracy_state = "uncollected"
        else:
            accuracy_state = "not_run"

        if perf_failed:
            perf_state = "failed"
        elif att.get("evidence_quality") == "blocked" or perf_blocked:
            perf_state = "blocked"
        elif att.get("evidence_quality") in {"diagnostic", "insufficient"} and has_perf_measurement:
            perf_state = "diagnostic_only"
        elif not has_perf_measurement and (accuracy_status == "failed" or compile_failed):
            perf_state = "skipped_after_failure"
        elif not has_perf_measurement and (has_unresolved_block or att.get("status") in {"blocked", "timeout"}):
            perf_state = "blocked"
        elif ranked_metric_key is not None:
            perf_state = "measured_primary"
        elif has_perf_measurement and primary_metric_key:
            perf_state = "diagnostic_only"
        elif has_perf_measurement:
            perf_state = "measured_unranked"
        else:
            perf_state = "not_run"

        blocked_duration_s = round(
            sum(float(b["duration_s"]) for b in blocked_events if _is_number(b.get("duration_s"))),
            4,
        )
        att["verification_summary"] = {
            "accuracy_state": accuracy_state,
            "accuracy_evidence_quality": last_acc_eq,
            "perf_state": perf_state,
            "evidence_quality": att.get("evidence_quality"),
            "evidence_quality_inferred": bool(att.get("evidence_quality_inferred")),
            "has_blocked_events": bool(blocked_events),
            "blocked_duration_s": blocked_duration_s,
            "compile_telemetry_status": compile_telemetry_status,
        }

        total_dur = round(sum(rounded_phases.values()), 4)
        att["stats"] = {
            "compile_count": compile_count,
            "compile_telemetry_status": compile_telemetry_status,
            "eval_count": eval_count,
            "accuracy_verified": accuracy_verified,
            "fail_count": fail_count,
            "action_count": len(primary_items),
            "reference_count": len(reference_items),
            "knowledge_count": knowledge_count,
            "has_measured_timing": has_measured_timing,
            "measured_duration_s": measured_dur,
            "unattributed_duration_s": unattr_dur,
            "total_duration_s": total_dur,
            "wall_duration_s": round(wall_span, 4),
            "paused_s": paused_s,
            "blocked_duration_s": blocked_duration_s,
        }
        att.pop("_explicit_status", None)
        att.pop("_check_statuses", None)
        att.pop("_check_items", None)
        att.pop("_metric_items", None)

    # Include unattached (global) phase spans in global profiling
    for sp in spans_by_attempt.get(None, []):
        sd = float(sp["duration_s"])
        global_phase_totals[sp["phase"]] += sd
        global_measured_phase_totals[sp["phase"]] += sd

    attempts_list = [attempts_map[aid] for aid in attempt_order]

    # Build per-attempt code snapshots and auto-compute unified diffs against nearest `code_from` ancestor.
    code_parents_by_att: Dict[str, List[str]] = defaultdict(list)
    for e in edges:
        if e.get("type") == "code_from":
            src, dst = e.get("source"), e.get("target")
            if src and dst and src != dst and src not in code_parents_by_att[dst]:
                code_parents_by_att[dst].append(src)

    snapshots_by_att: Dict[str, Dict[str, Dict[str, Any]]] = {}
    recorded_paths_by_att: Dict[str, Set[str]] = {}
    basenames_by_att: Dict[str, Dict[str, List[str]]] = {}
    notes_by_att: Dict[str, List[Dict[str, Any]]] = {}
    for att in attempts_list:
        aid = att["id"]
        file_snaps: Dict[str, Dict[str, Any]] = {}
        rec_paths: Set[str] = set()
        notes: List[Dict[str, Any]] = []
        for it in att.get("items") or []:
            if it.get("superseded"):
                continue
            it_arts = it.get("artifacts") or []
            code_arts = [a for a in it_arts if isinstance(a, dict) and a.get("kind") == "code_snapshot"]
            if it.get("primitive") == "write_kernel" or code_arts:
                notes.append(
                    {
                        "item_id": it["id"],
                        "title": it.get("title", ""),
                        "detail": it.get("detail", ""),
                        "target": it.get("target", ""),
                        "ts": it.get("ts"),
                    }
                )
            for a in code_arts:
                raw_path = str(a.get("path") or a.get("label") or "").strip()
                norm_p = _norm_code_path(raw_path, store.workspace_root)
                if norm_p:
                    rec_paths.add(norm_p)
                    if a.get("snapshot"):
                        file_snaps[norm_p] = {
                            "path": raw_path,
                            "norm_path": norm_p,
                            "snapshot": str(a["snapshot"]),
                            "sha256": str(a.get("sha256") or ""),
                        }
                    else:
                        # Latest revision of this path was not copied (e.g. >512KiB or --no-snapshot);
                        # drop any earlier stale snapshot so descendants never diff against outdated code.
                        file_snaps.pop(norm_p, None)
        snapshots_by_att[aid] = file_snaps
        recorded_paths_by_att[aid] = rec_paths
        bidx: Dict[str, List[str]] = defaultdict(list)
        for p_item in rec_paths:
            bname = Path(p_item).name
            if bname:
                bidx[bname].append(p_item)
        basenames_by_att[aid] = bidx
        notes_by_att[aid] = notes

    for att in attempts_list:
        aid = att["id"]
        file_snaps = snapshots_by_att.get(aid, {})
        rec_paths = recorded_paths_by_att.get(aid, set())
        primary_code_parent = (code_parents_by_att.get(aid) or [None])[0]
        files_out: List[Dict[str, Any]] = []
        total_added = 0
        total_removed = 0

        for norm_p, snap in file_snaps.items():
            cur_text = _read_artifact_text(store, snap["snapshot"])
            if cur_text is None:
                continue
            cur_lines = cur_text.splitlines()
            base_aid, base_snap = _find_ancestor_code_snapshot(
                aid,
                norm_p,
                code_parents_by_att,
                snapshots_by_att,
                recorded_paths_by_att,
                basenames_by_att,
                allow_single_file_fallback=(len(rec_paths) == 1),
            )
            status = "added"
            added = len(cur_lines)
            removed = 0
            diff_text = ""
            diff_truncated = False
            base_snapshot_name = None
            base_path = base_snap["path"] if base_snap else None
            cross_path = bool(base_snap and base_snap.get("norm_path") != norm_p)
            if base_aid and base_snap:
                base_snapshot_name = base_snap["snapshot"]
                from_header = f"{base_aid}/{base_snap['path']}"
                to_header = f"{aid}/{snap['path']}"
                if base_snap.get("sha256") and base_snap.get("sha256") == snap.get("sha256"):
                    status = "unchanged"
                    added = 0
                    removed = 0
                else:
                    base_text = _read_artifact_text(store, base_snap["snapshot"])
                    if base_text is not None:
                        diff_lines = list(
                            difflib.unified_diff(
                                base_text.splitlines(),
                                cur_lines,
                                fromfile=from_header,
                                tofile=to_header,
                                lineterm="",
                                n=3,
                            )
                        )
                        added, removed = _count_unified_diff_lines(diff_lines)
                        if added == 0 and removed == 0:
                            if base_text == cur_text:
                                status = "unchanged"
                            else:
                                status = "modified"
                                diff_lines = [
                                    f"--- {from_header}",
                                    f"+++ {to_header}",
                                    "@@ 仅换行符或文件末尾换行发生变化 (CRLF/LF 或尾行换行差异) @@",
                                ]
                        else:
                            status = "modified"
                        diff_text, diff_truncated = _truncate_text("\n".join(diff_lines), MAX_INLINE_DIFF_CHARS)
            content_inline, content_truncated = _truncate_text(cur_text, MAX_INLINE_CODE_CHARS)
            total_added += added
            total_removed += removed
            files_out.append(
                {
                    "path": snap["path"],
                    "snapshot": snap["snapshot"],
                    "base_attempt_id": base_aid,
                    "base_label": base_aid,
                    "base_path": base_path,
                    "cross_path": cross_path,
                    "base_snapshot": base_snapshot_name,
                    "status": status,
                    "added": added,
                    "removed": removed,
                    "diff": diff_text,
                    "diff_truncated": diff_truncated,
                    "content": content_inline,
                    "content_truncated": content_truncated,
                }
            )

        # Fallback: if no explicit code snapshots were captured, expose any git diff patch captured on this attempt.
        comparison_label = primary_code_parent
        if not files_out:
            git_diff_art = (att.get("git") or {}).get("diff_artifact")
            if isinstance(git_diff_art, dict) and git_diff_art.get("path"):
                patch_name = str(git_diff_art["path"])
                patch_text = _read_artifact_text(store, patch_name)
                if patch_text:
                    patch_lines = patch_text.splitlines()
                    added, removed = _count_unified_diff_lines(patch_lines)
                    diff_inline, diff_truncated = _truncate_text(patch_text, MAX_INLINE_DIFF_CHARS)
                    total_added += added
                    total_removed += removed
                    comparison_label = "git HEAD"
                    files_out.append(
                        {
                            "path": patch_name,
                            "snapshot": patch_name,
                            "base_attempt_id": None,
                            "base_label": "git HEAD",
                            "base_snapshot": None,
                            "status": "git_diff",
                            "added": added,
                            "removed": removed,
                            "diff": diff_inline,
                            "diff_truncated": diff_truncated,
                            "content": "",
                            "content_truncated": False,
                        }
                    )

        att["code_changes"] = {
            "base_attempt_id": primary_code_parent if comparison_label != "git HEAD" else None,
            "comparison_label": comparison_label,
            "total_added": total_added,
            "total_removed": total_removed,
            "notes": notes_by_att.get(aid, []),
            "files": files_out,
        }

    layout = _compute_layout(attempt_order, edges)
    for att in attempts_list:
        att["layout"] = layout.get(att["id"], {"layer": 0, "order": 0})

    best_id = _select_best_attempt(
        attempts_list,
        meta.get("primary_metric"),
        bool(meta.get("lower_is_better", True)),
    )
    best_verified_id = _select_best_attempt(
        attempts_list,
        meta.get("primary_metric"),
        bool(meta.get("lower_is_better", True)),
        require_accuracy=True,
    )
    best_path = _trace_ancestors(best_id, edges)

    resolved_phase_colors = dict(PHASE_COLORS)
    for pname in global_phase_totals:
        resolved_phase_colors.setdefault(pname, phase_color(pname))

    global_profiling = {
        "by_phase": {k: round(v, 4) for k, v in sorted(global_phase_totals.items(), key=lambda kv: -kv[1]) if v > 0},
        "measured_by_phase": {
            k: round(v, 4) for k, v in sorted(global_measured_phase_totals.items(), key=lambda kv: -kv[1]) if v > 0
        },
        "total_s": round(sum(global_phase_totals.values()), 4),
        "measured_total_s": round(sum(global_measured_phase_totals.values()), 4),
        "unattributed_timed_attempts_s": round(unattributed_timed_attempts_s, 4),
        "unattributed_untimed_attempts_s": round(unattributed_untimed_attempts_s, 4),
        "timed_attempt_count": timed_attempt_count,
        "untimed_attempt_count": untimed_attempt_count,
        "phase_colors": resolved_phase_colors,
    }

    dag_out: Dict[str, Any] = {
        "schema": "agent-tracing/dag@1",
        "meta": meta,
        "categories": VISUAL_CATEGORIES,
        "primitives": registry.all(),
        "attempts": attempts_list,
        "global_items": global_items,
        "edges": edges,
        "best_attempt_id": best_id,
        "best_verified_attempt_id": best_verified_id,
        "promoted_attempt_id": promoted_attempt_id,
        "promoted_info": promoted_info,
        "selected_attempt_id": selected_attempt_id,
        "best_path": best_path,
        "global_profiling": global_profiling,
        "global_usage": {
            **global_usage,
            "by_model": usage_by_model,
        },
        "event_count": len(events),
    }
    if isinstance(meta.get("operator_harness"), dict):
        harness = meta["operator_harness"]
        dag_out["operator_harness"] = harness
        # An accepted run can produce multiple candidates, but only its selected
        # candidate receives the acceptance event. Close the registration-only
        # siblings without copying the selected candidate's evaluation outcome.
        runs = (harness.get("execution_timeline") or {}).get("runs") or []
        finished_siblings = {
            cid for run in runs
            if run.get("open") is False and run.get("lifecycle_status") == "accepted"
            and run.get("evaluated_candidate_id")
            for cid in run.get("produced_candidate_ids") or []
            if cid != run["evaluated_candidate_id"]
        }
        registered_runs = {run["run_id"] for run in runs if run.get("run_id")}
        active_candidates = set()
        for run in runs:
            if not run.get("open") or run.get("stage") not in ("develop", "port-baseline"):
                continue
            if not any(job.get("final_status") == "running" for job in run.get("jobs", [])):
                continue
            cid = run.get("evaluated_candidate_id")
            if not cid and run.get("operation") == "verify-only":
                cid = run.get("input_candidate_id")
            produced = run.get("produced_candidate_ids") or []
            if not cid and len(produced) == 1:
                cid = produced[0]
            if cid:
                active_candidates.add(cid)
        for att in attempts_list:
            if att["status"] != "running":
                continue
            cid = att["id"]
            candidate = (harness.get("candidates") or {}).get(cid)
            if cid in active_candidates:
                continue
            if cid in finished_siblings:
                att["status"] = "producer_finished"
            elif candidate is not None:
                producer = candidate.get("producer_run")
                att["status"] = "missing_run" if producer and producer not in registered_runs else "awaiting_validation"
    return dag_out
