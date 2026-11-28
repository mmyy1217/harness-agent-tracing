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
) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    visited: Set[str] = {attempt_id}
    queue: deque[str] = deque(code_parents_by_att.get(attempt_id, []))
    while queue:
        parent_id = queue.popleft()
        if parent_id in visited:
            continue
        visited.add(parent_id)
        found = snapshots_by_att.get(parent_id, {}).get(norm_path)
        if found is not None:
            return parent_id, found
        for gp in code_parents_by_att.get(parent_id, []):
            if gp not in visited:
                queue.append(gp)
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


def _iteration_status(items: List[Dict[str, Any]]) -> str:
    # Track the latest status per core check primitive so a retried step (e.g. failed
    # in sandbox then passed on host GPU) resolves to its final outcome, while a
    # trailing diagnostic action (like run_profiler) never masks an unresolved failure.
    core_checks = {"compile", "eval_accuracy", "eval_perf"}
    latest_by_check: Dict[str, str] = {}
    for x in items:
        st = x.get("status")
        if not st:
            continue
        prim = x.get("primitive")
        if prim in core_checks or x.get("kind") == "result":
            latest_by_check[prim or x.get("id", "result")] = st

    statuses = list(latest_by_check.values()) or [x.get("status") for x in items if x.get("status")]
    if any(s in {"fail", "failed", "error"} for s in statuses):
        return "failed"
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


