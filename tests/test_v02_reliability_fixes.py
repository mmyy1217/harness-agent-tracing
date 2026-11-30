"""Regression tests for reliability & data-integrity fixes from Codex review."""

import json
from pathlib import Path
import sys
import threading

from harness_tracer.cli import _run_doctor, main as cli_main
from harness_tracer.ingest import ingest_payload
from harness_tracer.runner import MAX_CAPTURED_LOG_CHARS, run_wrapped_command
from harness_tracer.store import TraceStore


def test_batch_is_thread_bound_and_other_thread_writes_survive_rollback(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Thread Batch Isolation", trace_id="tbi")

    batch_entered = threading.Event()
    release_batch = threading.Event()
    other_result = {}

    def thread_a():
        try:
            with store.batch():
                store.add_attempt("Uncommitted A1", capture_git=False)
                batch_entered.set()
                release_batch.wait(timeout=5.0)
                raise RuntimeError("abort batch A")
        except RuntimeError:
            pass

    def thread_b():
        assert batch_entered.wait(timeout=5.0)
        ev = store.add_action("analyze", "Committed from thread B")
        other_result["item_id"] = ev["item_id"]

    ta = threading.Thread(target=thread_a)
    tb = threading.Thread(target=thread_b)
    ta.start()
    tb.start()

    # Give thread B a moment to block on the lock, then fail & roll back thread A's batch.
    assert batch_entered.wait(timeout=5.0)
    threading.Event().wait(0.05)
    release_batch.set()

    ta.join(timeout=5.0)
    tb.join(timeout=5.0)

    assert other_result.get("item_id") == "ACT1"
    events = store.load_events()
    assert len(events) == 1
    assert events[0]["type"] == "action_recorded"
    assert events[0]["title"] == "Committed from thread B"


def test_replaying_attempt_with_same_event_id_does_not_close_other_phase_or_duplicate_update(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Idempotent Replay", trace_id="idem")

    payload_a1 = {
        "schema": "agent-tracing/ingest@1",
        "attempts": [
            {
                "id": "A1",
                "event_id": "att-a1-fixed",
                "title": "First attempt",
                "status": "passed",
                "summary": "initial",
            }
        ],
    }
    ingest_payload(store, payload_a1)
    store.add_attempt("Second attempt", attempt_id="A2", capture_git=False)
    store.start_phase("edit", attempt_id="A2")
    events_before = store.load_events()
    count_before = len(events_before)

    # Replay A1 with the exact same event_id via ingest AND directly via add_attempt.
    ingest_payload(store, payload_a1)
    store.add_attempt("First attempt", attempt_id="A1", capture_git=False, event_id="att-a1-fixed")

    events_after = store.load_events()
    assert len(events_after) == count_before
    assert not any(e["type"] == "phase_ended" for e in events_after)
    assert sum(1 for e in events_after if e["type"] == "attempt_updated" and e["attempt_id"] == "A1") == 1


def test_optional_default_metric_json_ignores_preexisting_file_even_within_50ms(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    store.init_trace("Stale Metric JSON", trace_id="stale-mj")
    store.add_attempt("A1", capture_git=False)

    mj = tmp_path / "metrics.json"
    mj.write_text(json.dumps({"latency_ms": 7.0}), encoding="utf-8")

    # Command does NOT touch metrics.json, even immediately (<50ms) after creation.
    rc, ev = run_wrapped_command(
        store,
        [sys.executable, "-c", "pass"],
        attempt_id="A1",
        metric_json=str(mj),
        metric_json_optional=True,
        echo=False,
    )
    assert rc == 0
    assert ev["metrics"] == {}

    # Explicit (non-optional) --metric-json still reads pre-existing files.
    rc2, ev2 = run_wrapped_command(
        store,
        [sys.executable, "-c", "pass"],
        attempt_id="A1",
        metric_json=str(mj),
        metric_json_optional=False,
        echo=False,
    )
    assert rc2 == 0
    assert ev2["metrics"] == {"latency_ms": 7.0}

    # Optional default_metric_json DOES read when the command modifies the file.
    rc3, ev3 = run_wrapped_command(
        store,
        [sys.executable, "-c", f"import json, pathlib; pathlib.Path({str(mj)!r}).write_text(json.dumps({{'latency_ms': 2.5}}))"],
        attempt_id="A1",
        metric_json=str(mj),
        metric_json_optional=True,
        echo=False,
    )
    assert rc3 == 0
    assert ev3["metrics"] == {"latency_ms": 2.5}


def test_metrics_after_log_truncation_boundary_are_still_extracted(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Long Log Metrics", trace_id="long-log")
    store.add_attempt("A1", capture_git=False)

    script = (
        f"import sys; "
        f"sys.stdout.write(('a' * 1000 + '\\n') * {(MAX_CAPTURED_LOG_CHARS // 1000) + 50}); "
        f"sys.stdout.write('score=123\\n'); "
        f"sys.stdout.flush()"
    )
    rc, ev = run_wrapped_command(
        store,
        [sys.executable, "-c", script],
        attempt_id="A1",
        metric_regex=[r"score=score=(\d+)"],
        echo=False,
    )
    assert rc == 0
    assert ev["metrics"] == {"score": 123}


def test_invalid_metric_regex_fails_before_executing_command(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Bad Regex", trace_id="bad-rx")
    store.add_attempt("A1", capture_git=False)

    marker = tmp_path / "should_not_exist.txt"
    try:
        run_wrapped_command(
            store,
            [sys.executable, "-c", f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')"],
            attempt_id="A1",
            metric_regex=["x=["],
            echo=False,
        )
        assert False, "Expected ValueError on invalid regex"
    except ValueError as exc:
        assert "Invalid metric regex" in str(exc)

    assert not marker.exists()
    assert not any(e["type"] == "result_recorded" for e in store.load_events())


def test_doctor_detects_missing_required_fields_and_repair_allows_append(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    store.init_trace("Doctor Schema", trace_id="doc-schema")
    store.add_attempt("A1", capture_git=False)

    # Append a syntactically valid JSON object that lacks required fields (seq, type, event_id, ts).
    with store.events_path.open("a", encoding="utf-8") as f:
        f.write("{}\n")

    rc, report = _run_doctor(store, repair=False)
    assert rc == 1
    assert report["trace"]["status"] == "corrupt"
    assert len(report["trace"]["invalid_lines"]) == 1
    assert report["trace"]["invalid_lines"][0]["line"] == 2

    rc_rep, rep = _run_doctor(store, repair=True)
    assert rc_rep == 0
    assert rep["trace"]["status"] == "repaired"
    assert rep["trace"]["dropped_lines"] == 1

    # After doctor reports healthy/repaired, appending must succeed cleanly.
    ev = store.add_action("analyze", "Post-repair append", attempt_id="A1")
    assert ev["seq"] == 2
    assert ev["item_id"] == "ACT1"
    rc_ok, ok_rep = _run_doctor(store, repair=False)
    assert rc_ok == 0
    assert ok_rep["trace"]["status"] == "ok"


def test_batch_commit_stays_pinned_to_original_trace_despite_concurrent_set_current(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    s_init = TraceStore(base_dir=base, workspace_root=tmp_path)
    s_init.init_trace("Trace A", trace_id="trace-a")
    s_init.init_trace("Trace B", trace_id="trace-b")

    store = TraceStore(base_dir=base, trace_id="trace-a", workspace_root=tmp_path)
    entered = threading.Event()
    proceed = threading.Event()

    def thread_batch():
        with store.batch():
            store.add_action("analyze", "Belongs to A")
            entered.set()
            proceed.wait(timeout=5.0)

    def thread_switch():
        assert entered.wait(timeout=5.0)
        store.set_current("trace-b")

    t1 = threading.Thread(target=thread_batch)
    t2 = threading.Thread(target=thread_switch)
    t1.start()
    t2.start()
    assert entered.wait(timeout=5.0)
    threading.Event().wait(0.05)
    proceed.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    a_events = TraceStore(base_dir=base, trace_id="trace-a", workspace_root=tmp_path).load_events()
    b_events = TraceStore(base_dir=base, trace_id="trace-b", workspace_root=tmp_path).load_events()
    assert len(a_events) == 1
    assert a_events[0]["title"] == "Belongs to A"
    assert len(b_events) == 0


def test_legacy_ingested_attempt_replay_does_not_overwrite_newer_status(tmp_path: Path):
    from harness_tracer.graph import build_dag

    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Legacy Replay", trace_id="legacy-rep")

    # Simulate an older trace where attempt_created had event_id='legacy-a1' and
    # attempt_updated had a random event_id (NOT 'legacy-a1::update').
    store.add_attempt("Legacy A1", attempt_id="A1", capture_git=False, event_id="legacy-a1")
    store.update_attempt("A1", status="running")
    store.update_attempt("A1", status="passed", summary="newer passed state")

    # Now replay the original ingest payload (which had status='running').
    ingest_payload(
        store,
        {
            "schema": "agent-tracing/ingest@1",
            "attempts": [
                {
                    "id": "A1",
                    "event_id": "legacy-a1",
                    "title": "Legacy A1",
                    "status": "running",
                }
            ],
        },
    )
    dag = build_dag(store)
    assert dag["attempts"][0]["status"] == "passed"
    assert dag["attempts"][0]["summary"] == "newer passed state"


def test_metric_straddling_truncation_boundary_extracts_exact_full_value(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Boundary Metric", trace_id="bnd-metric")
    store.add_attempt("A1", capture_git=False)

    # 999,992 'a' chars + "score=123456\n" -> prefix in stdout_text gets truncated to "score=12".
    prefix_len = MAX_CAPTURED_LOG_CHARS - 8
    script = (
        f"import sys; "
        f"sys.stdout.write('a' * {prefix_len}); "
        f"sys.stdout.write('score=123456\\n'); "
        f"sys.stdout.flush()"
    )
    rc, ev = run_wrapped_command(
        store,
        [sys.executable, "-c", script],
        attempt_id="A1",
        metric_regex=[r"score=score=(\d+)"],
        echo=False,
    )
    assert rc == 0
    assert ev["metrics"] == {"score": 123456}


def test_low_frequency_progress_echoes_immediately_without_waiting_for_eof(tmp_path: Path):
    import io
    import time
    from unittest import mock

    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Live Echo", trace_id="live-echo")
    store.add_attempt("A1", capture_git=False)

    timestamps = []
    start_t = time.monotonic()

    class TimestampedStdout(io.StringIO):
        def write(self, s: str) -> int:
            if "ready" in s:
                timestamps.append(time.monotonic() - start_t)
            return super().write(s)

    fake_out = TimestampedStdout()
    with mock.patch.object(sys, "stdout", fake_out):
        rc, _ = run_wrapped_command(
            store,
            [sys.executable, "-c", "import sys, time; print('ready', flush=True); time.sleep(0.35)"],
            attempt_id="A1",
            echo=True,
        )
    assert rc == 0
    assert timestamps, "expected 'ready' to be echoed"
    assert timestamps[0] < 0.25, f"echo was delayed until EOF ({timestamps[0]:.3f}s)"


def test_doctor_validates_event_type_required_fields_and_dag_builds_after_repair(tmp_path: Path):
    from harness_tracer.graph import build_dag

    base = tmp_path / ".agent-tracing"
    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    store.init_trace("Doctor DAG", trace_id="doc-dag")
    store.add_attempt("A1", capture_git=False)

    # Append an attempt_created event that has seq/type/event_id/ts but lacks attempt_id.
    bad_ev = {
        "seq": 2,
        "type": "attempt_created",
        "event_id": "ev-bad-att",
        "ts": "2026-11-26T00:00:00+00:00",
        "title": "Missing attempt_id",
    }
    with store.events_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(bad_ev) + "\n")

    rc, report = _run_doctor(store, repair=False)
    assert rc == 1
    assert report["trace"]["status"] == "corrupt"
    assert report["trace"]["invalid_lines"][0]["line"] == 2
    assert "attempt_id" in report["trace"]["invalid_lines"][0]["error"]

    rc_rep, _ = _run_doctor(store, repair=True)
    assert rc_rep == 0
    dag = build_dag(store)
    assert len(dag["attempts"]) == 1
    assert dag["attempts"][0]["id"] == "A1"


def test_init_trace_waits_for_active_batch_so_artifacts_and_events_stay_together(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    store.init_trace("Trace A", trace_id="trace-a")

    entered = threading.Event()
    proceed = threading.Event()

    def thread_batch():
        with store.batch():
            entered.set()
            proceed.wait(timeout=5.0)
            art = store.save_text_artifact("log-a", "hello from A", kind="command_log")
            store.add_result("Run in A", status="passed", artifacts=[art])

    def thread_init_b():
        assert entered.wait(timeout=5.0)
        store.init_trace("Trace B", trace_id="trace-b")

    t1 = threading.Thread(target=thread_batch)
    t2 = threading.Thread(target=thread_init_b)
    t1.start()
    t2.start()
    assert entered.wait(timeout=5.0)
    threading.Event().wait(0.05)
    proceed.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    store_a = TraceStore(base_dir=base, trace_id="trace-a", workspace_root=tmp_path)
    store_b = TraceStore(base_dir=base, trace_id="trace-b", workspace_root=tmp_path)
    a_events = store_a.load_events()
    assert len(a_events) == 1
    snap = a_events[0]["artifacts"][0]["snapshot"]
    assert (store_a.artifacts_dir / snap).exists()
    assert not (store_b.artifacts_dir / snap).exists()


def test_unterminated_long_line_does_not_truncate_metric_at_line_buffer_edge(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Long Line Edge", trace_id="long-line")
    store.add_attempt("A1", capture_git=False)

    script = (
        "import sys, time; "
        "sys.stdout.write('a' * 65536 + 'score=12'); sys.stdout.flush(); "
        "time.sleep(0.05); "
        "sys.stdout.write('3456\\n'); sys.stdout.flush()"
    )
    rc, ev = run_wrapped_command(
        store,
        [sys.executable, "-c", script],
        attempt_id="A1",
        metric_regex=[r"score=score=(\d+)"],
        echo=False,
    )
    assert rc == 0
    assert ev["metrics"] == {"score": 123456}


def test_ingest_explicit_update_event_id_applies_new_update_on_replayed_attempt(tmp_path: Path):
    from harness_tracer.graph import build_dag

    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Explicit Update ID", trace_id="exp-upd")

    ingest_payload(
        store,
        {
            "schema": "agent-tracing/ingest@1",
            "attempts": [
                {
                    "id": "A1",
                    "event_id": "att-1",
                    "update_event_id": "u1",
                    "title": "First",
                    "status": "running",
                }
            ],
        },
    )
    ingest_payload(
        store,
        {
            "schema": "agent-tracing/ingest@1",
            "attempts": [
                {
                    "id": "A1",
                    "event_id": "att-1",
                    "update_event_id": "u2",
                    "title": "First",
                    "status": "passed",
                }
            ],
        },
    )
    dag = build_dag(store)
    assert dag["attempts"][0]["status"] == "passed"


def test_doctor_rejects_non_dict_metrics_and_dag_builds_after_repair(tmp_path: Path):
    from harness_tracer.graph import build_dag

    base = tmp_path / ".agent-tracing"
    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    store.init_trace("Doctor Metrics Type", trace_id="doc-metrics")
    store.add_attempt("A1", capture_git=False)

    bad_ev = {
        "seq": 2,
        "type": "result_recorded",
        "event_id": "ev-bad-metrics",
        "ts": "2026-11-26T00:00:00+00:00",
        "attempt_id": "A1",
        "item_id": "R1",
        "title": "Bad metrics",
        "status": "passed",
        "metrics": "not-a-dict",
    }
    with store.events_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(bad_ev) + "\n")

    rc, report = _run_doctor(store, repair=False)
    assert rc == 1
    assert report["trace"]["status"] == "corrupt"
    assert report["trace"]["invalid_lines"][0]["line"] == 2
    assert "metrics" in report["trace"]["invalid_lines"][0]["error"]

    rc_rep, _ = _run_doctor(store, repair=True)
    assert rc_rep == 0
    dag = build_dag(store)
    assert len(dag["attempts"]) == 1


def test_bare_usage_command_is_readonly_and_does_not_insert_empty_record(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    assert cli_main(["--dir", str(base), "init", "Usage ReadOnly", "--id", "uro"]) == 0
    assert cli_main(["--dir", str(base), "attempt", "A1", "--no-git"]) == 0
    store = TraceStore(base_dir=base, trace_id="uro")
    before_count = len(store.load_events())

    assert cli_main(["--dir", str(base), "usage"]) == 0
    assert len(store.load_events()) == before_count


def test_discover_session_files_finds_cac_projects_directory(tmp_path: Path):
    from unittest import mock
    from harness_tracer.usage import discover_session_files

    fake_home = tmp_path / "home"
    cac_proj = fake_home / ".cac" / "projects" / "demo"
    cac_proj.mkdir(parents=True)
    sess = cac_proj / "sess.jsonl"
    sess.write_text(
        json.dumps(
            {
                "type": "assistant",
                "timestamp": "2026-11-26T10:00:00Z",
                "message": {"model": "claude-sonnet", "usage": {"input_tokens": 10, "output_tokens": 5}},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    with mock.patch("harness_tracer.usage.Path.home", return_value=fake_home):
        found = discover_session_files(source="auto")
    assert ("claude", sess) in found
