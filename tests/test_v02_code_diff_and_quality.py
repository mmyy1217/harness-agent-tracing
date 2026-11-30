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

