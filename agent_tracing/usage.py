"""Zero-burden LLM token usage extraction and alignment from local agent transcripts.

Supports:
- Codex CLI session logs (~/.codex/sessions/**/*.jsonl)
- Claude Code session logs (~/.claude/projects/**/*.jsonl)
- Generic JSONL logs containing OpenAI/Anthropic/Gemini `usage` objects
"""

from datetime import datetime
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .store import TraceStore


def _parse_ts(ts: Optional[str]) -> Optional[float]:
    if not ts or not isinstance(ts, str):
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _int_or_zero(val: Any) -> int:
    if isinstance(val, bool) or val is None:
        return 0
    try:
        return max(0, int(val))
    except (TypeError, ValueError):
        return 0


def _float_or_none(val: Any) -> Optional[float]:
    if isinstance(val, bool) or val is None:
        return None
    try:
        f = float(val)
        return f if f >= 0 else None
    except (TypeError, ValueError):
        return None


def _det_event_id(source: str, path_name: str, key: str) -> str:
    h = hashlib.sha1(f"{source}:{path_name}:{key}".encode("utf-8")).hexdigest()[:12]
    return f"usage-{source}-{h}"


def _detect_format(path: Path) -> str:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for _ in range(25):
                line = f.readline()
                if not line:
                    break
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                if not isinstance(obj, dict):
                    continue
                t = obj.get("type")
                if t in ("session_meta", "event_msg", "response_item", "turn_context"):
                    return "codex"
                if t == "assistant" and isinstance(obj.get("message"), dict):
                    return "claude"
    except (OSError, json.JSONDecodeError):
        pass
    return "generic"


def _read_session_meta(path: Path) -> Dict[str, Any]:
    """Read lightweight metadata (cwd, model) from the head of a session log."""
    meta: Dict[str, Any] = {"cwd": None, "model": None}
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for _ in range(40):
                line = f.readline()
                if not line:
                    break
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                if not isinstance(obj, dict):
                    continue
                if obj.get("type") == "session_meta" and isinstance(obj.get("payload"), dict):
                    p = obj["payload"]
                    if p.get("cwd"):
                        meta["cwd"] = str(p["cwd"])
                    if p.get("model"):
                        meta["model"] = str(p["model"])
                elif obj.get("type") == "turn_context" and isinstance(obj.get("payload"), dict):
                    p = obj["payload"]
                    if p.get("cwd") and not meta["cwd"]:
                        meta["cwd"] = str(p["cwd"])
                    if p.get("model") and not meta["model"]:
                        meta["model"] = str(p["model"])
                elif obj.get("cwd") and not meta["cwd"]:
                    meta["cwd"] = str(obj["cwd"])
    except (OSError, json.JSONDecodeError):
        pass
    return meta


