"""Standard ingestion contract and pluggable adapter loader.

Allows any workspace or external harness to feed existing experiment records,
benchmarks, or custom adapters into Agent Tracing without coupling the core.
"""

import importlib.util
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .store import TraceStore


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
            if any(k in att for k in ("status", "summary", "abandon_reason", "metrics")):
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
