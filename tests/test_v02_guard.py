"""Tests for optional `harness-tracer guard` drift detection, active-run exclusion, actor isolation, concurrency, and Stop gate."""

import contextlib
import io
import json
from pathlib import Path
import sys
import threading
import time

from harness_tracer.cli import main as cli_main
from harness_tracer.guard import (
    parse_hook_stdin,
    register_active_run,
    run_guard_post_tool,
    run_guard_stop,
    unregister_active_run,
)
from harness_tracer.store import TraceStore


def _run_cli(argv, stdin_text: str = ""):
    out = io.StringIO()
    err = io.StringIO()
    fake_in = io.StringIO(stdin_text)
    fake_in.isatty = lambda: False  # type: ignore[method-assign]
    old_stdin = sys.stdin
    try:
        sys.stdin = fake_in
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli_main(argv)
    finally:
        sys.stdin = old_stdin
    return rc, out.getvalue(), err.getvalue()


def test_guard_nudges_once_on_stale_trace_and_respects_cooldown(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    store.init_trace("A5 Drift", trace_id="drift")
    store.add_attempt("A1", capture_git=False, ts="2026-11-26T10:00:00+00:00", actor="main")
    t0 = 1795687200.0  # 2026-11-26T10:00:00Z

    # Within stale threshold (2m later) -> silent.
    rc0, r0 = run_guard_post_tool(store, actor="main", tool="Bash", command="ssh a5 bench", now_epoch=t0 + 120)
    assert rc0 == 0 and r0["nudged"] is False and r0["status"] == "fresh"

    # Past stale threshold (10m later) -> nudges once.
    rc1, r1 = run_guard_post_tool(store, actor="main", tool="Bash", command="ssh a5 bench", now_epoch=t0 + 600)
    assert rc1 == 0 and r1["nudged"] is True
    assert "A1" in r1["message"]

    # Immediate follow-up (10m + 30s) -> suppressed by cooldown.
    rc2, r2 = run_guard_post_tool(store, actor="main", tool="Edit", file_path="topk.py", now_epoch=t0 + 630)
    assert rc2 == 0 and r2["nudged"] is False and r2["status"] == "cooldown"

    # After cooldown expires (10m + 301s) -> nudges again.
    rc3, r3 = run_guard_post_tool(store, actor="main", tool="Bash", command="ssh a5 bench", now_epoch=t0 + 901)
    assert rc3 == 0 and r3["nudged"] is True


def test_guard_ignores_active_long_running_benchmark_and_isolates_actors(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    store.init_trace("Active Run & Actors", trace_id="act-iso")
    store.add_attempt("Main A1", capture_git=False, ts="2026-11-26T10:00:00+00:00", actor="main")
    store.add_attempt("Worker B1", capture_git=False, ts="2026-11-26T10:09:00+00:00", actor="worker-b")
    t_now = 1795687200.0 + 600.0  # 10:10:00Z (main is 10m stale; worker-b is 1m fresh)

    # While `main` has an active `harness-tracer run` in flight, guard stays completely silent!
    rid = register_active_run(store, actor="main", cmd_label="make bench", now_epoch=t_now - 60)
    try:
        rc_act, res_act = run_guard_post_tool(store, actor="main", tool="Bash", command="nvidia-smi", now_epoch=t_now)
        assert rc_act == 0 and res_act["nudged"] is False and res_act["status"] == "active_run_in_progress"
    finally:
        unregister_active_run(store, rid)

    # `worker-b` is fresh -> silent even though `main` is stale.
    rc_b, res_b = run_guard_post_tool(store, actor="worker-b", tool="Edit", file_path="b.cu", now_epoch=t_now)
    assert rc_b == 0 and res_b["nudged"] is False and res_b["status"] == "fresh"

    # After `main`'s active run finishes, `main` is stale and gets nudged without affecting `worker-b`.
    rc_m, res_m = run_guard_post_tool(store, actor="main", tool="Edit", file_path="a.cu", now_epoch=t_now)
    assert rc_m == 0 and res_m["nudged"] is True


def test_guard_stdin_json_ignores_tracing_commands(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    store.init_trace("Stdin Hook", trace_id="sh")
    store.add_attempt("A1", capture_git=False, ts="2026-11-26T10:00:00+00:00")

    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "harness-tracer show"}})
    assert parse_hook_stdin(payload)["command"] == "harness-tracer show"
    rc, out, err = _run_cli(
        ["--dir", str(base), "--json", "guard", "--event", "post-tool", "--stdin-json", "--stale-seconds", "1"],
        stdin_text=payload,
    )
    assert rc == 0
    assert json.loads(out)["status"] == "tracing_command"
    assert err == ""


