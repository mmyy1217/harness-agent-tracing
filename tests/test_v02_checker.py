"""Tests for `harness-tracer check [--final] [--json]` and inline CLI stderr hints."""

import contextlib
import io
import json
from pathlib import Path

from harness_tracer.checker import check_trace
from harness_tracer.cli import main as cli_main
from harness_tracer.store import TraceStore


def _run_cli(argv):
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli_main(argv)
    return rc, out.getvalue(), err.getvalue()


def test_result_primary_metric_keeps_subsequent_improved_update_silent(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    assert _run_cli(["--dir", str(base), "init", "Silent OK", "--id", "sok", "--metric", "latency_us"])[0] == 0
    assert _run_cli(["--dir", str(base), "attempt", "Fast kernel", "--no-git"])[0] == 0
    rc_r, _, err_r = _run_cli(
        ["--dir", str(base), "result", "Bench", "--status", "improved", "--metric", "latency_us=416.1"]
    )
    assert rc_r == 0
    assert err_r == ""

    rc_u, out_u, err_u = _run_cli(
        ["--dir", str(base), "--json", "update", "A1", "--status", "improved", "--summary", "1.73x"]
    )
    assert rc_u == 0
    assert json.loads(out_u)["attempt_id"] == "A1"
    assert err_u == ""

    rep = check_trace(TraceStore(base_dir=base, trace_id="sok"), final=False)
    assert rep["ok"] is True


def test_inline_hint_for_missing_and_non_numeric_primary_metric_is_stderr_only_and_deduped(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    assert _run_cli(["--dir", str(base), "init", "Metric Check", "--id", "mc", "--metric", "latency_us"])[0] == 0
    assert _run_cli(["--dir", str(base), "attempt", "Candidate", "--no-git"])[0] == 0

    # Improved without primary_metric -> 1 line on stderr, clean JSON on stdout, exit 0, no '<...>'
    rc, out, err = _run_cli(
        ["--dir", str(base), "--json", "update", "A1", "--status", "improved", "--summary", "faster"]
    )
    assert rc == 0
    parsed = json.loads(out)
    assert parsed["attempt_id"] == "A1"
    err_lines = [ln for ln in err.splitlines() if ln.strip()]
    assert len(err_lines) == 1
    assert "[trace-hint]" in err_lines[0]
    assert "latency_us" in err_lines[0]
    assert "<" not in err_lines[0] and ">" not in err_lines[0]
    assert "latency_us=VALUE" in err_lines[0]

    # Repeating the update with the same missing metric does not spam stderr again.
    rc2, _, err2 = _run_cli(["--dir", str(base), "update", "A1", "--summary", "still faster"])
    assert rc2 == 0
    assert err2 == ""

    # Writing a non-numeric string value like '1317.3_2.16x' triggers non_numeric_primary_metric hint.
    rc3, _, err3 = _run_cli(
        ["--dir", str(base), "result", "Bad str metric", "--status", "improved", "--metric", "latency_us=1317.3_2.16x"]
    )
    assert rc3 == 0
    assert len([ln for ln in err3.splitlines() if ln.strip()]) == 1
    assert "非数值" in err3

    # Multi-shape measurements alone do not fabricate primary_metric.
    store = TraceStore(base_dir=base, trace_id="mc")
    store.add_attempt("Sweep only", attempt_id="A2", capture_git=False)
    store.add_result(
        "Sweep",
        status="improved",
        attempt_id="A2",
        measurements=[{"shape": "1024x4096x32", "latency_us": 416.1}],
    )
    store.update_attempt("A2", status="improved")
    rep = check_trace(store, final=False)
    rules_by_att = {(f["attempt_id"], f["rule"]) for f in rep["findings"]}
    assert ("A1", "non_numeric_primary_metric") in rules_by_att
    assert ("A2", "missing_primary_metric") in rules_by_att


def test_missing_pivot_reason_and_unverified_timing_cluster(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    assert _run_cli(["--dir", str(base), "init", "Pivot & Timing", "--id", "pt"])[0] == 0
    assert _run_cli(["--dir", str(base), "attempt", "Base", "--no-git"])[0] == 0
    rc2, _, err2 = _run_cli(["--dir", str(base), "attempt", "Pivot without reason", "--pivot", "A1", "--no-git"])
    assert rc2 == 0
    assert "pivoted_from" in err2
    assert "--reason" in err2

    rc3, _, err3 = _run_cli(["--dir", str(base), "attempt", "Third rapid", "--from", "A2", "--no-git"])
    assert rc3 == 0
    assert "缺少可核验的计时" in err3


def test_check_final_catches_running_open_phase_and_tracks_custom_render_freshness(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    assert _run_cli(["--dir", str(base), "init", "Final Check", "--id", "fc", "--metric", "latency_ms"])[0] == 0
    assert _run_cli(["--dir", str(base), "attempt", "Work in progress", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "phase", "start", "edit"])[0] == 0

    # Non-final `check` stays quiet on newly created running attempt & open phase.
    rc_live, out_live, _ = _run_cli(["--dir", str(base), "--json", "check"])
    assert rc_live == 0
    assert json.loads(out_live)["ok"] is True

    # `--final` flags running attempt, open phase, and missing render.
    rc_fin, out_fin, _ = _run_cli(["--dir", str(base), "--json", "check", "--final", "--strict"])
    assert rc_fin == 1
    fin_rep = json.loads(out_fin)
    rules = {f["rule"] for f in fin_rep["findings"]}
    assert {"attempt_still_running", "open_phase_unclosed", "render_missing"} <= rules
    render_f = next(f for f in fin_rep["findings"] if f["rule"] == "render_missing")
    assert render_f["suggested_command"] == "harness-tracer render"
    assert render_f["fix_template"] is None

    # Close phase, update status + metric, and render to a CUSTOM output path (-o).
    assert _run_cli(["--dir", str(base), "phase", "end"])[0] == 0
    assert _run_cli(["--dir", str(base), "update", "A1", "--status", "improved", "--metric", "latency_ms=0.4"])[0] == 0
    custom_html = tmp_path / "custom_out" / "viewer.html"
    assert _run_cli(["--dir", str(base), "render", "-o", str(custom_html)])[0] == 0

    rc_ok, out_ok, _ = _run_cli(["--dir", str(base), "--json", "check", "--final", "--strict"])
    assert rc_ok == 0
    assert json.loads(out_ok)["ok"] is True

    # Appending another event after render makes it stale.
    assert _run_cli(["--dir", str(base), "action", "analyze", "Late note"])[0] == 0
    rc_stale, out_stale, _ = _run_cli(["--dir", str(base), "--json", "check", "--final", "--strict"])
    assert rc_stale == 1
    stale_rules = {f["rule"] for f in json.loads(out_stale)["findings"]}
    assert "render_stale" in stale_rules


def test_link_with_reason_clears_missing_pivot_reason_and_result_improved_hints_missing_metric(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    assert _run_cli(["--dir", str(base), "init", "Fixable Pivot", "--id", "fp", "--metric", "latency_us"])[0] == 0
    assert _run_cli(["--dir", str(base), "attempt", "A1", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "attempt", "A2", "--pivot", "A1", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "check", "--strict"])[0] == 1

    # Following the suggested fix command clears the warning.
    assert _run_cli(["--dir", str(base), "link", "A1", "A2", "--type", "pivoted_from", "--reason", "new data"])[0] == 0
    assert _run_cli(["--dir", str(base), "check", "--strict"])[0] == 0

    # `result --status improved` without primary metric must emit inline hint on stderr.
    rc_r, _, err_r = _run_cli(["--dir", str(base), "result", "bench", "--status", "improved"])
    assert rc_r == 0
    assert "[trace-hint]" in err_r
    assert "latency_us" in err_r


def test_init_force_clears_stale_index_html_so_final_check_flags_unrendered(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    assert _run_cli(["--dir", str(base), "init", "First Run", "--id", "same-id"])[0] == 0
    assert _run_cli(["--dir", str(base), "attempt", "A1", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "update", "A1", "--status", "passed"])[0] == 0
    assert _run_cli(["--dir", str(base), "render"])[0] == 0
    assert _run_cli(["--dir", str(base), "check", "--final", "--strict"])[0] == 0

    # Overwrite with --force -> stale index.html must not pass check --final!
    assert _run_cli(["--dir", str(base), "init", "Second Run", "--id", "same-id", "--force"])[0] == 0
    rc_fin, out_fin, _ = _run_cli(["--dir", str(base), "--json", "check", "--final", "--strict"])
    assert rc_fin == 1
    assert "render_missing" in {f["rule"] for f in json.loads(out_fin)["findings"]}


def test_tightened_final_check_catches_missing_primary_acc_timing_spam_and_motivated_reason(tmp_path: Path):
    """Covers Item 5 tightened quality gates:
    - missing_primary_metric on measured/passed/regressed (suppressed only when explicitly tagged diagnostic)
    - perf_without_accuracy_event when other attempts use eval_accuracy
    - missing_timeline_spans on untimed finished attempts when timing is active (or >=2 untimed eval_perf attempts)
    - eval_perf_missing_metrics on >=3 empty-metric eval_perf results
    - missing_motivated_reason in --final / --quality
    """
    base = tmp_path / ".agent-tracing"
    assert _run_cli(["--dir", str(base), "init", "Tight Gates", "--id", "tg", "--metric", "decode_us"])[0] == 0

    # A1: measured with decode_us, NO eval_accuracy, NO timeline
    assert _run_cli(["--dir", str(base), "attempt", "Backfilled A1", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "update", "A1", "--status", "measured", "--metric", "decode_us=12800"])[0] == 0

    # A2: measured WITHOUT primary metric (decode_us missing!) + motivated_by A1 WITHOUT --reason
    assert _run_cli(["--dir", str(base), "attempt", "Missing primary A2", "--from", "A1", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "update", "A2", "--status", "measured"])[0] == 0

    # A3: complete verified timed baseline
    assert _run_cli(["--dir", str(base), "attempt", "Verified A3", "--from", "A1", "--reason", "real reason", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "result", "Acc", "--attempt", "A3", "--status", "passed", "--primitive", "eval_accuracy", "--duration", "0.5"])[0] == 0
    assert _run_cli(["--dir", str(base), "result", "Perf", "--attempt", "A3", "--status", "improved", "--evidence-quality", "exclusive", "--metric", "decode_us=12200", "--duration", "1.0"])[0] == 0

    # A4: unlabeled co-tenant only (passed, co_tenant_us without decode_us) + 4 empty-metric eval_perf results
    assert _run_cli(["--dir", str(base), "attempt", "Unlabeled diag + spam A4", "--from", "A3", "--reason", "try l2", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "result", "Acc", "--attempt", "A4", "--status", "passed", "--primitive", "eval_accuracy", "--duration", "0.4"])[0] == 0
    for i in range(4):
        assert _run_cli(["--dir", str(base), "result", f"Span {i}", "--attempt", "A4", "--status", "passed", "--primitive", "eval_perf", "--case", f"c{i}", "--duration", "0.2"])[0] == 0
    assert _run_cli(["--dir", str(base), "update", "A4", "--status", "passed", "--metric", "co_tenant_us=11900"])[0] == 0

    # A5: EXPLICITLY labeled --evidence-quality diagnostic -> MUST NOT trigger missing_primary_metric!
    assert _run_cli(["--dir", str(base), "attempt", "Explicit diag A5", "--from", "A3", "--reason", "explicit diag", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base), "result", "Acc", "--attempt", "A5", "--status", "passed", "--primitive", "eval_accuracy", "--duration", "0.4"])[0] == 0
    assert _run_cli(["--dir", str(base), "result", "Diag perf", "--attempt", "A5", "--status", "passed", "--primitive", "eval_perf", "--evidence-quality", "diagnostic", "--metric", "co_tenant_us=11800", "--duration", "0.5"])[0] == 0

    assert _run_cli(["--dir", str(base), "render"])[0] == 0
    store = TraceStore(base_dir=base, trace_id="tg", workspace_root=tmp_path)
    rep = check_trace(store, final=True)
    assert rep["ok"] is False
    pairs = {(f["attempt_id"], f["rule"]) for f in rep["findings"]}

    assert ("A1", "perf_without_accuracy_event") in pairs
    assert ("A1", "missing_timeline_spans") in pairs
    assert ("A2", "missing_primary_metric") in pairs
    assert ("A2", "missing_motivated_reason") in pairs
    assert ("A2", "missing_timeline_spans") in pairs
    assert ("A4", "missing_primary_metric") in pairs
    assert ("A4", "eval_perf_missing_metrics") in pairs

    # Properly completed A3 and explicitly labeled diagnostic A5 have ZERO missing_primary_metric warnings!
    assert ("A3", "missing_primary_metric") not in pairs
    assert ("A3", "perf_without_accuracy_event") not in pairs
    assert ("A5", "missing_primary_metric") not in pairs
    assert ("A5", "eval_perf_missing_metrics") not in pairs

    # Remediation templates must never hard-code `--status passed` for missing accuracy or nonexistent flags
    acc_finding = next(f for f in rep["findings"] if f["rule"] == "perf_without_accuracy_event")
    assert "--status passed" not in (acc_finding["fix_template"] or "")
    assert "harness-tracer run" in (acc_finding["fix_template"] or "")
    spam_finding = next(f for f in rep["findings"] if f["rule"] == "eval_perf_missing_metrics")
    assert "--measurements-json" not in (spam_finding["fix_template"] or "")
    assert "--metric-json" in (spam_finding["fix_template"] or "")

    # Verify best_unverified identifies metric-source diagnostic vs attempt-level diagnostic accurately
    base_eq = tmp_path / ".agent-tracing-eq"
    assert _run_cli(["--dir", str(base_eq), "init", "EQ Scope", "--id", "eqs", "--metric", "decode_us"])[0] == 0
    assert _run_cli(["--dir", str(base_eq), "attempt", "Baseline", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base_eq), "result", "Acc", "--attempt", "A1", "--status", "passed", "--primitive", "eval_accuracy", "--duration", "0.2"])[0] == 0
    assert _run_cli(["--dir", str(base_eq), "result", "Perf", "--attempt", "A1", "--status", "passed", "--evidence-quality", "exclusive", "--metric", "decode_us=12000", "--duration", "0.5"])[0] == 0
    assert _run_cli(["--dir", str(base_eq), "attempt", "Fast diag metric on exclusive attempt", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base_eq), "result", "Acc", "--attempt", "A2", "--status", "passed", "--primitive", "eval_accuracy", "--duration", "0.2"])[0] == 0
    assert _run_cli(["--dir", str(base_eq), "result", "Diag perf", "--attempt", "A2", "--status", "improved", "--evidence-quality", "diagnostic", "--metric", "decode_us=10000", "--duration", "0.5"])[0] == 0
    assert _run_cli(["--dir", str(base_eq), "update", "A2", "--evidence-quality", "exclusive"])[0] == 0
    assert _run_cli(["--dir", str(base_eq), "render"])[0] == 0
    rep_eq = check_trace(TraceStore(base_dir=base_eq, trace_id="eqs", workspace_root=tmp_path), final=True)
    bu = next(f for f in rep_eq["findings"] if f["rule"] == "best_unverified")
    assert "diagnostic" in bu["message"] and "exclusive" not in bu["message"]
    assert "--status STATUS" in (bu["fix_template"] or "")
    assert "--status improved" not in (bu["fix_template"] or "")
    assert "update A2 --evidence-quality exclusive" not in (bu["fix_template"] or "")

    # Also verify result-only diagnostic (without attempt_updated override) does NOT claim attempt-level override
    base_eq2 = tmp_path / ".agent-tracing-eq2"
    assert _run_cli(["--dir", str(base_eq2), "init", "EQ Fallback"])[0] == 0
    assert _run_cli(["--dir", str(base_eq2), "attempt", "Baseline", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base_eq2), "result", "Acc", "--attempt", "A1", "--status", "passed", "--primitive", "eval_accuracy", "--duration", "0.2"])[0] == 0
    assert _run_cli(["--dir", str(base_eq2), "result", "Perf", "--attempt", "A1", "--status", "passed", "--metric", "time_ms=10.0", "--duration", "0.5"])[0] == 0
    assert _run_cli(["--dir", str(base_eq2), "attempt", "Failed latency_ms + diag time_ms", "--no-git"])[0] == 0
    assert _run_cli(["--dir", str(base_eq2), "result", "Acc", "--attempt", "A2", "--status", "passed", "--primitive", "eval_accuracy", "--duration", "0.2"])[0] == 0
    assert _run_cli(["--dir", str(base_eq2), "result", "Failed lat", "--attempt", "A2", "--status", "failed", "--metric", "latency_ms=1.0", "--duration", "0.1"])[0] == 0
    assert _run_cli(["--dir", str(base_eq2), "result", "Diag time", "--attempt", "A2", "--status", "passed", "--evidence-quality", "diagnostic", "--metric", "time_ms=5.0", "--duration", "0.5"])[0] == 0
    assert _run_cli(["--dir", str(base_eq2), "update", "A2", "--status", "passed"])[0] == 0
    assert _run_cli(["--dir", str(base_eq2), "render"])[0] == 0
    rep_eq2 = check_trace(TraceStore(base_dir=base_eq2, trace_id=None, workspace_root=tmp_path), final=True)
    bu2 = next(f for f in rep_eq2["findings"] if f["rule"] == "best_unverified")
    assert "time_ms" in bu2["message"]
    assert "update A2 --evidence-quality exclusive" not in (bu2["fix_template"] or "")

    # Also verify trace-level missing_timeline_spans when NO attempt has timing but >=2 have eval_perf
    base2 = tmp_path / ".agent-tracing-untimed"
    assert _run_cli(["--dir", str(base2), "init", "All Untimed", "--id", "au", "--metric", "decode_us"])[0] == 0
    for idx in (1, 2):
        assert _run_cli(["--dir", str(base2), "attempt", f"Untimed {idx}", "--no-git"])[0] == 0
        assert _run_cli(["--dir", str(base2), "result", "Perf", "--attempt", f"A{idx}", "--status", "passed", "--metric", f"decode_us={12000 - idx * 100}"])[0] == 0
    assert _run_cli(["--dir", str(base2), "render"])[0] == 0
    rep2 = check_trace(TraceStore(base_dir=base2, trace_id="au", workspace_root=tmp_path), final=True)
    assert "missing_timeline_spans" in {f["rule"] for f in rep2["findings"]}
