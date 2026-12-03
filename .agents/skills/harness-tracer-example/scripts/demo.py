"""Explore locality and bit-plane optimizations in a new CPU matmul workspace."""

import argparse
import cProfile
import inspect
import json
import os
import platform
import pstats
import sys
import tempfile
import time
from importlib.util import module_from_spec, spec_from_file_location
from itertools import count
from pathlib import Path
from statistics import median

import matmul_kernels as kernels


PROJECT = "matmul-demo"
OWNER = "example"
SHAPES = {"short-k16": (12, 16, 12), "aligned-k64": (48, 64, 48),
          "tail-k67": (37, 67, 43), "deep-k511": (16, 511, 64)}
ORACLE = """def reference(left, right):
    output = [[0] * len(right[0]) for _ in left]
    for inner, row in enumerate(right):
        for values, result in zip(left, output):
            for column, value in enumerate(row):
                result[column] += values[inner] * value
    return output
"""


class LocalCpu:
    """Measure Python wall time on the local CPU."""

    def check_environment(self):
        return {"ok": True, "python": platform.python_version(), "machine": platform.machine()}

    def synchronize(self):
        pass

    def flush_cache(self):
        return False

    def read_clocks_mhz(self):
        return None

    def time_callable(self, launch):
        started_at = time.perf_counter_ns()
        launch()
        return (time.perf_counter_ns() - started_at) / 1_000_000

    def capture_profile(self, launch, output_dir):
        profile = cProfile.Profile()
        profile.runcall(launch)
        path = output_dir / "cpu-profile.txt"
        with path.open("w", encoding="utf-8") as stream:
            pstats.Stats(profile, stream=stream).strip_dirs().sort_stats("cumulative").print_stats()
        return path


def load_source(path, symbol):
    spec = spec_from_file_location(path.parent.name + "_" + symbol, path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, symbol)


def make_case(case_type, reference, shape):
    rows, depth, columns = shape
    left = [[(i * 7 + k * 3 + 1) % 16 for k in range(depth)] for i in range(rows)]
    right = [[(k * 11 + j * 5 + 3) % 16 for j in range(columns)] for k in range(depth)]
    expected = reference(left, right)

    def check(implementation):
        actual = implementation(left, right)
        if actual == expected:
            return {"ok": True}
        for i, (got_row, want_row) in enumerate(zip(actual, expected)):
            for j, (got, want) in enumerate(zip(got_row, want_row)):
                if got != want:
                    return {"ok": False, "first_mismatch": {"row": i, "column": j, "expected": want, "actual": got}}
        return {"ok": False, "reason": "output shape mismatch"}

    def prepare(implementation):
        return lambda: implementation(left, right)

    return case_type(check=check, prepare=prepare)


def measurements(result):
    return {name: {"baseline_ms": median(row["baseline_ms"]), "optimized_ms": median(row["candidate_ms"]),
                   "paired_speedup": 1.0 / row["ratio"]}
            for name, row in result["cases"].items()}


def measurement_summary(rows):
    return "\n".join(f"{name} 中位数 {row['baseline_ms']:.3f} → {row['optimized_ms']:.3f} ms，"
                     f"配对加速 {row['paired_speedup']:.2f}×" for name, row in rows.items())


