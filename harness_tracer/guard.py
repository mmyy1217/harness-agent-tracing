"""Optional hot-pluggable drift guard and Stop-hook gate (`harness-tracer guard`)."""

from datetime import datetime
import json
import os
from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Tuple
import uuid

from .checker import check_trace, format_check_report
from .store import TraceStore, atomic_write_json


GUARD_STATE_FILE = "guard_state.json"
ACTIVE_RUNS_FILE = "active_runs.json"
ACTIVE_RUN_MAX_AGE_S = 12 * 3600.0


def _parse_epoch(ts: Optional[str]) -> Optional[float]:
    if not ts or not isinstance(ts, str):
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _read_json_dict(path: Path) -> Dict[str, Any]:
    if not path.exists() or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def register_active_run(
    store: TraceStore,
    actor: Optional[str] = None,
    cmd_label: str = "",
    now_epoch: Optional[float] = None,
) -> Optional[str]:
    """Record an in-flight `harness-tracer run` so `guard` never flags active long benchmarks."""
    if not store.trace_id or not store.meta_path.exists():
        return None
    run_id = uuid.uuid4().hex[:12]
    eff_actor = store._effective_actor(actor)
    now = now_epoch if now_epoch is not None else time.time()
    path = store.trace_dir / ACTIVE_RUNS_FILE
    with store._lock():
        data = _read_json_dict(path)
        cleaned = _prune_active_runs(data, now)
        cleaned[run_id] = {
            "actor": eff_actor,
            "pid": os.getpid(),
            "started_epoch": now,
            "cmd": cmd_label[:160],
        }
        atomic_write_json(path, cleaned)
    return run_id


def unregister_active_run(store: TraceStore, run_id: Optional[str]) -> None:
    if not run_id or not store.trace_id:
        return
    path = store.trace_dir / ACTIVE_RUNS_FILE
    if not path.exists():
        return
    with store._lock():
        data = _read_json_dict(path)
        if run_id in data:
            data.pop(run_id, None)
            atomic_write_json(path, data)


def _prune_active_runs(data: Dict[str, Any], now: float) -> Dict[str, Any]:
    cleaned: Dict[str, Any] = {}
    for rid, info in data.items():
        if not isinstance(info, dict):
            continue
        started = info.get("started_epoch")
        pid = info.get("pid")
        if isinstance(started, (int, float)) and (now - float(started)) > ACTIVE_RUN_MAX_AGE_S:
            continue
        if isinstance(pid, int) and not _pid_alive(pid):
            continue
        cleaned[rid] = info
    return cleaned


def _has_active_run_for_actor(store: TraceStore, actor: str, now: float) -> bool:
    path = store.trace_dir / ACTIVE_RUNS_FILE
    if not path.exists():
        return False
    data = _prune_active_runs(_read_json_dict(path), now)
    return any(isinstance(v, dict) and v.get("actor") == actor for v in data.values())


def _is_tracing_command(command: Optional[str]) -> bool:
    if not command:
        return False
    lowered = command.lower()
    return any(name in lowered for name in ("harness-tracer", "harness_tracer", "agent-trace", "agent_tracing"))


def _last_actor_event_epoch(events: List[Dict[str, Any]], actor: str) -> Tuple[Optional[float], Optional[str]]:
    last_ep: Optional[float] = None
    last_aid: Optional[str] = None
    for ev in events:
        if ev.get("actor", "main") != actor:
            continue
        ep = _parse_epoch(ev.get("ended_at") or ev.get("ts"))
        if ep is not None and (last_ep is None or ep >= last_ep):
            last_ep = ep
            if ev.get("attempt_id"):
                last_aid = str(ev["attempt_id"])
    return last_ep, last_aid


def parse_hook_stdin(raw_text: str) -> Dict[str, Any]:
    """Extract tool_name, command, file_path, and stop_hook_active from Claude Code / CAC hook JSON."""
    out: Dict[str, Any] = {"tool": None, "command": None, "file": None, "stop_hook_active": False}
    if not raw_text or not raw_text.strip():
        return out
    try:
        obj = json.loads(raw_text)
    except json.JSONDecodeError:
        return out
    if not isinstance(obj, dict):
        return out
    tool = obj.get("tool_name") or obj.get("tool")
    if isinstance(tool, str):
        out["tool"] = tool
    if isinstance(obj.get("stop_hook_active"), bool):
        out["stop_hook_active"] = obj["stop_hook_active"]
    tinput = obj.get("tool_input")
    if isinstance(tinput, dict):
        cmd = tinput.get("command") or tinput.get("cmd")
        if isinstance(cmd, str):
            out["command"] = cmd
        fpath = tinput.get("file_path") or tinput.get("path")
        if isinstance(fpath, str):
            out["file"] = fpath
    return out


