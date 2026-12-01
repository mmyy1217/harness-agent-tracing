"""Standard ingestion contract and pluggable adapter loader.

Allows any workspace or external harness to feed existing experiment records,
benchmarks, or custom adapters into Agent Tracing without coupling the core.
"""

from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import math
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from .store import TraceStore, VALID_EVIDENCE_QUALITIES, VALID_ITEM_ROLES


INGEST_SCHEMA = "agent-tracing/ingest@1"


def _normalize_artifacts(store: TraceStore, raw_artifacts: Any) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    for item in raw_artifacts or []:
        if isinstance(item, str):
            result.append(store.reference_artifact(item))
        elif isinstance(item, dict):
            if "path" in item and "sha256" not in item:
                ref = store.reference_artifact(
                    item["path"],
                    kind=item.get("kind", "file"),
                    label=item.get("label"),
                )
                result.append(ref)
            else:
                result.append(item)
    return result


def ingest_payload(store: TraceStore, payload: Dict[str, Any], default_actor: Optional[str] = None) -> Dict[str, int]:
    """Ingest a standard `agent-tracing/ingest@1` dict into the active trace."""
    schema = payload.get("schema")
    if schema is not None and schema != INGEST_SCHEMA:
        raise ValueError(f"Unsupported ingest schema: {schema!r} (expected {INGEST_SCHEMA!r})")
    counts = {
        "primitives": 0,
        "attempts": 0,
        "blocks": 0,
        "actions": 0,
        "evidence": 0,
        "results": 0,
        "phases": 0,
        "edges": 0,
        "usage": 0,
    }

    with store.batch():
        existing_event_ids = {
            ev.get("event_id")
            for ev in store.load_events()
            if isinstance(ev.get("event_id"), str) and ev.get("event_id")
        }
        for prim in payload.get("primitives") or []:
            store.register_primitive(
                name=prim["name"],
                category=prim.get("category", "custom"),
                label=prim.get("label"),
                icon=prim.get("icon", "tag"),
                default_phase=prim.get("default_phase"),
                description=prim.get("description"),
                actor=prim.get("actor") or default_actor,
            )
            counts["primitives"] += 1

        for att in payload.get("attempts") or []:
            rels = []
            for rel in att.get("relations") or []:
                rels.append((rel["source"], rel.get("type", "motivated_by"), rel.get("reason")))
            att_event_id = att.get("event_id")
            already_ingested = bool(att_event_id and att_event_id in existing_event_ids)
            ev = store.add_attempt(
                title=att["title"],
                hypothesis=att.get("hypothesis"),
                relations=rels,
                actor=att.get("actor") or default_actor,
                capture_git=False,
                attempt_id=att.get("id"),
                tags=att.get("tags"),
                ts=att.get("ts"),
                event_id=att_event_id,
            )
            if ev.get("event_id"):
                existing_event_ids.add(ev["event_id"])
            aid = ev["attempt_id"]
            if any(k in att for k in ("status", "summary", "abandon_reason", "metrics", "evidence_quality", "blocked_reason")):
                explicit_upd_id = att.get("update_event_id")
                if explicit_upd_id is not None or not already_ingested:
                    upd_event_id = explicit_upd_id if explicit_upd_id is not None else (
                        f"{att_event_id}::update" if att_event_id else None
                    )
                    upd_ev = store.update_attempt(
                        aid,
                        status=att.get("status"),
                        summary=att.get("summary"),
                        abandon_reason=att.get("abandon_reason"),
                        metrics=att.get("metrics"),
                        evidence_quality=att.get("evidence_quality"),
                        blocked_reason=att.get("blocked_reason"),
                        actor=att.get("actor") or default_actor,
                        ts=att.get("updated_at") or att.get("ts"),
                        event_id=upd_event_id,
                    )
                    if upd_ev.get("event_id"):
                        existing_event_ids.add(upd_ev["event_id"])
            counts["attempts"] += 1

        for blk in payload.get("blocks") or []:
            ev = store.start_block(
                kind=blk.get("kind", "loop"),
                title=blk.get("title", "block"),
                attempt_id=blk.get("attempt_id"),
                parent_block_id=blk.get("parent_block_id"),
                branch=blk.get("branch"),
                actor=blk.get("actor") or default_actor,
                ts=blk.get("started_at") or blk.get("ts"),
                block_id=blk.get("id"),
            )
            if blk.get("ended_at") or blk.get("summary"):
                store.end_block(
                    ev["block_id"],
                    summary=blk.get("summary"),
                    actor=blk.get("actor") or default_actor,
                    ts=blk.get("ended_at") or blk.get("ts"),
                )
            counts["blocks"] += 1

        for act in payload.get("actions") or []:
            store.add_action(
                primitive=act.get("primitive", "custom"),
                title=act["title"],
                attempt_id=act.get("attempt_id"),
                target=act.get("target"),
                detail=act.get("detail"),
                status=act.get("status"),
                metrics=act.get("metrics"),
                artifacts=_normalize_artifacts(store, act.get("artifacts")),
                phase=act.get("phase"),
                duration_s=act.get("duration_s"),
                started_at=act.get("started_at"),
                ended_at=act.get("ended_at"),
                block_id=act.get("block_id"),
                iteration=act.get("iteration"),
                branch=act.get("branch"),
                actor=act.get("actor") or default_actor,
                ts=act.get("ts"),
                event_id=act.get("event_id"),
            )
            counts["actions"] += 1

        for ev_item in payload.get("evidence") or []:
            store.add_evidence(
                title=ev_item["title"],
                primitive=ev_item.get("primitive", "analyze"),
                attempt_id=ev_item.get("attempt_id"),
                source=ev_item.get("source"),
                summary=ev_item.get("summary"),
                artifacts=_normalize_artifacts(store, ev_item.get("artifacts")),
                block_id=ev_item.get("block_id"),
                iteration=ev_item.get("iteration"),
                branch=ev_item.get("branch"),
                actor=ev_item.get("actor") or default_actor,
                ts=ev_item.get("ts"),
                event_id=ev_item.get("event_id"),
            )
            counts["evidence"] += 1

        for res in payload.get("results") or []:
            store.add_result(
                title=res["title"],
                status=res.get("status", "passed"),
                attempt_id=res.get("attempt_id"),
                primitive=res.get("primitive", "eval_perf"),
                metrics=res.get("metrics"),
                measurements=res.get("measurements"),
                summary=res.get("summary"),
                error=res.get("error"),
                artifacts=_normalize_artifacts(store, res.get("artifacts")),
                phase=res.get("phase"),
                duration_s=res.get("duration_s"),
                started_at=res.get("started_at"),
                ended_at=res.get("ended_at"),
                block_id=res.get("block_id"),
                iteration=res.get("iteration"),
                branch=res.get("branch"),
                actor=res.get("actor") or default_actor,
                ts=res.get("ts"),
                event_id=res.get("event_id"),
                target=res.get("target"),
                evidence_quality=res.get("evidence_quality"),
                case=res.get("case"),
                role=res.get("role"),
            )
            counts["results"] += 1

        for ph in payload.get("phases") or []:
            s_ev = store.start_phase(
                phase=ph["phase"],
                attempt_id=ph.get("attempt_id"),
                label=ph.get("label"),
                actor=ph.get("actor") or default_actor,
                ts=ph.get("started_at"),
                auto_close_previous=False,
            )
            if ph.get("ended_at") is not None:
                store.end_phase(
                    span_id=s_ev["span_id"],
                    actor=ph.get("actor") or default_actor,
                    ts=ph.get("ended_at"),
                )
            counts["phases"] += 1

        for edge in payload.get("edges") or []:
            store.add_edge(
                source=edge["source"],
                target=edge["target"],
                edge_type=edge.get("type", "motivated_by"),
                reason=edge.get("reason"),
                actor=edge.get("actor") or default_actor,
                ts=edge.get("ts"),
            )
            counts["edges"] += 1

        for u in payload.get("usage") or []:
            store.add_usage(
                input_tokens=u.get("input_tokens", 0),
                output_tokens=u.get("output_tokens", 0),
                cache_read_tokens=u.get("cache_read_tokens", 0),
                cache_write_tokens=u.get("cache_write_tokens", 0),
                reasoning_tokens=u.get("reasoning_tokens", 0),
                total_tokens=u.get("total_tokens"),
                cost_usd=u.get("cost_usd"),
                model=u.get("model"),
                attempt_id=u.get("attempt_id"),
                source=u.get("source"),
                actor=u.get("actor") or default_actor,
                ts=u.get("ts"),
                event_id=u.get("event_id"),
            )
            counts["usage"] += 1

    return counts