def parse_transcript_usage(path: Path, source: str = "auto") -> List[Dict[str, Any]]:
    """Parse per-turn token usage entries from a Codex, Claude Code, or generic JSONL transcript."""
    fmt = _detect_format(path) if source == "auto" else source
    records: List[Dict[str, Any]] = []
    cur_model: Optional[str] = None
    last_codex_total: Optional[int] = None
    seen_claude_keys = set()

    with path.open("r", encoding="utf-8", errors="replace") as f:
        for lineno, raw in enumerate(f, start=1):
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue

            if fmt == "codex":
                etype = obj.get("type")
                payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
                if etype in ("session_meta", "turn_context") and payload.get("model"):
                    cur_model = str(payload["model"])
                if etype == "event_msg" and payload.get("type") == "token_count":
                    info = payload.get("info")
                    if not isinstance(info, dict):
                        continue
                    total_u = info.get("total_token_usage") if isinstance(info.get("total_token_usage"), dict) else {}
                    last_u = info.get("last_token_usage") if isinstance(info.get("last_token_usage"), dict) else {}
                    cum_total = _int_or_zero(total_u.get("total_tokens"))
                    # Codex emits duplicate token_count heartbeats with unchanged cumulative total; skip duplicates.
                    if cum_total > 0 and cum_total == last_codex_total:
                        continue
                    if cum_total > 0:
                        last_codex_total = cum_total
                    inp = _int_or_zero(last_u.get("input_tokens"))
                    out = _int_or_zero(last_u.get("output_tokens"))
                    cache_r = _int_or_zero(last_u.get("cached_input_tokens"))
                    cache_w = _int_or_zero(last_u.get("cache_write_input_tokens"))
                    reason = _int_or_zero(last_u.get("reasoning_output_tokens"))
                    tot = _int_or_zero(last_u.get("total_tokens")) or (inp + out)
                    if tot <= 0 and inp <= 0 and out <= 0:
                        continue
                    ts = obj.get("timestamp")
                    ordinal = obj.get("ordinal", lineno)
                    records.append(
                        {
                            "ts": ts,
                            "model": cur_model or "",
                            "input_tokens": inp,
                            "output_tokens": out,
                            "cache_read_tokens": cache_r,
                            "cache_write_tokens": cache_w,
                            "reasoning_tokens": reason,
                            "total_tokens": tot,
                            "cost_usd": None,
                            "source": "codex",
                            "event_id": _det_event_id("codex", path.name, f"{ordinal}:{cum_total}:{ts}"),
                        }
                    )

            elif fmt == "claude":
                if obj.get("type") != "assistant":
                    continue
                msg = obj.get("message")
                if not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict):
                    continue
                u = msg["usage"]
                req_key = str(obj.get("requestId") or obj.get("uuid") or lineno)
                if req_key in seen_claude_keys:
                    continue
                seen_claude_keys.add(req_key)
                inp = _int_or_zero(u.get("input_tokens"))
                out = _int_or_zero(u.get("output_tokens"))
                cache_r = _int_or_zero(u.get("cache_read_input_tokens"))
                cache_w = _int_or_zero(u.get("cache_creation_input_tokens"))
                tot = inp + out + cache_r + cache_w
                if tot <= 0:
                    continue
                ts = obj.get("timestamp")
                records.append(
                    {
                        "ts": ts,
                        "model": str(msg.get("model") or ""),
                        "input_tokens": inp,
                        "output_tokens": out,
                        "cache_read_tokens": cache_r,
                        "cache_write_tokens": cache_w,
                        "reasoning_tokens": 0,
                        "total_tokens": tot,
                        "cost_usd": _float_or_none(obj.get("costUSD")),
                        "source": "claude",
                        "event_id": _det_event_id("claude", path.name, req_key),
                    }
                )

            else:
                u = obj.get("usage")
                if not isinstance(u, dict):
                    continue
                inp = _int_or_zero(u.get("input_tokens") or u.get("prompt_tokens") or u.get("promptTokenCount"))
                out = _int_or_zero(u.get("output_tokens") or u.get("completion_tokens") or u.get("candidatesTokenCount"))
                cache_r = _int_or_zero(u.get("cache_read_tokens") or u.get("cached_input_tokens") or u.get("cache_read_input_tokens"))
                cache_w = _int_or_zero(u.get("cache_write_tokens") or u.get("cache_creation_input_tokens"))
                reason = _int_or_zero(u.get("reasoning_tokens") or u.get("reasoning_output_tokens"))
                tot = _int_or_zero(u.get("total_tokens") or u.get("totalTokenCount")) or (inp + out)
                if tot <= 0 and inp <= 0 and out <= 0:
                    continue
                ts = obj.get("timestamp") or obj.get("ts") or obj.get("created_at")
                records.append(
                    {
                        "ts": ts,
                        "model": str(obj.get("model") or u.get("model") or ""),
                        "input_tokens": inp,
                        "output_tokens": out,
                        "cache_read_tokens": cache_r,
                        "cache_write_tokens": cache_w,
                        "reasoning_tokens": reason,
                        "total_tokens": tot,
                        "cost_usd": _float_or_none(u.get("cost_usd") or obj.get("cost_usd")),
                        "source": fmt,
                        "event_id": _det_event_id(fmt, path.name, f"{lineno}:{ts}:{tot}"),
                    }
                )

    return records


def discover_session_files(
    source: str = "auto",
    workspace_root: Optional[Path] = None,
    start_epoch: Optional[float] = None,
    end_epoch: Optional[float] = None,
) -> List[Tuple[str, Path]]:
    """Discover local Codex / Claude session JSONL files overlapping the trace time window."""
    home = Path.home()
    candidates: List[Tuple[str, Path]] = []
    roots: List[Tuple[str, Path]] = []
    if source in ("auto", "codex"):
        roots.append(("codex", home / ".codex" / "sessions"))
    if source in ("auto", "claude"):
        roots.append(("claude", home / ".claude" / "projects"))
        roots.append(("claude", home / ".cac" / "projects"))

    ws_str = str(workspace_root.resolve()) if workspace_root else None
    matched_cwd: List[Tuple[str, Path]] = []
    fallback_time: List[Tuple[str, Path]] = []

    for src, root in roots:
        if not root.exists():
            continue
        for p in sorted(root.rglob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True):
            try:
                st = p.stat()
            except OSError:
                continue
            # Filter out files modified well before trace started.
            if start_epoch is not None and st.st_mtime < start_epoch - 120:
                continue
            meta = _read_session_meta(p)
            cwd = meta.get("cwd")
            if ws_str and cwd:
                try:
                    cwd_p = Path(cwd).resolve()
                    ws_p = Path(ws_str)
                    if cwd_p == ws_p or ws_p in cwd_p.parents or cwd_p in ws_p.parents:
                        matched_cwd.append((src, p))
                        continue
                except OSError:
                    pass
            if end_epoch is None or st.st_mtime <= end_epoch + 7200:
                fallback_time.append((src, p))

    candidates = matched_cwd if matched_cwd else fallback_time[:5]
    return candidates


