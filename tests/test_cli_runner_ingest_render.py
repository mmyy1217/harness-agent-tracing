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


def test_ingest_spans_batch_clock_calibration_reference_isolation_and_ui_folding(tmp_path: Path):
    """End-to-end test for `harness-tracer ingest-spans`:
    - multi-attempt interleaved JSONL spans with real clock.json ({before, after, remote}) calibration
    - unknown attempts (e.g., 'native') skipped by default with summary counts, rejected under --strict
    - idempotent re-ingestion produces 0 duplicate events
    - --reference-attempts tags baseline control reruns without overwriting baseline metrics/status/counts
    - high-frequency (>=4) per-case spans fold into a synthesized case table in rendered HTML (passes node --check)
    """
    import json
    import re
    import shutil
    import subprocess
    import pytest

    base = tmp_path / ".agent-tracing"
    assert cli_main(["--dir", str(base), "init", "Sweep Trace", "--id", "sweep", "--metric", "decode_us"]) == 0
    assert cli_main(["--dir", str(base), "attempt", "Baseline A1", "--no-git"]) == 0
    assert cli_main(["--dir", str(base), "result", "Acc", "--attempt", "A1", "--status", "passed", "--primitive", "eval_accuracy"]) == 0
    assert cli_main(["--dir", str(base), "result", "Exclusive perf", "--attempt", "A1", "--status", "improved", "--evidence-quality", "exclusive", "--metric", "decode_us=12200"]) == 0
    assert cli_main(["--dir", str(base), "attempt", "Candidate A2", "--no-git"]) == 0

    clock_file = tmp_path / "clock.json"
    clock_file.write_text(json.dumps({"before": 1052.0, "after": 1054.0, "remote": 1000.0}), encoding="utf-8")
    # Offset = (1052 + 1054)/2 - 1000 = +53.0s

    spans_file = tmp_path / "spans.jsonl"
    records = [
        {"version": "native", "phase": "eval_accuracy", "case": "distinct/gate_up", "start": "2026-11-27T07:00:00+00:00", "end": "2026-11-27T07:00:00.500000+00:00", "status": "passed"},
        {"version": "A1", "phase": "compile", "case": "gate_up", "start": "2026-11-27T07:00:01+00:00", "end": "2026-11-27T07:00:05+00:00", "status": "passed"},
        {"version": "A1", "phase": "eval_perf", "case": "distinct/gate_up", "start": "2026-11-27T07:00:06+00:00", "end": "2026-11-27T07:00:07+00:00", "status": "failed", "metrics": {"decode_us": 99999}, "error": "transient co-tenant noise"},
        {"version": "A2", "phase": "compile", "case": "gate_up", "start": "2026-11-27T07:00:08+00:00", "end": "2026-11-27T07:00:12+00:00", "status": "passed"},
        {"version": "A2", "phase": "eval_accuracy", "case": "distinct/gate_up", "start": "2026-11-27T07:00:13+00:00", "end": "2026-11-27T07:00:13.200000+00:00", "status": "passed"},
    ]
    # Add 6 per-case eval_perf spans for A2 to trigger UI batch folding (>=4 consecutive)
    for idx, cname in enumerate(["distinct/gate_up", "distinct/down", "mixed/gate_up", "mixed/down", "shared/gate_up", "shared/down"]):
        records.append(
            {
                "version": "A2",
                "phase": "eval_perf",
                "case": cname,
                "start": f"2026-11-27T07:00:{20 + idx * 2:02d}+00:00",
                "end": f"2026-11-27T07:00:{21 + idx * 2:02d}+00:00",
                "status": "passed",
                "metrics": {"co_tenant_us": 1000.0 + idx * 50.0},
            }
        )
    spans_file.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

    # First ingest: A1 tagged as reference rerun, 'native' skipped cleanly, diagnostic applied only to eval_perf
    rc = cli_main([
        "--dir", str(base), "--trace", "sweep",
        "ingest-spans", str(spans_file),
        "--clock-file", str(clock_file),
        "--reference-attempts", "A1",
        "--perf-evidence-quality", "diagnostic",
        "--target", "A5-BLUE/run.py",
    ])
    assert rc == 0

    store = TraceStore(base_dir=base, trace_id="sweep", workspace_root=tmp_path)
    events_after_first = store.load_events()

    # Second identical ingest MUST be 100% idempotent (0 new events)
    rc2 = cli_main([
        "--dir", str(base), "--trace", "sweep",
        "ingest-spans", str(spans_file),
        "--clock-file", str(clock_file),
        "--reference-attempts", "A1",
        "--perf-evidence-quality", "diagnostic",
        "--target", "A5-BLUE/run.py",
    ])
    assert rc2 == 0
    assert len(store.load_events()) == len(events_after_first)

    # Strict mode rejects unknown attempt 'native'
    rc_strict = cli_main([
        "--dir", str(base), "--trace", "sweep",
        "ingest-spans", str(spans_file),
        "--strict",
    ])
    assert rc_strict != 0

    dag = build_dag(store)
    by_id = {a["id"]: a for a in dag["attempts"]}

    # A1 baseline verdict, exclusive metric, and primary counts MUST NOT be corrupted by reference reruns!
    a1 = by_id["A1"]
    assert a1["status"] == "improved"
    assert a1["metrics"]["decode_us"] == 12200
    assert a1["evidence_quality"] == "exclusive"
    assert a1["stats"]["compile_count"] == 0
    assert a1["stats"]["reference_count"] == 2
    assert dag["best_verified_attempt_id"] == "A1"

    # A2 received calibrated timestamps (+53.0s), verified accuracy (not downgraded by --perf-evidence-quality), and diagnostic perf
    a2 = by_id["A2"]
    assert a2["stats"]["compile_count"] == 1
    assert a2["accuracy_status"] == "passed"
    assert a2["stats"]["accuracy_verified"] is True
    assert a2["evidence_quality"] == "diagnostic"
    compile_item = next(it for it in a2["items"] if it["primitive"] == "compile")
    assert compile_item["started_at"] == "2026-11-27T07:01:01+00:00"
    assert compile_item["ended_at"] == "2026-11-27T07:01:05+00:00"
    assert compile_item["duration_s"] == 4.0
    assert compile_item["case"] == "gate_up"
    assert compile_item["target"] == "A5-BLUE/run.py"

    # Rendered HTML includes batch span folding & passes JS syntax check
    html = render_html(dag)
    assert "renderBatchSpanGroup" in html
    assert "批量执行汇总" in html
    assert "对照复测" in html
    if shutil.which("node"):
        m = re.search(r"<script>(.*)</script>", html, re.DOTALL)
        assert m is not None
        js_file = tmp_path / "check_item4.js"
        js_file.write_text(m.group(1), encoding="utf-8")
        proc = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr

    # Verify direct clock offset & invalid timestamp order rejection
    from harness_tracer.ingest import ingest_spans
    bad_spans = tmp_path / "bad.jsonl"
    bad_spans.write_text(
        json.dumps({"version": "A2", "phase": "compile", "start": "2026-11-27T07:00:10+00:00", "end": "2026-11-27T07:00:05+00:00"}) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="precedes started_at"):
        ingest_spans(store, [bad_spans])

    # Regression checks for Item 4 review findings:
    # 1) Failed eval_accuracy on case A MUST NOT be cleared by passing eval_accuracy on case B
    #    (but retrying case A and passing DOES clear it!)
    # 2) Distinct executions differing only by `ts` or `iteration` are NOT deduplicated
    # 3) Missing `status` on a span defaults to 'unknown' (NEVER manufactured as 'passed')
    # 4) Duration-only span without timestamps sets ts_unknown=True and keeps timeline unanchored to import time
    base_reg = tmp_path / ".agent-tracing-reg4"
    assert cli_main(["--dir", str(base_reg), "init", "Reg4", "--id", "reg4", "--metric", "decode_us"]) == 0
    assert cli_main(["--dir", str(base_reg), "attempt", "Baseline", "--no-git"]) == 0
    assert cli_main(["--dir", str(base_reg), "result", "Acc", "--attempt", "A1", "--status", "passed", "--primitive", "eval_accuracy"]) == 0
    assert cli_main(["--dir", str(base_reg), "result", "Perf", "--attempt", "A1", "--status", "passed", "--metric", "decode_us=12000"]) == 0
    assert cli_main(["--dir", str(base_reg), "attempt", "Case A fail then B pass", "--no-git"]) == 0
    assert cli_main(["--dir", str(base_reg), "attempt", "Missing status + duration-only + multi-ts", "--no-git"]) == 0

    reg_spans = tmp_path / "reg_spans.jsonl"
    reg_records = [
        {"version": "A2", "phase": "eval_accuracy", "case": "case_a", "status": "failed", "ts": "2026-11-27T07:00:01+00:00"},
        {"version": "A2", "phase": "eval_accuracy", "case": "case_b", "status": "passed", "ts": "2026-11-27T07:00:02+00:00"},
        {"version": "A2", "phase": "eval_perf", "case": "case_b", "status": "improved", "metrics": {"decode_us": 9000}, "ts": "2026-11-27T07:00:03+00:00"},
        # Missing status with error -> MUST become 'unknown', NOT 'passed'
        {"version": "A3", "phase": "eval_accuracy", "case": "case_x", "error": "oom", "ts": "2026-11-27T07:00:04+00:00"},
        # Two separate runs distinguished only by `ts` (no start/end)
        {"version": "A3", "phase": "eval_perf", "case": "case_x", "status": "passed", "metrics": {"decode_us": 8000}, "ts": "2026-11-27T07:00:05+00:00"},
        {"version": "A3", "phase": "eval_perf", "case": "case_x", "status": "passed", "metrics": {"decode_us": 8000}, "ts": "2026-11-27T07:00:09+00:00"},
        # Duration-only historical span with no ts/start/end -> ts_unknown=True
        {"version": "A3", "phase": "compile", "case": "gate_up", "status": "passed", "duration_s": 4.25},
    ]
    reg_spans.write_text("\n".join(json.dumps(r) for r in reg_records) + "\n", encoding="utf-8")

    reg_store = TraceStore(base_dir=base_reg, trace_id="reg4", workspace_root=tmp_path)
    res_reg = ingest_spans(reg_store, [reg_spans])
    assert res_reg["ingested"] == 7
    assert res_reg["skipped_duplicates"] == 0

    dag_reg = build_dag(reg_store)
    by_reg = {a["id"]: a for a in dag_reg["attempts"]}

    # A2's case_a failure MUST survive case_b's pass; A1 stays best_verified_attempt_id
    assert by_reg["A2"]["status"] == "failed"
    assert by_reg["A2"]["accuracy_status"] == "failed"
    assert dag_reg["best_verified_attempt_id"] == "A1"

    # A3 missing-status eval_accuracy is 'unknown' -> unverified & inconclusive; cannot win best_verified!
    assert by_reg["A3"]["accuracy_status"] == "unverified"
    assert by_reg["A3"]["verification_summary"]["accuracy_state"] == "inconclusive"
    assert sum(1 for it in by_reg["A3"]["items"] if it["primitive"] == "eval_perf") == 2
    comp_it = next(it for it in by_reg["A3"]["items"] if it["primitive"] == "compile")
    assert comp_it.get("ts_unknown") is True
    comp_span = next(sp for sp in by_reg["A3"]["timeline"] if sp["phase"] == "compile")
    assert comp_span["duration_s"] == 4.25
    assert comp_span["started_at"] is None and comp_span["ended_at"] is None

    # Retrying case_a on A2 and passing DOES clear A2's failure
    retry_spans = tmp_path / "retry.jsonl"
    retry_spans.write_text(
        json.dumps({"version": "A2", "phase": "eval_accuracy", "case": "case_a", "status": "passed", "ts": "2026-11-27T07:01:00+00:00"}) + "\n",
        encoding="utf-8",
    )
    ingest_spans(reg_store, [retry_spans])
    dag_reg2 = build_dag(reg_store)
    by_reg2 = {a["id"]: a for a in dag_reg2["attempts"]}
    assert by_reg2["A2"]["accuracy_status"] == "passed"
    assert by_reg2["A2"]["status"] == "improved"
    assert dag_reg2["best_verified_attempt_id"] == "A2"

    # Regression checks for round-2 findings:
    # 1) Invalid block_id (non-string) / iteration (non-int) rejected atomically before commit
    bad_blk = tmp_path / "bad_block.jsonl"
    bad_blk.write_text(json.dumps({"version": "A2", "phase": "compile", "status": "passed", "block_id": ["B1"]}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="block_id"):
        ingest_spans(reg_store, [bad_blk])
    bad_iter = tmp_path / "bad_iter.jsonl"
    bad_iter.write_text(json.dumps({"version": "A2", "phase": "compile", "status": "passed", "iteration": "one"}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="iteration"):
        ingest_spans(reg_store, [bad_iter])

    # 2) Different artifacts on otherwise identical spans produce distinct event_ids (not dropped)
    # 3) start + duration_s without end derives ended_at = start + duration_s
    # 4) Case A wait_device timeout is NOT suppressed by Case B eval_perf pass
    # 5) Accuracy summary links to the case that caused timeout (not later passing case B)
    art1 = tmp_path / "log1.txt"
    art2 = tmp_path / "log2.txt"
    art1.write_text("run1", encoding="utf-8")
    art2.write_text("run2", encoding="utf-8")
    assert cli_main(["--dir", str(base_reg), "--trace", "reg4", "attempt", "R2 checks", "--no-git"]) == 0
    r2_spans = tmp_path / "r2_spans.jsonl"
    r2_records = [
        {"version": "A4", "phase": "compile", "case": "c1", "status": "passed", "start": "2026-11-27T08:00:00+00:00", "duration_s": 5.0, "artifacts": [str(art1)]},
        {"version": "A4", "phase": "compile", "case": "c1", "status": "passed", "start": "2026-11-27T08:00:00+00:00", "duration_s": 5.0, "artifacts": [str(art2)]},
        {"version": "A4", "phase": "wait_device", "case": "case_a", "status": "timeout", "start": "2026-11-27T08:00:10+00:00", "duration_s": 30.0},
        {"version": "A4", "phase": "eval_perf", "case": "case_b", "status": "passed", "start": "2026-11-27T08:00:45+00:00", "duration_s": 2.0},
        {"version": "A4", "phase": "eval_accuracy", "case": "case_a", "title": "Acc timeout on case_a", "status": "timeout", "ts": "2026-11-27T08:00:50+00:00"},
        {"version": "A4", "phase": "eval_accuracy", "case": "case_b", "title": "Acc pass on case_b", "status": "passed", "ts": "2026-11-27T08:00:51+00:00"},
    ]
    r2_spans.write_text("\n".join(json.dumps(r) for r in r2_records) + "\n", encoding="utf-8")
    res_r2 = ingest_spans(reg_store, [r2_spans])
    assert res_r2["ingested"] == 6
    dag_r2 = build_dag(reg_store)
    a4 = next(a for a in dag_r2["attempts"] if a["id"] == "A4")
    # Both artifact-distinguished compiles persisted & ended_at derived from start + 5s
    comp_items = [it for it in a4["items"] if it["primitive"] == "compile"]
    assert len(comp_items) == 2
    assert comp_items[0]["ended_at"] == "2026-11-27T08:00:05+00:00"
    # Case A wait_device timeout + Case A acc timeout NOT cleared by Case B!
    assert a4["status"] == "timeout"
    assert a4["accuracy_summary"]["title"] == "Acc timeout on case_a"
    assert a4["accuracy_summary"]["raw_status"] == "timeout"

    # Regression checks for round-3 findings:
    # 1) Historical out-of-order import (10:00 fail imported AFTER 10:05 pass) MUST NOT override the newer 10:05 pass!
    # 2) Replaying the exact same span file after referenced artifact content changes MUST stay idempotent (0 duplicates)
    # 3) Case A unknown + Case B passed -> accuracy_summary links to Case A with raw_status='unknown'
    # 4) Case A eval_perf failed + Case B eval_perf timeout -> perf_state == 'failed' (matching attempt status)
    assert cli_main(["--dir", str(base_reg), "--trace", "reg4", "attempt", "Out-of-order + mixed verdicts", "--no-git"]) == 0
    assert cli_main(["--dir", str(base_reg), "--trace", "reg4", "attempt", "Mixed unknown acc + fail/timeout perf", "--no-git"]) == 0
    mutable_log = tmp_path / "mutable.log"
    mutable_log.write_text("v1", encoding="utf-8")
    newer_span = tmp_path / "newer.jsonl"
    newer_span.write_text(
        json.dumps({"version": "A5", "phase": "eval_accuracy", "case": "c1", "status": "passed", "start": "2026-11-27T10:05:00+00:00", "end": "2026-11-27T10:05:01+00:00", "artifacts": [str(mutable_log)]}) + "\n",
        encoding="utf-8",
    )
    assert ingest_spans(reg_store, [newer_span])["ingested"] == 1
    # Mutate external log file content and replay newer_span -> MUST be deduplicated (0 ingested)
    mutable_log.write_text("v2-changed-content", encoding="utf-8")
    replay_res = ingest_spans(reg_store, [newer_span])
    assert replay_res["ingested"] == 0 and replay_res["skipped_duplicates"] == 1
    # Import older 10:00 failure AFTER 10:05 pass -> MUST NOT flip A5 back to failed!
    older_span = tmp_path / "older.jsonl"
    older_span.write_text(
        json.dumps({"version": "A5", "phase": "eval_accuracy", "case": "c1", "status": "failed", "start": "2026-11-27T10:00:00+00:00", "end": "2026-11-27T10:00:01+00:00"}) + "\n",
        encoding="utf-8",
    )
    assert ingest_spans(reg_store, [older_span])["ingested"] == 1

    mixed_span = tmp_path / "mixed.jsonl"
    mixed_records = [
        {"version": "A6", "phase": "eval_accuracy", "case": "case_a", "title": "Acc unknown A", "ts": "2026-11-27T10:10:00+00:00"},
        {"version": "A6", "phase": "eval_accuracy", "case": "case_b", "title": "Acc pass B", "status": "passed", "ts": "2026-11-27T10:10:01+00:00"},
        {"version": "A6", "phase": "eval_perf", "case": "case_a", "status": "failed", "ts": "2026-11-27T10:10:02+00:00"},
        {"version": "A6", "phase": "eval_perf", "case": "case_b", "status": "timeout", "ts": "2026-11-27T10:10:03+00:00"},
    ]
    mixed_span.write_text("\n".join(json.dumps(r) for r in mixed_records) + "\n", encoding="utf-8")
    assert ingest_spans(reg_store, [mixed_span])["ingested"] == 4

    dag_r3 = build_dag(reg_store)
    by_r3 = {a["id"]: a for a in dag_r3["attempts"]}
    assert by_r3["A5"]["status"] == "passed"
    assert by_r3["A5"]["accuracy_status"] == "passed"
    assert by_r3["A6"]["accuracy_status"] == "unverified"
    assert by_r3["A6"]["accuracy_summary"]["title"] == "Acc unknown A"
    assert by_r3["A6"]["accuracy_summary"]["raw_status"] == "unknown"
    assert by_r3["A6"]["status"] == "failed"
    assert by_r3["A6"]["verification_summary"]["perf_state"] == "failed"

    # Regression checks for round-4 findings:
    # 1) Newer exclusive metric (10:05, decode_us=9500) MUST NOT be overwritten by older diagnostic span (10:00, decode_us=15000)
    # 2) Two identical untimed observations in one span file are BOTH imported on first pass and BOTH deduplicated on replay
    assert cli_main(["--dir", str(base_reg), "--trace", "reg4", "attempt", "Metric chronological order + repeated untimed", "--no-git"]) == 0
    r4_spans = tmp_path / "r4_spans.jsonl"
    r4_records = [
        {"version": "A7", "phase": "eval_accuracy", "case": "c1", "status": "passed", "start": "2026-11-27T10:05:00+00:00", "end": "2026-11-27T10:05:01+00:00"},
        {"version": "A7", "phase": "eval_perf", "case": "c1", "status": "improved", "evidence_quality": "exclusive", "metrics": {"decode_us": 9500}, "start": "2026-11-27T10:05:02+00:00", "end": "2026-11-27T10:05:03+00:00"},
        {"version": "A7", "phase": "eval_perf", "case": "c1", "status": "passed", "evidence_quality": "diagnostic", "metrics": {"decode_us": 15000}, "start": "2026-11-27T10:00:02+00:00", "end": "2026-11-27T10:00:03+00:00"},
        {"version": "A7", "phase": "compile", "case": "gate_up", "status": "passed", "duration_s": 3.0},
        {"version": "A7", "phase": "compile", "case": "gate_up", "status": "passed", "duration_s": 3.0},
    ]
    r4_spans.write_text("\n".join(json.dumps(r) for r in r4_records) + "\n", encoding="utf-8")
    res_r4_first = ingest_spans(reg_store, [r4_spans])
    assert res_r4_first["ingested"] == 5 and res_r4_first["skipped_duplicates"] == 0
    res_r4_replay = ingest_spans(reg_store, [r4_spans])
    assert res_r4_replay["ingested"] == 0 and res_r4_replay["skipped_duplicates"] == 5
    dag_r4 = build_dag(reg_store)
    a7 = next(a for a in dag_r4["attempts"] if a["id"] == "A7")
    assert a7["metrics"]["decode_us"] == 9500
    assert a7["evidence_quality"] == "exclusive"
    assert a7["stats"]["compile_count"] == 2
