"""Unit tests for zero-burden LLM token usage recording, transcript sync, aggregation, and UI."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from harness_tracer.cli import main as cli_main
from harness_tracer.exporters import format_summary
from harness_tracer.graph import build_dag
from harness_tracer.ingest import ingest_payload
from harness_tracer.renderer import render_html
from harness_tracer.store import TraceStore
from harness_tracer.usage import parse_transcript_usage, sync_usage_to_store


def _ts(base: datetime, sec: float) -> str:
    return (base + timedelta(seconds=sec)).isoformat()


def test_codex_transcript_sync_deduplicates_and_aligns_to_attempts(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Token sync test", trace_id="tok1")
    t0 = datetime(2026, 11, 25, 13, 0, 0, tzinfo=timezone.utc)

    store.add_attempt("Baseline", attempt_id="A1", capture_git=False, ts=_ts(t0, 0))
    store.add_action("compile", "Build A1", attempt_id="A1", ts=_ts(t0, 20))
    store.add_attempt("Optimized", attempt_id="A2", capture_git=False, ts=_ts(t0, 30))
    store.add_action("compile", "Build A2", attempt_id="A2", ts=_ts(t0, 50))

    codex_log = tmp_path / "codex_session.jsonl"
    lines = [
        {"timestamp": _ts(t0, 0), "ordinal": 0, "type": "session_meta", "payload": {"cwd": str(tmp_path)}},
        {"timestamp": _ts(t0, 1), "ordinal": 1, "type": "turn_context", "payload": {"model": "gpt-test"}},
        # Turn 1 during A1 (t=10s)
        {
            "timestamp": _ts(t0, 10), "ordinal": 10, "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {"total_tokens": 1000},
                    "last_token_usage": {
                        "input_tokens": 800, "cached_input_tokens": 400,
                        "output_tokens": 200, "reasoning_output_tokens": 50, "total_tokens": 1000,
                    },
                },
            },
        },
        # Duplicate heartbeat with identical total_token_usage -> must be skipped!
        {
            "timestamp": _ts(t0, 12), "ordinal": 11, "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {"total_tokens": 1000},
                    "last_token_usage": {"input_tokens": 800, "output_tokens": 200, "total_tokens": 1000},
                },
            },
        },
        # Turn 2 during A2 (t=40s)
        {
            "timestamp": _ts(t0, 40), "ordinal": 20, "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {"total_tokens": 3500},
                    "last_token_usage": {
                        "input_tokens": 2000, "cached_input_tokens": 1500,
                        "output_tokens": 500, "reasoning_output_tokens": 100, "total_tokens": 2500,
                    },
                },
            },
        },
    ]
    codex_log.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")

    # First sync
    res1 = sync_usage_to_store(store, source="codex", session_path=codex_log)
    assert res1["imported"] == 2
    assert res1["total_tokens_imported"] == 3500

    # Second sync must be 100% idempotent
    res2 = sync_usage_to_store(store, source="codex", session_path=codex_log)
    assert res2["imported"] == 0
    assert res2["skipped_duplicates"] == 2

    dag = build_dag(store)
    assert dag["global_usage"]["total_tokens"] == 3500
    assert dag["global_usage"]["cache_read_tokens"] == 1900
    assert dag["attempts"][0]["usage"]["total_tokens"] == 1000
    assert dag["attempts"][1]["usage"]["total_tokens"] == 2500

    summary = format_summary(dag)
    assert "Tokens: 3.5k" in summary
    assert "tok=1.0k" in summary
    assert "tok=2.5k" in summary

    html_text = render_html(dag)
    assert "meta-tokens" in html_text
    assert "Token 消耗分布" in html_text
    assert "3500" in html_text


def test_claude_transcript_and_cli_usage_and_ingest_usage(tmp_path: Path):
    base_dir = tmp_path / ".agent-tracing"
    assert cli_main(["--dir", str(base_dir), "init", "CLI Usage", "--id", "u1"]) == 0
    assert cli_main(["--dir", str(base_dir), "attempt", "A1", "--id", "A1", "--no-git"]) == 0
    assert cli_main([
        "--dir", str(base_dir), "usage",
        "--input", "1200", "--output", "300", "--cache-read", "600",
        "--cost", "0.015", "--model", "claude-sonnet",
    ]) == 0

    store = TraceStore(base_dir=base_dir, trace_id="u1")
    ingest_payload(
        store,
        {
            "schema": "agent-tracing/ingest@1",
            "usage": [
                {"attempt_id": "A1", "input_tokens": 500, "output_tokens": 100, "model": "claude-sonnet"}
            ],
        },
    )

    dag = build_dag(store)
    assert dag["global_usage"]["total_tokens"] == 2100
    assert dag["global_usage"]["cost_usd"] == 0.015
    assert dag["attempts"][0]["usage"]["calls"] == 2

    # Verify Claude JSONL parser directly
    claude_log = tmp_path / "claude.jsonl"
    claude_log.write_text(
        json.dumps({
            "type": "assistant",
            "requestId": "req-1",
            "timestamp": "2026-11-25T13:05:00Z",
            "costUSD": 0.02,
            "message": {
                "model": "claude-opus",
                "usage": {
                    "input_tokens": 500,
                    "output_tokens": 250,
                    "cache_read_input_tokens": 1000,
                    "cache_creation_input_tokens": 100,
                },
            },
        }) + "\n",
        encoding="utf-8",
    )
    recs = parse_transcript_usage(claude_log, source="auto")
    assert len(recs) == 1
    assert recs[0]["total_tokens"] == 1850
    assert recs[0]["cost_usd"] == 0.02
