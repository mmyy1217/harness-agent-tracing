"""Tests for code snapshots, parent-child unified diff, Plan A UI copy, and quality prompt re-injection."""

import contextlib
import io
import json
from pathlib import Path

from harness_tracer.checker import check_trace
from harness_tracer.cli import main as cli_main
from harness_tracer.graph import build_dag
from harness_tracer.renderer import render_html
from harness_tracer.store import TraceStore


def _run_cli(argv):
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli_main(argv)
    return rc, out.getvalue(), err.getvalue()


def test_code_snapshot_parent_diff_and_renderer_plan_a_ui(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    base = tmp_path / ".agent-tracing"
    kernel_py = tmp_path / "kernel.py"
    helper_py = tmp_path / "helper.py"
    detail_md = tmp_path / "detail.txt"

    kernel_py.write_text("def topk(x):\n    mode = 'double'\n    return mode\n", encoding="utf-8")
    helper_py.write_text("TILE = 4\n", encoding="utf-8")

    assert _run_cli(["--dir", str(base), "init", "TopK Diff", "--metric", "latency_ms"])[0] == 0
    assert (
        _run_cli(
            [
                "--dir",
                str(base),
                "attempt",
                "Baseline kernel",
                "--idea",
                "建立双缓冲基线实现，验证正确性并采集初始 msprof 设备时延。",
                "--no-git",
            ]
        )[0]
        == 0
    )
    rc_a1, _, err_a1 = _run_cli(
        [
            "--dir",
            str(base),
            "action",
            "write_kernel",
            "编写基线核函数",
            "--target",
            "kernel.py",
            "--file",
            "helper.py",
            "--phase",
            "edit",
            "--duration",
            "1.0",
            "--detail",
            "1) 实现基础双缓冲版本；2) 设置默认 TILE=4 作为后续对照基线。",
        ]
    )
    assert rc_a1 == 0
    assert err_a1 == ""
    assert (
        _run_cli(
            [
                "--dir",
                str(base),
                "update",
                "A1",
                "--status",
                "passed",
                "--metric",
                "latency_ms=1.5",
                "--summary",
                "全量 35 组位级校验通过，主形状基线时延 1.50ms。",
            ]
        )[0]
        == 0
    )

    # A2 only edits helper.py (code_from A1) -> tests multi-hop ancestor diff when A3 later edits kernel.py
    helper_py.write_text("TILE = 8\n", encoding="utf-8")
    assert (
        _run_cli(
            [
                "--dir",
                str(base),
                "attempt",
                "Widen tile",
                "--from",
                "A1",
                "--reason",
                "扩大行块摊薄 DMA",
                "--idea",
                "将每核行块从 4 扩到 8，降低 DMA 与 VF 调度频次，预期时延下降。",
                "--no-git",
            ]
        )[0]
        == 0
    )
    assert (
        _run_cli(
            [
                "--dir",
                str(base),
                "action",
                "write_kernel",
                "扩大 TILE",
                "--target",
                "helper.py",
                "--phase",
                "edit",
                "--duration",
                "1.0",
                "--detail",
                "1) 将 TILE 常量由 4 改为 8；2) 保持 UB 预算在安全上限内。",
            ]
        )[0]
        == 0
    )
    assert (
        _run_cli(
            [
                "--dir",
                str(base),
                "update",
                "A2",
                "--status",
                "improved",
                "--metric",
                "latency_ms=0.9",
                "--summary",
                "主形状从 1.50ms 降至 0.90ms，其余形状整体同步提速。",
            ]
        )[0]
        == 0
    )

    # A3 edits kernel.py (code_from A2) -> should diff against A1's kernel.py via multi-hop code_from!
    kernel_py.write_text("def topk(x):\n    mode = 'single'\n    return mode\n", encoding="utf-8")
    detail_md.write_text("1) 单行块场景切换为 single 搬运，去掉无效双缓冲；\n2) 主形状多行块仍保持原双缓冲路径。", encoding="utf-8")
    assert (
        _run_cli(
            [
                "--dir",
                str(base),
                "attempt",
                "Single tile mode",
                "--from",
                "A2",
                "--reason",
                "单行块不需要双缓冲",
                "--idea",
                "当每核仅有一个行块时关闭双缓冲，消除无意义流水同步与额外 UB 暂存。",
                "--no-git",
            ]
        )[0]
        == 0
    )
    rc_a3, _, err_a3 = _run_cli(
        [
            "--dir",
            str(base),
            "action",
            "write_kernel",
            "单行块关闭双缓冲",
            "--target",
            "kernel.py",
            "--phase",
            "edit",
            "--duration",
            "1.0",
            "--detail-file",
            "detail.txt",
        ]
    )
    assert rc_a3 == 0
    assert err_a3 == ""
    assert (
        _run_cli(
            [
                "--dir",
                str(base),
                "update",
                "A3",
                "--status",
                "improved",
                "--metric",
                "latency_ms=0.88",
                "--summary",
                "6 个单行块形状全部提速，主形状稳定在 0.88ms，35 组位级校验通过。",
            ]
        )[0]
        == 0
    )
    assert _run_cli(["--dir", str(base), "render"])[0] == 0

    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    dag = build_dag(store)
    by_id = {a["id"]: a for a in dag["attempts"]}

    # A1 has 2 added baseline files
    a1_cc = by_id["A1"]["code_changes"]
    assert len(a1_cc["files"]) == 2
    assert all(f["status"] == "added" for f in a1_cc["files"])

    # A2 modified helper.py vs A1
    a2_cc = by_id["A2"]["code_changes"]
    assert len(a2_cc["files"]) == 1
    assert a2_cc["files"][0]["base_attempt_id"] == "A1"
    assert a2_cc["files"][0]["status"] == "modified"
    assert a2_cc["files"][0]["added"] == 1 and a2_cc["files"][0]["removed"] == 1
    assert "-TILE = 4" in a2_cc["files"][0]["diff"]
    assert "+TILE = 8" in a2_cc["files"][0]["diff"]

    # A3 modified kernel.py and found A1's kernel.py across A2 via code_from chain!
    a3_cc = by_id["A3"]["code_changes"]
    assert len(a3_cc["files"]) == 1
    assert a3_cc["files"][0]["base_attempt_id"] == "A1"
    assert a3_cc["files"][0]["status"] == "modified"
    assert "-    mode = 'double'" in a3_cc["files"][0]["diff"]
    assert "+    mode = 'single'" in a3_cc["files"][0]["diff"]
    assert "单行块场景切换为 single 搬运" in a3_cc["notes"][0]["detail"]

    # Everything detailed & snapshotted -> check --final passes with 0 findings
    report = check_trace(store, final=True)
    assert report["ok"] is True

    # Frontend HTML uses Plan A labels and Code Changes tab
    html = render_html(dag)
    assert "优化概览" in html
    assert "优化思路:" in html
    assert "实测结果:" in html
    assert "摘要与假设" not in html
    assert 'id="dtab-code"' in html
    assert "renderDiffHtml" in html
    assert "renderSourceHtml" in html
    assert "-    mode = 'double'" in html or "mode = 'single'" in html


def test_quality_hints_reinject_prompts_and_clear_after_enrichment(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    base = tmp_path / ".agent-tracing"
    kernel_py = tmp_path / "op.py"
    kernel_py.write_text("x = 1\n", encoding="utf-8")

    assert _run_cli(["--dir", str(base), "init", "Quality Guard", "--metric", "latency_ms"])[0] == 0
    assert _run_cli(["--dir", str(base), "attempt", "Thin attempt", "--no-git"])[0] == 0

    # 1) write_kernel with a directory target (no snapshot) and no detail -> inline hint on stderr
    rc1, _, err1 = _run_cli(
        [
            "--dir",
            str(base),
            "action",
            "write_kernel",
            "改了一下",
            "--target",
            ".",
        ]
    )
    assert rc1 == 0
    assert "[trace-hint]" in err1
    assert "源码快照" in err1

    # 2) Passing the real file still lacks --detail -> inline hint re-injects detail prompt
    rc2, _, err2 = _run_cli(
        [
            "--dir",
            str(base),
            "action",
            "write_kernel",
            "补充文件",
            "--target",
            "op.py",
        ]
    )
    assert rc2 == 0
    assert "[trace-hint]" in err2
    assert "--detail" in err2

    # 3) Closing with thin summary and no idea -> inline hint re-injects idea+summary prompt
    rc3, _, err3 = _run_cli(
        [
            "--dir",
            str(base),
            "update",
            "A1",
            "--status",
            "improved",
            "--metric",
            "latency_ms=0.5",
            "--summary",
            "快了",
        ]
    )
    assert rc3 == 0
    assert "[trace-hint]" in err3
    assert "优化思路" in err3

    # 4) Follow the re-injected prompts to enrich detail, idea, and summary -> check --final passes
    assert (
        _run_cli(
            [
                "--dir",
                str(base),
                "action",
                "write_kernel",
                "补充改动解读",
                "--target",
                "op.py",
                "--detail",
                "1) 修改了核心累加循环；2) 降低向量指令依赖链长度；3) 边界行采用掩码收尾。",
            ]
        )[0]
        == 0
    )
    assert (
        _run_cli(
            [
                "--dir",
                str(base),
                "update",
                "A1",
                "--idea",
                "针对向量 FMA 依赖链过长的问题，改为两路交错累加，预期降低计算等待周期。",
                "--summary",
                "主形状时延降至 0.50ms，全量正确性校验通过，无小形状回退。",
            ]
        )[0]
        == 0
    )
    assert _run_cli(["--dir", str(base), "render"])[0] == 0

    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    report = check_trace(store, final=True)
    assert report["ok"] is True


def test_check_quality_flag_audits_attempts_without_write_kernel(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    assert _run_cli(["--dir", str(base), "init", "No WK", "--metric", "latency_ms"])[0] == 0
    assert _run_cli(["--dir", str(base), "attempt", "Quick test", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "update", "A1", "--status", "passed", "--metric", "latency_ms=1.0"])[0] == 0
    assert _run_cli(["--dir", str(base), "render"])[0] == 0

    # Default check --final stays compatible for traces without write_kernel
    rc_def, out_def, _ = _run_cli(["--dir", str(base), "--json", "check", "--final"])
    assert rc_def == 0
    assert json.loads(out_def)["ok"] is True

    # `--quality` explicitly flags missing optimization idea & result summary
    rc_q, out_q, _ = _run_cli(["--dir", str(base), "--json", "check", "--final", "--quality", "--strict"])
    assert rc_q == 1
    rules = {f["rule"] for f in json.loads(out_q)["findings"]}
    assert "thin_idea_or_result" in rules


def test_codex_review_regressions_large_file_abs_path_cpp_diff_newline_and_failed(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    base = tmp_path / ".agent-tracing"
    cpp_file = tmp_path / "kernel.cu"
    # >64KB but <512KB kernel source file should still snapshot cleanly
    padding = "// " + ("x" * 100 + "\n") * 700
    cpp_file.write_text(padding + "int i = 0;\n", encoding="utf-8")

    assert _run_cli(["--dir", str(base), "init", "Edge Cases", "--metric", "latency_ms"])[0] == 0
    assert _run_cli(["--dir", str(base), "attempt", "Base", "--idea", "建立基础 CUDA 实现用于对照后续循环优化。", "--no-git"])[0] == 0
    assert (
        _run_cli(
            [
                "--dir",
                str(base),
                "action",
                "write_kernel",
                "写入大文件基线",
                "--target",
                "kernel.cu",
                "--phase",
                "edit",
                "--duration",
                "1.0",
                "--detail",
                "1) 初始化大于 64KB 的 CUDA 核函数源码作为基线。",
            ]
        )[0]
        == 0
    )
    assert _run_cli(["--dir", str(base), "update", "A1", "--status", "passed", "--metric", "latency_ms=1.0", "--summary", "基线编译通过，主形状时延 1.0ms。"])[0] == 0

    # Child uses ABSOLUTE path to same file and adds C++ `++i;` line (appears as `+++i;` in unified diff!)
    cpp_file.write_text(padding + "int i = 0;\n++i;\n", encoding="utf-8")
    assert _run_cli(["--dir", str(base), "attempt", "Cpp inc", "--from", "A1", "--reason", "test", "--idea", "增加前置自增指令以测试统一 diff 对 +++i 行的计数。", "--no-git"])[0] == 0
    assert (
        _run_cli(
            [
                "--dir",
                str(base),
                "action",
                "write_kernel",
                "加入 ++i",
                "--target",
                str(cpp_file.resolve()),
                "--phase",
                "edit",
                "--duration",
                "1.0",
                "--detail",
                "1) 在循环末尾增加 ++i 计数，测试 C++ 前缀行解析。",
            ]
        )[0]
        == 0
    )
    assert _run_cli(["--dir", str(base), "update", "A2", "--status", "improved", "--metric", "latency_ms=0.9", "--summary", "主形状时延降至 0.9ms，精度校验通过。"])[0] == 0

    # Grandchild changes only trailing newline (CRLF / trailing newline) -> must NOT be marked unchanged
    cpp_file.write_text(padding + "int i = 0;\n++i;", encoding="utf-8")
    assert _run_cli(["--dir", str(base), "attempt", "Newline tweak", "--from", "A2", "--reason", "nl", "--idea", "测试仅变更末尾换行时不会误报无改动。", "--no-git"])[0] == 0
    assert (
        _run_cli(
            [
                "--dir",
                str(base),
                "action",
                "write_kernel",
                "去掉末尾换行",
                "--target",
                "kernel.cu",
                "--phase",
                "edit",
                "--duration",
                "1.0",
                "--detail",
                "1) 去掉文件末尾换行以验证换行差异检测。",
            ]
        )[0]
        == 0
    )
    # Mark A3 as failed with NO summary -> quality check must include `failed` attempts!
    assert _run_cli(["--dir", str(base), "update", "A3", "--status", "failed"])[0] == 0

    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    dag = build_dag(store)
    by_id = {a["id"]: a for a in dag["attempts"]}

    # 1) >64KB file was snapshotted on A1
    assert len(by_id["A1"]["code_changes"]["files"]) == 1
    assert by_id["A1"]["code_changes"]["files"][0]["snapshot"]

    # 2) A2 matched A1 across relative vs absolute path, and counted `+++i;` as +1 added!
    a2_f = by_id["A2"]["code_changes"]["files"][0]
    assert a2_f["base_attempt_id"] == "A1"
    assert a2_f["status"] == "modified"
    assert a2_f["added"] == 1 and a2_f["removed"] == 0
    assert "+++i;" in a2_f["diff"]

    # 3) A3 trailing-newline-only change is marked modified, not unchanged
    a3_f = by_id["A3"]["code_changes"]["files"][0]
    assert a3_f["base_attempt_id"] == "A2"
    assert a3_f["status"] == "modified"
    assert "换行" in a3_f["diff"]

    # 4) Failed attempt A3 without failure summary is caught by thin_idea_or_result
    rep = check_trace(store, final=False, attempt_id="A3")
    f_rules = [f for f in rep["findings"] if f["rule"] == "thin_idea_or_result"]
    assert len(f_rules) == 1
    assert "失败" in f_rules[0]["message"]


def test_cross_path_parent_child_diff_fallback_and_guards(tmp_path: Path, monkeypatch):
    """Covers cross-path diff fallback for parallel sweep files (e.g. groupedgemm.py -> sweep/a6.py -> sweep/a9.py)
    plus strict guards against extension mismatches and ambiguous multi-file ancestors."""
    monkeypatch.chdir(tmp_path)
    base = tmp_path / ".agent-tracing"
    (tmp_path / "repos").mkdir()
    (tmp_path / "sweep").mkdir()
    (tmp_path / "v2").mkdir()

    op_py = tmp_path / "repos" / "groupedgemm.py"
    op_py.write_text("def run():\n    copy(rhs)\n    return 1\n", encoding="utf-8")
    a6_py = tmp_path / "sweep" / "a6.py"
    a6_py.write_text('def run():\n    copy(rhs, l2_cache_ctrl="NOTALLOC_KEEP")\n    return 1\n', encoding="utf-8")
    a9_py = tmp_path / "sweep" / "a9.py"
    a9_py.write_text('def run():\n    copy(rhs, l2_cache_ctrl="NOTALLOC_KEEP")\n    return 2\n', encoding="utf-8")
    a_cu = tmp_path / "sweep" / "alt.cu"
    a_cu.write_text("__global__ void k() {}\n", encoding="utf-8")
    helper_py = tmp_path / "repos" / "helper.py"
    helper_py.write_text("HELPER = 1\n", encoding="utf-8")
    other_py = tmp_path / "sweep" / "unrelated.py"
    other_py.write_text("X = 99\n", encoding="utf-8")
    v2_op_py = tmp_path / "v2" / "groupedgemm.py"
    v2_op_py.write_text("def run():\n    copy(rhs)\n    return 3\n", encoding="utf-8")

    assert _run_cli(["--dir", str(base), "init", "Cross-Path Diff", "--metric", "latency_ms"])[0] == 0
    # A1: single file repos/groupedgemm.py
    assert _run_cli(["--dir", str(base), "attempt", "Base", "--idea", "基线单文件核函数。", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "action", "write_kernel", "base", "--target", "repos/groupedgemm.py", "--detail", "基线实现。"])[0] == 0

    # A2 (--from A1): single file sweep/a6.py -> Tier 3 cross-path diff vs A1/repos/groupedgemm.py!
    assert _run_cli(["--dir", str(base), "attempt", "L2 bypass", "--from", "A1", "--idea", "绕过 L2。", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "action", "write_kernel", "a6", "--target", "sweep/a6.py", "--detail", "只增加 l2_cache_ctrl。"])[0] == 0

    # A3 (--from A2): single file sweep/a9.py -> Tier 3 cross-path diff vs A2/sweep/a6.py!
    assert _run_cli(["--dir", str(base), "attempt", "Return 2", "--from", "A2", "--idea", "修复返回值。", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "action", "write_kernel", "a9", "--target", "sweep/a9.py", "--detail", "修改返回值。"])[0] == 0

    # A4 (--from A1): single file sweep/alt.cu (different extension!) -> MUST NOT cross-diff vs .py -> stays added!
    assert _run_cli(["--dir", str(base), "attempt", "CUDA alt", "--from", "A1", "--idea", "切换 CUDA。", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "action", "write_kernel", "cu", "--target", "sweep/alt.cu", "--detail", "CUDA 版本。"])[0] == 0

    # A5 (--from A1): multi-file attempt (repos/groupedgemm.py + repos/helper.py)
    assert _run_cli(["--dir", str(base), "attempt", "Multi-file", "--from", "A1", "--idea", "拆分辅助文件。", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "action", "write_kernel", "mf", "--target", "repos/groupedgemm.py", "--file", "repos/helper.py", "--detail", "多文件版本。"])[0] == 0

    # A6 (--from A5): single file sweep/unrelated.py under multi-file A5 -> MUST NOT guess or hop past A5 to A1!
    assert _run_cli(["--dir", str(base), "attempt", "Single under multi", "--from", "A5", "--idea", "测试不越过双文件父节点。", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "action", "write_kernel", "u", "--target", "sweep/unrelated.py", "--detail", "独立文件。"])[0] == 0

    # A7 (--from A5): v2/groupedgemm.py -> Tier 2 unique basename match against A5/repos/groupedgemm.py!
    assert _run_cli(["--dir", str(base), "attempt", "Copied dir", "--from", "A5", "--idea", "复制到 v2 目录。", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "action", "write_kernel", "v2", "--target", "v2/groupedgemm.py", "--detail", "同文件名跨目录修改。"])[0] == 0

    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    dag = build_dag(store)
    by_id = {a["id"]: a for a in dag["attempts"]}

    # A2 vs A1 (Tier 3 single-file cross-path)
    f2 = by_id["A2"]["code_changes"]["files"][0]
    assert f2["status"] == "modified"
    assert f2["base_attempt_id"] == "A1"
    assert f2["base_path"] == "repos/groupedgemm.py"
    assert f2["cross_path"] is True
    assert f2["added"] == 1 and f2["removed"] == 1
    assert "--- A1/repos/groupedgemm.py" in f2["diff"]
    assert "+++ A2/sweep/a6.py" in f2["diff"]

    # A3 vs A2 (Tier 3 chained)
    f3 = by_id["A3"]["code_changes"]["files"][0]
    assert f3["status"] == "modified"
    assert f3["base_attempt_id"] == "A2"
    assert f3["base_path"] == "sweep/a6.py"
    assert f3["cross_path"] is True
    assert f3["added"] == 1 and f3["removed"] == 1

    # A4 (.cu vs .py) stays added
    f4 = by_id["A4"]["code_changes"]["files"][0]
    assert f4["status"] == "added" and f4["base_attempt_id"] is None

    # A6 (single file under multi-file A5) stays added (no guessing & no hopping past A5 to A1)
    f6 = by_id["A6"]["code_changes"]["files"][0]
    assert f6["status"] == "added" and f6["base_attempt_id"] is None

    # A7 (v2/groupedgemm.py under multi-file A5) matches A5/repos/groupedgemm.py via Tier 2 basename
    f7 = by_id["A7"]["code_changes"]["files"][0]
    assert f7["status"] == "modified"
    assert f7["base_attempt_id"] == "A5"
    assert f7["base_path"] == "repos/groupedgemm.py"
    assert f7["cross_path"] is True
    assert f7["added"] == 1 and f7["removed"] == 1

    html = render_html(dag)
    assert "crossSuffix" in html
    assert "repos/groupedgemm.py" in html

    # 5) Multi-parent ambiguity: two direct code_from parents (A2/sweep/a6.py & A3/sweep/a9.py) -> MUST NOT pick arbitrarily!
    ambig_py = tmp_path / "sweep" / "ambig.py"
    ambig_py.write_text("def run():\n    return 42\n", encoding="utf-8")
    assert _run_cli(["--dir", str(base), "attempt", "Ambig merge", "--code-from", "A2", "--code-from", "A3", "--idea", "双父合并。", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "action", "write_kernel", "am", "--target", "sweep/ambig.py", "--detail", "双父合并测试。"])[0] == 0

    # 6) Uncopied (>512KB) code artifact + small helper on parent: single-file child MUST NOT diff against helper!
    big_py = tmp_path / "repos" / "big_kernel.py"
    big_py.write_text("# " + ("x" * (520 * 1024)) + "\n", encoding="utf-8")
    assert _run_cli(["--dir", str(base), "attempt", "Oversized parent", "--idea", "超大核函数加小辅助文件。", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "action", "write_kernel", "ov", "--target", "repos/big_kernel.py", "--file", "repos/helper.py", "--detail", "含超大文件。"])[0] == 0
    renamed_py = tmp_path / "sweep" / "renamed_big.py"
    renamed_py.write_text("def renamed():\n    return 1\n", encoding="utf-8")
    assert _run_cli(["--dir", str(base), "attempt", "Child of oversized", "--from", "A9", "--idea", "重命名核函数。", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "action", "write_kernel", "rn", "--target", "sweep/renamed_big.py", "--detail", "不能误对比 helper.py。"])[0] == 0

    # 7) Extensionless files (`Makefile` -> `Dockerfile`) MUST NOT match via Tier 3 empty extension!
    mk = tmp_path / "repos" / "Makefile"
    mk.write_text("all:\n\techo hi\n", encoding="utf-8")
    dk = tmp_path / "sweep" / "Dockerfile"
    dk.write_text("FROM ubuntu\n", encoding="utf-8")
    assert _run_cli(["--dir", str(base), "attempt", "Makefile base", "--idea", "无后缀文件。", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "action", "write_kernel", "mk", "--target", "repos/Makefile", "--detail", "Makefile。"])[0] == 0
    assert _run_cli(["--dir", str(base), "attempt", "Dockerfile child", "--from", "A11", "--idea", "另一无后缀文件。", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "action", "write_kernel", "dk", "--target", "sweep/Dockerfile", "--detail", "Dockerfile。"])[0] == 0

    by_id2 = {a["id"]: a for a in build_dag(store)["attempts"]}
    assert by_id2["A8"]["code_changes"]["files"][0]["status"] == "added"
    assert by_id2["A8"]["code_changes"]["files"][0]["base_attempt_id"] is None
    assert by_id2["A10"]["code_changes"]["files"][0]["status"] == "added"
    assert by_id2["A10"]["code_changes"]["files"][0]["base_attempt_id"] is None
    assert by_id2["A12"]["code_changes"]["files"][0]["status"] == "added"
    assert by_id2["A12"]["code_changes"]["files"][0]["base_attempt_id"] is None

    # 8) Stale snapshot guard: parent records small k.py, then overwrites k.py with >512KB uncopied version ->
    #    renamed child MUST NOT diff against the stale earlier snapshot!
    stale_k = tmp_path / "repos" / "stale_k.py"
    stale_k.write_text("v = 1\n", encoding="utf-8")
    assert _run_cli(["--dir", str(base), "attempt", "Stale parent", "--idea", "先小后大。", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "action", "write_kernel", "s1", "--target", "repos/stale_k.py", "--detail", "初版。"])[0] == 0
    stale_k.write_text("# " + ("z" * (520 * 1024)) + "\n", encoding="utf-8")
    assert _run_cli(["--dir", str(base), "action", "write_kernel", "s2", "--target", "repos/stale_k.py", "--detail", "变大。"])[0] == 0
    child_k = tmp_path / "sweep" / "child_k.py"
    child_k.write_text("v = 2\n", encoding="utf-8")
    assert _run_cli(["--dir", str(base), "attempt", "Child of stale", "--from", "A13", "--idea", "派生测试。", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "action", "write_kernel", "ck", "--target", "sweep/child_k.py", "--detail", "不能对比旧快照。"])[0] == 0
    by_id3 = {a["id"]: a for a in build_dag(store)["attempts"]}
    assert by_id3["A14"]["code_changes"]["files"][0]["status"] == "added"
    assert by_id3["A14"]["code_changes"]["files"][0]["base_attempt_id"] is None


