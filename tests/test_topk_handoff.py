"""End-to-end regressions for the Ascend TopK case and portable handoff."""

import json
from pathlib import Path
import sys
from zipfile import ZipFile

from harness_tracer.cli import main
from harness_tracer.graph import build_dag
from harness_tracer.ingest import ingest_payload
from harness_tracer.runner import run_wrapped_command
from harness_tracer.store import TraceStore
from harness_tracer.usage import _build_attempt_windows, _match_attempt, sync_usage_to_store


def test_sweep_bundle_round_trip(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    store.init_trace("Sweep", primary_metric="latency_us")
    aid = store.add_attempt("Radix", capture_git=False)["attempt_id"]
    rows = [{"K": 32, "latency_us": 416.1}, {"K": 128, "latency_us": 1317.3}]
    path = tmp_path / "metrics.json"
    path.write_text(json.dumps(rows))
    _, result = run_wrapped_command(
        store, [sys.executable, "-c", "pass"], attempt_id=aid,
        metric_json=str(path), echo=False,
    )
    assert result["measurements"] == rows
    assert build_dag(store)["best_attempt_id"] is None
    archive = tmp_path / "handoff.zip"
    assert main(["--dir", str(base), "export", "--format", "bundle", "-o", str(archive)]) == 0
    dest = tmp_path / "received"
    with ZipFile(archive) as bundle:
        bundle.extractall(dest)
    received = TraceStore(base_dir=dest / ".agent-tracing", workspace_root=dest)
    assert build_dag(received) == build_dag(store)
    assert (received.trace_dir / "index.html").is_file()
    for artifact in result["artifacts"]:
        assert (received.artifacts_dir / artifact["snapshot"]).is_file()


def test_init_failure_and_bad_ingest_preserve_trace(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("B", trace_id="b")
    store.add_attempt("Existing", capture_git=False)
    store.init_trace("A", trace_id="a")
    try:
        store.init_trace("B", trace_id="b")
    except FileExistsError:
        pass
    else:
        raise AssertionError("expected duplicate trace failure")
    assert store.trace_id == "a"
    try:
        ingest_payload(store, {"results": [{"title": "invalid", "duration_s": "2ms"}]})
    except ValueError as error:
        assert "duration_s" in str(error)
    else:
        raise AssertionError("expected invalid duration failure")
    assert store.load_events() == []


def test_sparse_usage_windows_do_not_claim_idle_time(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Usage")
    for index in range(3):
        store.add_attempt(str(index), capture_git=False, ts=f"2026-01-01T00:00:0{index}Z")
    windows, _, end = _build_attempt_windows(store.load_events())
    assert _match_attempt(end + 1, windows) is None
    assert _match_attempt(end - 0.5, windows) is None
    transcript = tmp_path / "session.jsonl"
    transcript.write_text("")
    summary = sync_usage_to_store(store, source="claude", session_path=transcript)
    assert summary["warnings"]


def test_long_line_capture_handles_overlap_cut(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Boundary")
    script = (
        "import sys,time; data='a'*61433+'score=123456'+'z'*5000; "
        "sys.stdout.write(data[:65536]); sys.stdout.flush(); time.sleep(.1); "
        "sys.stdout.write(data[65536:65537]); sys.stdout.flush(); time.sleep(.1); print(data[65537:])"
    )
    _, result = run_wrapped_command(
        store, [sys.executable, "-c", script], metric_regex=[r"score=score=(\d+)"], echo=False,
    )
    assert result["metrics"] == {"score": 123456}