def _select_best_attempt(
    attempts: List[Dict[str, Any]],
    primary_metric: Optional[str],
    lower_is_better: bool,
    require_accuracy: bool = False,
) -> Optional[str]:
    candidates = [a for a in attempts if a.get("status") in {"passed", "improved"}]
    if require_accuracy:
        candidates = [a for a in candidates if a.get("accuracy_status") == "passed"]
    if not candidates:
        return None
    metric_key = primary_metric
    if not metric_key:
        for guess, lower in (("latency_ms", True), ("time_ms", True), ("speedup", False), ("tflops", False)):
            if any(_is_number(a.get("metrics", {}).get(guess)) for a in candidates):
                metric_key = guess
                lower_is_better = lower
                break
    if not metric_key:
        return None
    scored = [a for a in candidates if _is_number(a.get("metrics", {}).get(metric_key))]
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
    events = store.load_events()

    registry = PrimitiveRegistry()
    attempts_map: Dict[str, Dict[str, Any]] = {}
    attempt_order: List[str] = []
    selected_attempt_id: Optional[str] = None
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

    for ev in events:
        etype = ev.get("type")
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
                _bump_attempt_ts(aid, ev.get("ts"))
            else:
                attempt_order.append(aid)
                attempts_map[aid] = {
                    "id": aid,
                    "title": ev.get("title", aid),
                    "hypothesis": ev.get("hypothesis", ""),
                    "status": "running",
                    "_explicit_status": False,
                    "_check_statuses": {},
                    "summary": "",
                    "abandon_reason": "",
                    "actor": ev.get("actor", "main"),
                    "created_at": ev.get("ts"),
                    "updated_at": ev.get("ts"),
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
                _bump_attempt_ts(aid, ev.get("ts"))
        elif etype == "attempt_updated":
            aid = ev.get("attempt_id")
            if aid in attempts_map:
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
                if "selected" in ev:
                    if ev["selected"] is True:
                        selected_attempt_id = aid
                    elif ev["selected"] is False and selected_attempt_id == aid:
                        selected_attempt_id = None
                if ev.get("metrics"):
                    att["metrics"].update(ev["metrics"])
                    for mk in ev["metrics"]:
                        att["metric_sources"][mk] = {
                            "source": ev.get("event_id"),
                            "kind": "attempt_updated",
                            "ts": ev.get("ts"),
                        }
                _bump_attempt_ts(aid, ev.get("ts"))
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
                "ts": ev.get("ts"),
            }
            if ev.get("measurements"):
                item["measurements"] = ev["measurements"]
            item_to_attempt[item["id"]] = aid
            if aid in attempts_map:
                att = attempts_map[aid]
                att["items"].append(item)
                _bump_attempt_ts(aid, ev.get("ended_at") or ev.get("ts"))
                if item["metrics"]:
                    att["metrics"].update(item["metrics"])
                    for mk in item["metrics"]:
                        att["metric_sources"][mk] = {
                            "source": item["id"],
                            "kind": item_kind,
                            "ts": item["ts"],
                        }
                if item_kind == "result" and not att.get("_explicit_status"):
                    st = item["status"]
                    checks = att["_check_statuses"]
                    check_key = prim_name if prim_name in {"compile", "eval_accuracy", "eval_perf"} else item["id"]
                    checks[check_key] = st
                    # An unresolved compile or accuracy failure must never be masked by a passing benchmark.
                    if any(v in ("fail", "failed", "error") for v in checks.values()):
                        att["status"] = "failed"
                    elif st == "regressed" or any(v == "regressed" for v in checks.values()):
                        att["status"] = "regressed"
                    elif any(v == "improved" for v in checks.values()):
                        att["status"] = "improved"
                    elif any(v in ("pass", "passed") for v in checks.values()):
                        att["status"] = "passed"
            else:
                global_items.append(item)

            # Record timed span if duration or start/end timestamps exist
            dur = item["duration_s"]
            s_ts = _parse_ts(item["started_at"])
            e_ts = _parse_ts(item["ended_at"])
            if dur is None and s_ts is not None and e_ts is not None and e_ts >= s_ts:
                dur = round(e_ts - s_ts, 4)
                item["duration_s"] = dur
            if dur is not None and dur >= 0:
                end_epoch = e_ts if e_ts is not None else _parse_ts(item["ts"])
                start_epoch = s_ts if s_ts is not None else (end_epoch - dur if end_epoch is not None else None)
                inferred_start = s_ts is None
                if item["started_at"]:
                    started_str = item["started_at"]
                elif start_epoch is not None:
                    started_str = datetime.fromtimestamp(start_epoch, tz=timezone.utc).isoformat()
                else:
                    started_str = item["ts"]
                phase_spans.append(
                    {
                        "span_id": f"item-{item['id']}",
                        "attempt_id": aid,
                        "phase": item["phase"] or "other",
                        "label": item["title"] or item["primitive_label"],
                        "source": "item",
                        "item_id": item["id"],
                        "started_at": started_str,
                        "ended_at": item["ended_at"] or item["ts"],
                        "start_epoch": start_epoch,
                        "end_epoch": end_epoch,
                        "duration_s": round(float(dur), 4),
                        "actor": item["actor"],
                        "inferred_start": inferred_start,
                        "open": False,
                    }
                )
        elif etype == "edge_added":
            raw_edges.append(
                {
                    "id": ev["event_id"],
                    "source": ev["source"],
                    "target": ev["target"],
                    "type": ev.get("edge_type", "motivated_by"),
                    "reason": ev.get("reason", ""),
                    "actor": ev.get("actor", "main"),
                    "ts": ev.get("ts"),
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
            item_end = _parse_ts(item["ended_at"])
            work_epochs.append(item_end if item_end is not None else _parse_ts(item["ts"]))
            work_epochs.append(_parse_ts(item["started_at"]))
        for sp in spans_by_attempt.get(aid, []):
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
                        "status": _iteration_status(v),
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
                        "status": _iteration_status(v),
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
            phase_totals["unattributed"] += unattributed

        rounded_phases = {k: round(v, 4) for k, v in phase_totals.items() if v > 0}
        att["phase_summary"] = rounded_phases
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
            }
            for sp in att_spans
        ]
        for pname, dur in rounded_phases.items():
            global_phase_totals[pname] += dur

        # Summary stats for compact Global Graph card
        compile_count = sum(1 for it in items if it.get("primitive") == "compile")
        eval_count = sum(
            1 for it in items if it.get("primitive") in {"eval_accuracy", "eval_perf"}
        )
        acc_items = [it for it in items if it["kind"] == "result" and it.get("primitive") == "eval_accuracy"]
        acc_statuses = [str(it.get("status") or "").lower() for it in acc_items if it.get("status")]
        if not acc_statuses:
            accuracy_status = "unverified"
        elif acc_statuses[-1] in {"pass", "passed", "ok", "improved"}:
            accuracy_status = "passed"
        elif acc_statuses[-1] in {"fail", "failed", "error"}:
            accuracy_status = "failed"
        else:
            accuracy_status = "unverified"
        att["accuracy_status"] = accuracy_status
        if acc_items:
            last_acc = acc_items[-1]
            att["accuracy_summary"] = {
                "item_id": last_acc["id"],
                "status": accuracy_status,
                "title": last_acc.get("title", ""),
                "detail": last_acc.get("detail", ""),
                "target": last_acc.get("target", ""),
                "ts": last_acc.get("ts"),
                "run_count": len(acc_items),
            }
        else:
            att["accuracy_summary"] = None
        perf_meas_items = [
            it for it in items
            if it.get("kind") == "result" and it.get("primitive") == "eval_perf" and it.get("measurements")
        ]
        any_meas_items = [
            it for it in items
            if it.get("kind") == "result" and it.get("measurements")
        ]
        latest_meas_item = perf_meas_items[-1] if perf_meas_items else (any_meas_items[-1] if any_meas_items else None)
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
        fail_count = sum(1 for it in items if it.get("status") in {"fail", "failed", "error"})
        knowledge_count = sum(
            1 for it in items if it.get("category") in {"knowledge_input", "knowledge_output"}
        )
        total_dur = round(sum(rounded_phases.values()), 4)
        att["stats"] = {
            "compile_count": compile_count,
            "eval_count": eval_count,
            "accuracy_verified": accuracy_status == "passed",
            "fail_count": fail_count,
            "action_count": len(items),
            "knowledge_count": knowledge_count,
            "total_duration_s": total_dur,
            "wall_duration_s": round(wall_span, 4),
            "paused_s": paused_s,
        }
        att.pop("_explicit_status", None)
        att.pop("_check_statuses", None)

    # Include unattached (global) phase spans in global profiling
    for sp in spans_by_attempt.get(None, []):
        global_phase_totals[sp["phase"]] += float(sp["duration_s"])

    attempts_list = [attempts_map[aid] for aid in attempt_order]

    # Build per-attempt code snapshots and auto-compute unified diffs against nearest `code_from` ancestor.
    code_parents_by_att: Dict[str, List[str]] = defaultdict(list)
    for e in edges:
        if e.get("type") == "code_from":
            src, dst = e.get("source"), e.get("target")
            if src and dst and src != dst and src not in code_parents_by_att[dst]:
                code_parents_by_att[dst].append(src)

    snapshots_by_att: Dict[str, Dict[str, Dict[str, Any]]] = {}
    notes_by_att: Dict[str, List[Dict[str, Any]]] = {}
    for att in attempts_list:
        aid = att["id"]
        file_snaps: Dict[str, Dict[str, Any]] = {}
        notes: List[Dict[str, Any]] = []
        for it in att.get("items") or []:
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
                if norm_p and a.get("snapshot"):
                    file_snaps[norm_p] = {
                        "path": raw_path,
                        "norm_path": norm_p,
                        "snapshot": str(a["snapshot"]),
                        "sha256": str(a.get("sha256") or ""),
                    }
        snapshots_by_att[aid] = file_snaps
        notes_by_att[aid] = notes

    for att in attempts_list:
        aid = att["id"]
        file_snaps = snapshots_by_att.get(aid, {})
        primary_code_parent = (code_parents_by_att.get(aid) or [None])[0]
        files_out: List[Dict[str, Any]] = []
        total_added = 0
        total_removed = 0

        for norm_p, snap in file_snaps.items():
            cur_text = _read_artifact_text(store, snap["snapshot"])
            if cur_text is None:
                continue
            cur_lines = cur_text.splitlines()
            base_aid, base_snap = _find_ancestor_code_snapshot(aid, norm_p, code_parents_by_att, snapshots_by_att)
            status = "added"
            added = len(cur_lines)
            removed = 0
            diff_text = ""
            diff_truncated = False
            base_snapshot_name = None
            if base_aid and base_snap:
                base_snapshot_name = base_snap["snapshot"]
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
                                fromfile=f"{base_aid}/{snap['path']}",
                                tofile=f"{aid}/{snap['path']}",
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
                                    f"--- {base_aid}/{snap['path']}",
                                    f"+++ {aid}/{snap['path']}",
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
        "total_s": round(sum(global_phase_totals.values()), 4),
        "phase_colors": resolved_phase_colors,
    }

    return {
        "schema": "agent-tracing/dag@1",
        "meta": meta,
        "categories": VISUAL_CATEGORIES,
        "primitives": registry.all(),
        "attempts": attempts_list,
        "global_items": global_items,
        "edges": edges,
        "best_attempt_id": best_id,
        "best_verified_attempt_id": best_verified_id,
        "selected_attempt_id": selected_attempt_id,
        "best_path": best_path,
        "global_profiling": global_profiling,
        "global_usage": {
            **global_usage,
            "by_model": usage_by_model,
        },
        "event_count": len(events),
    }
