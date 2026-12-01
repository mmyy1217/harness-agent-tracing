"""Pure deterministic extraction of Operator Harness execution timeline & control-plane stats.

Zero disk I/O and zero mutation of caller inputs. Accepts pre-decoded upstream records
and returns `(execution_timeline_view, warnings)`.

Key invariants:
- Single clock per interval: coordinator run/reservation/job intervals use offset-aware
  `tree.json` `events[].at` strictly. Never subtracts remote observation timestamps from
  coordinator timestamps, and never masks reversed clocks with min/max.
- Separates `reservations[]` (reserve -> settle) from `jobs[]` (intent -> terminal) so
  multiple jobs sharing one reservation never double-count reservation duration.
- Separates three candidate roles per run: `input_candidate_id`, `evaluated_candidate_id`,
  and `produced_candidate_ids` (only from verified `producer_run` provenance).
- Preserves explicit `clock_domain` per receipt (`coordinator_aligned`, `host_local`,
  `elapsed_only`, `untimed`) and joins receipts to jobs strictly by verified
  `(project_id, run_id, request_id)`.
"""

from bisect import bisect_right
import math
from typing import Any, Dict, List, Optional, Set, Tuple

from .contracts import parse_aware_iso_instant


TERMINAL_JOB_STATUSES = {"exited", "cancelled", "not_submitted"}

_STAGE_OP_PHASE: Dict[Tuple[str, str], str] = {
    ("develop", "code-only"): "edit",
    ("develop", "implement-and-validate"): "edit",
    ("develop", "initial-and-validate"): "edit",
    ("develop", "verify-only"): "eval",
    ("develop", "collect-only"): "profile",
}

_STAGE_DEFAULT_PHASE: Dict[str, str] = {
    "analysis": "analysis",
    "develop": "edit",
    "establish-baseline": "preflight",
    "port-baseline": "preflight",
    "prepare-environment": "preflight",
    "device-test": "eval",
}


