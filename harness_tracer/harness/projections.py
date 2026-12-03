"""Pure projection builders for Operator Harness views (zero disk I/O or store mutation)."""

from typing import Any, Dict, List, Optional, Tuple


def build_comparison_groups(
    *,
    ordered_candidates: List[Tuple[str, Dict[str, Any]]],
    comparison_group_order: List[str],
    comparison_group_meta: Dict[str, Dict[str, Any]],
    comparison_group_runs: Dict[str, Dict[str, List[Dict[str, Any]]]],
    run_to_group_key: Dict[str, str],
    run_to_target_cand: Dict[str, str],
    desired_prom: Optional[Tuple[str, str, str]],
    tree_best: Any,
) -> List[Dict[str, Any]]:
    """Build strictly isolated per-`comparison_identity` groups with same-group deltas and winners."""
    cand_order_idx = {cid: i for i, (cid, _) in enumerate(ordered_candidates)}
    tree_best_comp = (
        tree_best.get("comparison")
        if isinstance(tree_best, dict) and isinstance(tree_best.get("comparison"), str)
        else None
    )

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
                        and tree_best_comp in (
                            comparison_group_meta[gk].get("previous_comparison_identity"),
                            comparison_group_meta[gk].get("previous_measurement_identity"),
                        )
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

        gmeta_pub = {k: v for k, v in gmeta.items()
                     if k not in ("previous_comparison_identity", "previous_measurement_identity")}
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
    return comparison_groups_out
