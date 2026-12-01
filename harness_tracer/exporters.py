"""Terminal summary and Mermaid DAG exporters."""

import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Set
from zipfile import ZIP_DEFLATED, ZipFile

from .graph import build_dag
from .renderer import render_html
from .store import TraceStore


def _fmt_dur(seconds: float) -> str:
    if seconds < 1.0:
        return f"{seconds * 1000:.0f}ms"
    if seconds < 60.0:
        return f"{seconds:.1f}s"
    total_sec = int(round(seconds))
    mins, rem = divmod(total_sec, 60)
    return f"{mins}m{rem}s"


def _fmt_metrics(metrics: Dict[str, Any], limit: int = 3) -> str:
    if not metrics:
        return "-"
    parts = []
    for k, v in list(metrics.items())[:limit]:
        if isinstance(v, float):
            parts.append(f"{k}={v:.4g}")
        else:
            parts.append(f"{k}={v}")
    return ", ".join(parts)


def _fmt_tokens(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.2f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}k"
    return str(count)


def _attempt_measured_dur(att: Dict[str, Any]) -> float:
    stats = att.get("stats") or {}
    if stats.get("measured_duration_s") is not None:
        return float(stats["measured_duration_s"])
    if isinstance(att.get("measured_phase_summary"), dict):
        return sum(float(v) for v in att["measured_phase_summary"].values())
    ps = att.get("phase_summary")
    if isinstance(ps, dict) and ps:
        return sum(float(v) for k, v in ps.items() if k != "unattributed")
    return float(stats.get("total_duration_s") or 0.0)


def format_summary(dag: Dict[str, Any]) -> str:
    """Format a compact, human-readable terminal summary of the DAG and profiling."""
    meta = dag.get("meta", {})
    attempts = dag.get("attempts", [])
    edges = dag.get("edges", [])
    best_id = dag.get("best_attempt_id")
    best_verified_id = dag.get("best_verified_attempt_id")
    promoted_id = dag.get("promoted_attempt_id")
    promoted_info = dag.get("promoted_info") or {}
    selected_id = dag.get("selected_attempt_id")
    gp = dag.get("global_profiling", {})
    gu = dag.get("global_usage", {})

    lines: List[str] = []
    lines.append(f"Trace: {meta.get('title', '')} ({meta.get('trace_id', '')})")
    if meta.get("operator") or meta.get("target"):
        lines.append(f"Operator: {meta.get('operator', '-')} | Target: {meta.get('target', '-')}")
    tok_part = f" | Tokens: {_fmt_tokens(gu['total_tokens'])}" if gu.get("total_tokens") else ""
    measured = (
        float(gp["measured_total_s"])
        if gp.get("measured_total_s") is not None
        else sum(v for k, v in gp.get("by_phase", {}).items() if k != "unattributed")
    )
    timing = _fmt_dur(measured) if measured or any(a.get("timeline") for a in attempts) else "unknown"
    if best_id and best_verified_id and best_verified_id != best_id:
        best_part = f"Best: {best_id} (unverified) | Verified best: {best_verified_id}"
    else:
        best_part = f"Best: {best_id or '-'}"
    prom_part = f" | Promoted: {promoted_id}" if promoted_id else ""
    sel_part = f" | Selected: {selected_id}" if selected_id else ""
    lines.append(
        f"Attempts: {len(attempts)} | Edges: {len(edges)} | "
        f"{best_part}{prom_part}{sel_part} | Measured phase time: {timing}{tok_part}"
    )
    lines.append("")
    lines.append("Attempts (Global DAG):")
    if not attempts:
        lines.append("  (none)")
    for att in attempts:
        star = "*" if att["id"] == best_id else " "
        tags_inline = []
        if promoted_id and att["id"] == promoted_id:
            tags_inline.append("[promoted]")
        if selected_id and att["id"] == selected_id:
            tags_inline.append("[selected]")
        eq = att.get("evidence_quality")
        if eq in {"diagnostic", "insufficient", "blocked"}:
            tags_inline.append(f"[{eq}]")
        if att.get("blocked_events"):
            tags_inline.append("[blocked/timeout]")
        sel_tag = (" " + " ".join(tags_inline)) if tags_inline else ""
        st = att.get("status", "running")
        stats = att.get("stats", {})
        dur = _fmt_dur(_attempt_measured_dur(att)) if att.get("timeline") else "unknown"
        comp_str = "uncollected" if stats.get("compile_telemetry_status") == "uncollected" else str(stats.get("compile_count", 0))
        metrics_str = _fmt_metrics(att.get("metrics", {}))
        shown_keys = list(att.get("metrics", {}))[:3]
        sources = att.get("metric_sources", {})
        origins = {key: sources[key]["source"] for key in shown_keys if key in sources}
        if len(set(origins.values())) > 1:
            metrics_str += " [" + ", ".join(f"{key} from {source}" for key, source in origins.items()) + "]"
        att_tok = (att.get("usage") or {}).get("total_tokens", 0)
        tok_str = f", tok={_fmt_tokens(att_tok)}" if att_tok else ""
        lines.append(
            f"  {star} {att['id']:<5} [{st:<9}] {att['title']}{sel_tag} "
            f"(compiles={comp_str}, time={dur}{tok_str}, metrics: {metrics_str})"
        )
        if promoted_id and att["id"] == promoted_id and promoted_info.get("reason"):
            run_part = f" (run={promoted_info['run_id']})" if promoted_info.get("run_id") else ""
            lines.append(f"          promoted{run_part}: {promoted_info['reason']}")
        if att.get("abandon_reason"):
            lines.append(f"          abandoned: {att['abandon_reason']}")

    if edges:
        lines.append("")
        lines.append("Edges:")
        for e in edges:
            auto = " (auto)" if e.get("auto_inferred") else ""
            reason = f" — {e['reason']}" if e.get("reason") else ""
            lines.append(f"  {e['source']} --[{e['type']}{auto}]--> {e['target']}{reason}")

    by_phase = gp.get("by_phase", {})
    if by_phase:
        lines.append("")
        lines.append("Phase Profiling Summary:")
        total = gp.get("total_s", 0.0) or 1.0
        for pname, dur in by_phase.items():
            pct = (dur / total) * 100.0
            lines.append(f"  {pname:<16} {_fmt_dur(dur):>8}  ({pct:5.1f}%)")

    return "\n".join(lines)


