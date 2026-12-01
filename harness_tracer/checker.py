"""Lightweight trace quality checker and inline CLI hint engine."""

from datetime import datetime
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from .graph import (
    _NON_MEASURED_RESULT_STATUSES,
    _NON_VERIFIED_EVIDENCE_QUALITIES,
    _is_measured_metric_source,
    _is_number,
    build_dag,
)
from .store import TraceStore, atomic_write_json, sha256_file, utc_now


RENDER_STATE_FILE = "render_state.json"
HINT_STATE_FILE = "hint_state.json"


def _parse_epoch(ts: Optional[str]) -> Optional[float]:
    if not ts or not isinstance(ts, str):
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def record_render_state(store: TraceStore, output_path: Path, dag: Dict[str, Any]) -> None:
    """Persist the latest rendered viewer path and event watermark for `check --final`."""
    if not store.trace_id:
        return
    state = {
        "output": str(Path(output_path).resolve()),
        "event_count": int(dag.get("event_count") or 0),
        "rendered_at": utc_now(),
    }
    with store._lock():
        atomic_write_json(store.trace_dir / RENDER_STATE_FILE, state)


def load_render_state(store: TraceStore) -> Optional[Dict[str, Any]]:
    if not store.trace_id:
        return None
    path = store.trace_dir / RENDER_STATE_FILE
    if not path.exists() or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _load_seen_hints(store: TraceStore) -> Set[str]:
    if not store.trace_id:
        return set()
    path = store.trace_dir / HINT_STATE_FILE
    if not path.exists() or not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    if isinstance(data, list):
        return {str(x) for x in data if isinstance(x, str)}
    return set()


def _save_seen_hints(store: TraceStore, keys: Set[str]) -> None:
    if not store.trace_id:
        return
    with store._lock():
        atomic_write_json(store.trace_dir / HINT_STATE_FILE, sorted(keys))


def _finding(
    rule: str,
    message: str,
    attempt_id: Optional[str] = None,
    suggested_command: Optional[str] = None,
    fix_template: Optional[str] = None,
    dedupe_key: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "rule": rule,
        "severity": "warning",
        "attempt_id": attempt_id,
        "message": message,
        "suggested_command": suggested_command,
        "fix_template": fix_template,
        "dedupe_key": dedupe_key or f"{rule}:{attempt_id or '*'}",
    }


MIN_DETAIL_CHARS = 15
MIN_NARRATIVE_CHARS = 10


def _text_len(text: Optional[str]) -> int:
    return len("".join((text or "").split()))


