"""Integration tests for CLI, command wrapper, ingestion, adapter, and HTML renderer."""

import json
from pathlib import Path
import sys

from harness_tracer.cli import main as cli_main
from harness_tracer.graph import build_dag
from harness_tracer.renderer import render_html
from harness_tracer.store import TraceStore


def test_cli_end_to_end_with_run_wrapper_and_render(tmp_path: Path):
    base_dir = tmp_path / ".agent-tracing"
    metrics_file = tmp_path / "bench_out.json"
    metrics_file.write_text(json.dumps({"latency_ms": 0.88, "tflops": 142.5}), encoding="utf-8")

    assert cli_main(["--dir", str(base_dir), "init", "GEMM Test", "--id", "t1", "--metric", "latency_ms"]) == 0
    assert cli_main(["--dir", str(base_dir), "attempt", "Baseline", "--id", "A1", "--no-git"]) == 0

    # Wrap a real python command with both regex and json metric extraction
    rc = cli_main(
        [
            "--dir", str(base_dir),
            "run", "--attempt", "A1", "--phase", "eval", "--primitive", "eval_perf",
            "--metric-regex", r"speedup=speedup:\s*([0-9.]+)",
            "--metric-json", str(metrics_file),
            "--", sys.executable, "-c", "print('speedup: 1.45')",
        ]
    )
    assert rc == 0

    out_html = tmp_path / "dag.html"
    assert cli_main(["--dir", str(base_dir), "render", "-o", str(out_html)]) == 0
    html_text = out_html.read_text(encoding="utf-8")
    assert "<!DOCTYPE html>" in html_text
    assert "GEMM Test" in html_text
    assert "0.88" in html_text
    # Ensure completely offline (no external CDN script/css links)
    assert "https://cdn" not in html_text
    assert "http://cdn" not in html_text

    out_mmd = tmp_path / "dag.mmd"
    assert cli_main(["--dir", str(base_dir), "export", "--format", "mermaid", "-o", str(out_mmd)]) == 0
    assert "flowchart LR" in out_mmd.read_text(encoding="utf-8")


def test_ingest_and_external_adapter(tmp_path: Path):
    # Create a mock external harness workspace matching examples/adapters/harness_adapter_example.py
    ext_ws = tmp_path / "ext_harness"
    r1 = ext_ws / "runs" / "run-001"
    r2 = ext_ws / "runs" / "run-002"
    r1.mkdir(parents=True)
    r2.mkdir(parents=True)
    (r1 / "summary.json").write_text(
        json.dumps(
            {
                "attempt_id": "H1",
                "title": "Harness baseline",
                "status": "passed",
                "metrics": {"latency_ms": 2.0},
                "steps": [{"title": "Compile", "primitive": "compile", "phase": "compile", "duration_s": 5.0}],
            }
        ),
        encoding="utf-8",
    )
    (r2 / "summary.json").write_text(
        json.dumps(
            {
                "attempt_id": "H2",
                "title": "Harness tuned",
                "status": "improved",
                "parent_run": "H1",
                "relation_type": "motivated_by",
                "relation_reason": "H1 showed memory bound",
                "metrics": {"latency_ms": 1.1},
                "steps": [{"title": "Eval", "primitive": "eval_perf", "phase": "eval", "duration_s": 3.0}],
            }
        ),
        encoding="utf-8",
    )

    base_dir = tmp_path / ".agent-tracing"
    adapter_path = Path(__file__).resolve().parents[1] / "examples" / "adapters" / "harness_adapter_example.py"
    assert cli_main(["--dir", str(base_dir), "init", "Imported", "--id", "imp", "--metric", "latency_ms"]) == 0
    assert cli_main(["--dir", str(base_dir), "ingest", "--adapter", str(adapter_path), str(ext_ws)]) == 0

    store = TraceStore(base_dir=base_dir, trace_id="imp")
    dag = build_dag(store)
    assert [a["id"] for a in dag["attempts"]] == ["H1", "H2"]
    assert dag["best_attempt_id"] == "H2"
    assert dag["edges"][0]["source"] == "H1"
    assert dag["edges"][0]["target"] == "H2"
    assert dag["global_profiling"]["by_phase"]["compile"] == 5.0
    assert dag["global_profiling"]["by_phase"]["eval"] == 3.0


def test_demo_script_runs_and_renders(tmp_path: Path):
    demo_script = Path(__file__).resolve().parents[1] / "examples" / "demo_trace.py"
    import subprocess

    res = subprocess.run(
        [sys.executable, str(demo_script), str(tmp_path / ".agent-tracing")],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "GEMM FP16 Optimization Demo" in res.stdout
    html_file = tmp_path / ".agent-tracing" / "traces" / "demo-gemm-fp16" / "index.html"
    assert html_file.exists()
    content = html_file.read_text(encoding="utf-8")
    assert "A5" in content
    assert "Roofline 瓶颈分析" in content


def test_renderer_no_inline_onclick_xss_and_mermaid_safe_ids(tmp_path: Path):
    from harness_tracer.exporters import export_mermaid
    from harness_tracer.ingest import ingest_payload

    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Security & Mermaid")
    ingest_payload(
        store,
        {
            "schema": "agent-tracing/ingest@1",
            "attempts": [
                {"id": "');alert(1);//", "title": "XSS attempt", "status": 'passed" onclick="alert(1)'},
                {"id": "run-001", "title": "Hyphen run", "status": "passed"},
                {"id": "end", "title": "Reserved keyword", "status": "improved"},
            ],
            "phases": [
                {"attempt_id": "run-001", "phase": "analysis", "started_at": "2026-11-25T00:00:00+00:00"}
            ],
            "edges": [
                {"source": "run-001", "target": "end", "type": "motivated_by", "reason": "better tile"}
            ],
        },
    )

    dag = build_dag(store)
    # Missing ended_at in ingest must remain open, not closed with utc_now()
    r1 = next(a for a in dag["attempts"] if a["id"] == "run-001")
    assert r1["timeline"][0]["open"] is True

    html_text = render_html(dag)
    assert "onclick=\"selectAttempt(" not in html_text
    assert "data-attempt-id=" in html_text

    mmd = export_mermaid(dag)
    assert "flowchart LR" in mmd
    # Unsafe / reserved IDs must be mapped to safe internal IDs (N1, N2, N3)
    assert 'N1["' in mmd
    assert 'N2["' in mmd
    assert 'N3["' in mmd
    assert 'N2 -->|"motivated_by: better tile"| N3' in mmd