def run_guard_post_tool(
    store: TraceStore,
    actor: Optional[str] = None,
    tool: Optional[str] = None,
    command: Optional[str] = None,
    file_path: Optional[str] = None,
    stale_seconds: float = 300.0,
    cooldown_seconds: float = 300.0,
    now_epoch: Optional[float] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Check if `actor` has drifted without updating the active trace; always soft-nudge (exit 0)."""
    eff_actor = store._effective_actor(actor)
    if not store.trace_id or not store.meta_path.exists():
        return 0, {"status": "no_active_trace", "nudged": False, "actor": eff_actor}

    if _is_tracing_command(command):
        return 0, {"status": "tracing_command", "nudged": False, "actor": eff_actor}

    now = now_epoch if now_epoch is not None else time.time()
    guard_path = store.trace_dir / GUARD_STATE_FILE

    with store._lock():
        if _has_active_run_for_actor(store, eff_actor, now):
            return 0, {"status": "active_run_in_progress", "nudged": False, "actor": eff_actor}

        events = store._load_events_unlocked()
        last_ep, last_aid = _last_actor_event_epoch(events, eff_actor)
        if last_ep is None:
            # This actor has not recorded any event yet; check trace creation time only for default actor.
            try:
                meta = store.load_meta()
                last_ep = _parse_epoch(meta.get("created_at"))
            except OSError:
                last_ep = None
        if last_ep is None:
            return 0, {"status": "no_baseline_ts", "nudged": False, "actor": eff_actor}

        idle_s = now - last_ep
        if idle_s < stale_seconds:
            return 0, {
                "status": "fresh",
                "nudged": False,
                "actor": eff_actor,
                "idle_seconds": round(idle_s, 1),
            }

        gstate = _read_json_dict(guard_path)
        actors_state = gstate.setdefault("actors", {})
        astate = actors_state.setdefault(eff_actor, {})
        last_nudge = astate.get("last_nudge_epoch")
        if isinstance(last_nudge, (int, float)) and (now - float(last_nudge)) < cooldown_seconds:
            return 0, {
                "status": "cooldown",
                "nudged": False,
                "actor": eff_actor,
                "idle_seconds": round(idle_s, 1),
            }

        astate["last_nudge_epoch"] = now
        astate["last_tool"] = tool or ""
        if file_path:
            astate["last_file"] = file_path
        atomic_write_json(guard_path, gstate)

        mins = max(1, int(round(idle_s / 60.0)))
        cur_part = f"（当前停留在 {last_aid}）" if last_aid else ""
        msg = (
            f"[harness-tracer guard] actor={eff_actor} 已连续 {mins} 分钟未更新 trace{cur_part}。"
            "若已开始新方向请先执行 harness-tracer attempt --idea 写清优化思路；"
            "改完内核请用 harness-tracer action write_kernel --target <文件> --detail \"<对照代码说明改动与硬件动机>\" 快照源码；"
            "跑编译/评测请用 harness-tracer run 包裹。"
        )
        return 0, {
            "status": "nudged",
            "nudged": True,
            "actor": eff_actor,
            "idle_seconds": round(idle_s, 1),
            "message": msg,
        }


def run_guard_stop(
    store: TraceStore,
    actor: Optional[str] = None,
    block_stop: bool = False,
    stop_hook_active: bool = False,
) -> Tuple[int, Dict[str, Any]]:
    """Run final handoff check at agent stop; soft-remind by default or block at most once per stop chain."""
    eff_actor = store._effective_actor(actor)
    if not store.trace_id or not store.meta_path.exists():
        return 0, {"status": "no_active_trace", "blocked": False, "ok": True, "findings": []}

    report = check_trace(store, final=True)
    findings = report.get("findings") or []
    guard_path = store.trace_dir / GUARD_STATE_FILE
    if not findings:
        with store._lock():
            gstate = _read_json_dict(guard_path)
            actors_state = gstate.get("actors")
            if isinstance(actors_state, dict) and eff_actor in actors_state:
                actors_state[eff_actor].pop("stop_blocked_attempts", None)
                atomic_write_json(guard_path, gstate)
        return 0, {
            "status": "ok",
            "blocked": False,
            "ok": True,
            "trace_id": store.trace_id,
            "findings": [],
        }

    text = format_check_report(report)
    if not block_stop or stop_hook_active:
        return 0, {
            "status": "stop_hook_active_bypass" if stop_hook_active else "warn",
            "blocked": False,
            "ok": False,
            "trace_id": store.trace_id,
            "findings": findings,
            "message": text,
        }

    with store._lock():
        events = store._load_events_unlocked()
        att_count = sum(1 for ev in events if ev.get("type") == "attempt_created")
        gstate = _read_json_dict(guard_path)
        actors_state = gstate.setdefault("actors", {})
        astate = actors_state.setdefault(eff_actor, {})
        if astate.get("stop_blocked_attempts") == att_count:
            return 0, {
                "status": "already_blocked_once",
                "blocked": False,
                "ok": False,
                "trace_id": store.trace_id,
                "findings": findings,
                "message": text,
            }
        astate["stop_blocked_attempts"] = att_count
        atomic_write_json(guard_path, gstate)
        return 2, {
            "status": "blocked",
            "blocked": True,
            "ok": False,
            "trace_id": store.trace_id,
            "findings": findings,
            "message": text,
        }
