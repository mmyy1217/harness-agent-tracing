#!/usr/bin/env python3
"""Generate a realistic KernelAgent optimization trace and render its HTML DAG."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness_tracer.exporters import export_mermaid, format_summary
from harness_tracer.graph import build_dag
from harness_tracer.renderer import render_html
from harness_tracer.store import TraceStore


def ts_at(base: datetime, offset_s: float) -> str:
    return (base + timedelta(seconds=offset_s)).isoformat()


def generate_demo(base_dir: Path) -> Path:
    store = TraceStore(base_dir=base_dir, workspace_root=ROOT)
    store.init_trace(
        title="GEMM FP16 Optimization Demo",
        trace_id="demo-gemm-fp16",
        operator="gemm_fp16_4096",
        target="Ascend / CUDA Generic Kernel",
        primary_metric="latency_ms",
        lower_is_better=True,
        description="Demonstrates branching, failure pivot, independent attempt, absorption, loop/tree blocks, primitives, and phase profiling.",
        overwrite=True,
    )

    t0 = datetime(2026, 11, 25, 10, 0, 0, tzinfo=timezone.utc)

    # Custom primitive registration example
    store.register_primitive(
        name="roofline_check",
        category="verify_diagnose",
        label="Roofline 瓶颈分析",
        icon="profile",
        default_phase="profile",
        description="Compute MFU and bandwidth utilization",
    )

    # A1: Baseline
    store.add_attempt(
        "初版 Baseline 实现",
        hypothesis="建立正确性参考与初始性能基线",
        attempt_id="A1",
        capture_git=False,
        ts=ts_at(t0, 0),
    )
    store.start_phase("analysis", attempt_id="A1", ts=ts_at(t0, 0))
    store.add_action("use_skill", "加载算子生成技能", attempt_id="A1", target="tilelang-ascend-generation", ts=ts_at(t0, 8))
    store.start_phase("edit", attempt_id="A1", ts=ts_at(t0, 15))
    store.add_action("write_kernel", "编写初版 64x64 分块 GEMM", attempt_id="A1", target="kernels/gemm.py", ts=ts_at(t0, 35))
    store.end_phase(attempt_id="A1", ts=ts_at(t0, 42))
    store.add_result(
        "编译初版 kernel",
        status="passed",
        attempt_id="A1",
        primitive="compile",
        phase="compile",
        started_at=ts_at(t0, 42),
        ended_at=ts_at(t0, 58),
        duration_s=16.0,
        ts=ts_at(t0, 58),
    )
    store.add_result(
        "精度与性能评测",
        status="passed",
        attempt_id="A1",
        primitive="eval_perf",
        phase="eval",
        metrics={"latency_ms": 1.85, "speedup": 1.0, "mfu": 0.28},
        started_at=ts_at(t0, 62),
        ended_at=ts_at(t0, 74),
        duration_s=12.0,
        ts=ts_at(t0, 74),
    )
    store.update_attempt("A1", status="passed", summary="精度通过，基线耗时 1.85ms", ts=ts_at(t0, 75))

    # A2: Double buffering (fails to speed up -> abandoned)
    store.add_attempt(
        "尝试双缓冲流水 (Double Buffering)",
        hypothesis="隐藏访存延迟，提升流水重叠率",
        relations=[("A1", "motivated_by", "基线 MFU 仅 28%，怀疑访存未掩盖")],
        attempt_id="A2",
        capture_git=False,
        ts=ts_at(t0, 80),
    )
    store.add_edge("A1", "A2", "code_from", reason="基于 A1 初版代码修改", ts=ts_at(t0, 80))
    b_loop = store.start_block("loop", "双缓冲编译修复循环", attempt_id="A2", block_id="B1", ts=ts_at(t0, 82))
    store.add_action(
        "write_kernel", "加入 2-stage pipeline buffer", attempt_id="A2",
        block_id=b_loop["block_id"], iteration=1, phase="edit", duration_s=18.0, ts=ts_at(t0, 100),
    )
    store.add_result(
        "第 1 次编译失败（UB 越界）", status="failed", attempt_id="A2", primitive="compile",
        error="Local memory allocation 288KB exceeds 256KB hardware limit",
        block_id=b_loop["block_id"], iteration=1, phase="compile", duration_s=14.0, ts=ts_at(t0, 114),
    )
    store.add_action(
        "write_kernel", "缩小单 stage tile 以适配 UB", attempt_id="A2",
        block_id=b_loop["block_id"], iteration=2, phase="edit", duration_s=12.0, ts=ts_at(t0, 126),
    )
    store.add_result(
        "第 2 次编译通过", status="passed", attempt_id="A2", primitive="compile",
        block_id=b_loop["block_id"], iteration=2, phase="compile", duration_s=15.0, ts=ts_at(t0, 141),
    )
    store.end_block(b_loop["block_id"], summary="2 轮编译后通过", ts=ts_at(t0, 142))
    store.add_action(
        "wait_device", "排队等待 NPU/GPU 评测卡", attempt_id="A2",
        phase="wait_device", duration_s=22.0, ts=ts_at(t0, 164),
    )
    store.add_result(
        "双缓冲性能测速", status="regressed", attempt_id="A2", primitive="eval_perf",
        metrics={"latency_ms": 1.92, "speedup": 0.96, "mfu": 0.27},
        phase="eval", duration_s=11.0, ts=ts_at(t0, 175),
    )
    store.add_evidence(
        "Profiler 显示缩小 tile 导致计算密度下降，双缓冲未带来净收益",
        primitive="run_profiler", attempt_id="A2", source="profiles/a2_prof.csv",
        summary="Compute-to-memory ratio dropped 35%", ts=ts_at(t0, 185),
    )
    store.add_action(
        "produce_hot_knowledge", "记录 Hot 知识：双缓冲导致 tile 缩小时会抵消访存掩盖收益",
        attempt_id="A2", ts=ts_at(t0, 188),
    )
    store.update_attempt(
        "A2", status="abandoned",
        summary="无提速（1.92ms vs 1.85ms），放弃纯缩小 tile 的双缓冲方案",
        abandon_reason="UB 容量受限迫使 tile 缩小，计算密度下降抵消了流水收益",
        ts=ts_at(t0, 190),
    )

    # A3: Independent exploration by sub-agent (NO edge from A2!)
    store.add_attempt(
        "独立探索：K 维 Split-K 与权重预重排",
        hypothesis="独立尝试从数据布局角度降低 L2 cache miss",
        attempt_id="A3",
        actor="agent-layout",
        capture_git=False,
        ts=ts_at(t0, 100),
    )
    store.add_action(
        "cite_knowledge", "引用历史布局知识库", attempt_id="A3", actor="agent-layout",
        target="knowledge/cooled/gemm-layout-v2.md", ts=ts_at(t0, 112),
    )
    store.add_action(
        "write_kernel", "实现 B 矩阵分块转置布局", attempt_id="A3", actor="agent-layout",
        phase="edit", duration_s=25.0, ts=ts_at(t0, 137),
    )
    store.add_result(
        "编译布局版本", status="passed", attempt_id="A3", actor="agent-layout",
        primitive="compile", phase="compile", duration_s=15.0, ts=ts_at(t0, 152),
    )
    store.add_result(
        "布局版本测速", status="improved", attempt_id="A3", actor="agent-layout",
        primitive="eval_perf", metrics={"latency_ms": 1.32, "speedup": 1.40, "mfu": 0.39},
        phase="eval", duration_s=10.0, ts=ts_at(t0, 162),
    )
    store.update_attempt("A3", status="improved", summary="布局优化带来 1.40x 提速", actor="agent-layout", ts=ts_at(t0, 165))

    # A4: Pivoted from A2 with local tree exploration
    store.add_attempt(
        "转向：大 Tile 分块扫描 (128x128 / 128x64)",
        hypothesis="放弃双缓冲，改为最大化单块复用比以突破访存瓶颈",
        relations=[("A2", "pivoted_from", "A2 证明 UB 应优先给大 tile 而不是双缓冲")],
        attempt_id="A4",
        capture_git=False,
        ts=ts_at(t0, 195),
    )
    store.add_action(
        "web_search", "检索大 Tile Swizzle 策略", attempt_id="A4",
        target="https://triton-lang.org/main/getting-started/tutorials/03-matrix-multiplication.html",
        phase="analysis", duration_s=9.0, ts=ts_at(t0, 204),
    )
    b_tree = store.start_block("tree", "分块形状局部发散对比", attempt_id="A4", block_id="B2", ts=ts_at(t0, 206))
    store.add_result(
        "Tile 128x64 仿真评估", status="passed", attempt_id="A4", primitive="run_simulator",
        metrics={"sim_cycles": 42100}, block_id=b_tree["block_id"], branch="tile_128x64",
        phase="simulate", duration_s=14.0, ts=ts_at(t0, 220),
    )
    store.add_result(
        "Tile 128x128 仿真评估", status="improved", attempt_id="A4", primitive="run_simulator",
        metrics={"sim_cycles": 33800}, block_id=b_tree["block_id"], branch="tile_128x128",
        phase="simulate", duration_s=16.0, ts=ts_at(t0, 236),
    )
    store.end_block(b_tree["block_id"], summary="128x128 仿真周期低 20%，选定该分支", ts=ts_at(t0, 238))
    store.add_result(
        "编译 128x128 版本", status="passed", attempt_id="A4", primitive="compile",
        phase="compile", duration_s=17.0, ts=ts_at(t0, 255),
    )
    store.add_result(
        "128x128 实卡测速", status="improved", attempt_id="A4", primitive="eval_perf",
        metrics={"latency_ms": 1.05, "speedup": 1.76, "mfu": 0.50},
        phase="eval", duration_s=11.0, ts=ts_at(t0, 266),
    )
    store.update_attempt("A4", status="improved", summary="大 Tile 方案提速至 1.76x (1.05ms)", ts=ts_at(t0, 268))

    # A5: Absorbs A3 + A4
    store.add_attempt(
        "融合方案：128x128 大 Tile + 权重预重排 + Swizzle",
        hypothesis="将 A4 的高计算密度分块与 A3 的低 cache miss 布局结合",
        relations=[
            ("A4", "code_from", "沿用 A4 的 128x128 主干代码"),
            ("A4", "absorbed", "吸收 128x128 大 tile 分块"),
            ("A3", "absorbed", "吸收 B 矩阵分块重排布局"),
        ],
        attempt_id="A5",
        capture_git=False,
        ts=ts_at(t0, 275),
    )
    store.add_action("write_kernel", "融合 A3 布局与 A4 分块", attempt_id="A5", phase="edit", duration_s=20.0, ts=ts_at(t0, 295))
    store.add_result("编译融合版本", status="passed", attempt_id="A5", primitive="compile", phase="compile", duration_s=18.0, ts=ts_at(t0, 313))
    store.add_result("全量精度校验", status="passed", attempt_id="A5", primitive="eval_accuracy", phase="eval", duration_s=8.0, ts=ts_at(t0, 321))
    store.add_result(
        "最终实卡测速", status="improved", attempt_id="A5", primitive="eval_perf",
        metrics={"latency_ms": 0.78, "speedup": 2.37, "mfu": 0.67},
        phase="eval", duration_s=12.0, ts=ts_at(t0, 333),
    )
    store.add_action(
        "roofline_check", "Roofline 验证已达 67% MFU", attempt_id="A5",
        phase="profile", duration_s=5.0, ts=ts_at(t0, 338),
    )
    store.add_action(
        "suggest_cool_knowledge", "建议沉淀：UB 受限时优先保大 Tile + 布局重排，优于牺牲 tile 的双缓冲",
        attempt_id="A5", ts=ts_at(t0, 342),
    )
    store.update_attempt("A5", status="improved", summary="最终方案达 0.78ms (2.37x speedup, 67% MFU)", ts=ts_at(t0, 345))

    dag = build_dag(store)
    out_html = store.trace_dir / "index.html"
    out_html.write_text(render_html(dag), encoding="utf-8")
    print(format_summary(dag))
    print("\n--- Mermaid ---")
    print(export_mermaid(dag))
    print(f"\nInteractive HTML rendered to: {out_html}")
    return out_html


if __name__ == "__main__":
    target_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else (ROOT / ".agent-tracing")
    generate_demo(target_dir)