def check_trace(
    store: TraceStore,
    final: bool = False,
    attempt_id: Optional[str] = None,
    quality: bool = False,
) -> Dict[str, Any]:
    """Run lightweight semantic & completeness checks against the materialized DAG."""
    dag = build_dag(store)
    meta = dag.get("meta") or {}
    attempts: List[Dict[str, Any]] = dag.get("attempts") or []
    edges: List[Dict[str, Any]] = dag.get("edges") or []
    primary_metric = meta.get("primary_metric")

    findings: List[Dict[str, Any]] = []

    scoped_attempts = [a for a in attempts if attempt_id is None or a.get("id") == attempt_id]

    # 1. Primary metric validity on measured/completed attempts (same rule as `_select_best_attempt`).
    if primary_metric:
        for att in scoped_attempts:
            aid = att.get("id")
            metrics = att.get("metrics") or {}
            has_key = primary_metric in metrics
            val = metrics.get(primary_metric)
            att_status = att.get("status")
            vs = att.get("verification_summary") or {}
            perf_state = vs.get("perf_state")
            explicit_non_primary = (
                att.get("evidence_quality") in _NON_VERIFIED_EVIDENCE_QUALITIES
                and not att.get("evidence_quality_inferred")
            )
            if has_key and not _is_number(val):
                findings.append(
                    _finding(
                        rule="non_numeric_primary_metric",
                        attempt_id=aid,
                        message=(
                            f"{aid} 的主指标 '{primary_metric}' 为非数值 ({val!r})，"
                            "无法参与 ★ 最优排名。"
                        ),
                        fix_template=f"harness-tracer update {aid} --metric {primary_metric}=VALUE",
                        dedupe_key=f"non_numeric_primary_metric:{aid}:{primary_metric}",
                    )
                )
            elif (
                not has_key
                and not explicit_non_primary
                and (
                    att_status in {"improved", "measured", "regressed"}
                    or (
                        att_status == "passed"
                        and perf_state in {"measured_primary", "diagnostic_only", "measured_unranked"}
                    )
                )
            ):
                other_keys = [k for k in metrics if k != primary_metric]
                if other_keys:
                    preview = ", ".join(other_keys[:3])
                    msg = (
                        f"{aid} 标记为 {att_status} 但缺少主指标 '{primary_metric}'"
                        f"（当前仅有辅助/诊断指标: {preview}）。"
                        "请补充主指标，或显式标记 --evidence-quality diagnostic 以区别于独占验收口径。"
                    )
                    tmpl = f"harness-tracer update {aid} --metric {primary_metric}=VALUE  # 或 --evidence-quality diagnostic"
                else:
                    msg = (
                        f"{aid} 标记为 {att_status} 但缺少主指标 '{primary_metric}'，"
                        "无法参与 ★ 最优排名。"
                    )
                    tmpl = f"harness-tracer update {aid} --metric {primary_metric}=VALUE"
                findings.append(
                    _finding(
                        rule="missing_primary_metric",
                        attempt_id=aid,
                        message=msg,
                        fix_template=tmpl,
                        dedupe_key=f"missing_primary_metric:{aid}:{primary_metric}",
                    )
                )

    # 2. `pivoted_from` edges without an explicit reason (always checked);
    #    `motivated_by` edges without `--reason` (checked in `--final` or `--quality`).
    for e in edges:
        etype = e.get("type")
        if e.get("auto_inferred"):
            continue
        tgt = e.get("target")
        if attempt_id is not None and tgt != attempt_id:
            continue
        if (e.get("reason") or "").strip():
            continue
        src = e.get("source")
        if etype == "pivoted_from":
            findings.append(
                _finding(
                    rule="missing_pivot_reason",
                    attempt_id=tgt,
                    message=f"转向边 {src} -> {tgt} (pivoted_from) 缺少 --reason 说明。",
                    fix_template=f"harness-tracer link {src} {tgt} --type pivoted_from --reason REASON",
                    dedupe_key=f"missing_pivot_reason:{src}->{tgt}",
                )
            )
        elif etype == "motivated_by" and (final or quality):
            findings.append(
                _finding(
                    rule="missing_motivated_reason",
                    attempt_id=tgt,
                    message=f"因果边 {src} -> {tgt} (motivated_by) 缺少 --reason 说明。",
                    fix_template=f"harness-tracer link {src} {tgt} --type motivated_by --reason REASON",
                    dedupe_key=f"missing_motivated_reason:{src}->{tgt}",
                )
            )

    # 3. Unverified timing cluster: >=3 attempts created within 5s with no measured timing.
    created_pts: List[Tuple[float, str, bool]] = []
    for att in attempts:
        ep = _parse_epoch(att.get("created_at"))
        if ep is not None:
            has_timing = bool(att.get("timeline"))
            created_pts.append((ep, att["id"], has_timing))
    created_pts.sort(key=lambda x: x[0])
    cluster_ids: Optional[List[str]] = None
    for i in range(len(created_pts) - 2):
        window = created_pts[i : i + 3]
        if window[2][0] - window[0][0] <= 5.0 and all(not w[2] for w in window):
            if attempt_id is None or attempt_id in {w[1] for w in window}:
                cluster_ids = [w[1] for w in window]
                break
    if cluster_ids:
        findings.append(
            _finding(
                rule="unverified_timing_cluster",
                attempt_id=attempt_id,
                message=(
                    f"这段实验（{', '.join(cluster_ids)}）缺少可核验的计时（5 秒内连续创建且无运行/阶段计时），"
                    "后续实验建议先建 attempt 再用 harness-tracer run 包裹实际命令。"
                ),
                fix_template="harness-tracer run -- COMMAND",
                dedupe_key="unverified_timing_cluster",
            )
        )

    # 3b. Code-snapshot & narrative richness checks (re-inject concrete writing prompts).
    terminal_statuses = {"passed", "improved", "regressed", "failed", "abandoned"}
    for att in scoped_attempts:
        aid = att.get("id")
        items = att.get("items") or []
        wk_items = [it for it in items if it.get("primitive") == "write_kernel"]
        if wk_items:
            code_arts = [
                a
                for it in items
                for a in (it.get("artifacts") or [])
                if isinstance(a, dict) and a.get("kind") == "code_snapshot"
            ]
            has_code_snap = any(a.get("snapshot") for a in code_arts)
            oversized_code = [a for a in code_arts if not a.get("snapshot") and not a.get("missing")]
            if not has_code_snap:
                if oversized_code:
                    sample_p = oversized_code[0].get("path") or oversized_code[0].get("label") or "file"
                    findings.append(
                        _finding(
                            rule="write_kernel_missing_code_snapshot",
                            attempt_id=aid,
                            message=(
                                f"{aid} 引用的源码文件 '{sample_p}' 超过 512KB 快照上限或启用了 --no-snapshot，"
                                "未能保存到 artifacts/，因此前端无法生成源码与父子 Diff。建议拆分核心核函数文件或附带精简补丁。"
                            ),
                            fix_template=f'harness-tracer action write_kernel "记录核心核函数源码" --attempt {aid} --file SMALLER_KERNEL_FILE.py --detail "对照代码差异说明改动点与动机"',
                            dedupe_key=f"write_kernel_missing_code_snapshot:{aid}",
                        )
                    )
                else:
                    findings.append(
                        _finding(
                            rule="write_kernel_missing_code_snapshot",
                            attempt_id=aid,
                            message=(
                                f"{aid} 记录了 write_kernel 但未捕获源码快照，前端无法展示源码与相对父节点的代码 Diff。"
                                "请传入修改的源码文件路径（--target 或 --file），工具会自动快照并计算父子 Diff。"
                            ),
                            fix_template=f'harness-tracer action write_kernel "记录源码快照" --attempt {aid} --file PATH/TO/KERNEL.py --detail "1) 改动点... 2) 硬件动机... 3) 边界取舍..."',
                            dedupe_key=f"write_kernel_missing_code_snapshot:{aid}",
                        )
                    )
            combined_detail_len = sum(_text_len(it.get("detail")) for it in wk_items)
            if combined_detail_len < MIN_DETAIL_CHARS:
                findings.append(
                    _finding(
                        rule="write_kernel_missing_detail",
                        attempt_id=aid,
                        message=(
                            f"{aid} 的 write_kernel 缺少对照代码差异的详细解读（--detail 过短或为空）。"
                            "请补充 2-3 条要点：1) 修改了哪段代码/数据结构 2) 针对的硬件或性能瓶颈 3) 边界条件与权衡。"
                        ),
                        fix_template=f'harness-tracer action write_kernel "补充改动解读" --attempt {aid} --target FILE --detail "1) 改动点: ...\\n2) 硬件动机: ...\\n3) 权衡: ..."',
                        dedupe_key=f"write_kernel_missing_detail:{aid}",
                    )
                )

        should_audit_narrative = bool(wk_items) or quality
        att_status = att.get("status")
        if should_audit_narrative and att_status in terminal_statuses:
            missing_parts: List[str] = []
            if _text_len(att.get("hypothesis")) < MIN_NARRATIVE_CHARS:
                missing_parts.append("优化思路 (--idea)")
            if _text_len(att.get("summary")) < MIN_NARRATIVE_CHARS:
                missing_parts.append("失败现象与定位 (--summary)" if att_status == "failed" else "实测结果 (--summary)")
            if missing_parts:
                if att_status == "failed":
                    guide = "优化思路（瓶颈依据+核心改动）与失败原因（编译/精度报错现象与根因定位）"
                    tmpl = f'harness-tracer update {aid} --idea "瓶颈依据+核心改动" --summary "报错现象+根因定位+下一步排查方向"'
                else:
                    guide = "优化思路（瓶颈依据+核心改动+预期收益）与实测结果（主指标+多形状/压力用例对比+取舍依据）"
                    tmpl = f'harness-tracer update {aid} --idea "瓶颈依据+核心改动+预期收益" --summary "主指标+多形状对比+硬件观测与取舍"'
                findings.append(
                    _finding(
                        rule="thin_idea_or_result",
                        attempt_id=aid,
                        message=f"{aid} 的{'和'.join(missing_parts)}过于简略。请写清：{guide}。",
                        fix_template=tmpl,
                        dedupe_key=f"thin_idea_or_result:{aid}:{'+'.join(missing_parts)}",
                    )
                )

        # 3c. Empty-metric `eval_perf` span spam (>=3 measured eval_perf results, all with empty metrics & measurements).
        primary_perf_results = [
            it
            for it in items
            if not it.get("superseded")
            and it.get("role") not in {"reference", "control"}
            and it.get("kind") == "result"
            and it.get("primitive") == "eval_perf"
            and str(it.get("status") or "").lower() not in _NON_MEASURED_RESULT_STATUSES
        ]
        if len(primary_perf_results) >= 3 and all(
            not (it.get("metrics") or {}) and not (it.get("measurements") or [])
            for it in primary_perf_results
        ):
            findings.append(
                _finding(
                    rule="eval_perf_missing_metrics",
                    attempt_id=aid,
                    message=(
                        f"{aid} 记录了 {len(primary_perf_results)} 条 eval_perf 结果但全部缺少数值指标"
                        "（metrics 与 measurements 均为空）。"
                    ),
                    fix_template="harness-tracer ingest-spans SPANS.jsonl  # 或在 result 中附带 --metric / --metric-json",
                    dedupe_key=f"eval_perf_missing_metrics:{aid}",
                )
            )

    # 4. Final-only handoff checks: running attempts, open phases, missing accuracy/timing telemetry, and render freshness.
    if final:
        any_has_accuracy = any(
            (a.get("verification_summary") or {}).get("accuracy_state") not in {None, "uncollected", "not_run"}
            for a in attempts
        )
        timed_attempt_count = sum(1 for a in attempts if bool(a.get("timeline")))
        finished_statuses = {"passed", "improved", "measured", "regressed", "failed"}
        perf_attempts_untimed = [
            a
            for a in attempts
            if a.get("status") in finished_statuses
            and not a.get("timeline")
            and any(
                not it.get("superseded")
                and it.get("role") not in {"reference", "control"}
                and it.get("kind") == "result"
                and it.get("primitive") == "eval_perf"
                for it in (a.get("items") or [])
            )
        ]

        for att in scoped_attempts:
            aid = att.get("id")
            vs = att.get("verification_summary") or {}
            if att.get("status") == "running":
                findings.append(
                    _finding(
                        rule="attempt_still_running",
                        attempt_id=aid,
                        message=f"{aid} 仍处于 running 状态，收尾前请更新最终状态与结论。",
                        fix_template=f"harness-tracer update {aid} --status STATUS --summary SUMMARY",
                        dedupe_key=f"attempt_still_running:{aid}",
                    )
                )
            for sp in att.get("timeline") or []:
                if sp.get("open"):
                    findings.append(
                        _finding(
                            rule="open_phase_unclosed",
                            attempt_id=aid,
                            message=f"{aid} 的阶段 '{sp.get('phase')}' 尚未关闭。",
                            suggested_command=f"harness-tracer phase end --attempt {aid}",
                            dedupe_key=f"open_phase_unclosed:{aid}:{sp.get('span_id')}",
                        )
                    )
            if (any_has_accuracy or quality) and vs.get("accuracy_state") == "uncollected":
                findings.append(
                    _finding(
                        rule="perf_without_accuracy_event",
                        attempt_id=aid,
                        message=(
                            f"{aid} 已记录性能数据但未关联独立正确性校验（eval_accuracy）事件，"
                            "接手者无法区分“测了未录入”与“尚未校验”。"
                        ),
                        fix_template=(
                            f"harness-tracer run --attempt {aid} --phase eval_accuracy --primitive eval_accuracy -- <正确性校验命令>"
                            f"  # 若已执行，请按实测结果用 harness-tracer result --attempt {aid} --primitive eval_accuracy --status STATUS 补录"
                        ),
                        dedupe_key=f"perf_without_accuracy_event:{aid}",
                    )
                )
            if (
                att.get("status") in finished_statuses
                and not att.get("timeline")
                and (timed_attempt_count > 0 or quality)
            ):
                findings.append(
                    _finding(
                        rule="missing_timeline_spans",
                        attempt_id=aid,
                        message=(
                            f"{aid} 已结束 ({att.get('status')}) 但缺少任何阶段/命令计时 span，"
                            "时间线视图无法展示其真实执行耗时。"
                        ),
                        fix_template=f"harness-tracer ingest-spans SPANS.jsonl  # 或使用 harness-tracer run / --duration 补充耗时",
                        dedupe_key=f"missing_timeline_spans:{aid}",
                    )
                )

        if attempt_id is None and timed_attempt_count == 0 and not quality and len(perf_attempts_untimed) >= 2:
            ids_preview = ", ".join(a["id"] for a in perf_attempts_untimed[:4])
            more = f" 等 {len(perf_attempts_untimed)} 个尝试" if len(perf_attempts_untimed) > 4 else ""
            findings.append(
                _finding(
                    rule="missing_timeline_spans",
                    message=(
                        f"整条 trace 缺少任何计时 span（{ids_preview}{more} 均记录了 eval_perf 但无耗时），"
                        "时间线视图将为空。"
                    ),
                    fix_template="harness-tracer ingest-spans SPANS.jsonl  # 或使用 harness-tracer run 包裹编译/测速命令",
                    dedupe_key="missing_timeline_spans:trace",
                )
            )

        if attempt_id is None:
            event_count = int(dag.get("event_count") or 0)
            rstate = load_render_state(store)
            if rstate is None:
                default_html = store.trace_dir / "index.html"
                if not default_html.exists():
                    findings.append(
                        _finding(
                            rule="render_missing",
                            message="尚未渲染离线 DAG 网页。",
                            suggested_command="harness-tracer render",
                            dedupe_key="render_missing",
                        )
                    )
            else:
                out_path = Path(rstate.get("output") or "")
                rendered_events = int(rstate.get("event_count") or 0)
                if not out_path.exists():
                    findings.append(
                        _finding(
                            rule="render_missing",
                            message=f"上次渲染的输出文件不存在：{out_path}",
                            suggested_command="harness-tracer render",
                            dedupe_key="render_missing",
                        )
                    )
                elif event_count > rendered_events:
                    findings.append(
                        _finding(
                            rule="render_stale",
                            message=f"上次渲染后又新增了 {event_count - rendered_events} 条事件，离线页面已过期。",
                            suggested_command="harness-tracer render",
                            dedupe_key="render_stale",
                        )
                    )

            unsnapshotted: List[str] = []
            missing_snapshots: List[str] = []
            corrupted_snapshots: List[str] = []
            seen_art_keys: Set[Tuple[str, str]] = set()
            seen_snap_keys: Set[Tuple[str, str]] = set()
            artifacts_root = store.artifacts_dir.resolve()
            all_items: List[Dict[str, Any]] = list(dag.get("global_items") or [])
            for att in attempts:
                all_items.extend(att.get("items") or [])
            for item in all_items:
                for art in item.get("artifacts") or []:
                    if not isinstance(art, dict):
                        continue
                    snap_name = art.get("snapshot")
                    if snap_name:
                        snap_str = str(snap_name).strip()
                        expected_sha = str(art.get("sha256") or "")
                        snap_key = (snap_str, expected_sha)
                        if snap_str and snap_key not in seen_snap_keys:
                            seen_snap_keys.add(snap_key)
                            snap_path = (store.artifacts_dir / snap_str).resolve()
                            if snap_path.parent != artifacts_root or not snap_path.is_file():
                                missing_snapshots.append(snap_str)
                            elif expected_sha and sha256_file(snap_path) != expected_sha:
                                corrupted_snapshots.append(snap_str)
                        continue
                    art_path = str(art.get("path") or art.get("label") or "").strip()
                    art_key = (art_path, str(art.get("sha256") or ""))
                    if not art_path or art_key in seen_art_keys:
                        continue
                    seen_art_keys.add(art_key)
                    unsnapshotted.append(art_path)
            if unsnapshotted:
                preview = ", ".join(unsnapshotted[:3])
                more = f" 等 {len(unsnapshotted)} 项" if len(unsnapshotted) > 3 else ""
                findings.append(
                    _finding(
                        rule="unsnapshotted_artifacts",
                        message=(
                            f"有 {len(unsnapshotted)} 个附件未保存到本地快照"
                            f"（仅原工作区可访问，export --format bundle 不会包含）：{preview}{more}。"
                        ),
                        fix_template="通过 --artifact / --metric-json / --log 挂接 <=64KB 关键证据文件以自动快照，或随包附带外部目录",
                        dedupe_key="unsnapshotted_artifacts",
                    )
                )
            if missing_snapshots:
                preview = ", ".join(missing_snapshots[:3])
                more = f" 等 {len(missing_snapshots)} 项" if len(missing_snapshots) > 3 else ""
                findings.append(
                    _finding(
                        rule="missing_artifact_snapshots",
                        message=(
                            f"有 {len(missing_snapshots)} 个已记录的附件快照文件在 artifacts/ 中丢失"
                            f"：{preview}{more}。"
                        ),
                        fix_template="恢复缺失的快照文件，或重新通过 --artifact / --metric-json / --log 挂接原始文件",
                        dedupe_key="missing_artifact_snapshots",
                    )
                )
            if corrupted_snapshots:
                preview = ", ".join(corrupted_snapshots[:3])
                more = f" 等 {len(corrupted_snapshots)} 项" if len(corrupted_snapshots) > 3 else ""
                findings.append(
                    _finding(
                        rule="corrupted_artifact_snapshots",
                        message=(
                            f"有 {len(corrupted_snapshots)} 个附件快照文件的 SHA-256 与事件记录不一致"
                            f"：{preview}{more}。"
                        ),
                        fix_template="核对 artifacts/ 中的快照文件是否被篡改或覆盖",
                        dedupe_key="corrupted_artifact_snapshots",
                    )
                )

            best_id = dag.get("best_attempt_id")
            best_verified_id = dag.get("best_verified_attempt_id")
            if best_id and any_has_accuracy and best_id != best_verified_id:
                best_att = next((a for a in attempts if a.get("id") == best_id), None) or {}
                best_vs = best_att.get("verification_summary") or {}
                ver_note = f"，当前已验证最优为 {best_verified_id}" if best_verified_id else ""
                if best_vs.get("accuracy_state") == "passed":
                    att_eq = best_att.get("evidence_quality")
                    att_eq_src = best_att.get("evidence_quality_source")
                    ranked_key = primary_metric
                    if not ranked_key:
                        att_metrics = best_att.get("metrics") or {}
                        for guess in ("latency_ms", "time_ms", "speedup", "tflops"):
                            if _is_number(att_metrics.get(guess)) and _is_measured_metric_source(
                                best_att, guess, primary_metric=primary_metric
                            ):
                                ranked_key = guess
                                break
                    metric_eq = (
                        (best_att.get("metric_sources") or {}).get(ranked_key, {}).get("evidence_quality")
                        if ranked_key
                        else None
                    )
                    att_override_non_ver = (
                        att_eq in _NON_VERIFIED_EVIDENCE_QUALITIES
                        and att_eq_src == "attempt_updated"
                    )
                    metric_non_ver = metric_eq in _NON_VERIFIED_EVIDENCE_QUALITIES
                    metric_lbl = ranked_key or "METRIC"
                    base_confirm = (
                        f'harness-tracer result "Exclusive confirm" --attempt {best_id} '
                        f"--status STATUS --evidence-quality exclusive --metric {metric_lbl}=VALUE"
                    )
                    if metric_non_ver and not att_override_non_ver:
                        best_msg = (
                            f"主指标最快候选 {best_id} 的排名指标 '{metric_lbl}' 来源证据被标记为 '{metric_eq}'（非独占验收口径）{ver_note}。"
                        )
                        best_tmpl = base_confirm
                    elif att_override_non_ver:
                        best_msg = (
                            f"主指标最快候选 {best_id} 的尝试级证据口径被显式标记为 '{att_eq}'（非独占验收口径）{ver_note}。"
                        )
                        best_tmpl = f"{base_confirm} && harness-tracer update {best_id} --evidence-quality exclusive"
                    else:
                        eq_label = metric_eq or att_eq or "diagnostic"
                        best_msg = (
                            f"主指标最快候选 {best_id} 的性能证据仅标记为 '{eq_label}'（非独占验收口径）{ver_note}。"
                        )
                        best_tmpl = base_confirm
                else:
                    best_msg = (
                        f"主指标最快候选 {best_id} 尚未关联通过的独立正确性校验（eval_accuracy）{ver_note}。"
                    )
                    best_tmpl = f"harness-tracer run --attempt {best_id} --phase eval_accuracy --primitive eval_accuracy -- <正确性校验命令>"
                findings.append(
                    _finding(
                        rule="best_unverified",
                        attempt_id=best_id,
                        message=best_msg,
                        fix_template=best_tmpl,
                        dedupe_key=f"best_unverified:{best_id}",
                    )
                )

    public_findings = [{k: v for k, v in f.items() if k != "dedupe_key"} for f in findings]
    return {
        "trace_id": store.trace_id,
        "final": final,
        "ok": len(public_findings) == 0,
        "findings": public_findings,
        "_internal_findings": findings,
    }