def ingest_file(store: TraceStore, path: Path, default_actor: Optional[str] = None) -> Dict[str, int]:
    """Ingest a JSON file (ingest@1 payload) or JSONL stream of ingest payloads."""
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return {}
    if path.suffix.lower() == ".jsonl":
        total: Dict[str, int] = {}
        with store.batch():
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                part = ingest_payload(store, json.loads(line), default_actor=default_actor)
                for k, v in part.items():
                    total[k] = total.get(k, 0) + v
        return total
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("Ingest JSON must be an object conforming to agent-tracing/ingest@1")
    return ingest_payload(store, data, default_actor=default_actor)


def run_adapter(
    store: TraceStore,
    adapter_path: Path,
    source_path: Path,
    default_actor: Optional[str] = None,
) -> Dict[str, int]:
    """Load an external Python adapter defining `collect(source_path) -> dict` and ingest it."""
    spec = importlib.util.spec_from_file_location("harness_tracer_external_adapter", str(adapter_path))
    if spec is None or spec.loader is None:
        raise ValueError(f"Could not load adapter module from {adapter_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    collect_fn = getattr(module, "collect", None)
    if not callable(collect_fn):
        raise ValueError(f"Adapter {adapter_path} must define a callable `collect(source_path)`")
    payload = collect_fn(source_path)
    if not isinstance(payload, dict):
        raise ValueError("Adapter `collect()` must return an agent-tracing/ingest@1 dict")
    return ingest_payload(store, payload, default_actor=default_actor)


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def load_clock_offset(clock_file: Path) -> float:
    """Compute host-minus-remote clock offset in seconds from a clock calibration JSON file.

    Supported formats:
      1. `{"before": <epoch>, "after": <epoch>, "remote": <epoch>}` -> `(before + after) / 2 - remote`
      2. `{"offset_s": <seconds>}` or `{"clock_offset_s": <seconds>}`
    """
    raw = json.loads(Path(clock_file).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Clock file must contain a JSON object: {clock_file}")
    if "offset_s" in raw or "clock_offset_s" in raw:
        key = "offset_s" if "offset_s" in raw else "clock_offset_s"
        val = raw[key]
        if not _is_finite_number(val):
            raise ValueError(f"Clock file field {key!r} must be a finite number: {clock_file}")
        return float(val)
    if all(k in raw for k in ("before", "after", "remote")):
        for k in ("before", "after", "remote"):
            if not _is_finite_number(raw[k]):
                raise ValueError(f"Clock file field {k!r} must be a finite number: {clock_file}")
        return (float(raw["before"]) + float(raw["after"])) / 2.0 - float(raw["remote"])
    raise ValueError(
        f"Clock file {clock_file} must provide either ('before', 'after', 'remote') or 'offset_s'"
    )


def _parse_span_timestamp(
    raw: Any,
    offset_s: float,
    *,
    field: str,
    loc: str,
) -> Tuple[datetime, str]:
    if _is_finite_number(raw):
        dt = datetime.fromtimestamp(float(raw) + offset_s, tz=timezone.utc)
        return dt, dt.isoformat()
    if isinstance(raw, str) and raw.strip():
        s = raw.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError as exc:
            raise ValueError(f"{loc}: invalid ISO timestamp for '{field}': {raw!r}") from exc
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt = dt + timedelta(seconds=offset_s)
        return dt, dt.isoformat()
    raise ValueError(f"{loc}: field '{field}' must be an ISO-8601 timestamp or Unix epoch number")


def _iter_span_records(source: Path) -> List[Tuple[str, Dict[str, Any]]]:
    text = source.read_text(encoding="utf-8")
    stripped = text.strip()
    if not stripped:
        return []
    if source.suffix.lower() == ".json" and stripped[0] in "[{":
        parsed = json.loads(stripped)
        if isinstance(parsed, dict) and isinstance(parsed.get("spans"), list):
            items = parsed["spans"]
        elif isinstance(parsed, list):
            items = parsed
        elif isinstance(parsed, dict):
            items = [parsed]
        else:
            raise ValueError(f"{source.name}: expected JSON array or object with 'spans'")
        out: List[Tuple[str, Dict[str, Any]]] = []
        for idx, rec in enumerate(items, start=1):
            if not isinstance(rec, dict):
                raise ValueError(f"{source.name}[{idx}]: span record must be a JSON object")
            out.append((f"{source.name}[{idx}]", rec))
        return out

    records: List[Tuple[str, Dict[str, Any]]] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        loc = f"{source.name}:{line_no}"
        try:
            rec = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{loc}: invalid JSON: {exc}") from exc
        if not isinstance(rec, dict):
            raise ValueError(f"{loc}: span line must be a JSON object")
        records.append((loc, rec))
    return records


def ingest_spans(
    store: TraceStore,
    sources: Iterable[Path],
    *,
    clock_offset_s: float = 0.0,
    clock_file: Optional[Path] = None,
    default_attempt: Optional[str] = None,
    only_attempts: Optional[Set[str]] = None,
    exclude_attempts: Optional[Set[str]] = None,
    reference_attempts: Optional[Set[str]] = None,
    default_role: Optional[str] = None,
    default_target: Optional[str] = None,
    default_evidence_quality: Optional[str] = None,
    perf_evidence_quality: Optional[str] = None,
    default_actor: Optional[str] = None,
    strict: bool = False,
) -> Dict[str, Any]:
    """Batch-ingest multi-attempt JSONL/JSON execution spans into a trace in one atomic batch.

    Supports remote-to-host clock calibration (`--clock-offset` or `--clock-file`),
    deterministic idempotent event IDs, reference/control tagging, and rich per-span
    metrics/measurements/error/artifact payloads.
    """
    source_paths = [Path(p) for p in sources]
    if not source_paths:
        raise ValueError("At least one span file is required")
    if clock_file is not None:
        eff_offset = load_clock_offset(Path(clock_file))
    else:
        if not _is_finite_number(clock_offset_s):
            raise ValueError(f"clock_offset_s must be a finite number, got: {clock_offset_s!r}")
        eff_offset = float(clock_offset_s)

    if default_evidence_quality is not None and default_evidence_quality not in VALID_EVIDENCE_QUALITIES:
        raise ValueError(
            f"default_evidence_quality must be one of {list(VALID_EVIDENCE_QUALITIES)}"
        )
    if perf_evidence_quality is not None and perf_evidence_quality not in VALID_EVIDENCE_QUALITIES:
        raise ValueError(
            f"perf_evidence_quality must be one of {list(VALID_EVIDENCE_QUALITIES)}"
        )
    if default_role is not None and default_role not in VALID_ITEM_ROLES:
        raise ValueError(f"default_role must be one of {list(VALID_ITEM_ROLES)}")

    ref_set = set(reference_attempts or set())
    excl_set = set(exclude_attempts or set())
    only_set = set(only_attempts) if only_attempts is not None else None

    all_records: List[Tuple[Path, str, Dict[str, Any]]] = []
    for src in source_paths:
        if not src.exists() or not src.is_file():
            raise FileNotFoundError(f"Span file not found: {src}")
        for loc, rec in _iter_span_records(src):
            all_records.append((src, loc, rec))

    ingested = 0
    skipped_duplicates = 0
    skipped_filtered = 0
    skipped_unknown = 0
    unknown_attempts: Dict[str, int] = {}
    seen_fingerprint_counts: Dict[Tuple[str, str], int] = {}

    with store.batch():
        existing_events = store.load_events()
        existing_event_ids: Set[str] = {
            ev["event_id"]
            for ev in existing_events
            if isinstance(ev.get("event_id"), str) and ev.get("event_id")
        }
        known_attempts: Set[str] = {
            ev["attempt_id"]
            for ev in existing_events
            if ev.get("type") == "attempt_created" and isinstance(ev.get("attempt_id"), str)
        }

        for src, loc, rec in all_records:
            raw_aid = None
            for k in ("attempt_id", "attempt", "version"):
                if k in rec and rec[k] is not None:
                    raw_aid = rec[k]
                    break
            if raw_aid is not None:
                if not isinstance(raw_aid, str) or not raw_aid.strip():
                    raise ValueError(f"{loc}: attempt/version field must be a non-empty string")
                aid: Optional[str] = raw_aid.strip()
            else:
                aid = default_attempt

            if only_set is not None and aid not in only_set:
                skipped_filtered += 1
                continue
            if aid is not None and aid in excl_set:
                skipped_filtered += 1
                continue
            if aid is not None and aid not in known_attempts:
                if strict:
                    raise ValueError(
                        f"{loc}: unknown attempt {aid!r} (not found in trace '{store.trace_id}')"
                    )
                skipped_unknown += 1
                unknown_attempts[aid] = unknown_attempts.get(aid, 0) + 1
                continue

            raw_phase = rec.get("phase")
            raw_prim = rec.get("primitive")
            if raw_phase is not None and (not isinstance(raw_phase, str) or not raw_phase.strip()):
                raise ValueError(f"{loc}: field 'phase' must be a non-empty string")
            if raw_prim is not None and (not isinstance(raw_prim, str) or not raw_prim.strip()):
                raise ValueError(f"{loc}: field 'primitive' must be a non-empty string")
            primitive = (raw_prim.strip() if raw_prim else (raw_phase.strip() if raw_phase else "eval_perf"))
            phase = raw_phase.strip() if raw_phase else primitive

            raw_case = rec.get("case")
            case_val: Optional[str] = None
            if raw_case is not None:
                if not isinstance(raw_case, str) or not raw_case.strip():
                    raise ValueError(f"{loc}: field 'case' must be a non-empty string")
                case_val = raw_case.strip()

            if "status" in rec and rec["status"] is not None:
                raw_status = rec["status"]
                if not isinstance(raw_status, str) or not raw_status.strip():
                    raise ValueError(f"{loc}: field 'status' must be a non-empty string")
                status = raw_status.strip()
            else:
                status = "unknown"

            raw_role = rec.get("role")
            if raw_role is not None:
                if not isinstance(raw_role, str) or raw_role not in VALID_ITEM_ROLES:
                    raise ValueError(f"{loc}: field 'role' must be one of {list(VALID_ITEM_ROLES)}")
                role: Optional[str] = raw_role
            elif aid is not None and aid in ref_set:
                role = "reference"
            else:
                role = default_role

            raw_eq = rec.get("evidence_quality")
            if raw_eq is not None:
                if not isinstance(raw_eq, str) or raw_eq not in VALID_EVIDENCE_QUALITIES:
                    raise ValueError(
                        f"{loc}: field 'evidence_quality' must be one of {list(VALID_EVIDENCE_QUALITIES)}"
                    )
                eq: Optional[str] = raw_eq
            elif primitive == "eval_perf" and perf_evidence_quality is not None:
                eq = perf_evidence_quality
            else:
                eq = default_evidence_quality

            raw_target = rec.get("target")
            if raw_target is not None and not isinstance(raw_target, str):
                raise ValueError(f"{loc}: field 'target' must be a string")
            target = (raw_target.strip() if isinstance(raw_target, str) and raw_target.strip() else None) or default_target or src.name

            raw_title = rec.get("title")
            if raw_title is not None:
                if not isinstance(raw_title, str) or not raw_title.strip():
                    raise ValueError(f"{loc}: field 'title' must be a non-empty string")
                title = raw_title.strip()
            else:
                title = " ".join(p for p in (aid, primitive, case_val) if p) or primitive

            raw_start = rec.get("started_at") if "started_at" in rec else rec.get("start")
            raw_end = rec.get("ended_at") if "ended_at" in rec else rec.get("end")
            start_dt: Optional[datetime] = None
            end_dt: Optional[datetime] = None
            started_iso: Optional[str] = None
            ended_iso: Optional[str] = None
            if raw_start is not None:
                start_dt, started_iso = _parse_span_timestamp(raw_start, eff_offset, field="started_at", loc=loc)
            if raw_end is not None:
                end_dt, ended_iso = _parse_span_timestamp(raw_end, eff_offset, field="ended_at", loc=loc)
            if start_dt is not None and end_dt is not None and end_dt < start_dt:
                raise ValueError(f"{loc}: ended_at ({ended_iso}) precedes started_at ({started_iso})")

            raw_dur = None
            for dk in ("duration_s", "duration", "elapsed_s"):
                if dk in rec and rec[dk] is not None:
                    raw_dur = rec[dk]
                    break
            if raw_dur is not None:
                if not _is_finite_number(raw_dur) or float(raw_dur) < 0:
                    raise ValueError(f"{loc}: duration must be a finite non-negative number")
                duration_s: Optional[float] = round(float(raw_dur), 4)
                if start_dt is not None and end_dt is None:
                    end_dt = start_dt + timedelta(seconds=duration_s)
                    ended_iso = end_dt.isoformat()
                elif end_dt is not None and start_dt is None:
                    start_dt = end_dt - timedelta(seconds=duration_s)
                    started_iso = start_dt.isoformat()
            elif start_dt is not None and end_dt is not None:
                duration_s = round((end_dt - start_dt).total_seconds(), 4)
            else:
                duration_s = None

            metrics = rec.get("metrics")
            if metrics is not None and not isinstance(metrics, dict):
                raise ValueError(f"{loc}: field 'metrics' must be an object")
            measurements = rec.get("measurements")
            if measurements is not None:
                if not isinstance(measurements, list) or not all(isinstance(r, dict) for r in measurements):
                    raise ValueError(f"{loc}: field 'measurements' must be a list of objects")

            summary = rec.get("summary") if rec.get("summary") is not None else rec.get("detail")
            if summary is not None and not isinstance(summary, str):
                raise ValueError(f"{loc}: field 'summary'/'detail' must be a string")
            error = rec.get("error")
            if error is not None and not isinstance(error, str):
                raise ValueError(f"{loc}: field 'error' must be a string")

            raw_artifacts = rec.get("artifacts")
            if raw_artifacts is not None:
                if not isinstance(raw_artifacts, list) or not all(
                    isinstance(a, (str, dict)) for a in raw_artifacts
                ):
                    raise ValueError(f"{loc}: field 'artifacts' must be a list of strings or objects")
            # Keep fingerprint independent of current filesystem state (file existence/content changes)
            # by canonicalizing only the record-supplied artifact descriptors.
            artifact_descriptors = list(raw_artifacts) if raw_artifacts is not None else []

            raw_ts = rec.get("ts")
            ts_iso: Optional[str] = None
            if raw_ts is not None:
                _, ts_iso = _parse_span_timestamp(raw_ts, eff_offset, field="ts", loc=loc)
            else:
                ts_iso = ended_iso or started_iso
            ts_unknown = ts_iso is None

            rec_block_id = rec.get("block_id")
            if rec_block_id is not None:
                if not isinstance(rec_block_id, str) or not rec_block_id.strip():
                    raise ValueError(f"{loc}: field 'block_id' must be a non-empty string")
                rec_block_id = rec_block_id.strip()
            rec_iteration = rec.get("iteration")
            if rec_iteration is not None:
                if isinstance(rec_iteration, bool) or not isinstance(rec_iteration, int):
                    raise ValueError(f"{loc}: field 'iteration' must be an integer")
            rec_branch = rec.get("branch")
            if rec_branch is not None and not isinstance(rec_branch, str):
                raise ValueError(f"{loc}: field 'branch' must be a string")
            raw_actor = rec.get("actor")
            if raw_actor is not None:
                if not isinstance(raw_actor, str) or not raw_actor.strip():
                    raise ValueError(f"{loc}: field 'actor' must be a non-empty string")
                rec_actor: Optional[str] = raw_actor.strip()
            else:
                rec_actor = default_actor

            explicit_eid = rec.get("event_id")
            if explicit_eid is not None:
                if not isinstance(explicit_eid, str) or not explicit_eid.strip():
                    raise ValueError(f"{loc}: field 'event_id' must be a non-empty string")
                event_id = explicit_eid.strip()
            else:
                fingerprint = json.dumps(
                    {
                        "attempt_id": aid,
                        "phase": phase,
                        "primitive": primitive,
                        "case": case_val,
                        "title": title,
                        "status": status,
                        "role": role,
                        "evidence_quality": eq,
                        "ts": ts_iso,
                        "started_at": started_iso,
                        "ended_at": ended_iso,
                        "duration_s": duration_s,
                        "target": target,
                        "summary": summary or "",
                        "metrics": metrics or {},
                        "measurements": measurements or [],
                        "artifacts": artifact_descriptors,
                        "error": error or "",
                        "block_id": rec_block_id,
                        "iteration": rec_iteration,
                        "branch": rec_branch,
                        "actor": rec_actor,
                    },
                    sort_keys=True,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                base_digest = hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()[:16]
                occ_key = (src.name, base_digest)
                occ = seen_fingerprint_counts.get(occ_key, 0)
                seen_fingerprint_counts[occ_key] = occ + 1
                event_id = f"span-{base_digest}" if occ == 0 else f"span-{base_digest}-n{occ}"

            if event_id in existing_event_ids:
                skipped_duplicates += 1
                continue

            norm_artifacts = _normalize_artifacts(store, raw_artifacts)
            store.add_result(
                title=title,
                status=status,
                attempt_id=aid,
                primitive=primitive,
                metrics=metrics,
                measurements=measurements,
                summary=summary,
                error=error,
                artifacts=norm_artifacts,
                phase=phase,
                duration_s=duration_s,
                started_at=started_iso,
                ended_at=ended_iso,
                block_id=rec_block_id,
                iteration=rec_iteration,
                branch=rec_branch,
                actor=rec_actor,
                ts=ts_iso,
                event_id=event_id,
                target=target,
                evidence_quality=eq,
                case=case_val,
                role=role,
                ts_unknown=ts_unknown,
            )
            existing_event_ids.add(event_id)
            ingested += 1

    return {
        "ingested": ingested,
        "skipped_duplicates": skipped_duplicates,
        "skipped_filtered": skipped_filtered,
        "skipped_unknown": skipped_unknown,
        "unknown_attempts": unknown_attempts,
        "clock_offset_s": round(eff_offset, 6),
        "files": [str(p) for p in source_paths],
    }
