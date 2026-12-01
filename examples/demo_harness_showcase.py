#!/usr/bin/env python3
"""Generate a full-featured Operator Harness (search@2 + @4) showcase trace and render its viewer.

Covers:
- Unified Strategy + Candidate Compound Graph:
  * 0-candidate closed/falsified strategy (N1)
  * 1:1 strategies (N0->C0, N2->C1, N4->C7, N5->C8)
  * 1:N multi-candidate strategy rendered fully expanded with left-gutter lineage (N3->C2..C6)
  * Cross-branch `code_from` inheritance (C1 -> C7 under N4)
- Execution Timeline & Control-Plane Reservations/Jobs:
  * Shared reservation with 2 jobs (env failure `query_exit=1` + contention `guard_exit=75`)
  * Successful device execution (`used_device`) + parallel `develop` & `analysis` runs
  * `verify-only` run (`evaluated=C7`, `produced=[]`)
  * `coordinator_aligned` vs `elapsed_only` receipts
  * Live `in_flight` open run anchored to `reference_end_at`
- Two isolated `comparison_identity` groups (G1 torch_npu/median vs G2 cpu/mean)
- Coordinator promotion (`tree.best` -> C5) vs fastest verified, real parent-child code diffs,
  Hot knowledge revisions, and Cooled knowledge with a successor revalidation notice.

Usage:
    python3 examples/demo_harness_showcase.py [--out-dir /tmp/harness-showcase-demo]
"""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile

# Allow running directly from repo root without editable install
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from harness_tracer.harness_sync import sync_harness_project
from harness_tracer.store import TraceStore


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_ref(root: Path, rel: str, content: str) -> dict:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    raw = content.encode("utf-8")
    p.write_bytes(raw)
    return {"path": rel, "sha256": _sha_bytes(raw)}


def _write_json_ref(root: Path, rel: str, obj: dict) -> dict:
    return _write_ref(root, rel, json.dumps(obj, ensure_ascii=False, indent=2))