def test_guard_stop_soft_by_default_and_blocks_at_most_once_when_enabled(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    assert _run_cli(["--dir", str(base), "init", "Stop Gate", "--id", "sg", "--metric", "latency_us"])[0] == 0
    assert _run_cli(["--dir", str(base), "attempt", "A1", "--no-git"])[0] == 0

    # Default --event stop is soft (exit 0) with warnings on stderr.
    rc_soft, _, err_soft = _run_cli(["--dir", str(base), "guard", "--event", "stop"])
    assert rc_soft == 0
    assert "attempt_still_running" in err_soft

    # Explicit --block-stop blocks ONCE (exit 2) for the current trace state.
    rc_blk1, _, err_blk1 = _run_cli(["--dir", str(base), "guard", "--event", "stop", "--block-stop"])
    assert rc_blk1 == 2
    assert "attempt_still_running" in err_blk1

    # Second stop without new events does NOT block again (exit 0 -> no infinite loop).
    rc_blk2, _, _ = _run_cli(["--dir", str(base), "guard", "--event", "stop", "--block-stop"])
    assert rc_blk2 == 0

    # Resolve all findings (update status + metric + render) -> clean exit 0 with silent stderr.
    assert _run_cli(["--dir", str(base), "update", "A1", "--status", "improved", "--metric", "latency_us=100"])[0] == 0
    assert _run_cli(["--dir", str(base), "render"])[0] == 0
    rc_ok, _, err_ok = _run_cli(["--dir", str(base), "guard", "--event", "stop", "--block-stop"])
    assert rc_ok == 0
    assert err_ok == ""


def test_guard_concurrent_calls_only_nudge_once(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    store.init_trace("Concurrent Guard", trace_id="cg")
    store.add_attempt("A1", capture_git=False, ts="2026-11-26T10:00:00+00:00", actor="main")
    t_now = 1795687200.0 + 600.0

    results = []
    barrier = threading.Barrier(6)

    def worker():
        s = TraceStore(base_dir=base, trace_id="cg", workspace_root=tmp_path)
        barrier.wait()
        _, res = run_guard_post_tool(s, actor="main", tool="Bash", command="make", now_epoch=t_now)
        results.append(res["nudged"])

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    assert len(results) == 6
    assert sum(1 for x in results if x) == 1


def test_claude_hook_format_outputs_additional_context_on_stdout_and_stop_blocks_once_across_partial_edits(tmp_path: Path):
    base = tmp_path / ".agent-tracing"
    store = TraceStore(base_dir=base, workspace_root=tmp_path)
    store.init_trace("Claude Hook Protocol", trace_id="chp", primary_metric="latency_us")
    store.add_attempt("A1", capture_git=False, ts="2026-11-26T10:00:00+00:00", actor="main")

    # PostToolUse in claude-hook format emits hookSpecificOutput.additionalContext on stdout (exit 0).
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "make bench"}})
    rc, out, err = _run_cli(
        [
            "--dir", str(base), "guard", "--event", "post-tool",
            "--stdin-json", "--format", "claude-hook", "--stale-seconds", "1",
        ],
        stdin_text=payload,
    )
    assert rc == 0
    assert err == ""
    hook_out = json.loads(out)
    assert hook_out["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert "harness-tracer guard" in hook_out["hookSpecificOutput"]["additionalContext"]

    # Stop with --block-stop blocks once; partial update (summary only) does NOT re-trigger block!
    rc_s1, _, _ = _run_cli(["--dir", str(base), "guard", "--event", "stop", "--block-stop"])
    assert rc_s1 == 2
    assert _run_cli(["--dir", str(base), "update", "A1", "--summary", "partial fix only"])[0] == 0
    rc_s2, _, _ = _run_cli(["--dir", str(base), "guard", "--event", "stop", "--block-stop"])
    assert rc_s2 == 0

    # Claude Stop hook with stop_hook_active=true also bypasses blocking cleanly.
    rc_s3, out_s3, _ = _run_cli(
        ["--dir", str(base), "guard", "--event", "stop", "--block-stop", "--stdin-json", "--format", "claude-hook"],
        stdin_text=json.dumps({"stop_hook_active": True}),
    )
    assert rc_s3 == 0
    assert "decision" not in json.loads(out_s3)


def test_upgrade_copy_sync_preserves_extra_local_files_and_reports_errors(tmp_path: Path):
    from harness_tracer.cli import _sync_copied_skill_mounts

    ws = tmp_path / "ws"
    dst = ws / ".agents" / "skills" / "harness-tracer"
    (dst / "references").mkdir(parents=True)
    (dst / "SKILL.md").write_text("old skill", encoding="utf-8")
    local_note = dst / "references" / "my-notes.md"
    local_note.write_text("keep me!", encoding="utf-8")

    synced, errors = _sync_copied_skill_mounts(Path.cwd(), ws)
    assert str(dst) in synced
    assert errors == []
    assert local_note.exists() and local_note.read_text(encoding="utf-8") == "keep me!"
    assert "Interactive Shortcuts" in (dst / "SKILL.md").read_text(encoding="utf-8")