def _build_attempt_windows(events: List[Dict[str, Any]]) -> Tuple[List[Tuple[str, float, float]], Optional[float], Optional[float]]:
    """Return ordered (attempt_id, start_epoch, end_epoch) windows for timestamp attribution."""
    starts: List[Tuple[str, float]] = []
    last_work: Dict[str, float] = {}
    all_epochs: List[float] = []

    for ev in events:
        ep = _parse_ts(ev.get("ts"))
        if ep is not None:
            all_epochs.append(ep)
        etype = ev.get("type")
        aid = ev.get("attempt_id")
        if etype == "attempt_created" and aid and ep is not None:
            starts.append((aid, ep))
            last_work[aid] = max(last_work.get(aid, ep), ep)
        elif aid and etype in ("action_recorded", "evidence_recorded", "result_recorded", "phase_started", "phase_ended"):
            e_ep = _parse_ts(ev.get("ended_at")) or ep
            if e_ep is not None:
                last_work[aid] = max(last_work.get(aid, e_ep), e_ep)

    if not starts:
        return [], (min(all_epochs) if all_epochs else None), (max(all_epochs) if all_epochs else None)

    starts.sort(key=lambda x: x[1])
    windows: List[Tuple[str, float, float]] = []
    for aid, start in starts:
        windows.append((aid, start, last_work[aid]))

    trace_start = min(all_epochs) if all_epochs else starts[0][1]
    trace_end = max(all_epochs) if all_epochs else windows[-1][2]
    return windows, trace_start, trace_end


def _match_attempt(ep: Optional[float], windows: List[Tuple[str, float, float]]) -> Optional[str]:
    if ep is None or not windows:
        return None
    matches = [aid for aid, start, end in windows if start <= ep <= end]
    return matches[0] if len(matches) == 1 else None


def sync_usage_to_store(
    store: TraceStore,
    source: str = "auto",
    session_path: Optional[Path] = None,
    actor: Optional[str] = None,
) -> Dict[str, Any]:
    """Import per-turn token usage from local agent transcripts and align to attempts by timestamp."""
    meta = store.load_meta()
    events = store.load_events()
    windows, trace_start, trace_end = _build_attempt_windows(events)

    if session_path is not None:
        files = [(source, Path(session_path))]
    else:
        ws_root = Path(meta["workspace_root"]) if meta.get("workspace_root") else store.workspace_root
        files = discover_session_files(
            source=source,
            workspace_root=ws_root,
            start_epoch=trace_start,
            end_epoch=trace_end,
        )

    existing_ids = {e.get("event_id") for e in events if e.get("event_id")}
    imported = 0
    skipped = 0
    matched_tokens = 0
    unassigned = 0
    scanned_files: List[str] = []

    with store.batch():
        for src, fpath in files:
            scanned_files.append(str(fpath))
            recs = parse_transcript_usage(fpath, source=src)
            for rec in recs:
                ep = _parse_ts(rec.get("ts"))
                # Only import usage turns that occurred within this trace's time span (with small buffer).
                if session_path is None and ep is not None and trace_start is not None and trace_end is not None:
                    if ep < trace_start - 180 or ep > trace_end + 120:
                        continue
                if rec["event_id"] in existing_ids:
                    skipped += 1
                    continue
                aid = _match_attempt(ep, windows)
                if aid is None:
                    unassigned += 1
                store.add_usage(
                    input_tokens=rec["input_tokens"],
                    output_tokens=rec["output_tokens"],
                    cache_read_tokens=rec["cache_read_tokens"],
                    cache_write_tokens=rec["cache_write_tokens"],
                    reasoning_tokens=rec["reasoning_tokens"],
                    total_tokens=rec["total_tokens"],
                    cost_usd=rec.get("cost_usd"),
                    model=rec.get("model"),
                    attempt_id=aid,
                    source=rec.get("source"),
                    actor=actor,
                    ts=rec.get("ts"),
                    event_id=rec["event_id"],
                )
                existing_ids.add(rec["event_id"])
                imported += 1
                matched_tokens += rec["total_tokens"]

    warnings = []
    if len(windows) >= 3 and any(
        windows[i + 2][1] - windows[i][1] <= 5 for i in range(len(windows) - 2)
    ):
        warnings.append("Several attempts were created within 5 seconds. Check for retrospective recording before interpreting per-attempt usage.")
    if unassigned:
        warnings.append(f"{unassigned} usage records have no unique observed attempt window; tokens retained at session level.")
    return {
        "warnings": warnings,
        "unassigned_records": unassigned,
        "files_scanned": scanned_files,
        "imported": imported,
        "skipped_duplicates": skipped,
        "total_tokens_imported": matched_tokens,
    }