COMMAND_INLINE_RULES: Dict[str, Set[str]] = {
    "attempt": {"missing_pivot_reason", "unverified_timing_cluster"},
    "action": {"write_kernel_missing_code_snapshot", "write_kernel_missing_detail"},
    "link": {"missing_pivot_reason"},
    "update": {"missing_primary_metric", "non_numeric_primary_metric", "thin_idea_or_result"},
    "result": {"missing_primary_metric", "non_numeric_primary_metric"},
    "run": {"missing_primary_metric", "non_numeric_primary_metric"},
}


def select_inline_hint(
    store: TraceStore,
    command: str,
    attempt_id: Optional[str] = None,
) -> Optional[str]:
    """Return at most one deduplicated single-line stderr hint for the touched attempt."""
    allowed = COMMAND_INLINE_RULES.get(command)
    if not allowed or not store.trace_id:
        return None
    report = check_trace(store, final=False, attempt_id=attempt_id)
    seen = _load_seen_hints(store)
    for f in report.get("_internal_findings") or []:
        if f["rule"] not in allowed:
            continue
        dkey = f["dedupe_key"]
        if dkey in seen:
            continue
        seen.add(dkey)
        _save_seen_hints(store, seen)
        action = f.get("suggested_command") or f.get("fix_template")
        if action:
            return f"[trace-hint] {f['message']} 建议: {action}"
        return f"[trace-hint] {f['message']}"
    return None


def format_check_report(report: Dict[str, Any]) -> str:
    tid = report.get("trace_id") or "(none)"
    mode = "final" if report.get("final") else "live"
    findings = report.get("findings") or []
    if not findings:
        return f"harness-tracer check ({tid}, mode={mode}): OK (0 findings)"
    lines = [f"harness-tracer check ({tid}, mode={mode}): {len(findings)} warning(s)"]
    for f in findings:
        prefix = f"[{f['rule']}]"
        if f.get("attempt_id"):
            prefix += f" {f['attempt_id']}:"
        lines.append(f"  - {prefix} {f['message']}")
        if f.get("suggested_command"):
            lines.append(f"      run: {f['suggested_command']}")
        elif f.get("fix_template"):
            lines.append(f"      template: {f['fix_template']}")
    return "\n".join(lines)