def _merge_intervals(intervals: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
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


def _nest_compiles(phases):
    parents = {}
    children = {}
    for row in phases:
        if row["source"] != "worker" or row["phase"] == "compile":
            continue
        key = row["request_id"], row.get("case_id")
        parents.setdefault(key, []).append(row)
    for row in phases:
        if row["source"] != "worker" or row["phase"] != "compile":
            continue
        start, end = (parse_aware_iso_instant(row[k]) for k in ("started_at", "ended_at"))
        if start is None or end is None:
            continue
        matches = []
        for parent in parents.get((row["request_id"], row.get("case_id")), []):
            lo, hi = (parse_aware_iso_instant(parent[k]) for k in ("started_at", "ended_at"))
            if lo is not None and hi is not None and lo <= start <= end <= hi:
                matches.append(parent)
        if len(matches) == 1:
            parent = matches[0]
            row["inside_phase"] = parent["phase"]
            children.setdefault(id(parent), []).append((start, end))
    for group in parents.values():
        for parent in group:
            windows = children.get(id(parent))
            if windows:
                parent["compile_wall_s"] = sum(b - a for a, b in _merge_intervals(windows))


def _classify_interval(
    start_str: Optional[str],
    end_str: Optional[str],
    *,
    is_terminal: bool,
) -> Tuple[str, Optional[float], Optional[float], Optional[float]]:
    """Classify `(timing_status, duration_s, start_ep, end_ep)` without masking reversed clocks."""
    s_ep = parse_aware_iso_instant(start_str)
    e_ep = parse_aware_iso_instant(end_str)
    if s_ep is not None and e_ep is not None:
        if e_ep >= s_ep:
            return "timed", round(e_ep - s_ep, 4), s_ep, e_ep
        return "reversed_clock", None, s_ep, e_ep
    if s_ep is not None and not is_terminal:
        return "open", None, s_ep, None
    if is_terminal and s_ep is None:
        return "missing_start", None, None, e_ep
    return "untimed", None, s_ep, e_ep


def _resolve_phase(stage: str, operation: str) -> str:
    st = (stage or "").strip()
    op = (operation or "").strip()
    if (st, op) in _STAGE_OP_PHASE:
        return _STAGE_OP_PHASE[(st, op)]
    return _STAGE_DEFAULT_PHASE.get(st, "other")


def _classify_job_outcome(
    *,
    final_status: str,
    terminal: bool,
    res_settled: bool,
    res_used: Optional[float],
    res_shared: bool,
    obs: Optional[Dict[str, Any]],
) -> str:
    used_pos = isinstance(res_used, (int, float)) and not isinstance(res_used, bool) and res_used > 0
    guard_started = obs.get("device_guard_started") if isinstance(obs, dict) else None
    worker_started = obs.get("device_worker_started") if isinstance(obs, dict) else None
    guard_exit = obs.get("guard_exit") if isinstance(obs, dict) else None
    # Job-specific verified observation always takes precedence over reservation-level aggregates.
    if worker_started is True:
        return "used_device"
    if terminal and guard_started is False:
        return "env_or_launch_failed"
    if terminal and worker_started is False and (guard_started is True or guard_exit is not None):
        return "guard_exited_no_worker"
    # Attribute positive reservation usage to a job only when the reservation is not shared across sibling jobs.
    if used_pos and not res_shared and worker_started is not False:
        return "used_device"
    if terminal and res_settled and isinstance(res_used, (int, float)) and res_used == 0:
        return "unacquired"
    if terminal and not res_settled:
        return "terminal_unsettled"
    if final_status == "unknown":
        return "unknown"
    if not terminal:
        return "in_flight"
    # Terminal job without per-job observation on a shared positive-usage reservation (or missing usage):
    # keep outcome unknown rather than fabricating zero usage or attributing sibling usage.
    return "unknown"


def extract_harness_timeline(
    *,
    project_id: str,
    tree: Dict[str, Any],
    run_records: Dict[str, Dict[str, Any]],
    cand_producers: Dict[str, List[str]],
    decoded_receipts_by_run: Dict[str, List[Dict[str, Any]]],
    verified_observations: Dict[str, Dict[str, Any]],
    checked_at: str,
    project_events=(),
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Build compact `operator_harness.execution_timeline` projection and timeline warnings."""
    warnings: List[Dict[str, Any]] = []
    upstream_events: List[Dict[str, Any]] = list(tree.get("events") or [])
    ctrl = tree.get("control") if isinstance(tree.get("control"), dict) else {}
    ctrl_budgets = ctrl.get("budgets") if isinstance(ctrl.get("budgets"), dict) else {}
    ctrl_reservations = ctrl.get("reservations") if isinstance(ctrl.get("reservations"), dict) else {}
    ctrl_jobs = ctrl.get("jobs") if isinstance(ctrl.get("jobs"), dict) else {}

    # 1. Single chronological scan over `tree["events"]` using offset-aware coordinator timestamps.
    reference_end_at: Optional[str] = None
    reference_end_ep: Optional[float] = None

    run_admit_ts: Dict[str, Tuple[int, str]] = {}
    run_term_ts: Dict[str, Tuple[int, str]] = {}
    run_queue_item: Dict[str, str] = {}
    run_request_id: Dict[str, str] = {}
    run_batch_id: Dict[str, str] = {}

    lifecycle = []
    for event in project_events:
        if (isinstance(event, dict) and event.get("action") == "claim"
                and parse_aware_iso_instant(event.get("at")) is not None):
            lifecycle.append(dict(at=event["at"], label="协调者接管", owner=event.get("owner")))
    coordinator_events = []
    clock_labels = {}
    activities_by_run = {}
    res_events: Dict[str, Dict[str, Any]] = {}
    job_events: Dict[str, Dict[str, Any]] = {}

    def _note_ref_end(at_str: Optional[str]) -> Optional[float]:
        nonlocal reference_end_at, reference_end_ep
        ep = parse_aware_iso_instant(at_str)
        if ep is not None and at_str is not None:
            if reference_end_ep is None or ep >= reference_end_ep:
                reference_end_ep = ep
                reference_end_at = at_str
        return ep

    for ev_idx, up_ev in enumerate(upstream_events):
        if not isinstance(up_ev, dict):
            continue
        at_raw = up_ev.get("at")
        at_str = at_raw.strip() if isinstance(at_raw, str) and at_raw.strip() else None
        at_ep = _note_ref_end(at_str)
        op = up_ev.get("operation")
        if not isinstance(op, dict):
            continue
        op_name = op.get("op")
        if not isinstance(op_name, str):
            continue

        if at_ep is not None:
            if op_name in ("control-pause", "control-resume"):
                lifecycle.append(dict(at=at_str, label="暂停新任务" if op_name == "control-pause" else "恢复派发"))
            coordinator_events.append((at_ep, op_name))
            clock_labels[at_ep] = at_str

        if op_name == "run":
            rid = op.get("id")
            if isinstance(rid, str) and rid and at_ep is not None and at_str is not None:
                run_admit_ts.setdefault(rid, (ev_idx, at_str))
        elif op_name == "queue-admit":
            rid = op.get("run_id")
            if isinstance(rid, str) and rid:
                if isinstance(op.get("id"), str) and op["id"]:
                    run_queue_item[rid] = op["id"]
                if isinstance(op.get("request_id"), str) and op["request_id"]:
                    run_request_id[rid] = op["request_id"]
                if at_ep is not None and at_str is not None:
                    run_admit_ts.setdefault(rid, (ev_idx, at_str))
        elif op_name == "develop-batch":
            bid = str(op.get("id") or "")
            for member in op.get("members") or []:
                if not isinstance(member, dict):
                    continue
                # Upstream search@1 uses `members[].id`; keep `run_id` fallback for defensive resilience.
                m_rid = member.get("id") or member.get("run_id")
                if isinstance(m_rid, str) and m_rid:
                    if bid:
                        run_batch_id[m_rid] = bid
                    if at_ep is not None and at_str is not None:
                        run_admit_ts.setdefault(m_rid, (ev_idx, at_str))
        elif op_name in ("accept", "close-run"):
            rid = op.get("id") or op.get("run_id")
            if isinstance(rid, str) and rid and at_ep is not None and at_str is not None:
                run_term_ts[rid] = (ev_idx, at_str)
        elif op_name == "run-activity" and at_ep is not None:
            rid, key = op.get("run_id"), op.get("id")
            if not isinstance(rid, str) or not isinstance(key, str):
                continue
            activities = activities_by_run.setdefault(rid, {})
            if op.get("state") == "start" and isinstance(op.get("label"), str):
                activities.setdefault(key, dict(id=key, label=op["label"], started_at=at_str, ended_at=None))
            elif op.get("state") == "end" and key in activities:
                activity = activities[key]
                if at_ep >= parse_aware_iso_instant(activity["started_at"]):
                    activity["ended_at"] = at_str
        elif op_name == "control-reserve":
            res_id = op.get("id")
            if isinstance(res_id, str) and res_id:
                rec = res_events.setdefault(res_id, {"seq": ev_idx})
                if isinstance(op.get("run_id"), str) and op["run_id"]:
                    rec["run_id"] = op["run_id"]
                if isinstance(op.get("pool"), str) and op["pool"]:
                    rec["pool"] = op["pool"]
                if isinstance(op.get("amount"), (int, float)) and not isinstance(op.get("amount"), bool):
                    rec["amount"] = op["amount"]
                if at_ep is not None and at_str is not None and "reserved_at" not in rec:
                    rec["reserved_at"] = at_str
        elif op_name == "control-settle":
            res_id = op.get("id")
            if isinstance(res_id, str) and res_id:
                rec = res_events.setdefault(res_id, {"seq": ev_idx})
                rec["settled"] = True
                if isinstance(op.get("used"), (int, float)) and not isinstance(op.get("used"), bool):
                    rec["used"] = op["used"]
                if at_ep is not None and at_str is not None:
                    rec["settled_at"] = at_str
        elif op_name == "control-job":
            jid = op.get("id")
            if isinstance(jid, str) and jid:
                jrec = job_events.setdefault(jid, {"seq": ev_idx, "transitions": []})
                if isinstance(op.get("reservation_id"), str) and op["reservation_id"]:
                    jrec.setdefault("reservation_id", op["reservation_id"])
                st = str(op.get("status") or "")
                jrec["transitions"].append((ev_idx, at_str, st))
                if st:
                    jrec["last_status"] = st
                if at_ep is not None and at_str is not None:
                    if st == "intent" and "intent_at" not in jrec:
                        jrec["intent_at"] = at_str
                    jrec["last_at"] = at_str
                    jrec.setdefault("first_at", at_str)
                    if st == "submitted" and "submitted_at" not in jrec:
                        jrec["submitted_at"] = at_str
                    if st in TERMINAL_JOB_STATUSES:
                        jrec["terminal_at"] = at_str

    # 2. Materialize reservations independently (merge events + authoritative `tree.control.reservations`).
    all_res_ids = sorted(
        set(res_events.keys()) | set(ctrl_reservations.keys()),
        key=lambda r: (res_events.get(r, {}).get("seq", 10**9), r),
    )
    reservations_by_id: Dict[str, Dict[str, Any]] = {}
    reservations_by_run: Dict[str, List[Dict[str, Any]]] = {}

    for res_id in all_res_ids:
        ev_r = res_events.get(res_id) or {}
        st_r = ctrl_reservations.get(res_id) if isinstance(ctrl_reservations.get(res_id), dict) else {}
        run_id = str(st_r.get("run_id") or ev_r.get("run_id") or "")
        pool = str(st_r.get("pool") or ev_r.get("pool") or "")
        budget_info = ctrl_budgets.get(pool) if isinstance(ctrl_budgets.get(pool), dict) else {}
        unit = str(budget_info.get("unit") or st_r.get("unit") or "")
        amount = st_r.get("amount") if st_r.get("amount") is not None else ev_r.get("amount")
        settled = bool(st_r.get("settled")) or bool(ev_r.get("settled")) or (st_r.get("status") == "settled")
        used = st_r.get("used") if st_r.get("used") is not None else ev_r.get("used")
        if used is not None and not settled and "used" in st_r:
            settled = True
        reserved_at = ev_r.get("reserved_at")
        settled_at = ev_r.get("settled_at") if settled else None

        t_status, dur_s, _, _ = _classify_interval(reserved_at, settled_at, is_terminal=settled)
        if t_status == "reversed_clock":
            warnings.append(
                {
                    "severity": "warning",
                    "kind": "timeline_reversed_clock",
                    "target": f"reservation:{res_id}",
                    "run_id": run_id or None,
                    "message": f"控制预留 {res_id} 结算时间早于预留时间（已保留原始时间戳并跳过时长计算）",
                    "checked_at": checked_at,
                }
            )
        res_obj = {
            "reservation_id": res_id,
            "run_id": run_id or None,
            "pool": pool or None,
            "unit": unit or None,
            "amount": amount,
            "used": used,
            "settled": settled,
            "reserved_at": reserved_at,
            "settled_at": settled_at,
            "duration_s": dur_s,
            "timing_status": t_status,
            "open": not settled,
        }
        reservations_by_id[res_id] = res_obj
        if run_id:
            reservations_by_run.setdefault(run_id, []).append(res_obj)

    # 3. Materialize jobs independently (merge events + authoritative `tree.control.jobs`).
    all_job_ids = sorted(
        set(job_events.keys()) | set(ctrl_jobs.keys()),
        key=lambda j: (job_events.get(j, {}).get("seq", 10**9), j),
    )
    res_job_counts: Dict[str, int] = {}
    for jid in all_job_ids:
        ev_j = job_events.get(jid) or {}
        st_j = ctrl_jobs.get(jid) if isinstance(ctrl_jobs.get(jid), dict) else {}
        rid_link = str(st_j.get("reservation_id") or ev_j.get("reservation_id") or "")
        if rid_link:
            res_job_counts[rid_link] = res_job_counts.get(rid_link, 0) + 1

    jobs_by_run: Dict[str, List[Dict[str, Any]]] = {}
    job_ids_by_run: Dict[str, Set[str]] = {}

    for jid in all_job_ids:
        ev_j = job_events.get(jid) or {}
        st_j = ctrl_jobs.get(jid) if isinstance(ctrl_jobs.get(jid), dict) else {}
        res_id = str(st_j.get("reservation_id") or ev_j.get("reservation_id") or "")
        linked_res = reservations_by_id.get(res_id) if res_id else None
        run_id = str(st_j.get("run_id") or (linked_res or {}).get("run_id") or "")
        pool = (linked_res or {}).get("pool")
        final_status = str(st_j.get("status") or ev_j.get("last_status") or "unknown")
        terminal = final_status in TERMINAL_JOB_STATUSES

        # Keep `intent_at` strictly from timestamped `intent` transitions so jobs missing
        # an intent record honestly report `missing_start` instead of fabricating 0s/partial spans.
        intent_at = ev_j.get("intent_at")
        submitted_at = ev_j.get("submitted_at")
        terminal_at = ev_j.get("terminal_at") if terminal else None
        t_status, dur_s, _, _ = _classify_interval(intent_at, terminal_at, is_terminal=terminal)
        if t_status == "reversed_clock":
            warnings.append(
                {
                    "severity": "warning",
                    "kind": "timeline_reversed_clock",
                    "target": f"job:{jid}",
                    "run_id": run_id or None,
                    "message": f"控制作业 {jid} 终态时间早于 intent 时间（已保留原始时间戳并跳过时长计算）",
                    "checked_at": checked_at,
                }
            )

        obs = verified_observations.get(jid)
        outcome_tag = _classify_job_outcome(
            final_status=final_status,
            terminal=terminal,
            res_settled=bool((linked_res or {}).get("settled")),
            res_used=(linked_res or {}).get("used"),
            res_shared=res_job_counts.get(res_id, 0) > 1,
            obs=obs,
        )
        job_obj: Dict[str, Any] = {
            "job_id": jid,
            "run_id": run_id or None,
            "reservation_id": res_id or None,
            "pool": pool,
            "final_status": final_status,
            "terminal": terminal,
            "outcome_tag": outcome_tag,
            "intent_at": intent_at,
            "submitted_at": submitted_at,
            "last_event_at": ev_j.get("last_at"),
            "terminal_at": terminal_at,
            "duration_s": dur_s,
            "timing_status": t_status,
            "open": not terminal,
        }
        if obs is not None:
            job_obj["observation"] = dict(obs)
        if run_id:
            jobs_by_run.setdefault(run_id, []).append(job_obj)
            job_ids_by_run.setdefault(run_id, set()).add(jid)

    # 4. Build runs ordered chronologically by coordinator admission (falling back to upstream run order).
    def _run_sort_key(rid: str) -> Tuple[int, float, int, str]:
        admit_info = run_admit_ts.get(rid)
        if admit_info is not None:
            ep = parse_aware_iso_instant(admit_info[1])
            if ep is not None:
                return (0, ep, admit_info[0], rid)
        term_info = run_term_ts.get(rid)
        if term_info is not None:
            ep = parse_aware_iso_instant(term_info[1])
            if ep is not None:
                return (1, ep, term_info[0], rid)
        return (2, 0.0, run_records[rid].get("order_idx", 10**9), rid)

    ordered_run_ids = sorted(run_records.keys(), key=_run_sort_key)

    runs_out: List[Dict[str, Any]] = []
    timed_run_intervals: List[Tuple[float, float]] = []
    timed_run_starts: List[float] = []
    timed_run_ends: List[float] = []
    by_stage_s: Dict[str, float] = {}
    timed_run_count = 0
    open_run_count = 0
    closed_run_count = 0
    cumulative_run_s = 0.0

    receipt_count_total = 0
    receipt_total_s = 0.0
    receipt_aligned_count = 0
    receipt_elapsed_only_count = 0
    receipt_host_local_count = 0

    for rid in ordered_run_ids:
        rec = run_records[rid]
        lifecycle_status = str(rec.get("lifecycle_status") or "in_flight")
        is_terminal = lifecycle_status in ("accepted", "closed")
        if lifecycle_status == "closed":
            closed_run_count += 1
        elif lifecycle_status == "in_flight":
            open_run_count += 1

        admit_str = run_admit_ts[rid][1] if rid in run_admit_ts else None
        term_str = run_term_ts[rid][1] if (is_terminal and rid in run_term_ts) else None
        t_status, dur_s, s_ep, e_ep = _classify_interval(admit_str, term_str, is_terminal=is_terminal)
        if t_status == "reversed_clock":
            warnings.append(
                {
                    "severity": "warning",
                    "kind": "timeline_reversed_clock",
                    "target": f"run:{rid}",
                    "run_id": rid,
                    "message": f"run {rid} 结束时间早于准入时间（已保留原始时间戳并跳过时长计算）",
                    "checked_at": checked_at,
                }
            )
        elif t_status == "timed" and dur_s is not None and s_ep is not None and e_ep is not None:
            timed_run_count += 1
            cumulative_run_s += dur_s
            timed_run_starts.append(s_ep)
            timed_run_ends.append(e_ep)
            if e_ep > s_ep:
                timed_run_intervals.append((s_ep, e_ep))
            stage_k = str(rec.get("stage") or "other")
            by_stage_s[stage_k] = round(by_stage_s.get(stage_k, 0.0) + dur_s, 4)

        # Deduplicate & clock-domain-classify receipts for this run
        run_job_ids = job_ids_by_run.get(rid, set())
        seen_receipts: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        receipt_spans_out: List[Dict[str, Any]] = []
        for idx_r, dec in enumerate(decoded_receipts_by_run.get(rid) or []):
            req_id = str(dec.get("request_id") or "")
            dedup_key = (
                str(dec.get("project_id") or project_id),
                str(dec.get("run_id") or rid),
                req_id or f"__anon_{idx_r}",
            )
            el_s = dec.get("elapsed_seconds")
            r_dur = round(float(el_s), 4) if isinstance(el_s, (int, float)) and math.isfinite(el_s) and el_s >= 0 else None
            r_start = dec.get("started_at")
            r_end = dec.get("ended_at")
            r_s_ep = parse_aware_iso_instant(r_start)
            r_e_ep = parse_aware_iso_instant(r_end)

            # Determine clock domain strictly: only overlay on coordinator axis when both endpoints
            # are offset-aware AND align within the owning run's coordinator window.
            if dec.get("has_paired_endpoints") and r_s_ep is not None and r_e_ep is not None and r_e_ep >= r_s_ep:
                aligned = False
                if s_ep is not None and e_ep is not None:
                    aligned = (r_s_ep >= s_ep - 1.0) and (r_e_ep <= e_ep + 1.0)
                elif s_ep is not None and t_status == "open":
                    aligned = r_s_ep >= s_ep - 1.0
                c_domain = "coordinator_aligned" if aligned else "host_local"
            elif r_dur is not None:
                c_domain = "elapsed_only"
            else:
                c_domain = "untimed"

            matched_job_id = (
                req_id
                if (req_id and dec.get("identity_ok") is True and req_id in run_job_ids)
                else None
            )
            att_info = dec.get("attestation") or {}
            span_obj = {
                "request_id": req_id or None,
                "backend": str(dec.get("backend") or ""),
                "candidate_id": dec.get("candidate_id"),
                "status": str(dec.get("status") or ""),
                "valid": bool(dec.get("valid")),
                "identity_ok": bool(dec.get("identity_ok")),
                "clock_domain": c_domain,
                "elapsed_source": dec.get("elapsed_source"),
                "duration_s": r_dur,
                "started_at": r_start,
                "ended_at": r_end,
                "matched_job_id": matched_job_id,
                "phase_spans": dec.get("phase_spans") or [],
                "phase_error": dec.get("phase_error"),
                "device_status": att_info.get("device_status"),
                "device_exits_ok": att_info.get("device_exits_ok"),
                "device_conflicts": (
                    att_info.get("device_conflicts")
                    if (att_info.get("device_identity_ok") is True and att_info.get("device_conflicts_valid") is True)
                    else None
                ),
            }
            if dedup_key in seen_receipts:
                prev_sp = seen_receipts[dedup_key]
                conflicts_disagree = prev_sp.get("device_conflicts") != span_obj.get("device_conflicts")
                dev_status_disagree = prev_sp.get("device_status") != span_obj.get("device_status")
                dev_exits_disagree = prev_sp.get("device_exits_ok") != span_obj.get("device_exits_ok")
                if (
                    prev_sp.get("duration_s") != span_obj.get("duration_s")
                    or prev_sp.get("started_at") != span_obj.get("started_at")
                    or prev_sp.get("ended_at") != span_obj.get("ended_at")
                    or prev_sp.get("status") != span_obj.get("status")
                    or dev_status_disagree
                    or dev_exits_disagree
                    or conflicts_disagree
                ):
                    if conflicts_disagree:
                        prev_sp["device_conflicts"] = None
                    if dev_status_disagree:
                        prev_sp["device_status"] = None
                    if dev_exits_disagree:
                        prev_sp["device_exits_ok"] = None
                    warnings.append(
                        {
                            "severity": "warning",
                            "kind": "duplicate_conflicting_receipt",
                            "target": f"run:{rid}/request:{req_id or idx_r}",
                            "run_id": rid,
                            "message": f"run {rid} 存在重复且内容冲突的执行回执 (request_id={req_id or idx_r})，时间线汇总已去重",
                            "checked_at": checked_at,
                        }
                    )
                continue
            seen_receipts[dedup_key] = span_obj
            receipt_spans_out.append(span_obj)
            receipt_count_total += 1
            if r_dur is not None:
                receipt_total_s += r_dur
            if c_domain == "coordinator_aligned":
                receipt_aligned_count += 1
            elif c_domain == "elapsed_only":
                receipt_elapsed_only_count += 1
            elif c_domain == "host_local":
                receipt_host_local_count += 1

        # A terminal observation and an accepted validation may attest the same worker log.
        phases_by_request = {}
        for receipt in receipt_spans_out:
            if receipt.get("identity_ok") and receipt.get("request_id"):
                phases_by_request[receipt["request_id"]] = (
                    receipt["phase_spans"], receipt["started_at"], receipt["ended_at"], receipt.get("phase_error"))
        for job in jobs_by_run.get(rid, []):
            request = job["job_id"]
            obs = job.get("observation") or {}
            existing = phases_by_request.get(request, ([], None, None, None))
            phases_by_request[request] = (existing[0] or obs.get("phase_spans") or [], job["intent_at"],
                                          job["terminal_at"], obs.get("phase_error") or existing[3])
        phases = []
        for request, (records, start, end, error) in phases_by_request.items():
            if error:
                warnings.append(dict(kind="phase_log_invalid", severity="warning", run_id=rid,
                                     target=request, message=error, checked_at=checked_at))
            lo, hi = parse_aware_iso_instant(start), parse_aware_iso_instant(end)
            for row in records:
                beg, fin = parse_aware_iso_instant(row["started_at"]), parse_aware_iso_instant(row["ended_at"])
                aligned = (None not in (s_ep, e_ep, lo, hi, beg, fin)
                           and s_ep <= beg <= fin <= e_ep and lo <= beg <= fin <= hi)
                phases.append(dict(row, request_id=request, aligned=aligned))

        _nest_compiles(phases)
        stage_str = str(rec.get("stage") or "develop")
        op_str = str(rec.get("operation") or "")
        runs_out.append(
            {
                "run_id": rid,
                "search_node_id": str(rec.get("search_node_id") or ""),
                "stage": stage_str,
                "operation": op_str,
                "phase": _resolve_phase(stage_str, op_str),
                "lifecycle_status": lifecycle_status,
                "disposition": rec.get("disposition"),
                "timing_status": t_status,
                "open": lifecycle_status == "in_flight",
                "admitted_at": admit_str,
                "ended_at": term_str,
                "duration_s": dur_s,
                "queue_item_id": rec.get("queue_item_id") or run_queue_item.get(rid),
                "request_id": run_request_id.get(rid),
                "batch_id": rec.get("batch_id") or run_batch_id.get(rid),
                "input_candidate_id": rec.get("input_candidate_id"),
                "evaluated_candidate_id": rec.get("evaluated_candidate_id"),
                "produced_candidate_ids": list(cand_producers.get(rid) or []),
                "summary": str(rec.get("summary") or ""),
                "task_path": rec.get("task_path"),
                "result_path": rec.get("result_path"),
                "reservations": list(reservations_by_run.get(rid) or []),
                "jobs": list(jobs_by_run.get(rid) or []),
                "receipt_spans": receipt_spans_out,
                "phase_spans": phases,
                "coordinator_activities": list(activities_by_run.get(rid, {}).values()),
            }
        )

    # 5. Build separate reservation & pool summaries (never conflating reservations with jobs).
    res_timed_count = 0
    res_open_count = 0
    res_unacquired_count = 0
    res_total_s = 0.0
    by_pool: Dict[str, Dict[str, Any]] = {}

    def _pool_bucket(pool_name: Optional[str], unit_name: Optional[str] = None) -> Dict[str, Any]:
        key = pool_name or "(default)"
        b = by_pool.setdefault(
            key,
            {
                "pool": key,
                "unit": unit_name or None,
                "reservations": 0,
                "timed_reservations": 0,
                "jobs": 0,
                "total_reservation_s": 0.0,
                "total_job_s": 0.0,
                "used_total": 0.0,
                "by_outcome": {},
            },
        )
        if unit_name and not b.get("unit"):
            b["unit"] = unit_name
        return b

    for res_obj in reservations_by_id.values():
        b = _pool_bucket(res_obj.get("pool"), res_obj.get("unit"))
        b["reservations"] += 1
        if res_obj.get("open"):
            res_open_count += 1
        if res_obj.get("timing_status") == "timed" and res_obj.get("duration_s") is not None:
            res_timed_count += 1
            res_total_s += float(res_obj["duration_s"])
            b["timed_reservations"] += 1
            b["total_reservation_s"] = round(b["total_reservation_s"] + float(res_obj["duration_s"]), 4)
        used_v = res_obj.get("used")
        if isinstance(used_v, (int, float)) and not isinstance(used_v, bool):
            b["used_total"] = round(b["used_total"] + float(used_v), 6)
            if res_obj.get("settled") and used_v == 0:
                res_unacquired_count += 1

    total_job_count = 0
    total_job_s = 0.0
    job_outcomes: Dict[str, int] = {}
    for run_jobs in jobs_by_run.values():
        for j in run_jobs:
            total_job_count += 1
            out_tag = str(j.get("outcome_tag") or "unknown")
            job_outcomes[out_tag] = job_outcomes.get(out_tag, 0) + 1
            b = _pool_bucket(j.get("pool"))
            b["jobs"] += 1
            b["by_outcome"][out_tag] = b["by_outcome"].get(out_tag, 0) + 1
            if j.get("timing_status") == "timed" and j.get("duration_s") is not None:
                total_job_s += float(j["duration_s"])
                b["total_job_s"] = round(b["total_job_s"] + float(j["duration_s"]), 4)

    merged_active = _merge_intervals(timed_run_intervals)
    gaps = []
    coordinator_events.sort()
    event_times = [t for t, _ in coordinator_events]
    for (_, left), (right, _) in zip(merged_active, merged_active[1:]):
        points = []
        for index in range(bisect_right(event_times, left), len(event_times)):
            t, name = coordinator_events[index]
            if t >= right:
                break
            points.append(dict(at=clock_labels[t], operation=name))
        gaps.append(dict(started_at=clock_labels[left], ended_at=clock_labels[right],
                         duration_s=round(right - left, 4), events=points))
    active_wall_union_s = round(sum(e - s for s, e in merged_active), 4)
    wall_clock_span_s = (
        round(max(timed_run_ends) - min(timed_run_starts), 4)
        if timed_run_starts and timed_run_ends
        else 0.0
    )

    # Sort warnings deterministically so repeat syncs stay strictly idempotent.
    warnings.sort(key=lambda w: (str(w.get("kind") or ""), str(w.get("target") or ""), str(w.get("message") or "")))

    timeline_view = {
        "schema": "agent-tracing/harness-timeline@1",
        "reference_end_at": reference_end_at,
        "lifecycle_events": sorted(lifecycle, key=lambda ev: parse_aware_iso_instant(ev["at"])),
        "runs": runs_out,
        "summary": {
            "run_count": len(runs_out),
            "timed_run_count": timed_run_count,
            "open_run_count": open_run_count,
            "closed_run_count": closed_run_count,
            "wall_clock_span_s": wall_clock_span_s,
            "active_wall_union_s": active_wall_union_s,
            "task_window_gaps": gaps,
            "cumulative_run_s": round(cumulative_run_s, 4),
            "by_stage_s": dict(sorted(by_stage_s.items(), key=lambda kv: (-kv[1], kv[0]))),
            "reservation_summary": {
                "count": len(reservations_by_id),
                "timed_count": res_timed_count,
                "open_count": res_open_count,
                "unacquired_count": res_unacquired_count,
                "total_s": round(res_total_s, 4),
                "job_count": total_job_count,
                "total_job_s": round(total_job_s, 4),
                "job_outcomes": dict(sorted(job_outcomes.items())),
                "by_pool": [by_pool[k] for k in sorted(by_pool.keys())],
            },
            "receipt_summary": {
                "count": receipt_count_total,
                "total_s": round(receipt_total_s, 4),
                "aligned_count": receipt_aligned_count,
                "elapsed_only_count": receipt_elapsed_only_count,
                "host_local_count": receipt_host_local_count,
            },
        },
    }
    return timeline_view, warnings