def build_showcase_project(workspace_root: Path, *, force: bool = False) -> Path:
    pid = "mla-paged-score-topk"
    prel = f".workspace/{pid}"
    pdir = workspace_root / prel
    ws_marker = workspace_root / ".showcase_demo_workspace"
    cooled_dir = workspace_root / "knowledge/cooled/showcase-mla-ub"
    cooled_files = (cooled_dir / "K1--v1.json", cooled_dir / "K1--v2.json")
    existing_targets = [p for p in (pdir, *cooled_files) if p.exists()]
    if existing_targets and not force:
        joined = ", ".join(str(p) for p in existing_targets)
        raise FileExistsError(
            f"Refusing to overwrite existing path(s): {joined} "
            "(pass --force or pick a fresh --out-dir)"
        )
    if existing_targets and not ws_marker.is_file():
        raise FileExistsError(
            f"Refusing to overwrite non-showcase workspace {workspace_root} (missing {ws_marker.name}); "
            "pick a fresh --out-dir"
        )
    if pdir.exists():
        shutil.rmtree(pdir)
    for kfile in cooled_files:
        if kfile.exists():
            kfile.unlink()
    workspace_root.mkdir(parents=True, exist_ok=True)
    ws_marker.write_text("generated-by=demo_harness_showcase\n", encoding="utf-8")

    _write_json_ref(
        workspace_root,
        f"{prel}/project.json",
        {
            "schema": "operator-harness/project@1",
            "id": pid,
            "title": "MLA Paged Score + Top-K (Ascend A5 Showcase)",
            "owner": "codex-demo-owner",
            "status": "active",
            "tracing": {
                "schema": "operator-harness/tracing-config@1",
                "enabled": True,
                "command": "harness-tracer",
                "trace_id": f"harness-{pid}",
                "store_dir": f"{prel}/tracing",
            },
        },
    )

    # Attested frozen inputs for evaluation plans
    env_npu = _write_ref(workspace_root, f"{prel}/inputs/env_npu.md", "Ascend A5 Card 2 · CANN 9.2 · TileLang 0.4\n")
    env_cpu = _write_ref(workspace_root, f"{prel}/inputs/env_cpu.md", "Host CPU Reference · PyTorch 2.6\n")
    proto_npu = _write_ref(workspace_root, f"{prel}/inputs/protocol_npu.md", "5 warmup, 10 timed median, exclusive guard\n")
    proto_cpu = _write_ref(workspace_root, f"{prel}/inputs/protocol_cpu.md", "2 timed runs, arithmetic mean, host CPU wall clock\n")
    cases_npu = _write_ref(workspace_root, f"{prel}/inputs/cases_npu.json", json.dumps(["seq2048_k512", "seq8192_k512"]))
    cases_cpu = _write_ref(workspace_root, f"{prel}/inputs/cases_cpu.json", json.dumps(["seq2048_k512"]))
    req_ref = _write_ref(workspace_root, f"{prel}/inputs/requirements.md", "rtol=1e-3, atol=1e-3, target <= 0.90ms\n")

    plan_npu = _write_json_ref(
        workspace_root,
        f"{prel}/plans/eval_npu.json",
        {
            "schema": "operator-harness/evaluation-plan@1",
            "project_id": pid,
            "performance_kind": "measured",
            "statistic": "median",
            "execution": {"backend": "torch_npu", "metric": "mean_device_busy_union_ms"},
            "inputs": {"environment": env_npu, "protocol": proto_npu, "cases": cases_npu, "requirements": req_ref},
            "cases": [
                {"id": "seq2048_k512", "outputs": ["out_val", "out_idx"], "min_samples": 3, "max_latency_ms": 0.95},
                {"id": "seq8192_k512", "outputs": ["out_val", "out_idx"], "min_samples": 3, "max_latency_ms": 1.35},
            ],
        },
    )
    plan_cpu = _write_json_ref(
        workspace_root,
        f"{prel}/plans/eval_cpu.json",
        {
            "schema": "operator-harness/evaluation-plan@1",
            "project_id": pid,
            "performance_kind": "measured",
            "statistic": "mean",
            "execution": {"backend": "cpu", "metric": "cpu_wall_ms"},
            "inputs": {"environment": env_cpu, "protocol": proto_cpu, "cases": cases_cpu, "requirements": req_ref},
            "cases": [
                {"id": "seq2048_k512", "outputs": ["out_val", "out_idx"], "min_samples": 2},
            ],
        },
    )

    # Realistic evolving kernel code snapshots for auto parent-child unified diff
    kernel_sources = {
        "C0": """# MLA Paged Score + Top-K (C0 Baseline)
def mla_score_topk(q, k_pages, weights, k=512):
    BLOCK_P = 1
    scores = []
    for p in range(len(k_pages)):
        # Scalar per-page ReLU accumulation
        s = relu(matmul_fp8(q, k_pages[p])) * weights[p]
        scores.append(s)
    return full_bitonic_sort(concat(scores), k=k)
""",
        "C1": """# MLA Paged Score + Top-K (C1 SIMD Page Score)
def mla_score_topk(q, k_pages, weights, k=512):
    BLOCK_P = 1
    scores = allocate_ub(len(k_pages))
    for p in range(len(k_pages)):
        # Vectorized SIMD column-wise ReLU + weighted accumulation
        raw = cube_matmul_fp8(q, k_pages[p])
        scores[p] = simd_relu_weighted_sum(raw, weights[p])
    return full_bitonic_sort(scores, k=k)
""",
        "C2": """# MLA Paged Score + Top-K (C2 Two-Page UB Grouping)
def mla_score_topk(q, k_pages, weights, k=512):
    BLOCK_P = 2
    scores = allocate_ub(len(k_pages))
    for p in range(0, len(k_pages), BLOCK_P):
        # Group two pages per UB tile to amortize DMA setup
        raw = cube_matmul_fp8_pair(q, k_pages[p : p + BLOCK_P])
        scores[p : p + BLOCK_P] = simd_relu_weighted_sum(raw, weights[p : p + BLOCK_P])
    return full_bitonic_sort(scores, k=k)
""",
        "C3": """# MLA Paged Score + Top-K (C3 Broken Tail Mask)
def mla_score_topk(q, k_pages, weights, k=512):
    BLOCK_P = 2
    scores = allocate_ub(len(k_pages))
    for p in range(0, len(k_pages), BLOCK_P):
        raw = cube_matmul_fp8_pair(q, k_pages[p : p + BLOCK_P], skip_tail_mask=True)  # BUG: tail OOB
        scores[p : p + BLOCK_P] = simd_relu_weighted_sum(raw, weights[p : p + BLOCK_P])
    return full_bitonic_sort(scores, k=k)
""",
        "C4": """# MLA Paged Score + Top-K (C4 Double Buffer UB Spill)
def mla_score_topk(q, k_pages, weights, k=512):
    BLOCK_P = 4  # Too large for UB double buffer -> spills to GM
    scores = allocate_ub(len(k_pages), double_buffer=True)
    for p in range(0, len(k_pages), BLOCK_P):
        raw = cube_matmul_fp8_quad(q, k_pages[p : p + BLOCK_P])
        scores[p : p + BLOCK_P] = simd_relu_weighted_sum(raw, weights[p : p + BLOCK_P])
    return full_bitonic_sort(scores, k=k)
""",
        "C5": """# MLA Paged Score + Top-K (C5 Promoted: Masked Two-Page + Narrow Tile)
def mla_score_topk(q, k_pages, weights, k=512):
    BLOCK_P = 2
    TILE_N = 128  # Fits cleanly in 192KB UB without spilling
    scores = allocate_ub(len(k_pages), tile_n=TILE_N)
    for p in range(0, len(k_pages), BLOCK_P):
        mask = valid_page_mask(p, BLOCK_P, len(k_pages))
        raw = cube_matmul_fp8_pair(q, k_pages[p : p + BLOCK_P], mask=mask)
        scores[p : p + BLOCK_P] = simd_relu_weighted_sum(raw, weights[p : p + BLOCK_P])
    return full_bitonic_sort(scores, k=k)
""",
        "C6": """# MLA Paged Score + Top-K (C6 Aggressive Prefetch)
def mla_score_topk(q, k_pages, weights, k=512):
    BLOCK_P = 2
    TILE_N = 128
    PREFETCH_STAGES = 3  # Slight MTE2/Vector pressure increase
    scores = allocate_ub(len(k_pages), tile_n=TILE_N, stages=PREFETCH_STAGES)
    for p in range(0, len(k_pages), BLOCK_P):
        mask = valid_page_mask(p, BLOCK_P, len(k_pages))
        raw = cube_matmul_fp8_pair(q, k_pages[p : p + BLOCK_P], mask=mask)
        scores[p : p + BLOCK_P] = simd_relu_weighted_sum(raw, weights[p : p + BLOCK_P])
    return full_bitonic_sort(scores, k=k)
""",
        "C7": """# MLA Paged Score + Top-K (C7 Cross-Branch from C1: Truncated Bitonic Top-K)
def mla_score_topk(q, k_pages, weights, k=512):
    BLOCK_P = 1
    scores = allocate_ub(len(k_pages))
    for p in range(len(k_pages)):
        raw = cube_matmul_fp8(q, k_pages[p])
        scores[p] = simd_relu_weighted_sum(raw, weights[p])
    # Replace full bitonic sort with truncated chunked bitonic merge (only keep top-K subtree)
    return truncated_bitonic_topk(scores, chunk=256, k=k)
""",
        "C8": """# MLA Paged Score + Top-K (C8 Offline Draft: Q-Resident Stripes)
def mla_score_topk(q, k_pages, weights, k=512):
    # Keep Q and QScale resident in L0/UB across 4 dual-page stripes (pending NPU validation)
    q_res = pin_q_resident(q)
    scores = score_stripes_q_resident(q_res, k_pages, weights, stripe=4)
    return truncated_bitonic_topk(scores, chunk=256, k=k)
""",
    }

    cand_specs = [
        ("C0", "N0", None, "baseline-001", "初版可复现基线，全量标量评分与完整 bitonic Top-K。"),
        ("C1", "N2", "C0", "develop-002", "页内向量化 SIMD ReLU + 加权累加，端到端提速 32%。"),
        ("C2", "N3", "C1", "develop-003", "双页 UB 分组，降低 Cube/Vector 搬运次数。"),
        ("C3", "N3", "C2", "develop-004", "尝试省去尾块掩码以减少分支，导致非对齐序列索引越界失败。"),
        ("C4", "N3", "C2", "develop-005", "四页双缓冲导致 UB 超限溢出至 GM，时延退化。"),
        ("C5", "N3", "C2", "develop-006", "收窄 TILE_N=128 并补齐精确尾块掩码，两用例均达标且最快（0.72ms / 0.90ms）。"),
        ("C6", "N3", "C5", "develop-007", "三级激进预取，吞吐略降（0.75ms / 0.93ms）。"),
        ("C7", "N4", "C1", "develop-008", "跨分支基于 C1 实现截断归并 bitonic Top-K，长序列 seq8192 优势明显。"),
        ("C8", "N5", "C5", "develop-009", "离线实现 Q/QScale 跨条带驻留草案，等待实卡窗口验证。"),
    ]

    candidates_map = {}
    for cid, nid, pcid, prod_run, desc in cand_specs:
        src_ref = _write_ref(workspace_root, f"{prel}/candidates/{cid}/mla_score_topk.py", kernel_sources[cid])
        m_ref = _write_ref(
            workspace_root,
            f"{prel}/candidates/{cid}/CANDIDATE.md",
            f"# Candidate {cid}\n\n"
            f"<!-- harness-metadata -->\n"
            f"- contract: operator-harness/candidate@2\n"
            f"- project_id: {pid}\n"
            f"- search_node_id: {nid}\n"
            f"- candidate_id: {cid}\n"
            f"- producer_run: {prod_run}\n"
            f"- parent_candidate: {pcid or 'not_applicable'}\n"
            f"- source: {src_ref['path']}\n"
            f"- source_sha256: {src_ref['sha256']}\n"
            f"<!-- /harness-metadata -->\n\n{desc}\n",
        )
        candidates_map[cid] = {
            "search_node_id": nid,
            "parent_candidate": pcid,
            "manifest": m_ref,
        }

    # Search plans for strategy nodes
    plan_n1 = _write_json_ref(
        workspace_root,
        f"{prel}/plans/N1-plan.json",
        {
            "schema": "operator-harness/search-plan@1",
            "project_id": pid,
            "mechanism_id": "simt-rank-threshold",
            "expected": "用直方图阈值筛选替代 bitonic 排序，降低 O(N log^2 N) 比较次数。",
            "falsifier": "若设备侧原子聚合导致 bank conflict 或无法稳定生成无 AICPU 代码，则关闭本方向。",
            "keep": "seq8192 较基线降低 >= 20% 且精度零误差。",
            "discard": "存在精度不确定性或编译回退 AICPU。",
        },
    )
    plan_n3 = _write_json_ref(
        workspace_root,
        f"{prel}/plans/N3-plan.json",
        {
            "schema": "operator-harness/search-plan@1",
            "project_id": pid,
            "mechanism_id": "ub-double-page-tuning",
            "expected": "通过双页 UB 合并与 Tile 尺寸调优，将 MTE2 访存占比从 58% 降至 35% 以下。",
            "falsifier": "若 UB 占用超过 192KB 触发溢出，则立刻收窄分块，不采用 4 页方案。",
            "keep": "两用例均满足目标上限且无 UB spill。",
            "discard": "任意用例精度失败或时延退化。",
            "prior_nodes": ["N2"],
        },
    )
    plan_n4 = _write_json_ref(
        workspace_root,
        f"{prel}/plans/N4-plan.json",
        {
            "schema": "operator-harness/search-plan@1",
            "project_id": pid,
            "mechanism_id": "truncated-bitonic-topk",
            "expected": "基于干净的 C1 评分主干，在 Top-K 阶段仅归并存活子树，消除长序列排序瓶颈。",
            "falsifier": "若 seq8192 排序阶段耗时未下降 >= 15%，则放弃本分支。",
            "keep": "长序列收益显著，可作为后续融合底座。",
            "discard": "小序列退化超过 10%。",
            "prior_nodes": ["N2", "N3"],
        },
    )

    def _make_task(run_id: str, nid: str, stage: str, op: str) -> dict:
        return _write_ref(
            workspace_root,
            f"{prel}/runs/{run_id}/TASK.md",
            f"<!-- harness-metadata -->\n"
            f"- contract: operator-harness/node-task@4\n"
            f"- project_id: {pid}\n"
            f"- search_node_id: {nid}\n"
            f"- run_id: {run_id}\n"
            f"- node: {stage}\n"
            f"- operation: {op}\n"
            f"<!-- /harness-metadata -->\n\nExecute {stage} ({op}) on {nid}.\n",
        )

    def _make_result(run_id: str, nid: str, stage: str, acc_st: str, perf_st: str, prose: str) -> dict:
        return _write_ref(
            workspace_root,
            f"{prel}/runs/{run_id}/RESULT.md",
            f"<!-- harness-metadata -->\n"
            f"- contract: operator-harness/node-result@4\n"
            f"- project_id: {pid}\n"
            f"- search_node_id: {nid}\n"
            f"- run_id: {run_id}\n"
            f"- node: {stage}\n"
            f"- status: completed\n"
            f"- accuracy_status: {acc_st}\n"
            f"- performance_status: {perf_st}\n"
            f"<!-- /harness-metadata -->\n\n{prose}\n",
        )

    def _make_validation(
        run_id: str,
        cid: str,
        plan_ref: dict,
        backend: str,
        metric: str,
        req_id: str,
        case_rows: list,
        *,
        elapsed_s: float,
        started_at=None,
        ended_at=None,
        with_device_receipt: bool = True,
    ) -> dict:
        proc_obj = {
            "schema": "operator-harness/process-receipt@1",
            "project_id": pid,
            "run_id": run_id,
            "elapsed_seconds": elapsed_s,
        }
        if started_at and ended_at:
            proc_obj["started_at"] = started_at
            proc_obj["ended_at"] = ended_at
        proc_ref = _write_json_ref(workspace_root, f"{prel}/runs/{run_id}/proc.json", proc_obj)
        exec_obj = {
            "schema": "operator-harness/execution-receipt@1",
            "project_id": pid,
            "run_id": run_id,
            "candidate_id": cid,
            "request_id": req_id,
            "backend": backend,
            "status": "ok",
            "valid": True,
            "process": proc_ref,
        }
        if with_device_receipt:
            dev_ref = _write_json_ref(
                workspace_root,
                f"{prel}/runs/{run_id}/dev_receipt.json",
                {
                    "schema": "operator-harness/device-receipt@1",
                    "project_id": pid,
                    "run_id": run_id,
                    "candidate_id": cid,
                    "request_id": req_id,
                    "status": "released",
                    "conflicts": [],
                    "exit_codes": {"guard": 0, "worker": 0},
                    "resource_usage": {"pool": "a5-blue-card2", "unit": "executions", "used": 1},
                },
            )
            exec_obj["device_receipt"] = dev_ref
        exec_ref = _write_json_ref(workspace_root, f"{prel}/runs/{run_id}/exec.json", exec_obj)
        return _write_json_ref(
            workspace_root,
            f"{prel}/runs/{run_id}/validation.json",
            {
                "schema": "operator-harness/validation@1",
                "project_id": pid,
                "run_id": run_id,
                "candidate_id": cid,
                "evaluation_plan": plan_ref,
                "receipts": [exec_ref],
                "cases": case_rows,
            },
        )

    def _case_row(cid_name: str, out_val: bool, out_idx: bool, metric: str, samples: list) -> dict:
        return {
            "id": cid_name,
            "accuracy": {"schema": "operator-harness/accuracy@1", "outputs": {"out_val": out_val, "out_idx": out_idx}},
            "performance": {"schema": "operator-harness/performance@1", "metric": metric, "samples_ms": samples},
        }

    # Build all runs
    runs_map = {}

    # 1. env-001
    runs_map["env-001"] = {
        "search_node_id": "N0",
        "stage": "prepare-environment",
        "candidate_id": None,
        "task": _make_task("env-001", "N0", "prepare-environment", "preflight"),
        "result": _make_result("env-001", "N0", "prepare-environment", "not_run", "not_run", "确认 Ascend A5 卡 2 与 CANN 9.2 环境可用。"),
    }

    # 2. baseline-001 -> C0 (1.58ms / 2.06ms, median agg = 1.82ms)
    val_c0 = _make_validation(
        "baseline-001", "C0", plan_npu, "torch_npu", "mean_device_busy_union_ms", "job-b001",
        [
            _case_row("seq2048_k512", True, True, "mean_device_busy_union_ms", [1.56, 1.58, 1.61]),
            _case_row("seq8192_k512", True, True, "mean_device_busy_union_ms", [2.04, 2.06, 2.11]),
        ],
        elapsed_s=48.0,
        started_at="2026-11-28T01:02:00+00:00",
        ended_at="2026-11-28T01:02:48+00:00",
    )
    runs_map["baseline-001"] = {
        "search_node_id": "N0",
        "stage": "establish-baseline",
        "candidate_id": None,
        "task": _make_task("baseline-001", "N0", "establish-baseline", "port-baseline"),
        "result": _make_result("baseline-001", "N0", "establish-baseline", "passed", "failed", "C0 标杆精度全部通过；聚合时延 1.82ms，作为初始对照基线。"),
        "evaluation_plan": plan_npu,
        "acceptance": {"validation": {"manifest": val_c0, "candidate_id": "C0", "eligible": True}},
    }

    # 3. analysis-001 on N1 -> falsifies N1 (0 candidates)
    runs_map["analysis-001"] = {
        "search_node_id": "N1",
        "stage": "analysis",
        "candidate_id": "C0",
        "task": _make_task("analysis-001", "N1", "analysis", "offline-analysis"),
        "result": _make_result("analysis-001", "N1", "analysis", "not_run", "not_run", "静态 IR 检查发现直方图阈值路径在 Ascend A5 上会回退 AICPU 且存在边界不确定性，证伪 N1 并关闭。"),
    }

    # 4. develop-002 on N2 -> C1 (1.06ms / 1.42ms, agg = 1.24ms)
    val_c1 = _make_validation(
        "develop-002", "C1", plan_npu, "torch_npu", "mean_device_busy_union_ms", "job-d002",
        [
            _case_row("seq2048_k512", True, True, "mean_device_busy_union_ms", [1.04, 1.06, 1.09]),
            _case_row("seq8192_k512", True, True, "mean_device_busy_union_ms", [1.40, 1.42, 1.45]),
        ],
        elapsed_s=52.0,
        started_at="2026-11-28T01:13:10+00:00",
        ended_at="2026-11-28T01:14:02+00:00",
    )
    runs_map["develop-002"] = {
        "search_node_id": "N2",
        "stage": "develop",
        "candidate_id": "C0",
        "task": _make_task("develop-002", "N2", "develop", "implement-and-validate"),
        "result": _make_result("develop-002", "N2", "develop", "passed", "failed", "SIMD 页内向量评分将聚合时延由 1.82ms 降至 1.24ms（-31.9%），精度全过。"),
        "evaluation_plan": plan_npu,
        "acceptance": {"validation": {"manifest": val_c1, "candidate_id": "C1", "eligible": True}},
    }

    # 5. baseline-002 on N3 -> closed/abandoned with 1 shared reservation + 2 failed/contended jobs!
    cl_ev_b2 = _write_json_ref(
        workspace_root,
        f"{prel}/runs/baseline-002/closure.json",
        {
            "schema": "operator-harness/run-closure@1",
            "project_id": pid,
            "run_id": "baseline-002",
            "summary": "首次作业因环境变量脚本路径缺失退出 1；修复后第二次作业在共享卡持续占用下 guard 退出 75，均结算为 0。",
            "writers_stopped": True,
            "jobs": [],
            "unsettled_resources": [],
        },
    )
    runs_map["baseline-002"] = {
        "search_node_id": "N3",
        "stage": "establish-baseline",
        "candidate_id": "C1",
        "task": _make_task("baseline-002", "N3", "establish-baseline", "collect-only"),
        "closure": {
            "disposition": "abandoned",
            "reason": "共享卡 2 连续无独占窗口（1 次环境启动失败 + 1 次 guard_exit=75），安全关闭本轮采样。",
            "evidence": cl_ev_b2,
        },
    }

    # 6. develop-003..007 on N3 -> C2, C3(fail), C4(regress), C5(PROMOTED!), C6
    val_c2 = _make_validation(
        "develop-003", "C2", plan_npu, "torch_npu", "mean_device_busy_union_ms", "job-d003",
        [
            _case_row("seq2048_k512", True, True, "mean_device_busy_union_ms", [0.91, 0.92, 0.95]),
            _case_row("seq8192_k512", True, True, "mean_device_busy_union_ms", [1.17, 1.18, 1.22]),
        ],
        elapsed_s=44.0,
        started_at="2026-11-28T01:33:10+00:00",
        ended_at="2026-11-28T01:33:54+00:00",
    )
    runs_map["develop-003"] = {
        "search_node_id": "N3",
        "stage": "develop",
        "candidate_id": "C1",
        "task": _make_task("develop-003", "N3", "develop", "implement-and-validate"),
        "result": _make_result("develop-003", "N3", "develop", "passed", "passed", "C2 双页合并两用例首次全部达标（0.92ms / 1.18ms，聚合 1.05ms）。"),
        "evaluation_plan": plan_npu,
        "acceptance": {"validation": {"manifest": val_c2, "candidate_id": "C2", "eligible": True}},
    }

    val_c3 = _make_validation(
        "develop-004", "C3", plan_npu, "torch_npu", "mean_device_busy_union_ms", "job-d004",
        [
            _case_row("seq2048_k512", True, True, "mean_device_busy_union_ms", [0.87, 0.88, 0.90]),
            _case_row("seq8192_k512", True, False, "mean_device_busy_union_ms", [1.10, 1.11, 1.14]),
        ],
        elapsed_s=39.0,
        started_at="2026-11-28T01:39:10+00:00",
        ended_at="2026-11-28T01:39:49+00:00",
    )
    runs_map["develop-004"] = {
        "search_node_id": "N3",
        "stage": "develop",
        "candidate_id": "C2",
        "task": _make_task("develop-004", "N3", "develop", "implement-and-validate"),
        "result": _make_result("develop-004", "N3", "develop", "failed", "passed", "C3 跳过尾块掩码导致 seq8192 out_idx 精度失败，不可晋升。"),
        "evaluation_plan": plan_npu,
        "acceptance": {"validation": {"manifest": val_c3, "candidate_id": "C3", "eligible": False}},
    }

    val_c4 = _make_validation(
        "develop-005", "C4", plan_npu, "torch_npu", "mean_device_busy_union_ms", "job-d005",
        [
            _case_row("seq2048_k512", True, True, "mean_device_busy_union_ms", [1.01, 1.02, 1.05]),
            _case_row("seq8192_k512", True, True, "mean_device_busy_union_ms", [1.34, 1.36, 1.40]),
        ],
        elapsed_s=41.0,
        started_at="2026-11-28T01:45:00+00:00",
        ended_at="2026-11-28T01:45:41+00:00",
    )
    runs_map["develop-005"] = {
        "search_node_id": "N3",
        "stage": "develop",
        "candidate_id": "C2",
        "task": _make_task("develop-005", "N3", "develop", "implement-and-validate"),
        "result": _make_result("develop-005", "N3", "develop", "passed", "failed", "C4 4 页双缓冲触发 UB spill，seq8192 退化至 1.36ms 超过 1.35ms 上限。"),
        "evaluation_plan": plan_npu,
        "acceptance": {"validation": {"manifest": val_c4, "candidate_id": "C4", "eligible": False}},
    }

    val_c5 = _make_validation(
        "develop-006", "C5", plan_npu, "torch_npu", "mean_device_busy_union_ms", "job-d006",
        [
            _case_row("seq2048_k512", True, True, "mean_device_busy_union_ms", [0.71, 0.72, 0.74]),
            _case_row("seq8192_k512", True, True, "mean_device_busy_union_ms", [0.89, 0.90, 0.93]),
        ],
        elapsed_s=46.0,
        started_at="2026-11-28T01:53:00+00:00",
        ended_at="2026-11-28T01:53:46+00:00",
    )
    runs_map["develop-006"] = {
        "search_node_id": "N3",
        "stage": "develop",
        "candidate_id": "C2",
        "task": _make_task("develop-006", "N3", "develop", "implement-and-validate"),
        "result": _make_result("develop-006", "N3", "develop", "passed", "passed", "C5 收窄 TILE_N=128 + 完整尾块掩码，消除 UB spill，聚合 0.81ms（较 C0 提速 2.25x）。"),
        "evaluation_plan": plan_npu,
        "acceptance": {"validation": {"manifest": val_c5, "candidate_id": "C5", "eligible": True}},
    }

    # Parallel analysis-002 running concurrently with develop-006!
    runs_map["analysis-002"] = {
        "search_node_id": "N4",
        "stage": "analysis",
        "candidate_id": "C1",
        "task": _make_task("analysis-002", "N4", "analysis", "offline-analysis"),
        "result": _make_result("analysis-002", "N4", "analysis", "not_run", "not_run", "剖析显示 seq8192 下排序阶段占比仍达 41%，提出截断归并 bitonic Top-K 方案（N4）。"),
    }

    val_c6 = _make_validation(
        "develop-007", "C6", plan_npu, "torch_npu", "mean_device_busy_union_ms", "job-d007",
        [
            _case_row("seq2048_k512", True, True, "mean_device_busy_union_ms", [0.74, 0.75, 0.77]),
            _case_row("seq8192_k512", True, True, "mean_device_busy_union_ms", [0.92, 0.93, 0.96]),
        ],
        elapsed_s=43.0,
        started_at="2026-11-28T02:02:10+00:00",
        ended_at="2026-11-28T02:02:53+00:00",
    )
    runs_map["develop-007"] = {
        "search_node_id": "N3",
        "stage": "develop",
        "candidate_id": "C5",
        "task": _make_task("develop-007", "N3", "develop", "implement-and-validate"),
        "result": _make_result("develop-007", "N3", "develop", "passed", "passed", "C6 三级预取略有寄存器压力，聚合 0.84ms，未超过 C5。"),
        "evaluation_plan": plan_npu,
        "acceptance": {"validation": {"manifest": val_c6, "candidate_id": "C6", "eligible": True}},
    }

    # 7. develop-008 on N4 -> C7 (cross-branch from C1; elapsed_only receipt!)
    val_c7_npu = _make_validation(
        "develop-008", "C7", plan_npu, "torch_npu", "mean_device_busy_union_ms", "job-d008",
        [
            _case_row("seq2048_k512", True, True, "mean_device_busy_union_ms", [0.82, 0.84, 0.86]),
            _case_row("seq8192_k512", True, True, "mean_device_busy_union_ms", [0.84, 0.86, 0.89]),
        ],
        elapsed_s=37.5,  # elapsed_only (no started_at/ended_at)
    )
    runs_map["develop-008"] = {
        "search_node_id": "N4",
        "stage": "develop",
        "candidate_id": "C1",
        "task": _make_task("develop-008", "N4", "develop", "implement-and-validate"),
        "result": _make_result("develop-008", "N4", "develop", "passed", "passed", "C7 截断归并 bitonic 在 seq8192 降至 0.86ms（优于 C5 的 0.90ms），聚合 0.85ms。"),
        "evaluation_plan": plan_npu,
        "acceptance": {"validation": {"manifest": val_c7_npu, "candidate_id": "C7", "eligible": True}},
    }

    # 8. verify-008-cpu on N4 -> verify-only on C7 in G2 (cpu/mean) -> proves verify-only produces []!
    val_c7_cpu = _make_validation(
        "verify-008-cpu", "C7", plan_cpu, "cpu", "cpu_wall_ms", "req-cpu-c7",
        [_case_row("seq2048_k512", True, True, "cpu_wall_ms", [14.2, 14.6])],
        elapsed_s=8.4,
        started_at="2026-11-28T02:14:20+00:00",
        ended_at="2026-11-28T02:14:28.400000+00:00",
        with_device_receipt=False,
    )
    runs_map["verify-008-cpu"] = {
        "search_node_id": "N4",
        "stage": "develop",
        "candidate_id": "C7",
        "task": _make_task("verify-008-cpu", "N4", "develop", "verify-only"),
        "result": _make_result("verify-008-cpu", "N4", "develop", "passed", "passed", "CPU 参考后端独立复核 C7（口径组 G2），仅校验不产生新候选。"),
        "evaluation_plan": plan_cpu,
        "acceptance": {"validation": {"manifest": val_c7_cpu, "candidate_id": "C7", "eligible": True}},
    }

    # 9. develop-009 on N5 -> in_flight open run!
    runs_map["develop-009"] = {
        "search_node_id": "N5",
        "stage": "develop",
        "candidate_id": "C5",
        "task": _make_task("develop-009", "N5", "develop", "code-only"),
    }

    # Control-plane verified job-observation@1 files
    obs_env_fail = _write_json_ref(
        workspace_root,
        f"{prel}/runs/baseline-002/obs_env_fail.json",
        {
            "schema": "operator-harness/job-observation@1",
            "project_id": pid,
            "run_id": "baseline-002",
            "request_id": "job-b002-01",
            "status": "exited",
            "observed_at": "2026-11-28T01:21:15+00:00",
            "device_guard_started": False,
            "device_worker_started": False,
            "query_exit": 1,
            "environment_log": "/opt/cann/set_env.sh: No such file or directory",
        },
    )
    obs_guard_75 = _write_json_ref(
        workspace_root,
        f"{prel}/runs/baseline-002/obs_guard_75.json",
        {
            "schema": "operator-harness/job-observation@1",
            "project_id": pid,
            "run_id": "baseline-002",
            "request_id": "job-b002-02",
            "status": "exited",
            "observed_at": "2026-11-28T01:26:40+00:00",
            "device_guard_started": True,
            "device_worker_started": False,
            "guard_exit": 75,
            "supervisor_exit": 75,
            "conflicts": [{"device": "a5-blue-card2", "owner": "external-eval-worker"}],
            "source": "a5-blue-card2 持续被外部进程占用，guard 等待超时退出 75",
        },
    )
    obs_used_c5 = _write_json_ref(
        workspace_root,
        f"{prel}/runs/develop-006/obs_d006.json",
        {
            "schema": "operator-harness/job-observation@1",
            "project_id": pid,
            "run_id": "develop-006",
            "request_id": "job-d006",
            "status": "exited",
            "observed_at": "2026-11-28T01:54:00+00:00",
            "device_guard_started": True,
            "device_worker_started": True,
            "guard_exit": 0,
            "source": "独占卡 2 执行完成，零冲突",
        },
    )

    # Hot & Cooled knowledge (with a successor revalidation notice to showcase warning drawer)
    hot_snap = _write_ref(workspace_root, f"{prel}/knowledge/evidence/ub_spill.snapshot", "C4 UB usage=248KB > 192KB limit -> spill\n")
    hot_h1 = _write_json_ref(
        workspace_root,
        f"{prel}/knowledge/hot/H1/r1.json",
        {
            "kind": "conclusion",
            "statement": "Ascend A5 上 MLA 评分双页分组 + TILE_N=128 可控制在 192KB UB 内；4 页双缓冲会触发 UB 溢出导致性能退化。",
            "applicability": "Ascend A5 · CANN 9.2 · FP8 Cube + FP32 累加 · seq 2048~8192",
            "limitations": "超短序列 (<256) 下分组收益有限",
            "nodes": ["N3"],
            "evidence": [hot_snap],
            "evidence_sources": [runs_map["develop-005"]["result"]["path"], runs_map["develop-006"]["result"]["path"]],
        },
    )
    cooled_v1 = _write_json_ref(
        workspace_root,
        "knowledge/cooled/showcase-mla-ub/K1--v1.json",
        {
            "schema": "operator-harness/cooled@1",
            "id": "K1",
            "version": "v1",
            "status": "active",
            "kind": "guideline",
            "statement": "Ascend UB 双缓冲单块预算上限建议不超过 192KB。",
            "applicability": "Ascend A5 / CANN 9.0+",
            "limitations": "CANN 9.2 编译器自动重排后需复验边界。",
            "evidence_summary": "多算子实测汇总：超过 192KB 时 MTE2 溢出搬运激增 1.6x。",
            "review": {"reviewer": "fuzuoming", "reviewed_at": "2026-11-20", "delivery": "ascend-kb-2026q4"},
        },
    )
    # Write a successor cooled file in the same directory so sync-harness detects and surfaces the revalidation warning!
    _write_json_ref(
        workspace_root,
        "knowledge/cooled/showcase-mla-ub/K1--v2.json",
        {
            "schema": "operator-harness/cooled@1",
            "id": "K1",
            "version": "v2",
            "status": "needs_revalidation",
            "supersedes_sha256": cooled_v1["sha256"],
            "reason": "CANN 9.2.1 升级了 UB 分配器，建议复验 192KB 边界。",
        },
    )

    events = [
        {"at": "2026-11-28T01:00:00+00:00", "operation": {"event_id": "e01", "op": "run", "id": "env-001"}},
        {"at": "2026-11-28T01:00:02+00:00", "operation": {"event_id": "e02", "op": "accept", "id": "env-001"}},
        {"at": "2026-11-28T01:01:00+00:00", "operation": {"event_id": "e03", "op": "run", "id": "baseline-001"}},
        {"at": "2026-11-28T01:03:10+00:00", "operation": {"event_id": "e04", "op": "candidate", "id": "C0"}},
        {"at": "2026-11-28T01:03:20+00:00", "operation": {"event_id": "e05", "op": "accept", "id": "baseline-001"}},
        # N1 added, analyzed, falsified & closed (0 candidates)
        {"at": "2026-11-28T01:04:00+00:00", "operation": {"event_id": "e06", "op": "add-node", "id": "N1", "parent": "N0"}},
        {"at": "2026-11-28T01:04:10+00:00", "operation": {"event_id": "e07", "op": "queue-admit", "id": "q-a1", "run_id": "analysis-001"}},
        {"at": "2026-11-28T01:08:30+00:00", "operation": {"event_id": "e08", "op": "accept", "id": "analysis-001"}},
        {"at": "2026-11-28T01:08:45+00:00", "operation": {"event_id": "e09", "op": "node-status", "id": "N1", "status": "closed", "reason": "静态检查发现 AICPU 回退风险，证伪关闭。"}},
        # N2 -> C1
        {"at": "2026-11-28T01:09:00+00:00", "operation": {"event_id": "e10", "op": "add-node", "id": "N2", "parent": "N0"}},
        {"at": "2026-11-28T01:09:15+00:00", "operation": {"event_id": "e11", "op": "queue-admit", "id": "q-d2", "run_id": "develop-002"}},
        {"at": "2026-11-28T01:14:20+00:00", "operation": {"event_id": "e12", "op": "candidate", "id": "C1"}},
        {"at": "2026-11-28T01:14:40+00:00", "operation": {"event_id": "e13", "op": "accept", "id": "develop-002"}},
        # N3 + shared reservation with 2 jobs (env fail + guard_exit=75) -> closed
        {"at": "2026-11-28T01:16:00+00:00", "operation": {"event_id": "e14", "op": "add-node", "id": "N3", "parent": "N2"}},
        {"at": "2026-11-28T01:18:00+00:00", "operation": {"event_id": "e15", "op": "run", "id": "baseline-002"}},
        {"at": "2026-11-28T01:19:00+00:00", "operation": {"event_id": "e16", "op": "control-reserve", "id": "res-b002", "run_id": "baseline-002", "pool": "a5-blue-card2", "amount": 1}},
        {"at": "2026-11-28T01:19:05+00:00", "operation": {"event_id": "e17", "op": "control-job", "id": "job-b002-01", "reservation_id": "res-b002", "status": "intent"}},
        {"at": "2026-11-28T01:21:15+00:00", "operation": {"event_id": "e18", "op": "control-job", "id": "job-b002-01", "status": "exited"}},
        {"at": "2026-11-28T01:22:00+00:00", "operation": {"event_id": "e19", "op": "control-job", "id": "job-b002-02", "reservation_id": "res-b002", "status": "intent"}},
        {"at": "2026-11-28T01:23:10+00:00", "operation": {"event_id": "e20", "op": "control-job", "id": "job-b002-02", "status": "submitted"}},
        {"at": "2026-11-28T01:26:40+00:00", "operation": {"event_id": "e21", "op": "control-job", "id": "job-b002-02", "status": "exited"}},
        {"at": "2026-11-28T01:27:00+00:00", "operation": {"event_id": "e22", "op": "control-settle", "id": "res-b002", "used": 0}},
        {"at": "2026-11-28T01:27:30+00:00", "operation": {"event_id": "e23", "op": "close-run", "id": "baseline-002"}},
        # N3 iterative candidates C2..C6 (5 candidates -> triggers >4 inline fold!)
        {"at": "2026-11-28T01:29:00+00:00", "operation": {"event_id": "e24", "op": "queue-admit", "id": "q-d3", "run_id": "develop-003"}},
        {"at": "2026-11-28T01:34:10+00:00", "operation": {"event_id": "e25", "op": "candidate", "id": "C2"}},
        {"at": "2026-11-28T01:34:20+00:00", "operation": {"event_id": "e26", "op": "accept", "id": "develop-003"}},
        {"at": "2026-11-28T01:35:00+00:00", "operation": {"event_id": "e27", "op": "queue-admit", "id": "q-d4", "run_id": "develop-004"}},
        {"at": "2026-11-28T01:40:00+00:00", "operation": {"event_id": "e28", "op": "candidate", "id": "C3"}},
        {"at": "2026-11-28T01:40:10+00:00", "operation": {"event_id": "e29", "op": "accept", "id": "develop-004"}},
        {"at": "2026-11-28T01:41:00+00:00", "operation": {"event_id": "e30", "op": "queue-admit", "id": "q-d5", "run_id": "develop-005"}},
        {"at": "2026-11-28T01:46:00+00:00", "operation": {"event_id": "e31", "op": "candidate", "id": "C4"}},
        {"at": "2026-11-28T01:46:10+00:00", "operation": {"event_id": "e32", "op": "accept", "id": "develop-005"}},
        # develop-006 (C5 promoted) + parallel analysis-002 (N4)
        {"at": "2026-11-28T01:48:00+00:00", "operation": {"event_id": "e33", "op": "add-node", "id": "N4", "parent": "N3"}},
        {"at": "2026-11-28T01:48:15+00:00", "operation": {"event_id": "e34", "op": "queue-admit", "id": "q-d6", "run_id": "develop-006"}},
        {"at": "2026-11-28T01:49:30+00:00", "operation": {"event_id": "e35", "op": "queue-admit", "id": "q-a2", "run_id": "analysis-002"}},
        {"at": "2026-11-28T01:52:40+00:00", "operation": {"event_id": "e36", "op": "control-reserve", "id": "res-d006", "run_id": "develop-006", "pool": "a5-blue-card2", "amount": 1}},
        {"at": "2026-11-28T01:52:45+00:00", "operation": {"event_id": "e37", "op": "control-job", "id": "job-d006", "reservation_id": "res-d006", "status": "intent"}},
        {"at": "2026-11-28T01:52:55+00:00", "operation": {"event_id": "e38", "op": "control-job", "id": "job-d006", "status": "submitted"}},
        {"at": "2026-11-28T01:54:00+00:00", "operation": {"event_id": "e39", "op": "control-job", "id": "job-d006", "status": "exited"}},
        {"at": "2026-11-28T01:54:05+00:00", "operation": {"event_id": "e40", "op": "control-settle", "id": "res-d006", "used": 1}},
        {"at": "2026-11-28T01:54:20+00:00", "operation": {"event_id": "e41", "op": "candidate", "id": "C5"}},
        {"at": "2026-11-28T01:54:30+00:00", "operation": {"event_id": "e42", "op": "accept", "id": "develop-006"}},
        {"at": "2026-11-28T01:55:10+00:00", "operation": {"event_id": "e43", "op": "promote-candidate", "run_id": "develop-006", "reason": "两用例均通过精度与时延上限，聚合 0.81ms 最优且无 UB spill。"}},
        {"at": "2026-11-28T01:56:00+00:00", "operation": {"event_id": "e44", "op": "accept", "id": "analysis-002"}},
        # develop-007 -> C6
        {"at": "2026-11-28T01:57:00+00:00", "operation": {"event_id": "e45", "op": "queue-admit", "id": "q-d7", "run_id": "develop-007"}},
        {"at": "2026-11-28T02:03:10+00:00", "operation": {"event_id": "e46", "op": "candidate", "id": "C6"}},
        {"at": "2026-11-28T02:03:20+00:00", "operation": {"event_id": "e47", "op": "accept", "id": "develop-007"}},
        # develop-008 -> C7 (cross-branch from C1, elapsed_only receipt) + verify-008-cpu (G2)
        {"at": "2026-11-28T02:04:00+00:00", "operation": {"event_id": "e48", "op": "queue-admit", "id": "q-d8", "run_id": "develop-008"}},
        {"at": "2026-11-28T02:12:00+00:00", "operation": {"event_id": "e49", "op": "candidate", "id": "C7"}},
        {"at": "2026-11-28T02:12:15+00:00", "operation": {"event_id": "e50", "op": "accept", "id": "develop-008"}},
        {"at": "2026-11-28T02:13:00+00:00", "operation": {"event_id": "e51", "op": "queue-admit", "id": "q-v8", "run_id": "verify-008-cpu"}},
        {"at": "2026-11-28T02:15:00+00:00", "operation": {"event_id": "e52", "op": "accept", "id": "verify-008-cpu"}},
        # N5 current strategy + offline candidate C8 + open in_flight develop-009
        {"at": "2026-11-28T02:16:00+00:00", "operation": {"event_id": "e53", "op": "add-node", "id": "N5", "parent": "N3"}},
        {"at": "2026-11-28T02:16:10+00:00", "operation": {"event_id": "e54", "op": "select", "id": "N5", "reason": "尝试将 Q/QScale 片上驻留与双页分组结合，冲击 0.70ms。"}},
        {"at": "2026-11-28T02:16:30+00:00", "operation": {"event_id": "e55", "op": "queue-admit", "id": "q-d9", "run_id": "develop-009"}},
        {"at": "2026-11-28T02:21:00+00:00", "operation": {"event_id": "e56", "op": "candidate", "id": "C8"}},
    ]

    tree = {
        "schema": "operator-harness/search@2",
        "project_id": pid,
        "operator": "mla_paged_score_topk",
        "task_contract": "requirements-v1",
        "current_node": "N5",
        "best": {
            "candidate_id": "C5",
            "run_id": "develop-006",
            "reason": "两用例均通过精度与时延上限，聚合 0.81ms 最优且无 UB spill。",
        },
        "nodes": {
            "N0": {"parent": None, "status": "open", "hypothesis": "建立 MLA 评分与 Top-K 初始基线", "scope": "seq2048 & seq8192 全用例"},
            "N1": {"parent": "N0", "status": "closed", "hypothesis": "SIMT 阈值筛选替代 bitonic 排序", "scope": "长序列 Top-512", "mechanism_id": "simt-rank-threshold", "plan": plan_n1},
            "N2": {"parent": "N0", "status": "open", "hypothesis": "页内列方向 SIMD ReLU 与加权累加", "scope": "单页 FP8 Cube 评分", "mechanism_id": "simd-page-score"},
            "N3": {"parent": "N2", "status": "open", "hypothesis": "UB 双页合并与分块边界调优（含 5 轮迭代验证）", "scope": "192KB UB 预算内全用例", "mechanism_id": "ub-double-page-tuning", "plan": plan_n3},
            "N4": {"parent": "N3", "status": "open", "hypothesis": "截断归并 bitonic Top-K（跨分支基于 C1 底座）", "scope": "长序列 Top-K 归并 + CPU 复核", "mechanism_id": "truncated-bitonic-topk", "plan": plan_n4},
            "N5": {"parent": "N3", "status": "open", "hypothesis": "跨双页条带保持 Q/QScale 片上驻留", "scope": "端到端融合优化（进行中）", "mechanism_id": "q-resident-stripes"},
        },
        "candidates": candidates_map,
        "runs": runs_map,
        "hot": {"H1": [hot_h1]},
        "cooled_inputs": [{"search_node_id": "N3", "artifact": cooled_v1, "reason": "复用历史 Ascend UB 192KB 预算边界结论"}],
        "control": {
            "budgets": {"a5-blue-card2": {"unit": "executions", "limit": 20}},
            "reservations": {
                "res-b002": {"run_id": "baseline-002", "pool": "a5-blue-card2", "amount": 1, "used": 0, "settled": True},
                "res-d006": {"run_id": "develop-006", "pool": "a5-blue-card2", "amount": 1, "used": 1, "settled": True},
            },
            "jobs": {
                "job-b002-01": {"run_id": "baseline-002", "reservation_id": "res-b002", "status": "exited", "evidence": obs_env_fail},
                "job-b002-02": {"run_id": "baseline-002", "reservation_id": "res-b002", "status": "exited", "evidence": obs_guard_75},
                "job-d006": {"run_id": "develop-006", "reservation_id": "res-d006", "status": "exited", "evidence": obs_used_c5},
            },
        },
        "events": events,
    }
    _write_json_ref(workspace_root, f"{prel}/search/tree.json", tree)
    return pdir


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate a full-featured Operator Harness showcase trace.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(tempfile.gettempdir()) / "harness-showcase-demo",
        help="Workspace directory to create the demo project and rendered viewer in.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing showcase directory under --out-dir.",
    )
    args = parser.parse_args()
    ws = args.out_dir.expanduser().resolve()
    ws.mkdir(parents=True, exist_ok=True)
    try:
        pdir = build_showcase_project(ws, force=args.force)
    except FileExistsError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
    store = TraceStore(base_dir=pdir / "tracing", workspace_root=ws)
    result = sync_harness_project(pdir, store=store)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