def run_demo(workspace):
    from tilelang_harness.autopilot import Store, Workspace, records
    from tilelang_harness.bench import Case, freeze_baseline, run_suite

    if "trace" not in inspect.signature(run_suite).parameters:
        raise ValueError("Select a TileLang Harness checkout with bench tracing enabled.")

    os.chdir(workspace)
    Workspace(workspace).create(PROJECT, "CPU 四位整数矩阵乘法优化", OWNER)
    store = Store(workspace, PROJECT, OWNER)
    project = store.records.relative_to(workspace)
    events = count(1)

    def apply(operation, **fields):
        return store.apply({"op": operation, "event_id": f"demo-{next(events)}", **fields})

    def write(name, content):
        path = project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path.as_posix()

    def markdown(name, title, body="", **fields):
        return write(name, records.render(title, {"project_id": PROJECT, **fields}, body))

    def history(run):
        return (project / "runs" / run / "history.jsonl").as_posix()

    def candidate(identity, node, parent, title, source, run, assignments=None):
        path = write(f"candidates/{identity}/matmul.py", source)
        if assignments is None:
            assignments = {name: {"strategies": [title], "origins": [identity]} for name in SHAPES}
        fields = store.case_strategy_fields(assignments)
        manifest = markdown(f"candidates/{identity}/CANDIDATE.md", title, title,
                            contract="operator-harness/candidate@2", candidate_id=identity,
                            search_node_id=node, parent_candidate=parent or "not_applicable",
                            producer_run=run, source=path, source_sha256=store.reference(path)["sha256"], **fields)
        apply("candidate", id=identity, search_node_id=node, parent_candidate=parent, manifest=manifest)
        return path

    def start(run, node, stage, candidate_id, title):
        task = markdown(f"runs/{run}/TASK.md", title, title, contract="operator-harness/node-task@4",
                        run_id=run, search_node_id=node, node=stage)
        apply("run", id=run, stage=stage, task=task, search_node_id=node, candidate_id=candidate_id)

    def result(run, node, stage, status, summary, **fields):
        return markdown(f"runs/{run}/RESULT.md", "本地评测记录", summary,
                        contract="operator-harness/node-result@4", run_id=run,
                        search_node_id=node, node=stage, status=status,
                        analysis_data=history(run), **fields)

    def strategy(node, parent, mechanism, title, reason, evidence, *, expected, falsifier):
        plan = write(f"plans/{node}.json", json.dumps({
            "schema": "operator-harness/search-plan@1", "project_id": PROJECT, "mechanism_id": mechanism,
            "expected": expected, "falsifier": falsifier, "keep": "保留通过独立参考校验的实测结果",
            "discard": "精度失败时停止全量测速", "simplification": "固定输入范围和计时边界，每轮只改当前机制",
            "prior_nodes": [], "new_evidence": [store.reference(history(run)) for run in evidence],
        }, ensure_ascii=False, indent=2) + "\n")
        apply("add-node", id=node, parent=parent, hypothesis=title, scope="CPU 无符号四位整数矩阵乘法", plan=plan)
        apply("select", id=node, reason=reason)

    def note(identity, nodes, runs, statement, limitations):
        apply("hot", id=identity, base_revision=0, kind="observation", statement=statement,
              applicability="本机 CPU 和本例冻结的四组尺寸", limitations=limitations,
              nodes=nodes, evidence=[history(run) for run in runs])

    spec = {"require_case_strategies": True, "pairs": 3, "warmup": 1, "check_fallback": "off", "input_dtype": "uint4", "accumulator": "int",
            "cases": {case: {"shape": shape} for case, shape in SHAPES.items()}}
    spec_path = write("spec.json", json.dumps(spec, indent=2) + "\n")
    oracle_path = write("exam/reference.py", ORACLE)
    reference = load_source(Path(oracle_path), "reference")
    store.init("四位整数矩阵乘法", spec_path, "冻结朴素三重循环基线", "逐项验证无符号四位输入与整数累加")

    baseline_path = candidate("C0", "N0", None, "朴素三重循环", kernels.BASELINE, "baseline")
    options = dict(project=PROJECT, target="cpu", runtime=LocalCpu(), trace=True,
                   cases={name: make_case(Case, reference, shape) for name, shape in SHAPES.items()},
                   baseline=load_source(Path(baseline_path), "matmul"))

    start("baseline", "N0", "establish-baseline", "C0", "验证并计时原始 CPU 实现")
    frozen = freeze_baseline(**options, run="baseline", frozen_files=[oracle_path, baseline_path])
    baseline_ms = frozen["timings_ms"]
    baseline_summary = "CPU 基线通过逐项比较。" + "，".join(
        f"{name} 中位数 {value:.3f} ms" for name, value in baseline_ms.items())
    apply("accept", id="baseline", result=result("baseline", "N0", "establish-baseline", "completed",
                                                 baseline_summary))

    candidate_rows = {}

    def evaluate(run, node, cid, path, title, profile=False):
        start(run, node, "analysis", cid, title)
        measured = run_suite(**options, run=run, candidate_files=[path],
                             candidate=load_source(Path(path), "matmul"), profile=profile, defer_promotion=True)
        rows = measurements(measured)
        summary = title + "。逐项校验通过。\n\n" + measurement_summary(rows)
        fields = {"diagnostic_evidence": measured["cases"]["deep-k511"]["profile"]} if profile else {}
        apply("accept", id=run, result=result(run, node, "analysis", "completed", summary, **fields))
        candidate_rows.setdefault(cid, rows)
        return rows

    strategy("N1", "N0", "output-locality", "交换内层循环，连续累加输出行", "先检查访问局部性",
             ["baseline"], expected="减少重复访问输入行的开销",
             falsifier="全量配对结果显示 Python 逐元素更新抵消连续访问的收益")
    row_path = candidate("C1", "N1", "C0", "I-K-J 行累加", kernels.ROW_ACCUMULATE, "row-accumulate")
    evaluate("row-accumulate", "N1", "C1", row_path, "测量按输出行累加的实现")
    apply("node-status", id="N1", status="parked", reason="保留循环重排实测，转而测试连续点积与位平面")

    strategy("N2", "N0", "contiguous-dot", "转置右矩阵以连续计算点积", "对照循环重排，尝试减少解释器循环开销",
             ["row-accumulate"], expected="以连续的列数据构造点积，缩短 Python 内层循环",
             falsifier="转置开销使短归约的实测失去收益")
    transpose_path = candidate("C2", "N2", "C0", "转置右矩阵后计算点积", kernels.TRANSPOSED, "transpose")
    evaluate("transpose", "N2", "C2", transpose_path, "测量转置后的点积")

    tail_run = "unroll-aligned"
    strategy("N3", "N2", "aligned-unroll", "按四项展开归约，尝试只处理完整块", "先看对齐尺寸，再用完整用例检验边界",
             ["transpose"], expected="展开四项后减少循环次数",
             falsifier="当 K 对 4 取余时，对照参考输出出现差异")
    invalid_path = candidate("C3", "N3", "C2", "四项展开，遗漏归约尾块", kernels.UNROLLED_ALIGNED, tail_run)
    start(tail_run, "N3", "analysis", "C3", "先测 K=64，再验证完整尺寸集")
    invalid = load_source(Path(invalid_path), "matmul")
    aligned_options = dict(options, cases={"aligned-k64": options["cases"]["aligned-k64"]})
    aligned = run_suite(**aligned_options, run=tail_run, candidate_files=[invalid_path],
                        candidate=invalid, defer_promotion=True)
    try:
        run_suite(**options, run=tail_run, candidate_files=[invalid_path], candidate=invalid, defer_promotion=True)
    except ValueError as exc:
        if str(exc) != "accuracy failed for tail-k67":
            raise
        failed = json.loads(Path(history(tail_run)).read_text(encoding="utf-8").splitlines()[-1])["response"]
        mismatch = failed["cases"]["tail-k67"]["comparison"]["first_mismatch"]
        failure = ("K=64 的单用例通过并完成测速。全量复核在 K=67 失败。"
                   f"输出 [{mismatch['row']}, {mismatch['column']}] 预期 {mismatch['expected']}，"
                   f"实际 {mismatch['actual']}。")
    else:
        raise RuntimeError("The aligned-only implementation unexpectedly passed the tail case.")

    checkpoint = result(tail_run, "N3", "analysis", "failed",
                        failure + "\n\n对齐用例的诊断结果\n" + measurement_summary(measurements(aligned)))
    closure = write(f"runs/{tail_run}/CLOSURE.json", json.dumps({
        "schema": "operator-harness/run-closure@1", "project_id": PROJECT, "run_id": tail_run,
        "summary": failure, "writers_stopped": True, "jobs": [], "unsettled_resources": [],
        "evidence": [store.reference(history(tail_run))],
    }))
    apply("close-run", id=tail_run, disposition="rejected", reason=failure, checkpoint=checkpoint, evidence=closure)
    apply("node-status", id="N3", status="closed", reason=failure)

    strategy("N4", "N3", "unroll-tail", "补齐尾块，保留四项展开", "根据 K=67 的失败修补余项",
             [tail_run], expected="K=67 与 K=511 都通过整数精度检查",
             falsifier="任何一组尾块仍与独立参考不一致")
    tail_path = candidate("C4", "N4", "C3", "四项展开并处理余项", kernels.UNROLLED_WITH_TAIL, "unroll-tail")
    evaluate("unroll-tail", "N4", "C4", tail_path, "全量复测尾块修复")
    note("tail-coverage", ["N3", "N4"], [tail_run, "unroll-tail"], failure,
         "对齐尺寸的成功只覆盖完整块。修复后的本例通过两组有尾项的尺寸。")

    strategy("N5", "N2", "uint4-bitplanes", "把四位整数点积分解为位平面交集", "保留列布局，改用 bit_count 归约",
             ["transpose", "unroll-tail"], expected="长 K 受益于按字并行统计交集",
             falsifier="长 K 的配对测量仍慢于转置点积，或位权不满足整数参考")
    bitplanes_path = candidate("C5", "N5", "C2", "位平面交集与通用位权求和", kernels.BITPLANES, "bitplanes")
    evaluate("bitplanes", "N5", "C5", bitplanes_path, "验证通用位平面点积")
    grouped_path = candidate("C6", "N5", "C5", "合并相同位权的交集", kernels.GROUPED_BITPLANES, "bitplanes-grouped")
    evaluate("bitplanes-grouped", "N5", "C6", grouped_path, "测量按位权合并的点积")

    strategy("N6", "N5", "depth-dispatch", "按归约深度分派转置与位平面实现", "复用两条路线，复测长短归约",
             ["transpose", "bitplanes-grouped"], expected="短 K 使用转置点积，长 K 使用合并位权的位平面归约",
             falsifier="分派后出现精度失败，或复测无法复现相应尺寸的收益")
    assignments = {
        name: {"strategies": ["转置点积" if depth <= kernels.SHORT_DEPTH else "位平面归约"],
               "params": {"K": depth, "threshold": kernels.SHORT_DEPTH},
               "origins": ["C2" if depth <= kernels.SHORT_DEPTH else "C6"]}
        for name, (_, depth, _) in SHAPES.items()
    }
    dispatch_path = candidate("C7", "N6", "C6", "短 K 转置，长 K 位平面", kernels.DISPATCHED, "dispatch", assignments)
    evaluate("dispatch", "N6", "C7", dispatch_path, "验证分派和四组尺寸的实际计时")
    comparison = evaluate("confirm", "N6", "C7", dispatch_path, "独立复测分派候选并采集 CPU profile", profile=True)

    headings = " | ".join(SHAPES)
    table = [f"| 候选 | {headings} |", "| --- | " + " | ".join("---:" for _ in SHAPES) + " |"]
    for cid, rows in (*candidate_rows.items(), ("C7 复测", comparison)):
        table.append(f"| {cid} | " + " | ".join(f"{rows[name]['paired_speedup']:.2f}×" for name in SHAPES) + " |")
    write("PROJECT.md", "# 四位整数矩阵乘法\n\n"
          "使用本机 CPU 测量四组无符号四位整数输入。固定独立参考和计时协议，计入转置、打包和分派开销。\n\n"
          f"{failure}\n\n## 各候选相对基线的配对加速\n\n" + "\n".join(table) + "\n")

    from harness_tracer.harness_sync import sync_harness_project
    from harness_tracer.store import TraceStore

    trace = TraceStore(base_dir=store.records / "tracing", workspace_root=workspace)
    rendered = sync_harness_project(store.records, store=trace)
    tree = store.load()
    return {"workspace": str(workspace), "viewer_path": rendered["viewer_path"],
            "cpu_diagnostic_measurements": comparison, "accuracy_failure": failure,
            "strategies": len(tree["nodes"]), "candidates": len(tree["candidates"]), "runs": len(tree["runs"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, help="Empty workspace directory (default: create one)")
    parser.add_argument("--tilelang-harness", type=Path, help="Path to the tracing-enabled TileLang Harness checkout")
    args = parser.parse_args()
    repository = next((parent for parent in Path(__file__).resolve().parents
                       if (parent / "harness_tracer" / "__main__.py").is_file()), None)
    harness_root = args.tilelang_harness
    if repository:
        sys.path.insert(0, str(repository))
        harness_root = harness_root or repository.with_name("tilelang-harness")
    if harness_root:
        harness_source = harness_root.expanduser().resolve() / "python"
        if (harness_source / "tilelang_harness").is_dir():
            sys.path.insert(0, str(harness_source))
        elif args.tilelang_harness:
            parser.error(f"TileLang Harness Python sources not found in {harness_source}")

    if args.workspace is None:
        workspace = Path(tempfile.mkdtemp(prefix="harness-tracer-example-")).resolve()
    else:
        workspace = args.workspace.expanduser().resolve()
        if workspace.exists() and (not workspace.is_dir() or any(workspace.iterdir())):
            parser.error("--workspace must name an empty directory")
        workspace.mkdir(parents=True, exist_ok=True)

    try:
        report = run_demo(workspace)
    except ModuleNotFoundError as exc:
        if exc.name == "tilelang_harness":
            parser.error("Pass --tilelang-harness or install the tracing-enabled TileLang Harness.")
        if exc.name == "harness_tracer":
            parser.error("Install Harness Tracer or run the example from its source checkout.")
        raise
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