_MERMAID_RESERVED = {"end", "subgraph", "graph", "flowchart", "class", "style", "click", "linkStyle", "classDef"}


def _mermaid_escape(text: str) -> str:
    return (
        text.replace('"', "'")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("#", "#35;")
    )


def _build_mermaid_id_map(attempt_ids: List[str]) -> Dict[str, str]:
    """Map arbitrary attempt IDs to collision-free Mermaid-safe node identifiers."""
    used: Set[str] = set()
    mapping: Dict[str, str] = {}
    seq = 1
    for aid in attempt_ids:
        if (
            re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", aid)
            and aid.lower() not in _MERMAID_RESERVED
            and aid not in used
        ):
            safe = aid
        else:
            while f"N{seq}" in used or f"N{seq}" in attempt_ids:
                seq += 1
            safe = f"N{seq}"
            seq += 1
        used.add(safe)
        mapping[aid] = safe
    return mapping


def export_mermaid(dag: Dict[str, Any]) -> str:
    """Export the Global Attempt DAG as a Mermaid flowchart."""
    lines: List[str] = ["flowchart LR"]
    best_id = dag.get("best_attempt_id")
    attempts = dag.get("attempts", [])
    id_map = _build_mermaid_id_map([att["id"] for att in attempts])

    for att in attempts:
        aid = att["id"]
        mid = id_map[aid]
        stats = att.get("stats", {})
        metrics_str = _fmt_metrics(att.get("metrics", {}), limit=2)
        star = "★ " if aid == best_id else ""
        att_time = _fmt_dur(_attempt_measured_dur(att)) if att.get("timeline") else "unknown"
        label = (
            f"{star}{_mermaid_escape(aid)}: {_mermaid_escape(att['title'])}"
            f"<br/>[{_mermaid_escape(att.get('status', 'running'))}] compiles={stats.get('compile_count', 0)} "
            f"time={att_time}"
        )
        if metrics_str != "-":
            label += f"<br/>{_mermaid_escape(metrics_str)}"
        lines.append(f'    {mid}["{label}"]')

    for e in dag.get("edges", []):
        src = id_map.get(e["source"])
        dst = id_map.get(e["target"])
        if not src or not dst:
            continue
        arrow = "-.->" if e.get("kind") == "code" else "-->"
        elabel = _mermaid_escape(e.get("label") or e.get("type", ""))
        if e.get("reason"):
            short_reason = _mermaid_escape(e["reason"][:36])
            elabel = f"{elabel}: {short_reason}"
        lines.append(f'    {src} {arrow}|"{elabel}"| {dst}')

    return "\n".join(lines)


def export_bundle(store: TraceStore, output: Path) -> None:
    """Write a portable trace with its locally stored evidence and offline viewer."""
    output = output.resolve()
    if store.base_dir == output or store.base_dir in output.parents:
        raise ValueError("Choose a bundle path outside the trace store")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as stream:
        temp = Path(stream.name)
    try:
        with store._shared_lock(), ZipFile(temp, "w", ZIP_DEFLATED) as archive:
            dag = build_dag(store)
            tid = dag["meta"]["trace_id"]
            root = f".agent-tracing/traces/{tid}/"
            archive.writestr(".agent-tracing/current", tid + "\n")
            archive.writestr(root + "index.html", render_html(dag))
            for path in (store.meta_path, store.events_path, store.current_attempts_path):
                if path.is_file():
                    archive.write(path, root + path.name)
            for path in sorted(store.artifacts_dir.glob("*")):
                if path.is_file() and not path.is_symlink():
                    archive.write(path, root + "artifacts/" + path.name)
        temp.replace(output)
    finally:
        temp.unlink(missing_ok=True)
