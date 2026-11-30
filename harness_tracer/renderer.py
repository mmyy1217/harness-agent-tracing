"""Self-contained offline interactive HTML DAG & Phase Profiling renderer.

Zero external CDN dependencies. Embeds the materialized DAG JSON and renders:
1. Studio-grade Interactive Top-to-Bottom Tree/DAG Canvas (emissive dark aesthetic,
   adaptive card heights, barycenter tree layout, zoom-to-cursor, pan/click separation,
   auto fit-to-view, distinct code vs causal edges with custom hover tooltips).
2. Resizable White-Box Detail Drawer (drag splitter handle, loop/tree blocks +
   nested/empty blocks + auto-folded iterations, primitive visual buckets, phase timing).
3. Global Phase Profiling Panel (session-wide & per-attempt timing breakdown).
"""

import html as html_lib
import json
import math
from typing import Any, Dict, Optional


def _sanitize_json_value(val: Any) -> Any:
    if isinstance(val, float):
        return val if math.isfinite(val) else None
    if isinstance(val, dict):
        return {k: _sanitize_json_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_sanitize_json_value(v) for v in val]
    return val


def render_html(dag: Dict[str, Any], live_api: Optional[str] = None) -> str:
    title = html_lib.escape(dag.get("meta", {}).get("title") or "Agent Tracing DAG")
    # Safely escape </script> inside embedded JSON and disallow non-finite floats (NaN/Infinity)
    safe_dag = _sanitize_json_value(dag)
    dag_json = json.dumps(safe_dag, ensure_ascii=False, allow_nan=False).replace("</", "<\\/")
    live_js = json.dumps(live_api) if live_api else "null"
    return (
        _HTML_TEMPLATE.replace("__TITLE__", title)
        .replace("__DAG_JSON__", dag_json)
        .replace("__LIVE_API__", live_js)
    )


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>__TITLE__ — Agent Tracing</title>
<style>
  :root {
    --bg: #0b101b;
    --bg-grid: rgba(148, 163, 184, 0.16);
    --surface: #131b2e;
    --surface-2: #1b253d;
    --surface-glass: rgba(19, 27, 46, 0.84);
    --border: rgba(148, 163, 184, 0.18);
    --border-strong: rgba(148, 163, 184, 0.34);
    --text: #e2e8f0;
    --text-bright: #f8fafc;
    --muted: #94a3b8;
    --accent: #3b82f6;
    --accent-glow: rgba(59, 130, 246, 0.35);
    --pass: #10b981;
    --fail: #ef4444;
    --warn: #f59e0b;
    --purple: #a78bfa;
    --radius: 11px;
    --shadow: 0 8px 24px rgba(2, 6, 23, 0.45);
  }
  * { box-sizing: border-box; }
  html, body {
    margin: 0; padding: 0; height: 100%;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
    background: var(--bg); color: var(--text); font-size: 13px;
    -webkit-font-smoothing: antialiased;
  }
  body { display: flex; flex-direction: column; overflow: hidden; }
  body.resizing-drawer { cursor: col-resize !important; user-select: none !important; }
  body.panning-canvas { cursor: grabbing !important; user-select: none !important; }

  /* Header */
  header {
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 9px 16px; background: var(--surface); border-bottom: 1px solid var(--border);
    flex-shrink: 0; flex-wrap: wrap; z-index: 20;
  }
  .brand { display: flex; align-items: center; gap: 9px; flex-wrap: wrap; }
  .brand h1 { margin: 0; font-size: 14.5px; font-weight: 700; color: var(--text-bright); letter-spacing: 0.01em; }
  .pill {
    display: inline-flex; align-items: center; gap: 4px;
    padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600;
    background: var(--surface-2); color: var(--muted); border: 1px solid var(--border);
  }
  .pill.best {
    background: rgba(245, 158, 11, 0.16); color: #fbbf24;
    border-color: rgba(245, 158, 11, 0.45);
    box-shadow: 0 0 12px rgba(245, 158, 11, 0.18);
  }
  .toolbar { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
  button, select {
    font: inherit; font-size: 12px; padding: 5px 10px; border-radius: 7px;
    border: 1px solid var(--border); background: var(--surface-2); color: var(--text);
    cursor: pointer; transition: all 0.14s ease;
  }
  button:hover, select:hover { border-color: var(--border-strong); background: #23304f; color: var(--text-bright); }
  button.active {
    background: rgba(59, 130, 246, 0.2); color: #93c5fd;
    border-color: rgba(59, 130, 246, 0.65);
    box-shadow: 0 0 12px rgba(59, 130, 246, 0.22);
  }
  .tabs { display: inline-flex; background: #0d1424; padding: 2px; border-radius: 8px; border: 1px solid var(--border); }
  .tabs button { border: none; background: transparent; padding: 4px 12px; border-radius: 6px; color: var(--muted); box-shadow: none; }
  .tabs button.active { background: var(--surface-2); color: var(--text-bright); font-weight: 600; }

  /* Main layout */
  .main { display: flex; flex: 1; min-height: 0; position: relative; }
  .viewport {
    flex: 1; min-width: 240px; position: relative; overflow: hidden;
    cursor: grab;
    background-color: var(--bg);
    background-image:
      radial-gradient(circle at 50% 0%, rgba(59, 130, 246, 0.08), transparent 55%),
      radial-gradient(var(--bg-grid) 1.1px, transparent 1.1px);
    background-size: 100% 100%, 24px 24px;
  }
  .viewport.dragging { cursor: grabbing; }
  .canvas-stage { position: absolute; top: 0; left: 0; transform-origin: 0 0; will-change: transform; }
  svg.edges-layer { position: absolute; top: 0; left: 0; overflow: visible; pointer-events: none; }
  svg.edges-layer path.edge-hit { pointer-events: stroke; cursor: pointer; }
  svg.edges-layer path.edge-line { pointer-events: none; transition: opacity 0.16s, stroke-width 0.16s, filter 0.16s; stroke-linecap: round; stroke-linejoin: round; }
  svg.edges-layer g.edge-group:hover path.edge-line { stroke-width: 3.2px; filter: drop-shadow(0 0 7px currentColor); }
  svg.edges-layer .edge-pill-bg { fill: #0d1424; stroke-width: 1px; pointer-events: none; }
  svg.edges-layer .edge-label {
    font-size: 10px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    fill: #e2e8f0; font-weight: 600;
    pointer-events: none; dominant-baseline: central;
  }

  /* Edge Hover Tooltip */
  .edge-tooltip {
    position: fixed; z-index: 60; pointer-events: none; max-width: 340px;
    background: rgba(15, 23, 42, 0.96); color: var(--text-bright);
    border: 1px solid var(--border-strong); border-radius: 8px;
    padding: 7px 10px; font-size: 11.5px; line-height: 1.45;
    box-shadow: 0 12px 28px rgba(0, 0, 0, 0.55); backdrop-filter: blur(8px);
    display: none;
  }
  .edge-tooltip .et-head { font-weight: 700; margin-bottom: 2px; color: #93c5fd; }

  /* Attempt Node Cards (Shader/Studio Node Style) */
  .node-card {
    position: absolute; width: 256px;
    background: linear-gradient(180deg, #172138 0%, #121a2d 100%);
    border: 1.5px solid var(--border); border-radius: var(--radius);
    box-shadow: var(--shadow), inset 0 1px 0 rgba(255, 255, 255, 0.05);
    padding: 10px 12px 0 12px;
    cursor: pointer; user-select: none; overflow: visible;
    transition: box-shadow 0.15s ease, opacity 0.16s ease, border-color 0.15s ease, transform 0.12s ease;
  }
  .node-card:hover {
    border-color: rgba(148, 163, 184, 0.45);
    box-shadow: 0 12px 28px rgba(2, 6, 23, 0.6), 0 0 18px rgba(59, 130, 246, 0.16);
    z-index: 4;
  }
  .node-card.selected {
    border-color: var(--accent);
    box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.5), 0 0 26px var(--accent-glow), var(--shadow);
    z-index: 6;
  }
  .node-card.dimmed { opacity: 0.2; }
  .node-card.best-node {
    border-color: rgba(245, 158, 11, 0.75);
    box-shadow: 0 0 22px rgba(245, 158, 11, 0.2), var(--shadow);
  }
  .node-card.best-node.selected {
    border-color: #fbbf24;
    box-shadow: 0 0 0 2px rgba(251, 191, 36, 0.55), 0 0 28px rgba(245, 158, 11, 0.35), var(--shadow);
  }
  /* Port Sockets */
  .node-port {
    position: absolute; width: 8px; height: 8px; border-radius: 50%;
    background: #1e293b; border: 1.5px solid #64748b; pointer-events: none;
    transition: border-color 0.15s, background 0.15s;
  }
  .node-card.selected .node-port { border-color: #60a5fa; background: #1d4ed8; }
  .node-port.port-in-tb { top: -5px; left: 50%; transform: translateX(-50%); }
  .node-port.port-out-tb { bottom: -5px; left: 50%; transform: translateX(-50%); }
  .node-port.port-in-lr { left: -5px; top: 50%; transform: translateY(-50%); }
  .node-port.port-out-lr { right: -5px; top: 50%; transform: translateY(-50%); }

  .node-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; margin-bottom: 5px; }
  .node-id { font-weight: 700; font-size: 12px; color: #93c5fd; display: flex; align-items: center; gap: 4px; }
  .node-card.best-node .node-id { color: #fbbf24; }
  .status-badge {
    font-size: 10px; font-weight: 700; padding: 1.5px 7px; border-radius: 999px; text-transform: uppercase;
    letter-spacing: 0.02em;
  }
  .st-improved { background: rgba(16, 185, 129, 0.2); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.42); }
  .st-passed { background: rgba(56, 189, 248, 0.14); color: #7dd3fc; border: 1px solid rgba(56, 189, 248, 0.34); }
  .st-failed, .st-fail, .st-error { background: rgba(239, 68, 68, 0.18); color: #f87171; border: 1px solid rgba(239, 68, 68, 0.35); }
  .st-abandoned, .st-regressed { background: rgba(245, 158, 11, 0.16); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.35); }
  .st-running { background: rgba(59, 130, 246, 0.2); color: #60a5fa; border: 1px solid rgba(59, 130, 246, 0.4); }
  .st-ok, .st-info, .st-neutral { background: rgba(148, 163, 184, 0.16); color: #cbd5e1; border: 1px solid rgba(148, 163, 184, 0.3); }

  .node-title { font-weight: 600; font-size: 13px; line-height: 1.38; margin-bottom: 7px; word-break: break-word; color: var(--text-bright); }
  .metric-row { display: flex; flex-wrap: wrap; gap: 4px; margin-bottom: 8px; }
  .metric-chip {
    font-size: 11px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    background: rgba(15, 23, 42, 0.72); border: 1px solid rgba(148, 163, 184, 0.16);
    padding: 1.5px 6px; border-radius: 5px; color: #cbd5e1;
  }
  .node-foot {
    display: flex; align-items: center; justify-content: space-between;
    font-size: 11px; color: var(--muted); padding-bottom: 8px;
  }
  .phase-strip {
    display: flex; height: 4px; margin: 0 -12px;
    background: rgba(15, 23, 42, 0.8);
    border-radius: 0 0 calc(var(--radius) - 1.5px) calc(var(--radius) - 1.5px);
    overflow: hidden;
  }
  .phase-seg { height: 100%; }

  /* Floating Legend & Zoom HUD */
  .legend {
    position: absolute; bottom: 14px; left: 14px; background: var(--surface-glass);
    border: 1px solid var(--border); border-radius: 9px; padding: 7px 12px;
    display: flex; gap: 12px; flex-wrap: wrap; font-size: 11px; color: var(--muted);
    box-shadow: var(--shadow); backdrop-filter: blur(10px); z-index: 10;
  }
  .legend-item { display: flex; align-items: center; gap: 5px; }
  .legend-line { width: 18px; height: 2.5px; display: inline-block; border-radius: 1px; }
  .legend-line.dashed-blue { border-top: 2px dashed #60a5fa; background: none; height: 0; }
  .legend-line.dashed-red { border-top: 2px dashed #ef4444; background: none; height: 0; }

  .zoom-hud {
    position: absolute; bottom: 14px; right: 14px; z-index: 10;
    display: inline-flex; align-items: center; gap: 2px;
    background: var(--surface-glass); border: 1px solid var(--border);
    border-radius: 9px; padding: 3px; box-shadow: var(--shadow); backdrop-filter: blur(10px);
  }
  .zoom-hud button {
    border: none; background: transparent; padding: 4px 8px; border-radius: 6px;
    font-size: 12px; font-weight: 600; color: var(--text); min-width: 28px;
  }
  .zoom-hud button:hover { background: rgba(148, 163, 184, 0.16); }
  .zoom-hud .zoom-pct { font-family: ui-monospace, monospace; font-size: 11px; color: var(--muted); min-width: 46px; text-align: center; }

  /* Resizable Splitter Handle */
  .drawer-resizer {
    width: 6px; cursor: col-resize; flex-shrink: 0; position: relative; z-index: 15;
    background: transparent; transition: background 0.15s;
  }
  .drawer-resizer::after {
    content: ""; position: absolute; top: 0; bottom: 0; left: 2px; width: 2px;
    background: var(--border); transition: background 0.15s, box-shadow 0.15s;
  }
  .drawer-resizer:hover::after, body.resizing-drawer .drawer-resizer::after {
    background: var(--accent); box-shadow: 0 0 10px var(--accent-glow);
  }
  .drawer-resizer.hidden { display: none; }

  /* Detail Drawer */
  .drawer {
    width: 480px; min-width: 300px; max-width: 78vw;
    background: var(--surface);
    display: flex; flex-direction: column; min-height: 0;
    box-shadow: -8px 0 28px rgba(2, 6, 23, 0.45);
    flex-shrink: 0; z-index: 12;
  }
  .drawer.hidden { display: none; }
  .drawer-head {
    padding: 13px 16px; border-bottom: 1px solid var(--border);
    display: flex; align-items: flex-start; justify-content: space-between; gap: 10px;
  }
  .drawer-title-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 4px; }
  .drawer-head h2 { margin: 0; font-size: 15px; color: var(--text-bright); }
  .drawer-tabs {
    display: flex; gap: 4px; padding: 8px 16px; border-bottom: 1px solid var(--border);
    background: #0f1627; flex-shrink: 0; flex-wrap: wrap;
  }
  .drawer-tabs button { font-size: 11px; padding: 4px 10px; }
  .drawer-body { flex: 1; overflow-y: auto; padding: 14px 16px; display: flex; flex-direction: column; gap: 12px; }
  .section { border: 1px solid var(--border); border-radius: 9px; padding: 11px 12px; background: rgba(15, 23, 42, 0.55); }
  .section-title {
    font-size: 11px; font-weight: 700; color: var(--muted); text-transform: uppercase;
    letter-spacing: 0.04em; margin-bottom: 8px; display: flex; justify-content: space-between; align-items: center;
  }

  /* Primitive Item Cards */
  .item-card {
    border: 1px solid var(--border); border-left: 3px solid var(--accent);
    border-radius: 7px; padding: 8px 10px; margin-bottom: 6px; background: var(--surface);
  }
  .item-card[data-attempt-id]:hover { border-color: var(--border-strong); background: var(--surface-2); }
  .item-top { display: flex; align-items: center; justify-content: space-between; gap: 6px; margin-bottom: 3px; }
  .prim-badge {
    font-size: 10.5px; font-weight: 700; padding: 1px 6px; border-radius: 4px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    display: inline-flex; align-items: center; gap: 4px;
  }
  .trigger-cmd {
    font-size: 10px; font-weight: 400; color: var(--muted); opacity: 0.85;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  }
  .item-title { font-weight: 600; font-size: 12.5px; color: var(--text-bright); }
  .item-meta { font-size: 11px; color: var(--muted); margin-top: 3px; word-break: break-all; }
  .item-meta code { background: rgba(148, 163, 184, 0.14); padding: 1px 4px; border-radius: 4px; color: #cbd5e1; }
  .artifact-link {
    display: inline-block; background: rgba(59, 130, 246, 0.14); border: 1px solid rgba(59, 130, 246, 0.35);
    color: #93c5fd; text-decoration: none; padding: 1px 6px; border-radius: 4px; font-family: ui-monospace, monospace;
    font-size: 10.5px; transition: all 0.12s;
  }
  .artifact-link:hover { background: rgba(59, 130, 246, 0.28); color: #dbeafe; }
  .meas-wrap { overflow-x: auto; margin-top: 6px; border: 1px solid var(--border); border-radius: 6px; }
  .meas-table { width: 100%; border-collapse: collapse; font-size: 11.5px; }
  .meas-table th, .meas-table td { padding: 4px 8px; border-bottom: 1px solid rgba(148,163,184,0.14); white-space: nowrap; text-align: left; }
  .meas-table th { background: rgba(15,23,42,0.55); color: var(--muted); font-weight: 600; font-size: 11px; }
  .meas-table tr:last-child td { border-bottom: none; }
  .meas-table td.num, .meas-table th.num { text-align: right; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  .meas-table td.primary-col, .meas-table th.primary-col { color: #93c5fd; font-weight: 600; }
  .overview-row { margin-top: 6px; line-height: 1.55; white-space: pre-wrap; word-break: break-word; }
  .overview-row:first-of-type { margin-top: 0; }
  .overview-label { color: #93c5fd; font-weight: 600; margin-right: 4px; }
  .code-shortcut {
    margin-top: 8px; padding: 6px 10px; border-radius: 6px;
    background: rgba(59, 130, 246, 0.1); border: 1px solid rgba(59, 130, 246, 0.3);
    display: flex; justify-content: space-between; align-items: center; gap: 8px;
    font-size: 12px; cursor: pointer; width: 100%; color: var(--text-bright); text-align: left;
  }
  .code-shortcut:hover { background: rgba(59, 130, 246, 0.18); border-color: rgba(96, 165, 250, 0.55); }
  .diff-card { border: 1px solid var(--border); border-radius: 8px; overflow: hidden; margin-bottom: 12px; background: rgba(15, 23, 42, 0.45); }
  .diff-head {
    display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap;
    padding: 7px 10px; background: rgba(30, 41, 59, 0.85); border-bottom: 1px solid var(--border);
    font-size: 12px;
  }
  .diff-path { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-weight: 600; color: var(--text-bright); word-break: break-all; }
  .diff-stat-add { color: #4ade80; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-weight: 600; }
  .diff-stat-del { color: #f87171; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-weight: 600; }
  .code-mode-btn {
    padding: 2px 8px; border-radius: 4px; font-size: 11px; cursor: pointer;
    background: rgba(15, 23, 42, 0.6); color: var(--muted); border: 1px solid var(--border);
  }
  .code-mode-btn.active { background: rgba(59, 130, 246, 0.25); color: #dbeafe; border-color: rgba(96, 165, 250, 0.55); }
  .diff-pre {
    margin: 0; padding: 6px 0; overflow-x: auto; font-size: 11.5px; line-height: 1.5;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; max-height: 460px; overflow-y: auto;
  }
  .diff-line { display: block; padding: 0 10px; white-space: pre; }
  .diff-add { background: rgba(16, 185, 129, 0.14); color: #86efac; }
  .diff-del { background: rgba(239, 68, 68, 0.14); color: #fca5a5; }
  .diff-hunk { background: rgba(59, 130, 246, 0.14); color: #93c5fd; font-weight: 600; }
  .diff-meta { color: var(--muted); font-weight: 600; }
  .diff-ctx { color: var(--text); }
  .code-ln { display: inline-block; width: 38px; text-align: right; padding-right: 10px; color: var(--muted); user-select: none; opacity: 0.7; }
  .code-note-item { padding: 8px 10px; border-left: 3px solid #3b82f6; background: rgba(30, 41, 59, 0.55); border-radius: 0 6px 6px 0; margin-bottom: 8px; }
  .code-note-title { font-weight: 600; font-size: 12.5px; color: var(--text-bright); }
  .code-note-body { margin-top: 4px; font-size: 12px; line-height: 1.6; color: var(--text); white-space: pre-wrap; word-break: break-word; }
  .item-error {
    margin-top: 5px; padding: 6px 8px; border-radius: 5px;
    background: rgba(239, 68, 68, 0.12); border: 1px solid rgba(239, 68, 68, 0.3);
    color: #fca5a5; font-family: ui-monospace, monospace; font-size: 11px; white-space: pre-wrap;
  }

  /* Loop & Tree Blocks */
  .block-box {
    border: 1.5px solid var(--border-strong); border-radius: 8px;
    background: rgba(15, 23, 42, 0.65); padding: 9px 10px; margin-bottom: 8px;
  }
  .block-box.loop { border-color: rgba(59, 130, 246, 0.45); background: rgba(30, 58, 138, 0.14); }
  .block-box.tree { border-color: rgba(167, 139, 250, 0.45); background: rgba(76, 29, 149, 0.14); }
  .block-box.custom { border-color: rgba(236, 72, 153, 0.45); background: rgba(131, 24, 67, 0.14); }
  .block-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; margin-bottom: 6px; flex-wrap: wrap; }
  .block-kind {
    font-size: 10px; font-weight: 700; padding: 1px 6px; border-radius: 4px; text-transform: uppercase;
  }
  .block-kind.loop { background: rgba(59, 130, 246, 0.22); color: #93c5fd; }
  .block-kind.tree { background: rgba(167, 139, 250, 0.22); color: #c4b5fd; }
  .block-kind.custom { background: rgba(236, 72, 153, 0.22); color: #f9a8d4; }
  .iter-strip { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin: 4px 0 2px 0; font-size: 11px; }
  .iter-pill {
    display: inline-flex; align-items: center; gap: 5px; padding: 4px 9px; border-radius: 7px;
    font-size: 11.5px; font-weight: 600; border: 1px solid var(--border); background: var(--surface);
    color: var(--text); cursor: pointer; transition: all 0.14s;
  }
  .iter-pill:hover { border-color: var(--border-strong); background: var(--surface-2); color: var(--text-bright); }
  .iter-pill.active {
    border-color: rgba(59, 130, 246, 0.8); background: rgba(59, 130, 246, 0.2);
    color: var(--text-bright); box-shadow: 0 0 12px rgba(59, 130, 246, 0.22);
  }
  .iter-pill .iter-hint { font-size: 10.5px; color: var(--muted); font-weight: 500; }
  .iter-pill.active .iter-hint { color: #cbd5e1; }
  .expand-caret {
    display: inline-flex; align-items: center; justify-content: center;
    font-size: 11px; color: var(--muted); margin-left: 2px;
    transition: transform 0.16s ease, color 0.16s ease;
  }
  .iter-pill:hover .expand-caret, .branch-tab:hover .expand-caret, .single-run-pill:hover .expand-caret { color: var(--text-bright); }
  .iter-pill.active .expand-caret, .branch-tab.active .expand-caret, .single-run-pill.active .expand-caret {
    transform: rotate(180deg); color: #93c5fd;
  }
  .single-run-pill {
    display: inline-flex; align-items: center; gap: 7px; flex-wrap: wrap; max-width: 100%;
    padding: 5px 10px; border-radius: 7px; border: 1px solid var(--border);
    background: var(--surface); color: var(--text); font-size: 11.5px; font-weight: 600;
    cursor: pointer; transition: all 0.14s;
  }
  .single-run-pill:hover { border-color: var(--border-strong); background: var(--surface-2); color: var(--text-bright); }
  .single-run-pill.active {
    border-color: rgba(59, 130, 246, 0.75); background: rgba(59, 130, 246, 0.16);
    color: var(--text-bright); box-shadow: 0 0 12px rgba(59, 130, 246, 0.18);
  }
  .single-run-left { display: inline-flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .single-run-right { display: inline-flex; align-items: center; gap: 5px; font-size: 10.5px; color: var(--muted); font-weight: 500; }
  .iter-arrow { color: var(--muted); font-size: 10px; user-select: none; }
  .iter-panel { background: var(--surface); border: 1px solid var(--border); border-radius: 7px; padding: 8px 9px; margin-top: 7px; }
  .iter-panel-head { display: flex; align-items: center; justify-content: space-between; font-size: 11px; color: var(--muted); margin-bottom: 6px; }
  .branch-tabs { display: flex; gap: 6px; flex-wrap: wrap; margin: 6px 0 8px 0; }
  .branch-tab {
    display: inline-flex; align-items: center; gap: 6px; padding: 5px 9px; border-radius: 7px;
    background: var(--surface); border: 1px solid var(--border); color: var(--text);
    font-size: 11.5px; font-weight: 600; cursor: pointer; transition: all 0.14s;
  }
  .branch-tab:hover { border-color: var(--border-strong); background: var(--surface-2); }
  .branch-tab.active {
    border-color: rgba(167, 139, 250, 0.75); background: rgba(124, 58, 237, 0.2);
    color: var(--text-bright); box-shadow: 0 0 12px rgba(139, 92, 246, 0.2);
  }
  .branch-tab .br-metric { font-family: ui-monospace, monospace; font-size: 10.5px; color: var(--muted); }
  .branch-panel { background: var(--surface); border: 1px solid var(--border); border-radius: 7px; padding: 8px 9px; }

  /* Profiling Panel */
  .profiling-view { flex: 1; overflow-y: auto; padding: 20px 24px; max-width: 1100px; margin: 0 auto; width: 100%; }
  .profiling-view.hidden { display: none; }
  .bar-row { display: grid; grid-template-columns: 130px 1fr 100px; align-items: center; gap: 10px; margin-bottom: 8px; }
  .bar-track { height: 14px; background: var(--surface-2); border-radius: 999px; overflow: hidden; }
  .bar-fill { height: 100%; border-radius: 999px; }
  .stack-bar { display: flex; height: 18px; border-radius: 6px; overflow: hidden; background: var(--surface-2); }
  .empty-state { padding: 48px; text-align: center; color: var(--muted); }

  /* Timeline Waterfall View */
  .timeline-view {
    flex: 1; min-width: 240px; display: flex; flex-direction: column; min-height: 0;
    background: var(--bg); overflow: hidden;
  }
  .timeline-view.hidden { display: none; }
  .tl-toolbar {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    padding: 8px 16px; background: #0f1627; border-bottom: 1px solid var(--border); flex-shrink: 0;
  }
  .tl-legend { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; font-size: 11px; color: var(--muted); }
  .tl-legend-item { display: inline-flex; align-items: center; gap: 5px; }
  .tl-dot { width: 9px; height: 9px; border-radius: 3px; display: inline-block; }
  .tl-controls { display: inline-flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .tl-playhead-pill {
    display: inline-flex; align-items: center; gap: 6px;
    padding: 2px 8px; border-radius: 999px; font-size: 11px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    background: rgba(244, 63, 94, 0.14); border: 1px solid rgba(244, 63, 94, 0.45);
    color: #fda4af;
  }
  .tl-playhead-clear {
    background: transparent; border: none; color: #fda4af; padding: 0 2px;
    font-size: 12px; line-height: 1; cursor: pointer;
  }
  .tl-playhead-clear:hover { background: transparent; color: #fff1f2; }
  .tl-scroll {
    flex: 1; overflow: auto; position: relative;
    overscroll-behavior-x: contain;
    -webkit-overflow-scrolling: touch;
  }
  .tl-scroll.panning { cursor: grabbing; user-select: none; }
  .tl-grid-wrap { position: relative; min-width: 100%; }
  .tl-ruler-row {
    position: sticky; top: 0; z-index: 10; display: flex; height: 36px;
    background: #10182b; border-bottom: 1px solid var(--border-strong);
  }
  .tl-corner {
    position: sticky; left: 0; z-index: 12; width: 230px; flex-shrink: 0;
    padding: 0 12px; display: flex; align-items: center; justify-content: space-between;
    font-size: 11px; font-weight: 700; color: var(--muted); text-transform: uppercase;
    background: #10182b; border-right: 1px solid var(--border-strong);
  }
  .tl-ruler-track {
    position: relative; z-index: 1; flex-shrink: 0; height: 100%;
    cursor: col-resize; user-select: none;
  }
  .tl-tick {
    position: absolute; top: 0; bottom: 0; border-left: 1px solid rgba(148, 163, 184, 0.22);
    padding-left: 5px; font-size: 10.5px; font-family: ui-monospace, monospace; color: var(--muted);
    display: flex; align-items: center; white-space: nowrap; pointer-events: none;
  }
  .tl-break-head {
    position: absolute; top: 0; bottom: 0; z-index: 2;
    background: repeating-linear-gradient(
      -45deg, rgba(148, 163, 184, 0.11), rgba(148, 163, 184, 0.11) 4px,
      rgba(15, 23, 42, 0.42) 4px, rgba(15, 23, 42, 0.42) 8px
    );
    border-left: 1px solid rgba(148, 163, 184, 0.26);
    border-right: 1px solid rgba(148, 163, 184, 0.26);
    display: flex; align-items: center; justify-content: center;
    font-size: 11px; font-weight: 700; color: #cbd5e1; letter-spacing: 0.08em; cursor: pointer;
    transition: background-color 0.12s, color 0.12s;
  }
  .tl-break-head:hover { background-color: rgba(59, 130, 246, 0.22); color: #f8fafc; }
  .tl-row {
    display: flex; min-height: 52px; border-bottom: 1px solid var(--border);
    transition: background 0.12s;
  }
  .tl-row:nth-child(even) { background: rgba(19, 27, 46, 0.35); }
  .tl-row:hover { background: rgba(59, 130, 246, 0.06); }
  .tl-row.selected { background: rgba(59, 130, 246, 0.13); }
  .tl-session-cell {
    position: sticky; left: 0; z-index: 8; width: 230px; flex-shrink: 0;
    padding: 7px 12px; background: var(--surface); border-right: 1px solid var(--border-strong);
    cursor: pointer; display: flex; flex-direction: column; justify-content: center; gap: 3px;
  }
  .tl-row.selected .tl-session-cell { background: #192642; border-left: 3px solid var(--accent); padding-left: 9px; }
  .tl-session-top { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
  .tl-session-id { font-weight: 700; font-size: 12px; color: #93c5fd; }
  .tl-session-title {
    font-size: 11px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .tl-lane { position: relative; flex-shrink: 0; min-height: 52px; cursor: crosshair; user-select: none; }
  .tl-gridline {
    position: absolute; top: 0; bottom: 0; z-index: 0; border-left: 1px solid rgba(148, 163, 184, 0.11);
    pointer-events: none;
  }
  .tl-break-band {
    position: absolute; top: 0; bottom: 0; z-index: 1; cursor: pointer;
    background: repeating-linear-gradient(
      -45deg, rgba(148, 163, 184, 0.06), rgba(148, 163, 184, 0.06) 4px,
      transparent 4px, transparent 8px
    );
    border-left: 1px solid rgba(148, 163, 184, 0.18);
    border-right: 1px solid rgba(148, 163, 184, 0.18);
    transition: background-color 0.12s;
  }
  .tl-break-band:hover { background-color: rgba(59, 130, 246, 0.14); }
  .tl-bar {
    position: absolute; top: 12px; height: 26px; min-width: 2px; border-radius: 3px; z-index: 3;
    cursor: pointer; display: flex; align-items: center; padding: 0 6px; overflow: hidden;
    font-size: 10.5px; font-weight: 600; color: #f8fafc; white-space: nowrap;
    border: none;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.15), inset -1px 0 0 rgba(11, 16, 27, 0.65), 0 1px 3px rgba(2, 6, 23, 0.35);
    transition: filter 0.12s, box-shadow 0.12s;
  }
  .tl-bar:hover {
    filter: brightness(1.16);
    box-shadow: inset 0 0 0 1px rgba(255, 255, 255, 0.55), 0 3px 10px rgba(2, 6, 23, 0.6); z-index: 5;
  }
  .tl-bar.source-phase { opacity: 0.84; z-index: 2; }
  .tl-bar.has-break { background-image: linear-gradient(90deg, rgba(255,255,255,0) 44%, rgba(11,16,27,0.38) 50%, rgba(255,255,255,0) 56%); }
  .tl-bar-text { overflow: hidden; text-overflow: ellipsis; text-shadow: 0 1px 2px rgba(0, 0, 0, 0.55); }
  .tl-playhead-line {
    position: absolute; top: 36px; bottom: 0; width: 1.5px; z-index: 7; pointer-events: none;
    background: #f43f5e; box-shadow: 0 0 8px rgba(244, 63, 94, 0.5);
    transform: translateX(-0.75px);
  }
  .tl-playhead-cap {
    position: absolute; top: 0; bottom: 0; z-index: 5; pointer-events: none;
  }
  .tl-playhead-head {
    position: absolute; top: 0; left: -6px; width: 12px; height: 11px;
    background: #f43f5e; clip-path: polygon(0 0, 100% 0, 100% 55%, 50% 100%, 0 55%);
    filter: drop-shadow(0 1px 3px rgba(2, 6, 23, 0.7));
  }
  .tl-playhead-stem {
    position: absolute; top: 10px; bottom: 0; left: -0.75px; width: 1.5px; background: #f43f5e;
  }
  .tl-playhead-tag {
    position: absolute; top: 8px; left: 8px; padding: 1px 6px; border-radius: 4px;
    background: #f43f5e; color: #fff; font-size: 10px; font-weight: 700;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace; white-space: nowrap;
    box-shadow: 0 2px 6px rgba(2, 6, 23, 0.55);
  }
  .tl-playhead-tag.flip-left { left: auto; right: 8px; }
  .tl-hover-line {
    position: absolute; top: 36px; bottom: 0; width: 1px; z-index: 6; pointer-events: none;
    background: rgba(226, 232, 240, 0.30);
  }
  .tl-hover-tag {
    position: absolute; top: 9px; left: 6px; z-index: 4; pointer-events: none;
    padding: 1px 5px; border-radius: 3px; background: rgba(15, 23, 42, 0.92);
    border: 1px solid rgba(148, 163, 184, 0.38); color: #e2e8f0;
    font-size: 10px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; white-space: nowrap;
  }
  .tl-hover-tag.flip-left { left: auto; right: 6px; }
</style>
</head>
<body>
<header>
  <div class="brand">
    <h1 id="trace-title">Agent Tracing</h1>
    <span class="pill" id="meta-target"></span>
    <span class="pill" id="meta-counts"></span>
    <span class="pill" id="meta-tokens" style="display:none"></span>
    <span class="pill best" id="meta-best" style="display:none"></span>
  </div>
  <div class="toolbar">
    <div class="tabs">
      <button id="tab-dag" class="active" onclick="switchView('dag')">全局 DAG</button>
      <button id="tab-timeline" onclick="switchView('timeline')">时间线</button>
      <button id="tab-prof" onclick="switchView('profiling')">阶段耗时汇总</button>
    </div>
    <button id="btn-best" onclick="toggleBestPath()">高亮最优路径</button>
    <button id="btn-ref-edges" class="active" onclick="toggleRefEdges()">显示思路参考边</button>
    <select id="actor-filter" onchange="renderAll(); fitToView();" style="display:none"></select>
    <button id="fold-leaves" onclick="toggleLeaves()"></button>
    <button onclick="fitToView()">适应画布</button>
    <button id="btn-live" onclick="toggleLive()" style="display:none">实时刷新: 开</button>
  </div>
</header>

<div class="main">
  <div id="dag-viewport" class="viewport">
    <div id="canvas-stage" class="canvas-stage">
      <svg id="edges-layer" class="edges-layer"></svg>
      <div id="nodes-layer"></div>
    </div>
    <div class="legend">
      <div class="legend-item"><span class="legend-line" style="background:#3b82f6"></span>code_from（实线=代码继承）</div>
      <div class="legend-item"><span class="legend-line" style="background:#10b981"></span>absorbed（实线=融合优化）</div>
      <div class="legend-item"><span class="legend-line dashed-blue"></span>motivated_by（虚线=仅思路参考）</div>
      <div class="legend-item"><span class="legend-line dashed-red"></span>pivoted_from（虚线=失败转向）</div>
      <div class="legend-item">滚轮定点缩放 · 拖拽移动 · 双击聚焦</div>
    </div>
    <div class="zoom-hud">
      <button onclick="zoomBy(0.85)" title="缩小 (-)">−</button>
      <button id="zoom-pct" class="zoom-pct" onclick="resetZoom()" title="重置为 100%">100%</button>
      <button onclick="zoomBy(1.18)" title="放大 (+)">+</button>
      <button onclick="fitToView()" title="适应画布 (0)">⊡</button>
    </div>
  </div>

  <div id="timeline-view" class="timeline-view hidden"></div>
  <div id="profiling-view" class="profiling-view hidden"></div>

  <div id="drawer-resizer" class="drawer-resizer hidden" title="拖动调整边栏宽度"></div>
  <aside id="detail-drawer" class="drawer hidden">
    <div class="drawer-head">
      <div>
        <div class="drawer-title-row">
          <h2 id="drawer-title">Attempt</h2>
          <span id="drawer-status" class="status-badge"></span>
        </div>
        <div id="drawer-sub" style="font-size:11px;color:var(--muted)"></div>
      </div>
      <button onclick="closeDrawer()" title="关闭 (Esc)">✕</button>
    </div>
    <div class="drawer-tabs">
      <button id="dtab-flow" class="active" onclick="switchDrawerTab('flow')">执行流</button>
      <button id="dtab-code" onclick="switchDrawerTab('code')">代码变更</button>
      <button id="dtab-timing" onclick="switchDrawerTab('timing')">耗时分布</button>
      <button id="dtab-links" onclick="switchDrawerTab('links')">因果血缘</button>
    </div>
    <div id="drawer-body" class="drawer-body"></div>
  </aside>
</div>

<div id="edge-tooltip" class="edge-tooltip"></div>

<script>
let DAG = __DAG_JSON__;
const LIVE_API = __LIVE_API__;

const state = {
  view: 'dag',
  drawerTab: 'flow',
  selectedId: null,
  highlightBest: false,
  showRefEdges: true,
  drawerWidth: Math.max(360, Math.round((typeof window !== 'undefined' ? window.innerWidth : 1280) * 0.5)),
  activeLoopIter: {},
  activeTreeBranch: {},
  activeSingleRun: {},
  codeFileMode: {},
  drawerForcedInAltView: false,
  tlCompressGaps: true,
  tlZoom: 1,
  tlPlayheadMs: null,
  tlHoverMs: null,
  tlAxis: null,
  tlScrubbing: false,
  tlPanning: false,
  tlPanButton: 0,
  tlPanMoved: false,
  tlSuppressNextClick: false,
  tlPanStartX: 0,
  tlPanStartY: 0,
  tlPanOriginLeft: 0,
  tlPanOriginTop: 0,
  tlGestureLastScale: 1,
  tlPendingZoomFactor: 1,
  tlPendingZoomClientX: null,
  tlZoomRafId: null,
  scale: 1,
  tx: 40,
  ty: 40,
  bounds: { minX: 0, minY: 0, maxX: 800, maxY: 500 },
  nodePos: {},
  panCandidate: false,
  dragging: false,
  dragMoved: false,
  dragStartClientX: 0,
  dragStartClientY: 0,
  dragOriginTx: 0,
  dragOriginTy: 0,
  spaceDown: false,
  resizingDrawer: false,
  liveEnabled: Boolean(LIVE_API),
};

const NODE_W = 256;
const NODE_H = 128;
const COL_GAP = 104;
const ROW_GAP = 44;
const TREE_H_GAP = 108;
const TREE_V_GAP = 84;

function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function fmtDur(sec) {
  const s = Number(sec || 0);
  if (s <= 0) return '0s';
  if (s < 1) return Math.round(s * 1000) + 'ms';
  if (s < 60) return s.toFixed(1) + 's';
  const totalSec = Math.round(s);
  const m = Math.floor(totalSec / 60);
  const r = totalSec % 60;
  return m + 'm' + r + 's';
}

function fmtVal(v) {
  if (typeof v === 'number') return Number.isInteger(v) ? String(v) : Number(v.toPrecision(4)).toString();
  return String(v);
}

function fmtTokens(n) {
  const v = Number(n || 0);
  if (v >= 1000000) return (v / 1000000).toFixed(2) + 'M';
  if (v >= 1000) return (v / 1000).toFixed(1) + 'k';
  return String(Math.round(v));
}

function statusClass(st) {
  return 'st-' + String(st || 'running').replace(/[^A-Za-z0-9_-]/g, '');
}

function phaseColor(phase) {
  return (DAG.global_profiling && DAG.global_profiling.phase_colors && DAG.global_profiling.phase_colors[phase]) || '#64748b';
}

const PHASE_LABELS = {
  analysis: '分析规划',
  edit: '编写修改',
  compile: '编译构建',
  wait_device: '等待设备',
  eval: '验证评测',
  eval_accuracy: '精度验证',
  eval_perf: '性能测速',
  simulate: '仿真模拟',
  profile: '性能剖析',
  preflight: '环境预检',
  unattributed: '未归类间隔',
};

function phaseLabel(phase) {
  return PHASE_LABELS[phase] || phase;
}

function catStyle(cat) {
  const raw = (DAG.categories && DAG.categories[cat]) || { label: cat, color: '#94a3b8', bg: '#1e293b', border: '#475569' };
  return {
    label: raw.label || cat,
    color: raw.color || '#94a3b8',
    bg: 'rgba(148, 163, 184, 0.12)',
    border: raw.color || '#475569',
  };
}

function displayTitle(att) {
  const title = String(att.title || '').trim();
  if (!title.startsWith(att.id)) return title;
  const suffix = title.slice(att.id.length).trimStart();
  return /^[:：]/.test(suffix) ? suffix.slice(1).trimStart() : title;
}

function terminalLeaves() {
  const parents = new Set((DAG.edges || []).map(e => e.source));
  return new Set((DAG.attempts || []).filter(a =>
    ['abandoned', 'failed'].includes(a.status) && !parents.has(a.id)
  ).map(a => a.id));
}

function toggleLeaves() {
  state.foldLeaves = !state.foldLeaves;
  if (state.foldLeaves && terminalLeaves().has(state.selectedId)) state.selectedId = null;
  renderAll();
  fitToView();
}

function timingCoverage(attempts) {
  const spans = attempts.flatMap(a => a.timeline || []);
  const items = attempts.flatMap(a => a.items || []);
  const timedItems = spans.filter(s => s.source === 'item').length;
  return `已计时步骤 ${timedItems}/${items.length} · ${spans.length ? spans.length + ' 个计时区间' : '实验耗时未知'}`;
}

function visibleAttempts() {
  const actorSel = document.getElementById('actor-filter').value;
  return (DAG.attempts || []).filter(a => !actorSel || a.actor === actorSel);
}

function visibleEdges(attIds) {
  const set = new Set(attIds);
  const raw = (DAG.edges || []).filter(e => set.has(e.source) && set.has(e.target));
  const merged = mergeParallelEdges(raw);
  return merged.filter(e => state.showRefEdges || e.inherited);
}

function computeHighlightSet(edges) {
  if (state.highlightBest && DAG.best_path && DAG.best_path.length) {
    return new Set(DAG.best_path);
  }
  if (!state.selectedId) return null;
  const set = new Set([state.selectedId]);
  const edgeList = edges || DAG.edges || [];
  const up = [state.selectedId];
  while (up.length) {
    const cur = up.pop();
    for (const e of edgeList) {
      if (e.target === cur && !set.has(e.source)) { set.add(e.source); up.push(e.source); }
    }
  }
  const down = [state.selectedId];
  while (down.length) {
    const cur = down.pop();
    for (const e of edgeList) {
      if (e.source === cur && !set.has(e.target)) { set.add(e.target); down.push(e.target); }
    }
  }
  return set;
}

function renderHeader() {
  const meta = DAG.meta || {};
  document.getElementById('trace-title').textContent = meta.title || meta.trace_id || 'Agent Tracing';
  const targetEl = document.getElementById('meta-target');
  const targetTxt = [meta.operator, meta.target].filter(Boolean).join(' · ');
  targetEl.textContent = targetTxt || 'Kernel Optimization';
  targetEl.style.display = targetTxt ? 'inline-flex' : 'none';

  const gp = DAG.global_profiling || {};
  const hasMeasuredTiming = (DAG.attempts || []).some(a => (a.timeline || []).length > 0);
  const covTxt = timingCoverage(DAG.attempts || []);
  const countsEl = document.getElementById('meta-counts');
  countsEl.textContent =
    `${(DAG.attempts || []).length} 次尝试 · ${(DAG.edges || []).length} 条边 · ${hasMeasuredTiming ? '总耗时 ' + fmtDur(gp.total_s || 0) : covTxt}`;
  countsEl.title = covTxt;

  const gu = DAG.global_usage || {};
  const tokEl = document.getElementById('meta-tokens');
  if (tokEl) {
    if (gu.total_tokens > 0) {
      tokEl.style.display = 'inline-flex';
      const costPart = gu.cost_usd > 0 ? ` · $${gu.cost_usd.toFixed(3)}` : '';
      tokEl.textContent = `Token ${fmtTokens(gu.total_tokens)}${costPart}`;
      tokEl.title = `输入: ${fmtTokens(gu.input_tokens)} · 输出: ${fmtTokens(gu.output_tokens)} · 缓存读取: ${fmtTokens(gu.cache_read_tokens)} · 调用: ${gu.calls || 0} 次`;
    } else {
      tokEl.style.display = 'none';
    }
  }

  const bestEl = document.getElementById('meta-best');
  if (DAG.best_attempt_id || DAG.selected_attempt_id) {
    bestEl.style.display = 'inline-flex';
    const parts = [];
    if (DAG.selected_attempt_id) {
      parts.push(`✓ 交付: ${DAG.selected_attempt_id}`);
    }
    if (DAG.best_attempt_id) {
      if (DAG.best_verified_attempt_id && DAG.best_verified_attempt_id !== DAG.best_attempt_id) {
        parts.push(`★ 最快: ${DAG.best_attempt_id} (未校验) · ✓ 已验证: ${DAG.best_verified_attempt_id}`);
      } else if (DAG.selected_attempt_id && DAG.selected_attempt_id === DAG.best_attempt_id) {
        parts[0] = `★ 交付最优: ${DAG.selected_attempt_id}`;
      } else if (DAG.best_verified_attempt_id === DAG.best_attempt_id) {
        parts.push(`★ 最优(已校验): ${DAG.best_attempt_id}`);
      } else {
        parts.push(`★ 最优: ${DAG.best_attempt_id}`);
      }
    }
    bestEl.textContent = parts.join(' · ');
  } else {
    bestEl.style.display = meta.primary_metric ? 'inline-flex' : 'none';
    bestEl.textContent = '暂无可排名结果 · ' + (meta.primary_metric || '');
  }

  const actors = [...new Set((DAG.attempts || []).map(a => a.actor).filter(Boolean))];
  const sel = document.getElementById('actor-filter');
  if (actors.length > 1) {
    const cur = sel.value;
    sel.style.display = 'inline-block';
    sel.innerHTML = `<option value="">全部 Actor (${actors.length})</option>` +
      actors.map(a => `<option value="${esc(a)}" ${a === cur ? 'selected' : ''}>Actor: ${esc(a)}</option>`).join('');
  } else {
    sel.style.display = 'none';
  }

  if (LIVE_API) {
    const lb = document.getElementById('btn-live');
    lb.style.display = 'inline-block';
    lb.textContent = state.liveEnabled ? '实时刷新: 开' : '实时刷新: 关';
    lb.classList.toggle('active', state.liveEnabled);
  }
}

function computeTreeX(attempts, allEdges) {
  // Build a clean primary tree skeleton:
  // 1) Prefer code_from as the structural parent (so returning to an earlier code base
  //    like A2 -> A6 forms a clean sibling branch beside A3 -> A4 -> A5).
  // 2) Otherwise fall back to causal parent (preferring deepest / non-cycle parent).
  const idSet = new Set(attempts.map(a => a.id));
  const attOrder = Object.fromEntries(attempts.map((a, i) => [a.id, i]));
  const inEdges = {};
  for (const a of attempts) inEdges[a.id] = [];
  for (const e of allEdges) {
    if (idSet.has(e.source) && idSet.has(e.target) && e.source !== e.target) {
      inEdges[e.target].push(e);
    }
  }

  const treeParent = {};
  const treeChildren = {};
  for (const a of attempts) treeChildren[a.id] = [];

  function createsCycle(parentId, childId) {
    let cur = parentId;
    const seen = new Set();
    while (cur && !seen.has(cur)) {
      if (cur === childId) return true;
      seen.add(cur);
      cur = treeParent[cur];
    }
    return false;
  }

  for (const a of attempts) {
    const incoming = inEdges[a.id] || [];
    if (!incoming.length) continue;
    // Prefer code_from first, then motivated_by/derived_from/absorbed, then pivoted_from.
    const score = e => {
      if (e.kind === 'code') return 0;
      if (e.type === 'motivated_by' || e.type === 'derived_from') return 1;
      if (e.type === 'absorbed') return 2;
      return 3;
    };
    const sorted = [...incoming].sort((x, y) => {
      const sd = score(x) - score(y);
      if (sd !== 0) return sd;
      // For absorbed/multi-parent, prefer the later/deeper parent so merge sits below branches.
      return (attOrder[y.source] || 0) - (attOrder[x.source] || 0);
    });
    for (const cand of sorted) {
      if (!createsCycle(cand.source, a.id)) {
        treeParent[a.id] = cand.source;
        treeChildren[cand.source].push(a.id);
        break;
      }
    }
  }

  // Sort children deterministically by attempt order.
  for (const id of Object.keys(treeChildren)) {
    treeChildren[id].sort((x, y) => (attOrder[x] || 0) - (attOrder[y] || 0));
  }

  const roots = attempts.filter(a => !treeParent[a.id]).map(a => a.id);
  const depth = {};
  const subW = {};

  function measure(id, d) {
    depth[id] = d;
    const kids = treeChildren[id] || [];
    if (!kids.length) {
      subW[id] = NODE_W;
      return NODE_W;
    }
    let total = 0;
    for (let i = 0; i < kids.length; i++) {
      if (i > 0) total += TREE_H_GAP;
      total += measure(kids[i], d + 1);
    }
    subW[id] = Math.max(NODE_W, total);
    return subW[id];
  }

  for (const r of roots) measure(r, 0);
  // Ensure any disconnected/cycle nodes still have depth & width.
  for (const a of attempts) {
    if (depth[a.id] == null) {
      depth[a.id] = (a.layout && a.layout.layer) || 0;
      subW[a.id] = NODE_W;
      roots.push(a.id);
    }
  }

  // Push multi-parent merge nodes (e.g. absorbed) below all their causal parents,
  // and propagate the depth increase down their tree descendants so a child is never placed above its parent.
  function pushSubtreeDepth(nodeId, minDepth, seen) {
    if (seen.has(nodeId)) return;
    seen.add(nodeId);
    if ((depth[nodeId] || 0) < minDepth) {
      depth[nodeId] = minDepth;
    }
    for (const cid of (treeChildren[nodeId] || [])) {
      pushSubtreeDepth(cid, depth[nodeId] + 1, seen);
    }
  }
  for (let pass = 0; pass < 4; pass++) {
    let changed = false;
    for (const e of allEdges) {
      if (e.kind === 'code' || e.type === 'pivoted_from') continue;
      if (depth[e.source] != null && depth[e.target] != null && treeParent[e.target] !== e.source) {
        if (depth[e.target] <= depth[e.source]) {
          pushSubtreeDepth(e.target, depth[e.source] + 1, new Set());
          changed = true;
        }
      }
    }
    if (!changed) break;
  }

  // Top-down symmetric placement: each parent centered cleanly over its subtree.
  const xLeft = {};
  function place(id, left) {
    const w = subW[id] || NODE_W;
    xLeft[id] = Math.round(left + (w - NODE_W) / 2);
    const kids = treeChildren[id] || [];
    if (!kids.length) return;
    let kidsTotal = 0;
    for (let i = 0; i < kids.length; i++) {
      if (i > 0) kidsTotal += TREE_H_GAP;
      kidsTotal += subW[kids[i]] || NODE_W;
    }
    let cursor = left + (w - kidsTotal) / 2;
    for (const cid of kids) {
      place(cid, cursor);
      cursor += (subW[cid] || NODE_W) + TREE_H_GAP;
    }
  }

  let rootCursor = 0;
  for (let i = 0; i < roots.length; i++) {
    if (i > 0) rootCursor += Math.round(TREE_H_GAP * 1.35);
    place(roots[i], rootCursor);
    rootCursor += subW[roots[i]] || NODE_W;
  }

  return { xLeft, depth, treeParent, treeChildren };
}

function roundedOrthogonalPath(pts, radius) {
  // Remove consecutive duplicates & collinear intermediate points.
  const clean = [];
  for (const pt of pts) {
    if (!clean.length || Math.hypot(pt[0] - clean[clean.length - 1][0], pt[1] - clean[clean.length - 1][1]) > 0.5) {
      clean.push(pt);
    }
  }
  const simp = [];
  for (let i = 0; i < clean.length; i++) {
    if (i > 0 && i < clean.length - 1) {
      const a = simp[simp.length - 1], b = clean[i], c = clean[i + 1];
      if ((Math.abs(a[0] - b[0]) < 0.5 && Math.abs(b[0] - c[0]) < 0.5) ||
          (Math.abs(a[1] - b[1]) < 0.5 && Math.abs(b[1] - c[1]) < 0.5)) {
        continue;
      }
    }
    simp.push(clean[i]);
  }
  if (simp.length < 2) return '';
  let d = `M ${simp[0][0]} ${simp[0][1]}`;
  for (let i = 1; i < simp.length - 1; i++) {
    const prev = simp[i - 1], cur = simp[i], next = simp[i + 1];
    const v1x = cur[0] - prev[0], v1y = cur[1] - prev[1];
    const v2x = next[0] - cur[0], v2y = next[1] - cur[1];
    const len1 = Math.hypot(v1x, v1y), len2 = Math.hypot(v2x, v2y);
    const r = Math.min(radius, len1 / 2, len2 / 2);
    const sx = cur[0] - (v1x / len1) * r, sy = cur[1] - (v1y / len1) * r;
    const ex = cur[0] + (v2x / len2) * r, ey = cur[1] + (v2y / len2) * r;
    d += ` L ${sx.toFixed(1)} ${sy.toFixed(1)} Q ${cur[0].toFixed(1)} ${cur[1].toFixed(1)} ${ex.toFixed(1)} ${ey.toFixed(1)}`;
  }
  const last = simp[simp.length - 1];
  d += ` L ${last[0].toFixed(1)} ${last[1].toFixed(1)}`;
  return d;
}

function mergeParallelEdges(edges) {
  // Visual rule:
  //   SOLID line  = code/optimization actually inherited or merged (code_from / absorbed,
  //                 or primary motivated_by/derived_from when target has no explicit code parent)
  //   DASHED line = non-inherited cross-branch reference or pivot away from an abandoned branch
  const targetsWithExplicitInherit = new Set();
  for (const e of edges) {
    if (e.kind === 'code' || e.type === 'absorbed') {
      targetsWithExplicitInherit.add(e.target);
    }
  }
  const byPair = new Map();
  for (const e of edges) {
    const k = e.source + '->' + e.target;
    if (!byPair.has(k)) byPair.set(k, []);
    byPair.get(k).push(e);
  }
  const implicitInheritedTarget = new Set();
  const merged = [];
  for (const list of byPair.values()) {
    const targetId = list[0].target;
    const causal = list.filter(e => e.kind !== 'code');
    const code = list.filter(e => e.kind === 'code');
    const hasAbsorb = causal.some(e => e.type === 'absorbed');
    const hasCode = code.length > 0;
    const isImplicitBase = !hasCode && !hasAbsorb
      && !targetsWithExplicitInherit.has(targetId)
      && !implicitInheritedTarget.has(targetId)
      && causal.some(e => e.type === 'motivated_by' || e.type === 'derived_from');
    if (isImplicitBase) implicitInheritedTarget.add(targetId);
    const inherited = hasCode || hasAbsorb || isImplicitBase;

    if (inherited) {
      const base = Object.assign({}, causal[0] || code[0]);
      base.inherited = true;
      base.style = 'solid';
      if (hasAbsorb) {
        base.color = '#10b981';
        base.label = hasCode ? 'code_from + absorbed' : 'absorbed';
      } else {
        base.color = '#3b82f6';
        const hasPivot = causal.some(e => e.type === 'pivoted_from');
        base.label = hasPivot ? 'code_from + pivoted_from' : 'code_from';
      }
      const reasons = [...causal.map(c => c.reason), ...code.map(c => c.reason)].filter(Boolean);
      base.reason = [...new Set(reasons)].join(' | ');
      merged.push(base);
    } else {
      for (const e of causal) {
        const ref = Object.assign({}, e);
        ref.inherited = false;
        ref.style = 'dashed';
        if (ref.type === 'pivoted_from') {
          ref.color = '#ef4444';
          ref.label = 'pivoted_from';
        } else if (ref.type === 'motivated_by' || ref.type === 'derived_from') {
          ref.color = '#60a5fa';
          ref.label = 'motivated_by';
        } else {
          ref.color = '#a78bfa';
          ref.label = ref.type || ref.label;
        }
        merged.push(ref);
      }
    }
  }
  return merged;
}

function renderDag() {
  const nodesLayer = document.getElementById('nodes-layer');
  const edgesSvg = document.getElementById('edges-layer');
  const leaves = terminalLeaves();
  const toggle = document.getElementById('fold-leaves');
  toggle.hidden = !leaves.size || state.view !== 'dag';
  toggle.textContent = (state.foldLeaves ? '展开' : '收起') + '失败/放弃叶节点 (' + leaves.size + ')';
  toggle.setAttribute('aria-pressed', String(state.foldLeaves));
  const attempts = visibleAttempts().filter(a => !state.foldLeaves || !leaves.has(a.id));
  if (!attempts.length) {
    nodesLayer.innerHTML = '<div class="empty-state">暂无 Attempt 记录。</div>';
    edgesSvg.innerHTML = '';
    return;
  }

  const attIds = attempts.map(a => a.id);
  const attIdSet = new Set(attIds);
  const allVisibleNodeEdges = (DAG.edges || []).filter(e => attIdSet.has(e.source) && attIdSet.has(e.target));
  const edges = visibleEdges(attIds);
  const hl = computeHighlightSet(edges);

  const treeInfo = computeTreeX(attempts, allVisibleNodeEdges);

  const byLayer = {};
  for (const att of attempts) {
    const lk = Number(treeInfo.depth[att.id] || 0);
    if (!byLayer[lk]) byLayer[lk] = [];
    byLayer[lk].push(att);
  }
  const layerKeys = Object.keys(byLayer).map(Number).sort((a, b) => a - b);
  for (const lk of layerKeys) {
    byLayer[lk].sort((a, b) => (treeInfo.xLeft[a.id] || 0) - (treeInfo.xLeft[b.id] || 0));
  }

  // Pass 1: render cards with provisional coordinates to measure real rendered heights.
  const pos = {};
  const multiActor = new Set(attempts.map(a => a.actor)).size > 1;
  nodesLayer.innerHTML = attempts.map(att => {
    const x = treeInfo.xLeft[att.id] || 0;
    const y = (treeInfo.depth[att.id] || 0) * (NODE_H + TREE_V_GAP);
    pos[att.id] = { x, y, h: NODE_H };
    const st = att.status || 'running';
    const stats = att.stats || {};
    const isBest = att.id === DAG.best_attempt_id;
    const isSelectedDelivery = Boolean(DAG.selected_attempt_id && att.id === DAG.selected_attempt_id);
    const isVerifiedBest = Boolean(DAG.best_verified_attempt_id && att.id === DAG.best_verified_attempt_id && DAG.best_verified_attempt_id !== DAG.best_attempt_id);
    const isUnverifiedPerf = att.accuracy_status === 'unverified'
      && (st === 'passed' || st === 'improved')
      && (att.items || []).some(it => it.primitive === 'eval_perf');
    const isSel = att.id === state.selectedId;
    const isDim = hl && !hl.has(att.id);
    const metrics = Object.entries(att.metrics || {}).slice(0, 3)
      .map(([k, v]) => `<span class="metric-chip">${esc(k)}: ${esc(fmtVal(v))}</span>`).join('');
    const phaseEntries = Object.entries(att.phase_summary || {});
    const pTotal = phaseEntries.reduce((s, [, v]) => s + v, 0) || 1;
    const strip = phaseEntries.map(([k, v]) =>
      `<div class="phase-seg" style="width:${(v / pTotal) * 100}%;background:${phaseColor(k)}" title="${esc(k)}: ${fmtDur(v)}"></div>`
    ).join('');
    const actorTag = multiActor ? `<span class="pill" style="font-size:10px;padding:0 5px">${esc(att.actor)}</span>` : '';
    const accInfo = att.accuracy_summary || {};
    const accTip = [accInfo.title, accInfo.detail, accInfo.target].filter(Boolean).join(' | ');
    const selTag = isSelectedDelivery
      ? '<span class="pill" style="background:rgba(59,130,246,.22);color:#93c5fd;border-color:rgba(59,130,246,.5);font-size:10px;padding:0 5px">交付版本</span>'
      : '';
    const accTag = isVerifiedBest
      ? `<span class="pill" title="${esc(accTip)}" style="background:rgba(16,185,129,.18);color:#34d399;border-color:rgba(16,185,129,.4);font-size:10px;padding:0 5px">✓ 已验证</span>`
      : (isUnverifiedPerf
        ? '<span class="pill" style="background:rgba(245,158,11,.15);color:#fbbf24;border-color:rgba(245,158,11,.35);font-size:10px;padding:0 5px">未校验</span>'
        : '');
    const ports = '<span class="node-port port-in-tb"></span><span class="node-port port-out-tb"></span><span class="node-port port-in-lr"></span><span class="node-port port-out-lr"></span>';
    return `<div class="node-card ${isSel ? 'selected' : ''} ${isBest ? 'best-node' : ''} ${isDim ? 'dimmed' : ''}"
      style="left:${x}px;top:${y}px" data-attempt-id="${esc(att.id)}">
      ${ports}
      <div class="node-head">
        <span class="node-id">${isBest ? '★ ' : ''}${esc(att.id)} ${actorTag} ${selTag} ${accTag}</span>
        <span class="status-badge ${statusClass(st)}">${esc(st)}</span>
      </div>
      <div class="node-title">${esc(displayTitle(att))}</div>
      <div class="metric-row">${metrics || '<span style="font-size:11px;color:var(--muted)">暂无指标</span>'}</div>
      <div class="node-foot">
        <span>编译 ${stats.compile_count || 0} 次 · 动作 ${stats.action_count || 0}</span>
        <span>${(att.usage && att.usage.total_tokens > 0) ? fmtTokens(att.usage.total_tokens) + ' tok · ' : ''}${(att.timeline || []).length ? fmtDur(stats.total_duration_s || 0) : '未计时'}</span>
      </div>
      <div class="phase-strip">${strip}</div>
    </div>`;
  }).join('');

  // Pass 2: measure real card heights and stack layers cumulatively without overlaps.
  const cardsById = {};
  nodesLayer.querySelectorAll('.node-card').forEach(el => {
    const id = el.getAttribute('data-attempt-id');
    if (id == null) return;
    cardsById[id] = el;
    const measured = el.offsetHeight || NODE_H;
    if (pos[id]) pos[id].h = measured;
  });

  let maxX = 800, maxY = 500;
  let minX = Infinity, minY = Infinity, boundMaxX = -Infinity, boundMaxY = -Infinity;

  let cursorY = 0;
  for (const lk of layerKeys) {
    let rowMaxH = NODE_H;
    for (const att of byLayer[lk]) {
      const p = pos[att.id];
      if (!p) continue;
      p.y = cursorY;
      rowMaxH = Math.max(rowMaxH, p.h);
      if (cardsById[att.id]) {
        cardsById[att.id].style.left = p.x + 'px';
        cardsById[att.id].style.top = p.y + 'px';
      }
      minX = Math.min(minX, p.x);
      minY = Math.min(minY, p.y);
      boundMaxX = Math.max(boundMaxX, p.x + NODE_W);
      boundMaxY = Math.max(boundMaxY, p.y + p.h);
      maxX = Math.max(maxX, p.x + NODE_W + 140);
      maxY = Math.max(maxY, p.y + p.h + 140);
    }
    cursorY += rowMaxH + TREE_V_GAP;
  }

  // Pass 3: PCB-style orthogonal circuit routing (clean vertical spine + side-channel bypasses).
  edgesSvg.setAttribute('width', maxX);
  edgesSvg.setAttribute('height', maxY);
  const defs = `
    <defs>
      <marker id="arr-blue" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,1 L9,5 L0,9 z" fill="#3b82f6"/></marker>
      <marker id="arr-red" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,1 L9,5 L0,9 z" fill="#ef4444"/></marker>
      <marker id="arr-green" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,1 L9,5 L0,9 z" fill="#10b981"/></marker>
      <marker id="arr-slate" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,1 L9,5 L0,9 z" fill="#94a3b8"/></marker>
      <marker id="arr-purple" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0,1 L9,5 L0,9 z" fill="#a78bfa"/></marker>
    </defs>`;

  function brightColor(c) {
    if (c === '#dc2626' || c === '#ef4444') return '#ef4444';
    if (c === '#059669' || c === '#10b981') return '#10b981';
    if (c === '#64748b' || c === '#94a3b8') return '#94a3b8';
    if (c === '#7c3aed' || c === '#a78bfa') return '#a78bfa';
    if (c === '#60a5fa') return '#60a5fa';
    return '#3b82f6';
  }

  function markerFor(color) {
    if (color === '#ef4444' || color === '#dc2626') return 'url(#arr-red)';
    if (color === '#10b981' || color === '#059669') return 'url(#arr-green)';
    if (color === '#94a3b8' || color === '#64748b') return 'url(#arr-slate)';
    if (color === '#a78bfa' || color === '#7c3aed') return 'url(#arr-purple)';
    return 'url(#arr-blue)';
  }

  // Check if a vertical or horizontal segment intersects any other card.
  function verticalChannelClear(x, yA, yB, ignoreA, ignoreB) {
    const lo = Math.min(yA, yB) - 6;
    const hi = Math.max(yA, yB) + 6;
    for (const [id, p] of Object.entries(pos)) {
      if (id === ignoreA || id === ignoreB) continue;
      if (x >= p.x - 10 && x <= p.x + NODE_W + 10 && p.y + p.h >= lo && p.y <= hi) {
        return false;
      }
    }
    return true;
  }
  function horizontalChannelClear(xA, xB, y, ignoreA, ignoreB) {
    const lo = Math.min(xA, xB) - 6;
    const hi = Math.max(xA, xB) + 6;
    for (const [id, p] of Object.entries(pos)) {
      if (id === ignoreA || id === ignoreB) continue;
      if (y >= p.y - 8 && y <= p.y + p.h + 8 && p.x + NODE_W >= lo && p.x <= hi) {
        return false;
      }
    }
    return true;
  }

  const pairCounts = {};
  const pairSeen = {};
  for (const e of edges) {
    const pk = e.source + '->' + e.target;
    pairCounts[pk] = (pairCounts[pk] || 0) + 1;
  }

  let leftLane = 0;
  let rightLane = 0;
  let innerChannelSlot = 0;
  const gMinX = isFinite(minX) ? minX : 0;
  const gMaxX = isFinite(boundMaxX) ? boundMaxX : maxX;
  let routeMinY = minY;
  let routeMinX = gMinX;
  let routeMaxX = gMaxX;

  let svgHtml = defs;
  edges.forEach((e) => {
    const p1 = pos[e.source], p2 = pos[e.target];
    if (!p1 || !p2) return;
    const pk = e.source + '->' + e.target;
    const totalSame = pairCounts[pk] || 1;
    const slot = pairSeen[pk] || 0;
    pairSeen[pk] = slot + 1;
    const spread = totalSame > 1 ? (slot - (totalSame - 1) / 2) * 20 : 0;

    let d = '', lx = 0, ly = 0;
    const isSpine = treeInfo && treeInfo.treeParent[e.target] === e.source && p2.y > p1.y;
    if (p1.y === p2.y && p1.x !== p2.x) {
      const x1 = p1.x + NODE_W / 2 + spread;
      const x2 = p2.x + NODE_W / 2 + spread;
      const corridor = p1.y - 24 - (innerChannelSlot++ % 3) * 12;
      d = roundedOrthogonalPath([[x1, p1.y], [x1, corridor], [x2, corridor], [x2, p2.y]], 8);
      lx = (x1 + x2) / 2;
      ly = corridor;
      routeMinY = Math.min(routeMinY, corridor - 12);
    } else if (isSpine) {
      // Primary top-to-bottom orthogonal tree bus (one clean line down the middle).
      const x1 = p1.x + NODE_W / 2 + spread;
      const y1 = p1.y + p1.h;
      const x2 = p2.x + NODE_W / 2 + spread;
      const y2 = p2.y;
      const busY = y1 + Math.min(TREE_V_GAP * 0.44, (y2 - y1) * 0.44);
      d = roundedOrthogonalPath([[x1, y1], [x1, busY], [x2, busY], [x2, y2]], 9);
      lx = x2;
      ly = busY + (y2 - busY) * 0.5;
    } else {
      // Cross-branch / skip-layer / pivot bypass: route cleanly via side ports & clear vertical corridor.
      const y1 = p1.y + p1.h / 2 + spread;
      const y2 = p2.y + p2.h / 2 + spread;
      const p2RightOfP1 = p2.x >= p1.x + NODE_W + 24;
      const p2LeftOfP1 = p1.x >= p2.x + NODE_W + 24;
      const midChanRight = p1.x + NODE_W + (p2.x - (p1.x + NODE_W)) / 2;
      const midChanLeft = p2.x + NODE_W + (p1.x - (p2.x + NODE_W)) / 2;

      if (
        p2RightOfP1
        && verticalChannelClear(midChanRight, y1, y2, e.source, e.target)
        && horizontalChannelClear(p1.x + NODE_W, midChanRight, y1, e.source, e.target)
        && horizontalChannelClear(midChanRight, p2.x, y2, e.source, e.target)
      ) {
        const cx = midChanRight + (innerChannelSlot++ % 3 - 1) * 10;
        d = roundedOrthogonalPath([
          [p1.x + NODE_W, y1], [cx, y1], [cx, y2], [p2.x, y2],
        ], 10);
        lx = cx;
        ly = (y1 + y2) / 2;
      } else if (
        p2LeftOfP1
        && verticalChannelClear(midChanLeft, y1, y2, e.source, e.target)
        && horizontalChannelClear(p1.x, midChanLeft, y1, e.source, e.target)
        && horizontalChannelClear(midChanLeft, p2.x + NODE_W, y2, e.source, e.target)
      ) {
        const cx = midChanLeft + (innerChannelSlot++ % 3 - 1) * 10;
        d = roundedOrthogonalPath([
          [p1.x, y1], [cx, y1], [cx, y2], [p2.x + NODE_W, y2],
        ], 10);
        lx = cx;
        ly = (y1 + y2) / 2;
      } else if (e.kind === 'code') {
        const gx = gMinX - 42 - (leftLane++) * 26;
        routeMinX = Math.min(routeMinX, gx - 30);
        d = roundedOrthogonalPath([
          [p1.x, y1], [gx, y1], [gx, y2], [p2.x, y2],
        ], 10);
        lx = gx;
        ly = (y1 + y2) / 2;
      } else {
        const gx = gMaxX + 42 + (rightLane++) * 26;
        routeMaxX = Math.max(routeMaxX, gx + 40);
        d = roundedOrthogonalPath([
          [p1.x + NODE_W, y1], [gx, y1], [gx, y2], [p2.x + NODE_W, y2],
        ], 10);
        lx = gx;
        ly = (y1 + y2) / 2;
      }
    }

    const strokeCol = brightColor(e.color);
    const dimmed = hl && (!hl.has(e.source) || !hl.has(e.target));
    const dash = e.style === 'dashed' ? 'stroke-dasharray="6,4"' : '';
    const opacity = dimmed ? 0.14 : 0.94;
    const labelText = e.label || e.type || '';
    const estW = [...labelText].reduce((w, ch) => w + (ch.charCodeAt(0) > 127 ? 11 : 6.4), 0);
    const pillW = Math.max(54, Math.min(200, Math.ceil(estW + 16)));
    const pillH = 19;
    const tipHead = esc(`${e.source} → ${e.target} · ${labelText}`);
    const tipBody = esc(e.reason || '');
    svgHtml += `<g class="edge-group" opacity="${opacity}" style="color:${strokeCol}">
      <path class="edge-hit" d="${d}" fill="none" stroke="transparent" stroke-width="16" data-tip-head="${tipHead}" data-tip-body="${tipBody}"></path>
      <path class="edge-line" d="${d}" fill="none" stroke="${strokeCol}" stroke-width="${dimmed ? 1.5 : 2.3}" ${dash} marker-end="${markerFor(strokeCol)}"></path>
      <rect class="edge-pill-bg" x="${(lx - pillW / 2).toFixed(1)}" y="${(ly - pillH / 2).toFixed(1)}" width="${pillW}" height="${pillH}" rx="5" stroke="${strokeCol}" stroke-opacity="0.55"></rect>
      <text class="edge-label" x="${lx.toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="middle">${esc(labelText)}</text>
    </g>`;
  });
  edgesSvg.innerHTML = svgHtml;

  state.nodePos = pos;
  state.bounds = {
    minX: routeMinX,
    minY: isFinite(routeMinY) ? routeMinY : 0,
    maxX: routeMaxX,
    maxY: isFinite(boundMaxY) ? boundMaxY : maxY,
  };

  applyTransform();
}

function artifactHref(snapshotName) {
  if (!snapshotName || /[\/\\]|\.\./.test(snapshotName)) return null;
  const encoded = encodeURIComponent(snapshotName);
  return LIVE_API ? `/artifacts/${encoded}` : `artifacts/${encoded}`;
}

function inferTriggerCommand(it) {
  const k = String(it.kind || '').toLowerCase();
  if (k === 'action') return 'harness-tracer action';
  if (k === 'evidence') return 'harness-tracer evidence';
  if (k === 'result') {
    const hasCmdLog = (it.artifacts || []).some(a => a && a.kind === 'command_log');
    return hasCmdLog ? 'harness-tracer run' : 'harness-tracer result';
  }
  return k ? `harness-tracer ${k}` : '';
}

function renderMeasurementsTable(rows, primaryMetric) {
  if (!Array.isArray(rows) || !rows.length) return '';
  const priority = ['case', 'shape', 'name', 'rows', 'width', 'hidden', 'k', 'dtype', 'input', 'dist'];
  const keySet = new Set();
  for (const row of rows) {
    if (row && typeof row === 'object') {
      for (const k of Object.keys(row)) keySet.add(k);
    }
  }
  const cols = [];
  for (const k of priority) {
    if (keySet.has(k)) { cols.push(k); keySet.delete(k); }
  }
  if (primaryMetric && keySet.has(primaryMetric)) {
    cols.push(primaryMetric); keySet.delete(primaryMetric);
  }
  for (const k of keySet) cols.push(k);
  if (!cols.length) return '';
  const isNumCol = {};
  for (const c of cols) {
    const vals = rows.map(r => r && r[c]).filter(v => v !== undefined && v !== null);
    isNumCol[c] = vals.length > 0 && vals.every(v => typeof v === 'number');
  }
  const head = cols.map(c => {
    const cls = [isNumCol[c] ? 'num' : '', c === primaryMetric ? 'primary-col' : ''].filter(Boolean).join(' ');
    return `<th${cls ? ` class="${cls}"` : ''}>${esc(c)}</th>`;
  }).join('');
  const body = rows.map(r => {
    const tds = cols.map(c => {
      const v = r ? r[c] : undefined;
      const cls = [isNumCol[c] ? 'num' : '', c === primaryMetric ? 'primary-col' : ''].filter(Boolean).join(' ');
      let txt = '-';
      let titleAttr = '';
      if (v !== undefined && v !== null) {
        if (Array.isArray(v)) {
          const allPrim = v.every(x => x === null || typeof x !== 'object');
          txt = allPrim ? v.map(x => fmtVal(x)).join(', ') : JSON.stringify(v);
        } else if (typeof v === 'object') {
          txt = JSON.stringify(v);
        } else {
          txt = fmtVal(v);
          if (typeof v === 'number' && String(v) !== txt) {
            titleAttr = ` title="${esc(String(v))}"`;
          }
        }
      }
      return `<td${cls ? ` class="${cls}"` : ''}${titleAttr}>${esc(txt)}</td>`;
    }).join('');
    return `<tr>${tds}</tr>`;
  }).join('');
  return `<div class="meas-wrap"><table class="meas-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div><details style="margin-top:4px"><summary style="cursor:pointer;font-size:11px;color:var(--muted)">原始 JSON</summary><pre style="margin-top:4px">${esc(JSON.stringify(rows, null, 2))}</pre></details>`;
}

function renderDiffHtml(diffText) {
  if (!diffText) return '<div style="padding:10px;color:var(--muted);font-size:12px">与父节点内容完全一致，无行级差异。</div>';
  const rawLines = String(diffText).split('\n');
  let inHunk = false;
  const lines = rawLines.map((ln, idx) => {
    let cls = 'diff-ctx';
    if (ln.startsWith('diff --git ') || ln.startsWith('index ')) {
      inHunk = false;
      cls = 'diff-meta';
    } else if (ln.startsWith('--- ') && idx + 1 < rawLines.length && rawLines[idx + 1].startsWith('+++ ')) {
      inHunk = false;
      cls = 'diff-meta';
    } else if (ln.startsWith('+++ ') && !inHunk) {
      cls = 'diff-meta';
    } else if (ln.startsWith('@@')) {
      inHunk = true;
      cls = 'diff-hunk';
    } else if (inHunk && ln.startsWith('+')) {
      cls = 'diff-add';
    } else if (inHunk && ln.startsWith('-')) {
      cls = 'diff-del';
    }
    return `<span class="diff-line ${cls}">${esc(ln)}</span>`;
  }).join('');
  return `<div class="diff-pre">${lines}</div>`;
}

function renderSourceHtml(sourceText) {
  if (!sourceText) return '<div style="padding:10px;color:var(--muted);font-size:12px">暂无内联源码内容。</div>';
  const lines = String(sourceText).split('\n').map((ln, idx) =>
    `<span class="diff-line diff-ctx"><span class="code-ln">${idx + 1}</span>${esc(ln)}</span>`
  ).join('');
  return `<div class="diff-pre">${lines}</div>`;
}

function renderItemCard(it) {
  const cs = catStyle(it.category);
  const metrics = Object.entries(it.metrics || {})
    .map(([k, v]) => `<span class="metric-chip">${esc(k)}=${esc(fmtVal(v))}</span>`).join(' ');
  const dur = it.duration_s != null ? `<span class="pill">${fmtDur(it.duration_s)}</span>` : '';
  const trig = inferTriggerCommand(it);
  const trigHtml = trig ? `<span class="trigger-cmd" title="触发该记录的 CLI 命令">${esc(trig)}</span>` : '';
  const target = it.target ? `<div class="item-meta">目标/命令: <code>${esc(it.target)}</code></div>` : '';
  const detail = it.detail ? `<div class="item-meta" style="white-space:pre-wrap;line-height:1.5">${esc(it.detail)}</div>` : '';
  const err = it.error ? `<div class="item-error">${esc(it.error)}</div>` : '';
  const arts = (it.artifacts || []).length
    ? `<div class="item-meta">产物: ${(it.artifacts || []).map(a => {
        const href = a && a.snapshot ? artifactHref(a.snapshot) : null;
        const lbl = esc(a.label || a.path);
        return href ? `<a class="artifact-link" href="${esc(href)}" target="_blank" rel="noopener">${lbl} ↗</a>` : `<code>${lbl}</code>`;
      }).join(' ')}</div>`
    : '';
  return `<div class="item-card" style="border-left-color:${cs.color}">
    <div class="item-top">
      <span class="prim-badge" style="background:${cs.bg};color:${cs.color};border:1px solid ${cs.border}" title="${esc(it.primitive_label || it.primitive)}">${esc(it.primitive || 'custom')}</span>
      <div style="display:flex;gap:6px;align-items:center">${trigHtml}${dur}<span class="status-badge ${statusClass(it.status)}">${esc(it.status || 'ok')}</span></div>
    </div>
    <div class="item-title">${esc(it.title)}</div>
    ${target}${detail}
    ${Array.isArray(it.measurements) && it.measurements.length ? `<details${it.measurements.length <= 10 ? ' open' : ''}><summary style="cursor:pointer;font-size:11.5px;color:var(--muted);margin-top:4px">${it.measurements.length} 行测量数据</summary>${renderMeasurementsTable(it.measurements, (DAG.meta || {}).primary_metric)}</details>` : ''}
    ${metrics ? `<div class="metric-row" style="margin-top:5px;margin-bottom:0">${metrics}</div>` : ''}
    ${arts}${err}
  </div>`;
}

function renderDrawer() {
  const drawer = document.getElementById('detail-drawer');
  const resizer = document.getElementById('drawer-resizer');
  const att = (DAG.attempts || []).find(a => a.id === state.selectedId);
  const hideInAltView = state.view !== 'dag' && !state.drawerForcedInAltView;
  if (!att || hideInAltView) {
    drawer.classList.add('hidden');
    if (resizer) resizer.classList.add('hidden');
    return;
  }
  drawer.classList.remove('hidden');
  if (resizer) resizer.classList.remove('hidden');
  drawer.style.width = state.drawerWidth + 'px';

  document.getElementById('drawer-title').textContent = `${att.id}: ${displayTitle(att)}`;
  const stEl = document.getElementById('drawer-status');
  if (stEl) {
    const st = att.status || 'running';
    stEl.textContent = st;
    stEl.className = `status-badge ${statusClass(st)}`;
  }
  const git = att.git || {};
  const gitTxt = git.commit ? ` · git ${git.commit.slice(0, 8)}${git.dirty ? ' (dirty)' : ''}` : '';
  const tokTxt = (att.usage && att.usage.total_tokens > 0) ? ` · Token: ${fmtTokens(att.usage.total_tokens)}` : '';
  document.getElementById('drawer-sub').textContent =
    `Actor: ${att.actor} · ${timingCoverage([att])}${tokTxt}${gitTxt}`;

  if (state.drawerTab === 'buckets') state.drawerTab = 'flow';
  const cc = att.code_changes || { files: [], notes: [], total_added: 0, total_removed: 0 };
  const codeTabEl = document.getElementById('dtab-code');
  if (codeTabEl) {
    if ((cc.files || []).length > 0) {
      codeTabEl.textContent = `代码变更 (+${cc.total_added || 0} -${cc.total_removed || 0})`;
    } else if ((cc.notes || []).length > 0) {
      codeTabEl.textContent = `代码变更 (${cc.notes.length})`;
    } else {
      codeTabEl.textContent = '代码变更';
    }
  }
  ['flow', 'code', 'timing', 'links'].forEach(t => {
    const el = document.getElementById('dtab-' + t);
    if (el) el.classList.toggle('active', state.drawerTab === t);
  });

  const body = document.getElementById('drawer-body');
  const itemLookup = Object.fromEntries((att.items || []).map(it => [it.id, it]));

  if (state.drawerTab === 'flow') {
    let html = '';
    const hasCodeFiles = (cc.files || []).length > 0;
    const hasCodeNotes = (cc.notes || []).some(n => (n.detail || '').trim());
    if (att.hypothesis || att.summary || att.abandon_reason || hasCodeFiles) {
      const cmpLabel = cc.comparison_label || cc.base_attempt_id;
      const codeBtn = hasCodeFiles
        ? `<button type="button" class="code-shortcut" data-switch-tab="code">
            <span><b>代码变更:</b> ${cc.files.length} 个文件 (<span class="diff-stat-add">+${cc.total_added || 0}</span> / <span class="diff-stat-del">-${cc.total_removed || 0}</span>)${cmpLabel ? ` · 对比 ${esc(cmpLabel)}` : ''}${hasCodeNotes ? ' · 含改动解读' : ''}</span>
            <span style="color:#93c5fd;font-weight:600">查看代码与 Diff →</span>
          </button>`
        : '';
      html += `<div class="section">
        <div class="section-title">优化概览</div>
        ${att.hypothesis ? `<div class="overview-row"><span class="overview-label">优化思路:</span>${esc(att.hypothesis)}</div>` : ''}
        ${att.summary ? `<div class="overview-row"><span class="overview-label">实测结果:</span>${esc(att.summary)}</div>` : ''}
        ${att.abandon_reason ? `<div class="overview-row" style="color:var(--fail)"><b>放弃原因:</b> ${esc(att.abandon_reason)}</div>` : ''}
        ${codeBtn}
      </div>`;
    }
    if (Array.isArray(att.measurements) && att.measurements.length) {
      const msrc = att.measurements_source || {};
      const msrcTxt = msrc.item_id ? ` · ${esc(msrc.item_id)}` : '';
      html += `<div class="section">
        <div class="section-title"><span>多形状 / 细粒度测量</span><span>${att.measurements.length} 行${msrcTxt}</span></div>
        ${renderMeasurementsTable(att.measurements, (DAG.meta || {}).primary_metric)}
      </div>`;
    }

    const blocks = att.blocks || [];
    const blockById = Object.fromEntries(blocks.map(b => [b.id, b]));
    const childrenByParent = {};
    for (const blk of blocks) {
      const pid = blk.parent_block_id;
      if (pid && blockById[pid]) {
        if (!childrenByParent[pid]) childrenByParent[pid] = [];
        childrenByParent[pid].push(blk);
      }
    }
    const topBlocks = blocks.filter(blk => !blk.parent_block_id || !blockById[blk.parent_block_id]);

    function topAncestor(blk) {
      let cur = blk;
      const seen = new Set();
      while (cur && cur.parent_block_id && blockById[cur.parent_block_id] && !seen.has(cur.id)) {
        seen.add(cur.id);
        cur = blockById[cur.parent_block_id];
      }
      return cur || blk;
    }

    const groupedIds = new Set();
    const topBlockByItem = {};
    for (const blk of blocks) {
      const topId = topAncestor(blk).id;
      const ids = new Set(blk.item_ids || []);
      for (const iter of (blk.iterations || [])) {
        for (const id of (iter.item_ids || [])) ids.add(id);
      }
      for (const br of (blk.branches || [])) {
        for (const id of (br.item_ids || [])) ids.add(id);
      }
      for (const id of ids) {
        groupedIds.add(id);
        topBlockByItem[id] = topId;
      }
    }

    function summarizeStepGroupLabel(groupItems) {
      const stages = [];
      for (const it of (groupItems || [])) {
        const lbl = String(it.primitive || 'custom');
        if (stages[stages.length - 1] !== lbl && !stages.includes(lbl)) {
          stages.push(lbl);
        }
      }
      if (!stages.length) return 'steps';
      if (stages.length <= 3) return stages.join(' → ');
      return stages.slice(0, 3).join(' → ') + ' …';
    }

    function renderStepGroupPill(groupKey, groupItems, label) {
      const isOpen = Boolean(state.activeSingleRun[groupKey]);
      const failCount = groupItems.filter(x => ['fail', 'failed', 'error'].includes(String(x.status || '').toLowerCase())).length;
      const lastResult = [...groupItems].reverse().find(x => x.kind === 'result' && x.status);
      const itemStatuses = groupItems.map(x => String(x.status || '').toLowerCase()).filter(Boolean);
      const groupStatus = lastResult
        ? lastResult.status
        : (failCount > 0 ? 'failed' : (itemStatuses.length ? itemStatuses[itemStatuses.length - 1] : 'ok'));
      const lastMetricItem = [...groupItems].reverse().find(x => x.metrics && Object.keys(x.metrics).length);
      let statusChip = '<span class="pill" style="background:rgba(16,185,129,0.12);color:#6ee7b7;border-color:rgba(16,185,129,0.32)" title="该组命令与操作均执行成功（不代表整体性能结论）">success</span>';
      if (groupStatus === 'failed') {
        statusChip = '<span class="status-badge st-failed">failed</span>';
      } else if (failCount > 0) {
        statusChip = `<span class="pill" style="color:#fcd34d;border-color:rgba(245,158,11,0.4)">success (${failCount} retries)</span>`;
      }
      let hint = `${groupItems.length}步`;
      if (lastMetricItem) {
        const [mk, mv] = Object.entries(lastMetricItem.metrics)[0];
        hint = `${groupItems.length}步 · ${mk}=${fmtVal(mv)}`;
      }
      const panel = isOpen
        ? `<div class="iter-panel"><div class="iter-panel-head"><span>${esc(label)} · ${groupItems.length} 项操作</span><span>点击上方胶囊收起</span></div>${groupItems.map(renderItemCard).join('')}</div>`
        : '';
      return `<div style="margin-bottom:8px"><button type="button" class="single-run-pill ${isOpen ? 'active' : ''}" data-single-run="${esc(groupKey)}" title="点击展开/收起步骤详情">
        <span class="single-run-left"><span style="font-family:ui-monospace,SFMono-Regular,Menlo,monospace">${esc(label)}</span>${statusChip}</span>
        <span class="single-run-right"><span>${esc(hint)}</span><span class="expand-caret">▾</span></span>
      </button>${panel}</div>`;
    }

    const renderedBlocks = new Set();
    let flowHtml = '';
    const allItems = att.items || [];
    let ungroupedRun = [];
    let groupIdx = 0;

    function flushUngrouped() {
      if (!ungroupedRun.length) return;
      groupIdx += 1;
      const gKey = `${att.id}::grp::${groupIdx}`;
      const label = summarizeStepGroupLabel(ungroupedRun);
      flowHtml += ungroupedRun.length === 1 ? renderItemCard(ungroupedRun[0]) : renderStepGroupPill(gKey, ungroupedRun, label);
      ungroupedRun = [];
    }

    for (const it of allItems) {
      if (groupedIds.has(it.id)) {
        flushUngrouped();
        const topId = topBlockByItem[it.id];
        const blk = blockById[topId];
        if (blk && !renderedBlocks.has(blk.id)) {
          renderedBlocks.add(blk.id);
          flowHtml += renderBlock(blk, itemLookup, childrenByParent);
        }
      } else {
        ungroupedRun.push(it);
      }
    }
    flushUngrouped();

    for (const blk of topBlocks) {
      if (renderedBlocks.has(blk.id)) continue;
      renderedBlocks.add(blk.id);
      flowHtml += renderBlock(blk, itemLookup, childrenByParent);
    }
    if (allItems.some(it => it.primitive === 'eval_perf') && !allItems.some(it => it.primitive === 'eval_accuracy')) {
      flowHtml += '<div class="item-meta">此尝试未关联独立的正确性检查记录。</div>';
    }
    html += `<div class="section"><div class="section-title"><span>执行步骤</span><span>${allItems.length} 项</span></div>${flowHtml || '<div style="color:var(--muted)">暂无内部记录</div>'}</div>`;
    body.innerHTML = html;
  } else if (state.drawerTab === 'code') {
    const cc = att.code_changes || { files: [], notes: [], total_added: 0, total_removed: 0 };
    const notes = cc.notes || [];
    const files = cc.files || [];
    let noteHtml = '';
    if (att.hypothesis) {
      noteHtml += `<div class="code-note-item"><div class="code-note-title">整体优化思路</div><div class="code-note-body">${esc(att.hypothesis)}</div></div>`;
    }
    for (const n of notes) {
      const targetPart = n.target ? ` <code style="font-size:11px;color:var(--muted)">${esc(n.target)}</code>` : '';
      noteHtml += `<div class="code-note-item">
        <div class="code-note-title">${esc(n.title || n.item_id)}${targetPart}</div>
        ${n.detail ? `<div class="code-note-body">${esc(n.detail)}</div>` : '<div class="code-note-body" style="color:var(--muted)">（未填写详细改动解读，建议在 write_kernel 时通过 --detail 补充）</div>'}
      </div>`;
    }
    if (!noteHtml) {
      noteHtml = '<div style="color:var(--muted);font-size:12px">暂无改动解读。记录代码修改时使用 <code>harness-tracer action write_kernel "标题" --target 文件 --detail "对照代码说明改动点与硬件动机"</code> 即可自动呈现。</div>';
    }

    let filesHtml = '';
    if (!files.length) {
      filesHtml = '<div style="color:var(--muted);font-size:12px">该节点未捕获源码快照或 Git Diff。在 <code>write_kernel</code> 时传入源码文件路径（<code>--target</code> 或 <code>--file</code>），工具会自动快照并生成相对父节点的彩色 Diff。</div>';
    } else {
      filesHtml = files.map((f, idx) => {
        const fKey = `${att.id}::${f.path}::${idx}`;
        const hasDiff = Boolean(f.diff);
        const hasSrc = Boolean(f.content);
        const defaultMode = (f.status === 'modified' || f.status === 'git_diff' || (hasDiff && !hasSrc)) ? 'diff' : 'source';
        const curMode = state.codeFileMode[fKey] || defaultMode;
        const stBadge = f.status === 'modified' && (f.base_label || f.base_attempt_id)
          ? `<span class="pill">vs ${esc(f.base_label || f.base_attempt_id)}</span>`
          : (f.status === 'added'
            ? '<span class="pill" style="color:#86efac;border-color:rgba(16,185,129,0.4)">新增 / 基线源码</span>'
            : (f.status === 'unchanged'
              ? `<span class="pill">与 ${esc(f.base_label || f.base_attempt_id || '父节点')} 一致</span>`
              : `<span class="pill">vs ${esc(f.base_label || 'git HEAD')}</span>`));
        const modeBtns = (hasDiff && hasSrc)
          ? `<button type="button" class="code-mode-btn ${curMode === 'diff' ? 'active' : ''}" data-code-mode="${esc(fKey)}" data-mode-val="diff">查看 Diff</button>
             <button type="button" class="code-mode-btn ${curMode === 'source' ? 'active' : ''}" data-code-mode="${esc(fKey)}" data-mode-val="source">完整源码</button>`
          : '';
        const snapLink = f.snapshot
          ? `<a class="artifact-link" href="${esc(artifactHref(f.snapshot))}" target="_blank" rel="noopener">原文件 ↗</a>`
          : '';
        const truncNote = (curMode === 'diff' && f.diff_truncated) || (curMode === 'source' && f.content_truncated)
          ? '<div style="padding:4px 10px;font-size:11px;color:#fbbf24;border-top:1px solid var(--border)">内容较长已内联截断，请点击右上角「原文件 ↗」查看完整内容。</div>'
          : '';
        const bodyView = (curMode === 'diff' && (hasDiff || f.status === 'unchanged'))
          ? renderDiffHtml(f.diff)
          : renderSourceHtml(f.content);
        return `<div class="diff-card">
          <div class="diff-head">
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
              <span class="diff-path">${esc(f.path)}</span>
              ${stBadge}
              <span class="diff-stat-add">+${f.added || 0}</span>
              <span class="diff-stat-del">-${f.removed || 0}</span>
            </div>
            <div style="display:flex;align-items:center;gap:6px">${modeBtns}${snapLink}</div>
          </div>
          ${bodyView}${truncNote}
        </div>`;
      }).join('');
    }
    body.innerHTML = `
      <div class="section"><div class="section-title"><span>优化思路与改动解读</span><span>对照下方代码</span></div>${noteHtml}</div>
      <div class="section"><div class="section-title"><span>源码与父子差异</span><span>${files.length} 个文件 · +${cc.total_added || 0} / -${cc.total_removed || 0}</span></div>${filesHtml}</div>`;
  } else if (state.drawerTab === 'timing') {
    const ps = Object.entries(att.phase_summary || {}).sort((a, b) => b[1] - a[1]);
    const total = ps.reduce((s, [, v]) => s + v, 0) || 1;
    const bars = ps.map(([k, v]) => `
      <div class="bar-row" title="${esc(k)}">
        <span style="font-weight:600">${esc(phaseLabel(k))}</span>
        <div class="bar-track"><div class="bar-fill" style="width:${(v / total) * 100}%;background:${phaseColor(k)}"></div></div>
        <span style="text-align:right;font-family:monospace">${fmtDur(v)} (${((v / total) * 100).toFixed(0)}%)</span>
      </div>`).join('');
    const tl = (att.timeline || []).map(sp => `
      <div class="item-card" style="border-left-color:${sp.color}">
        <div class="item-top"><span style="font-weight:700" title="${esc(sp.phase)}">${esc(phaseLabel(sp.phase))}</span><div style="display:flex;gap:4px;align-items:center">${sp.open ? '<span class="pill">进行中</span>' : ''}<span class="pill">${fmtDur(sp.duration_s)}</span></div></div>
        <div class="item-meta">${esc(sp.label)} (${esc(sp.source)})</div>
      </div>`).join('');
    body.innerHTML = `
      <div class="section"><div class="section-title"><span>阶段耗时分布</span><span>${timingCoverage([att])}</span></div>${bars || '<div style="color:var(--muted)">暂无阶段计时数据</div>'}</div>
      <div class="section"><div class="section-title">计时时间线</div>${tl || '<div style="color:var(--muted)">暂无时间线事件</div>'}</div>`;
  } else if (state.drawerTab === 'links') {
    const allMerged = mergeParallelEdges(DAG.edges || []);
    const incoming = allMerged.filter(e => e.target === att.id);
    const outgoing = allMerged.filter(e => e.source === att.id);
    const fmtEdge = (e, dir) => {
      const other = dir === 'in' ? e.source : e.target;
      const otherAtt = (DAG.attempts || []).find(a => a.id === other);
      const inheritTag = e.inherited ? '代码已继承' : '仅思路参考';
      return `<div class="item-card" style="border-left-color:${e.color};cursor:pointer" data-attempt-id="${esc(other)}">
        <div class="item-top"><b>${esc(other)}: ${esc(otherAtt ? otherAtt.title : '')}</b><div style="display:flex;gap:4px"><span class="pill">${esc(inheritTag)}</span><span class="pill">${esc(e.label || e.type)}</span></div></div>
        ${e.reason ? `<div class="item-meta">${esc(e.reason)}</div>` : ''}
      </div>`;
    };
    body.innerHTML = `
      <div class="section"><div class="section-title">上游来源 (${incoming.length})</div>${incoming.map(e => fmtEdge(e, 'in')).join('') || '<div style="color:var(--muted)">独立尝试（无上游依赖）</div>'}</div>
      <div class="section"><div class="section-title">促成的后续尝试 (${outgoing.length})</div>${outgoing.map(e => fmtEdge(e, 'out')).join('') || '<div style="color:var(--muted)">暂无后续衍生</div>'}</div>`;
  }
}

function blockHasRecords(blk, childrenByParent, visited) {
  if (!blk) return false;
  const seen = visited || new Set();
  if (seen.has(blk.id)) return false;
  seen.add(blk.id);
  if ((blk.item_ids || []).length) return true;
  for (const iter of (blk.iterations || [])) {
    if ((iter.item_ids || []).length) return true;
  }
  for (const br of (blk.branches || [])) {
    if ((br.item_ids || []).length) return true;
  }
  const childMap = childrenByParent || {};
  return (childMap[blk.id] || []).some(child => blockHasRecords(child, childMap, seen));
}

function renderBlock(blk, itemLookup, childrenByParent, visited) {
  if (!blk) return '';
  const seen = visited || new Set();
  if (seen.has(blk.id)) return '';
  seen.add(blk.id);
  const childMap = childrenByParent || {};
  const childBlocks = (childMap[blk.id] || []).filter(c => !seen.has(c.id));
  const rawKind = String(blk.kind || 'loop').toLowerCase();
  const styleKind = rawKind === 'tree' ? 'tree' : (rawKind === 'loop' ? 'loop' : 'custom');
  const autoTag = blk.auto_grouped
    ? '<span class="pill" title="连续的修改/编译/验证步骤已自动按轮次折叠">自动折叠</span>'
    : '';
  let inner = '';
  if (rawKind === 'loop' && blk.iterations && blk.iterations.length) {
    const total = blk.iterations.length;
    const activeIter = state.activeLoopIter[blk.id] != null ? Number(state.activeLoopIter[blk.id]) : null;
    const strip = blk.iterations.map((it, idx) => {
      const itItems = (it.item_ids || []).map(id => itemLookup[id]).filter(Boolean);
      const failCount = itItems.filter(x => ['fail', 'failed', 'error'].includes(String(x.status || '').toLowerCase())).length;
      const lastMetricItem = [...itItems].reverse().find(x => x.metrics && Object.keys(x.metrics).length);
      let hint = `${itItems.length}步`;
      if (it.status === 'failed') {
        hint = `${itItems.length}步 · 点击查看失败`;
      } else if (failCount > 0) {
        hint = `${itItems.length}步 · 含${failCount}次失败重试`;
      } else if (lastMetricItem) {
        const [mk, mv] = Object.entries(lastMetricItem.metrics)[0];
        hint = `${itItems.length}步 · ${mk}=${fmtVal(mv)}`;
      }
      const isAct = activeIter === Number(it.iteration) ? 'active' : '';
      const iterBadge = it.status === 'failed'
        ? '<span class="status-badge st-failed">failed</span>'
        : (it.status === 'passed' || it.status === 'ok'
            ? '<span class="pill" style="background:rgba(16,185,129,0.12);color:#6ee7b7;border-color:rgba(16,185,129,0.32)">success</span>'
            : `<span class="status-badge ${statusClass(it.status)}">${esc(it.status)}</span>`);
      return `<button type="button" class="iter-pill ${isAct}" data-loop-block="${esc(blk.id)}" data-loop-iter="${esc(it.iteration)}" title="点击展开/收起第 ${esc(it.iteration)} 轮详情">
        <span>R${esc(it.iteration)}</span>
        ${iterBadge}
        <span class="iter-hint">${esc(hint)}</span>
        <span class="expand-caret">▾</span>
      </button>` + (idx < total - 1 ? '<span class="iter-arrow">→</span>' : '');
    }).join('');
    let panel = '';
    if (activeIter != null) {
      const chosen = blk.iterations.find(it => Number(it.iteration) === activeIter);
      if (chosen) {
        const cards = (chosen.item_ids || []).map(id => itemLookup[id]).filter(Boolean).map(renderItemCard).join('');
        panel = `<div class="iter-panel">
          <div class="iter-panel-head"><span>第 ${esc(chosen.iteration)} 轮 · ${(chosen.item_ids || []).length} 项操作</span><span>再次点击 R${esc(chosen.iteration)} 收起</span></div>
          ${cards || '<div style="color:var(--muted)">该轮暂无记录</div>'}
        </div>`;
      }
    }
    inner = `<div class="iter-strip">${strip}</div>${panel}`;
  } else if (rawKind === 'tree' && blk.branches && blk.branches.length) {
    const branches = blk.branches;
    const activeName = state.activeTreeBranch[blk.id] || null;
    const tabBtns = branches.map(br => {
      const brItems = (br.item_ids || []).map(id => itemLookup[id]).filter(Boolean);
      const firstMetricEntry = brItems.flatMap(it => Object.entries(it.metrics || {}))[0];
      const metricTag = firstMetricEntry
        ? `<span class="br-metric">${esc(firstMetricEntry[0])}=${esc(fmtVal(firstMetricEntry[1]))}</span>`
        : '';
      const isAct = br.branch === activeName ? 'active' : '';
      return `<button type="button" class="branch-tab ${isAct}" data-tree-block="${esc(blk.id)}" data-tree-branch="${esc(br.branch)}" title="点击展开/收起分支详情">
        <span>${esc(br.branch)}</span>
        <span class="status-badge ${statusClass(br.status)}">${esc(br.status)}</span>
        ${metricTag}
        <span class="expand-caret">▾</span>
      </button>`;
    }).join('');
    let panel = '';
    if (activeName) {
      const activeBr = branches.find(b => b.branch === activeName);
      if (activeBr) {
        const activeCards = (activeBr.item_ids || []).map(id => itemLookup[id]).filter(Boolean).map(renderItemCard).join('');
        panel = `<div class="branch-panel">${activeCards || '<div style="color:var(--muted)">该分支暂无记录</div>'}</div>`;
      }
    }
    inner = `<div class="branch-tabs">${tabBtns}</div>${panel}`;
  } else {
    const flatItems = (blk.item_ids || []).map(id => itemLookup[id]).filter(Boolean);
    if (flatItems.length) {
      const fKey = `blk::${blk.id}`;
      const isOpen = Boolean(state.activeSingleRun[fKey]);
      const panel = isOpen
        ? `<div class="iter-panel"><div class="iter-panel-head"><span>${esc(blk.title)} · ${flatItems.length} 项操作</span><span>点击上方胶囊收起</span></div>${flatItems.map(renderItemCard).join('')}</div>`
        : '';
      inner = `<button type="button" class="single-run-pill ${isOpen ? 'active' : ''}" data-single-run="${esc(fKey)}" title="点击展开/收起详情">
        <span class="single-run-left"><span>${flatItems.length} 项操作</span></span>
        <span class="single-run-right"><span class="expand-caret">▾</span></span>
      </button>${panel}`;
    } else {
      inner = '';
    }
  }
  if (!blockHasRecords(blk, childMap, new Set())) {
    inner = '<div style="color:var(--muted);padding:4px 0">暂无记录</div>';
  }
  if (childBlocks.length) {
    inner += childBlocks.map(child => renderBlock(child, itemLookup, childMap, seen)).join('');
  }
  return `<div class="block-box ${styleKind}" data-block-id="${esc(blk.id)}">
    <div class="block-head">
      <div><span class="block-kind ${styleKind}">${esc(blk.kind)}</span> <b style="margin-left:4px;color:var(--text-bright)">${esc(blk.title)}</b></div>
      ${autoTag}
    </div>
    ${blk.summary ? `<div class="item-meta" style="margin-bottom:5px">${esc(blk.summary)}</div>` : ''}
    ${inner}
  </div>`;
}

function fmtClock(ms) {
  if (!isFinite(ms)) return '';
  const d = new Date(ms);
  const pad = n => String(n).padStart(2, '0');
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

const TL_SESSION_W = 230;
const TL_MIN_ZOOM = 0.5;
const TL_MAX_ZOOM = 256;

function fmtTimecode(sec) {
  const s = Math.max(0, Number(sec || 0));
  if (s < 1) return `+${Math.round(s * 1000)}ms`;
  if (s < 60) return `+${s.toFixed(1)}s`;
  const mins = Math.floor(s / 60);
  const rem = s - mins * 60;
  return `+${String(mins).padStart(2, '0')}:${rem.toFixed(1).padStart(4, '0')}`;
}

function fmtTickLabel(sec, stepSec) {
  const s = Math.max(0, Number(sec || 0));
  if (stepSec < 1) {
    if (s < 60) return `${s.toFixed(stepSec < 0.1 ? 2 : 1)}s`;
  }
  return fmtDur(s);
}

function pickNiceTickStep(rawStepSec) {
  const steps = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1200, 1800, 3600, 7200, 14400, 28800, 86400];
  for (const st of steps) {
    if (st >= rawStepSec) return st;
  }
  return Math.ceil(rawStepSec / 3600) * 3600;
}

function renderTimelinePlayheadStatusHtml() {
  const axis = state.tlAxis;
  if (!axis || state.tlPlayheadMs == null || !isFinite(state.tlPlayheadMs)) {
    return '<span class="pill" title="点击时间线任意位置放置时间截面线，双指捏合或 Ctrl+滚轮将围绕截面线缩放">点击放置截面线 · 双指/Ctrl+滚轮缩放</span>';
  }
  const t = Math.max(axis.minMs, Math.min(axis.maxMs, state.tlPlayheadMs));
  const rel = fmtTimecode((t - axis.minMs) / 1000);
  const clk = fmtClock(t);
  const hits = axis.allSpans.filter(sp => sp.startMs <= t && sp.endMs >= t);
  const hitSummary = hits.length
    ? ` · ${hits.length} 项活动`
    : ' · 空闲';
  const hitTitle = hits.length
    ? hits.map(sp => `${sp.attemptId} ${phaseLabel(sp.phase)} (${sp.label})`).join('\n')
    : '该时刻无正在运行的阶段';
  return `<span class="tl-playhead-pill" title="${esc(hitTitle)}"><span>▼ ${esc(rel)} (${esc(clk)})${esc(hitSummary)}</span><button type="button" class="tl-playhead-clear" data-tl-clear-playhead="1" title="清除截面线 (Esc)">×</button></span>`;
}

function updateTimelinePlayheadDom() {
  const axis = state.tlAxis;
  const lineEl = document.getElementById('tl-playhead-line');
  const capEl = document.getElementById('tl-playhead-cap');
  const statusSlot = document.getElementById('tl-playhead-status');
  if (statusSlot) {
    statusSlot.innerHTML = renderTimelinePlayheadStatusHtml();
  }
  if (!axis || !lineEl || !capEl) return;
  if (state.tlPlayheadMs == null || !isFinite(state.tlPlayheadMs)) {
    lineEl.style.display = 'none';
    capEl.style.display = 'none';
    return;
  }
  const t = Math.max(axis.minMs, Math.min(axis.maxMs, state.tlPlayheadMs));
  const trackX = axis.timeToX(t);
  lineEl.style.display = 'block';
  lineEl.style.left = (TL_SESSION_W + trackX).toFixed(2) + 'px';
  capEl.style.display = 'block';
  capEl.style.left = trackX.toFixed(2) + 'px';
  const tagEl = capEl.querySelector('.tl-playhead-tag');
  if (tagEl) {
    tagEl.textContent = fmtTimecode((t - axis.minMs) / 1000);
    tagEl.classList.toggle('flip-left', trackX > axis.trackW - 96);
  }
}

function updateTimelineHoverDom(clientX) {
  const axis = state.tlAxis;
  const scroller = document.querySelector('#timeline-view .tl-scroll');
  const lineEl = document.getElementById('tl-hover-line');
  const tagEl = document.getElementById('tl-hover-tag');
  if (!axis || !scroller || !lineEl || !tagEl || clientX == null) {
    if (lineEl) lineEl.style.display = 'none';
    if (tagEl) tagEl.style.display = 'none';
    state.tlHoverMs = null;
    return;
  }
  const rect = scroller.getBoundingClientRect();
  const relScreenX = clientX - rect.left - TL_SESSION_W;
  if (relScreenX < 0 || relScreenX > scroller.clientWidth - TL_SESSION_W) {
    lineEl.style.display = 'none';
    tagEl.style.display = 'none';
    state.tlHoverMs = null;
    return;
  }
  const trackX = scroller.scrollLeft + relScreenX;
  const clampedX = Math.max(axis.startX, Math.min(axis.endX, trackX));
  const t = axis.xToTime(clampedX);
  state.tlHoverMs = t;
  lineEl.style.display = 'block';
  lineEl.style.left = (TL_SESSION_W + clampedX).toFixed(2) + 'px';
  tagEl.style.display = 'block';
  tagEl.style.left = clampedX.toFixed(2) + 'px';
  tagEl.textContent = fmtTimecode((t - axis.minMs) / 1000);
  tagEl.classList.toggle('flip-left', clampedX > axis.trackW - 90);
}

function setTimelinePlayheadAtClientX(clientX) {
  const axis = state.tlAxis;
  const scroller = document.querySelector('#timeline-view .tl-scroll');
  if (!axis || !scroller) return;
  const rect = scroller.getBoundingClientRect();
  const relScreenX = Math.max(0, clientX - rect.left - TL_SESSION_W);
  const trackX = scroller.scrollLeft + relScreenX;
  state.tlPlayheadMs = axis.xToTime(trackX);
  updateTimelinePlayheadDom();
}

function applyTimelineZoom(factor, clientX) {
  const axis = state.tlAxis;
  const scroller = document.querySelector('#timeline-view .tl-scroll');
  if (!axis || !scroller || !isFinite(factor) || factor <= 0) return;
  const oldZoom = state.tlZoom || 1;
  const nextZoom = Math.min(TL_MAX_ZOOM, Math.max(TL_MIN_ZOOM, oldZoom * factor));
  if (Math.abs(nextZoom - oldZoom) < 1e-4) return;

  const rect = scroller.getBoundingClientRect();
  const visibleTrackW = Math.max(120, scroller.clientWidth - TL_SESSION_W);
  let anchorMs;
  let anchorScreenX;

  if (state.tlPlayheadMs != null && isFinite(state.tlPlayheadMs)) {
    // Video-editor behavior: zoom smoothly around the placed playhead cross-section line!
    anchorMs = Math.max(axis.minMs, Math.min(axis.maxMs, state.tlPlayheadMs));
    const oldX = axis.timeToX(anchorMs);
    const curScreenX = oldX - scroller.scrollLeft;
    if (curScreenX >= 0 && curScreenX <= visibleTrackW) {
      anchorScreenX = curScreenX;
    } else {
      anchorScreenX = visibleTrackW * 0.5;
    }
  } else {
    // No playhead placed yet: anchor around the mouse cursor X (or viewport center for keyboard zoom).
    if (clientX != null && isFinite(clientX)) {
      anchorScreenX = Math.max(0, Math.min(visibleTrackW, clientX - rect.left - TL_SESSION_W));
    } else {
      anchorScreenX = visibleTrackW * 0.5;
    }
    anchorMs = axis.xToTime(scroller.scrollLeft + anchorScreenX);
  }

  state.tlZoom = nextZoom;
  renderTimeline({ anchorMs, anchorScreenX });
}

function scheduleTimelineZoom(factor, clientX) {
  state.tlPendingZoomFactor *= factor;
  if (clientX != null) state.tlPendingZoomClientX = clientX;
  if (state.tlZoomRafId != null) return;
  const run = () => {
    const f = state.tlPendingZoomFactor;
    const cx = state.tlPendingZoomClientX;
    state.tlPendingZoomFactor = 1;
    state.tlPendingZoomClientX = null;
    state.tlZoomRafId = null;
    applyTimelineZoom(f, cx);
  };
  if (typeof requestAnimationFrame === 'function') {
    state.tlZoomRafId = requestAnimationFrame(run);
  } else {
    run();
  }
}

function resetTimelineView() {
  state.tlZoom = 1;
  renderTimeline({ resetScroll: true });
}

function renderTimeline(opts) {
  const options = opts || {};
  const el = document.getElementById('timeline-view');
  if (!el) return;
  const attempts = visibleAttempts();
  if (!attempts.length) {
    state.tlAxis = null;
    el.innerHTML = '<div class="empty-state">暂无 Attempt 记录。</div>';
    return;
  }

  // Extract timed spans per attempt with exact [startMs, endMs] wall-clock coordinates.
  const rows = [];
  const allSpans = [];
  const usedPhases = new Set();

  for (const att of attempts) {
    const rowSpans = [];
    for (const sp of (att.timeline || [])) {
      const durMs = Math.max(0, Number(sp.duration_s || 0) * 1000);
      let sMs = sp.started_at ? Date.parse(sp.started_at) : NaN;
      let eMs = sp.ended_at ? Date.parse(sp.ended_at) : NaN;
      if (!isFinite(eMs) && isFinite(sMs)) eMs = sMs + durMs;
      if (!isFinite(sMs) && isFinite(eMs)) sMs = eMs - durMs;
      if (!isFinite(sMs) || !isFinite(eMs)) continue;
      if (eMs <= sMs && durMs > 0) sMs = eMs - durMs;
      if (eMs < sMs) eMs = sMs;
      const entry = {
        attemptId: att.id,
        phase: sp.phase || 'other',
        label: sp.label || sp.phase || '',
        source: sp.source || 'item',
        open: Boolean(sp.open),
        color: sp.color || phaseColor(sp.phase),
        duration_s: Number(sp.duration_s || ((eMs - sMs) / 1000)),
        startMs: sMs,
        endMs: Math.max(eMs, sMs + 1),
      };
      rowSpans.push(entry);
      allSpans.push(entry);
      usedPhases.add(entry.phase);
    }
    // Sort so outer phase spans render behind inner item spans.
    rowSpans.sort((a, b) => (a.source === 'phase' ? 0 : 1) - (b.source === 'phase' ? 0 : 1) || a.startMs - b.startMs);
    rows.push({ att, spans: rowSpans });
  }

  if (!allSpans.length) {
    state.tlAxis = null;
    el.innerHTML = '<div class="empty-state">暂无计时区间。运行时用 harness-tracer run 包装每个阶段，或用 phase start/end 记录编辑和分析。</div>';
    return;
  }

  const minMs = Math.min(...allSpans.map(s => s.startMs));
  const maxMs = Math.max(...allSpans.map(s => s.endMs));
  const totalSpanSec = Math.max(0.1, (maxMs - minMs) / 1000);

  if (state.tlPlayheadMs != null && isFinite(state.tlPlayheadMs)) {
    state.tlPlayheadMs = Math.max(minMs, Math.min(maxMs, state.tlPlayheadMs));
  }

  // Build piecewise monotonic time axis: compresses long idle gaps and ultra-long uniform
  // stretches into `...` visual break segments when state.tlCompressGaps is enabled.
  const boundarySet = new Set([minMs, maxMs]);
  for (const sp of allSpans) {
    boundarySet.add(sp.startMs);
    boundarySet.add(sp.endMs);
  }
  const boundaries = [...boundarySet].sort((a, b) => a - b);

  // Sweep-line over span endpoints in O(N log N) to identify idle vs active intervals
  // without retaining quadratic span lists in memory.
  const sweepEvents = [];
  for (const sp of allSpans) {
    const lbl = `${sp.attemptId}(${phaseLabel(sp.phase)})`;
    sweepEvents.push({ t: sp.startMs, delta: 1, lbl });
    sweepEvents.push({ t: sp.endMs, delta: -1, lbl });
  }
  sweepEvents.sort((a, b) => a.t - b.t || a.delta - b.delta);

  const rawSegs = [];
  const activeCounts = new Map();
  let evPtr = 0;
  let normalTotalSec = 0;
  for (let i = 0; i < boundaries.length - 1; i++) {
    const s = boundaries[i], e = boundaries[i + 1];
    while (evPtr < sweepEvents.length && sweepEvents[evPtr].t <= s) {
      const ev = sweepEvents[evPtr++];
      const next = (activeCounts.get(ev.lbl) || 0) + ev.delta;
      if (next > 0) activeCounts.set(ev.lbl, next);
      else activeCounts.delete(ev.lbl);
    }
    const dtSec = (e - s) / 1000;
    if (dtSec <= 0) continue;
    const active = activeCounts.size > 0;
    const compressThreshold = active ? 35 : 12;
    const compressed = Boolean(state.tlCompressGaps && dtSec > compressThreshold);
    let activeLabels = null;
    if (compressed && active) {
      activeLabels = [];
      for (const k of activeCounts.keys()) {
        activeLabels.push(k);
        if (activeLabels.length >= 4) break;
      }
    }
    rawSegs.push({ s, e, dtSec, active, activeLabels, compressed });
    if (!compressed) normalTotalSec += dtSec;
  }

  const existingScroller = el.querySelector('.tl-scroll');
  const prevScrollTop = existingScroller ? existingScroller.scrollTop : 0;
  const prevScrollLeft = existingScroller ? existingScroller.scrollLeft : 0;

  const vpW = Math.max(420, (el.clientWidth || 860) - TL_SESSION_W - 16);
  const padL = 12;
  const padR = 40;
  const compressedCount = rawSegs.filter(sg => sg.compressed).length;
  const breakW = Math.min(50, Math.max(28, Math.round(50 * Math.min(1, state.tlZoom))));
  const reservedBreakW = compressedCount * breakW;
  const availLinearW = Math.max(60, (vpW - padL - padR) * state.tlZoom - reservedBreakW);
  const pxPerSec = normalTotalSec > 0 ? Math.max(0.001, availLinearW / normalTotalSec) : 12;

  const axisSegs = [];
  let cursorX = padL;
  for (const sg of rawSegs) {
    const w = sg.compressed ? breakW : (sg.dtSec * pxPerSec);
    axisSegs.push({ ...sg, x0: cursorX, x1: cursorX + w, w });
    cursorX += w;
  }
  const startX = axisSegs.length ? axisSegs[0].x0 : padL;
  const endX = axisSegs.length ? axisSegs[axisSegs.length - 1].x1 : padL;
  const trackW = Math.max(vpW, Math.ceil(endX + padR));

  function timeToX(ms) {
    if (!axisSegs.length || ms <= minMs) return startX;
    if (ms >= maxMs) return endX;
    for (const sg of axisSegs) {
      if (ms >= sg.s && ms <= sg.e) {
        const frac = (sg.e > sg.s) ? (ms - sg.s) / (sg.e - sg.s) : 0;
        return sg.x0 + frac * sg.w;
      }
    }
    return endX;
  }

  function xToTime(x) {
    if (!axisSegs.length || x <= startX) return minMs;
    if (x >= endX) return maxMs;
    for (const sg of axisSegs) {
      if (x >= sg.x0 && x <= sg.x1) {
        const frac = (sg.w > 0) ? (x - sg.x0) / sg.w : 0;
        return sg.s + frac * (sg.e - sg.s);
      }
    }
    return maxMs;
  }

  function spanCrossesBreak(sMs, eMs) {
    return axisSegs.some(sg => sg.compressed && sg.s >= sMs && sg.e <= eMs);
  }

  state.tlAxis = { minMs, maxMs, totalSpanSec, axisSegs, allSpans, startX, endX, trackW, vpW, pxPerSec, timeToX, xToTime };

  // Generate clean nice-step vertical gridlines & ruler ticks (~every 90px) plus inspectable `...` break bands.
  const tickStepSec = pickNiceTickStep(92 / Math.max(0.001, pxPerSec));
  const tickStepMs = tickStepSec * 1000;
  const gridTicks = [];
  let lastTickX = -999;
  const breakBands = [];

  for (const sg of axisSegs) {
    if (sg.compressed) {
      breakBands.push(sg);
      lastTickX = sg.x1;
      continue;
    }
    if (sg.x0 - lastTickX >= 78) {
      gridTicks.push({ x: sg.x0, label: fmtTickLabel((sg.s - minMs) / 1000, tickStepSec) });
      lastTickX = sg.x0;
    }
    const firstMultiple = Math.ceil((sg.s - minMs) / tickStepMs) * tickStepMs;
    for (let relMs = firstMultiple; minMs + relMs < sg.e; relMs += tickStepMs) {
      const tms = minMs + relMs;
      if (tms <= sg.s) continue;
      const tx = sg.x0 + ((tms - sg.s) / (sg.e - sg.s)) * sg.w;
      if (tx - lastTickX >= 74 && sg.x1 - tx >= 24) {
        gridTicks.push({ x: tx, label: fmtTickLabel(relMs / 1000, tickStepSec) });
        lastTickX = tx;
      }
    }
  }
  if (endX - lastTickX >= 58) {
    gridTicks.push({ x: endX, label: fmtTickLabel(totalSpanSec, tickStepSec) });
  }

  function breakTipAttrs(sg) {
    const kindTxt = sg.active ? '已折叠超长连续时段' : '已省略空闲时段';
    const head = `${kindTxt} · ${fmtDur(sg.dtSec)}`;
    const relRange = `+${fmtDur((sg.s - minMs) / 1000)} → +${fmtDur((sg.e - minMs) / 1000)} (${fmtClock(sg.s)} → ${fmtClock(sg.e)})`;
    const activeTxt = (sg.active && sg.activeLabels && sg.activeLabels.length)
      ? ' · 运行中: ' + sg.activeLabels.join(', ')
      : '';
    const body = `${relRange}${activeTxt} · 双击可展开完整时间轴`;
    const midMs = Math.round((sg.s + sg.e) / 2);
    return `data-tl-head="${esc(head)}" data-tl-body="${esc(body)}" data-tl-break-mid="${midMs}"`;
  }

  const rulerHtml =
    gridTicks.map(t => `<div class="tl-tick" style="left:${t.x.toFixed(1)}px">${esc(t.label)}</div>`).join('') +
    breakBands.map(sg =>
      `<div class="tl-break-head" style="left:${sg.x0.toFixed(1)}px;width:${sg.w.toFixed(1)}px" ${breakTipAttrs(sg)}>...</div>`
    ).join('') +
    `<div id="tl-hover-tag" class="tl-hover-tag" style="display:none"></div>` +
    `<div id="tl-playhead-cap" class="tl-playhead-cap" style="display:none"><div class="tl-playhead-head"></div><div class="tl-playhead-stem"></div><div class="tl-playhead-tag"></div></div>`;

  const bgGridHtml =
    gridTicks.map(t => `<div class="tl-gridline" style="left:${t.x.toFixed(1)}px"></div>`).join('') +
    breakBands.map(sg =>
      `<div class="tl-break-band" style="left:${sg.x0.toFixed(1)}px;width:${sg.w.toFixed(1)}px" ${breakTipAttrs(sg)}></div>`
    ).join('');

  const rowsHtml = rows.map(({ att, spans }) => {
    const isBest = att.id === DAG.best_attempt_id;
    const isSel = att.id === state.selectedId;
    const dur = (att.stats || {}).total_duration_s || 0;
    const barsHtml = spans.map(sp => {
      const x1 = timeToX(sp.startMs);
      const x2 = timeToX(sp.endMs);
      const w = Math.max(2, x2 - x1);
      const hasBreak = spanCrossesBreak(sp.startMs, sp.endMs);
      const relStart = fmtDur((sp.startMs - minMs) / 1000);
      const relEnd = fmtDur((sp.endMs - minMs) / 1000);
      const tipHead = esc(`${att.id} · ${phaseLabel(sp.phase)} (${fmtDur(sp.duration_s)})`);
      const tipBody = esc(`${sp.label} · +${relStart} → +${relEnd} (${fmtClock(sp.startMs)} → ${fmtClock(sp.endMs)})${hasBreak ? ' · 含折叠时段' : ''}${sp.open ? ' · 进行中' : ''}`);
      const inlineTxt = w >= 68
        ? `${phaseLabel(sp.phase)}${hasBreak ? ' ... ' : ' '}${fmtDur(sp.duration_s)}`
        : (w >= 34 ? (hasBreak ? '...' : fmtDur(sp.duration_s)) : '');
      const cls = `tl-bar ${sp.source === 'phase' ? 'source-phase' : ''} ${hasBreak ? 'has-break' : ''}`;
      return `<div class="${cls}" style="left:${x1.toFixed(2)}px;width:${w.toFixed(2)}px;background-color:${sp.color}" data-attempt-id="${esc(att.id)}" data-tl-head="${tipHead}" data-tl-body="${tipBody}">
        <span class="tl-bar-text">${esc(inlineTxt)}</span>
      </div>`;
    }).join('');

    return `<div class="tl-row ${isSel ? 'selected' : ''}">
      <div class="tl-session-cell" data-attempt-id="${esc(att.id)}" title="${esc(att.id + ': ' + displayTitle(att))}">
        <div class="tl-session-top">
          <span class="tl-session-id">${isBest ? '★ ' : ''}${esc(att.id)}</span>
          <span style="display:inline-flex;align-items:center;gap:5px">
            <span class="status-badge ${statusClass(att.status)}">${esc(att.status || 'running')}</span>
            <span style="font-family:monospace;font-size:10.5px;color:var(--muted)">${(att.timeline || []).length ? fmtDur(dur) : '未计时'}</span>
          </span>
        </div>
        <div class="tl-session-title">${esc(displayTitle(att))}</div>
      </div>
      <div class="tl-lane" style="width:${trackW}px">${bgGridHtml}${barsHtml}</div>
    </div>`;
  }).join('');

  const legendHtml = [...usedPhases].map(ph =>
    `<span class="tl-legend-item"><span class="tl-dot" style="background:${phaseColor(ph)}"></span>${esc(phaseLabel(ph))}</span>`
  ).join('');

  const toolbarHtml = `
    <div class="tl-legend">${legendHtml}</div>
    <div class="tl-controls">
      <span id="tl-playhead-status">${renderTimelinePlayheadStatusHtml()}</span>
      <span class="pill" title="总跨度">${esc(fmtClock(minMs))} → ${esc(fmtClock(maxMs))} (${fmtDur(totalSpanSec)})</span>
      <button type="button" class="${state.tlCompressGaps ? 'active' : ''}" data-tl-compress="1">省略长时段 (...)</button>
      <button type="button" data-tl-fit="1" title="重置缩放并适应窗口 (0)">适应视图</button>
    </div>`;

  const gridInnerHtml = `
    <div class="tl-ruler-row">
      <div class="tl-corner"><span>Session (${rows.length})</span><span>耗时</span></div>
      <div class="tl-ruler-track" style="width:${trackW}px">${rulerHtml}</div>
    </div>
    ${rowsHtml}
    <div id="tl-hover-line" class="tl-hover-line" style="display:none"></div>
    <div id="tl-playhead-line" class="tl-playhead-line" style="display:none"></div>`;

  // Keep existing .tl-scroll container alive across zoom/re-renders so macOS momentum scroll
  // and trackpad gesture state are never interrupted.
  let toolbarEl = el.querySelector(':scope > .tl-toolbar');
  let scrollerEl = el.querySelector(':scope > .tl-scroll');
  let gridWrapEl = scrollerEl ? scrollerEl.querySelector(':scope > .tl-grid-wrap') : null;
  if (!toolbarEl || !scrollerEl || !gridWrapEl) {
    el.innerHTML = `<div class="tl-toolbar"></div><div class="tl-scroll"><div class="tl-grid-wrap"></div></div>`;
    toolbarEl = el.querySelector(':scope > .tl-toolbar');
    scrollerEl = el.querySelector(':scope > .tl-scroll');
    gridWrapEl = scrollerEl.querySelector(':scope > .tl-grid-wrap');
  }
  toolbarEl.innerHTML = toolbarHtml;
  gridWrapEl.style.width = `${TL_SESSION_W + trackW}px`;
  gridWrapEl.innerHTML = gridInnerHtml;

  if (options.resetScroll) {
    scrollerEl.scrollLeft = 0;
    scrollerEl.scrollTop = 0;
  } else {
    scrollerEl.scrollTop = prevScrollTop;
    if (options.anchorMs != null && isFinite(options.anchorMs)) {
      const newAnchorX = timeToX(options.anchorMs);
      const targetScreenX = (options.anchorScreenX != null && isFinite(options.anchorScreenX))
        ? options.anchorScreenX
        : Math.max(120, scrollerEl.clientWidth - TL_SESSION_W) * 0.5;
      scrollerEl.scrollLeft = Math.max(0, newAnchorX - targetScreenX);
    } else {
      scrollerEl.scrollLeft = prevScrollLeft;
    }
  }
  updateTimelinePlayheadDom();
}

function renderProfiling() {
  const el = document.getElementById('profiling-view');
  const gp = DAG.global_profiling || {};
  const entries = Object.entries(gp.by_phase || {});
  const total = gp.total_s || 1;
  const globalBars = entries.map(([k, v]) => `
    <div class="bar-row" title="${esc(k)}">
      <span style="font-weight:600">${esc(phaseLabel(k))}</span>
      <div class="bar-track"><div class="bar-fill" style="width:${(v / total) * 100}%;background:${phaseColor(k)}"></div></div>
      <span style="text-align:right;font-family:monospace">${fmtDur(v)} (${((v / total) * 100).toFixed(1)}%)</span>
    </div>`).join('');

  const maxAttDur = Math.max(0.01, ...(DAG.attempts || []).map(a => (a.stats || {}).total_duration_s || 0));
  const perAttempt = (DAG.attempts || []).map(att => {
    const dur = (att.stats || {}).total_duration_s || 0;
    const segs = Object.entries(att.phase_summary || {}).map(([k, v]) =>
      `<div style="width:${(v / maxAttDur) * 100}%;background:${phaseColor(k)}" title="${esc(k)}: ${fmtDur(v)}"></div>`
    ).join('');
    return `<div style="margin-bottom:10px;cursor:pointer" data-attempt-id="${esc(att.id)}" data-switch-dag="1">
      <div style="display:flex;justify-content:space-between;margin-bottom:3px">
        <span><b>${esc(att.id)}</b>: ${esc(displayTitle(att))}</span>
        <span style="font-family:monospace">${(att.timeline || []).length ? fmtDur(dur) : '未计时'}</span>
      </div>
      <div class="stack-bar">${segs}</div>
    </div>`;
  }).join('');

  const gu = DAG.global_usage || {};
  let tokenSection = '';
  if (gu.total_tokens > 0) {
    const maxAttTok = Math.max(1, ...(DAG.attempts || []).map(a => (a.usage && a.usage.total_tokens) || 0));
    const perAttTok = (DAG.attempts || []).map(att => {
      const u = att.usage || {};
      const tot = u.total_tokens || 0;
      const pct = (tot / maxAttTok) * 100;
      return `<div style="margin-bottom:9px;cursor:pointer" data-attempt-id="${esc(att.id)}" data-switch-dag="1">
        <div style="display:flex;justify-content:space-between;margin-bottom:3px">
          <span><b>${esc(att.id)}</b>: ${esc(displayTitle(att))}</span>
          <span style="font-family:monospace">${fmtTokens(tot)} (in ${fmtTokens(u.input_tokens || 0)} / out ${fmtTokens(u.output_tokens || 0)})</span>
        </div>
        <div class="bar-track"><div class="bar-fill" style="width:${pct}%;background:#3b82f6"></div></div>
      </div>`;
    }).join('');
    tokenSection = `
    <div class="section" style="margin-bottom:16px">
      <div class="section-title">
        <span>Token 消耗分布</span>
        <span>总计 ${fmtTokens(gu.total_tokens)} · 输入 ${fmtTokens(gu.input_tokens)} · 输出 ${fmtTokens(gu.output_tokens)} · 缓存读取 ${fmtTokens(gu.cache_read_tokens || 0)}</span>
      </div>
      ${perAttTok}
    </div>`;
  }

  el.innerHTML = `
    ${tokenSection}
    <div class="section" style="margin-bottom:16px">
      <div class="section-title"><span>全局阶段耗时分布</span><span>${timingCoverage(DAG.attempts || [])}</span></div>
      ${globalBars || '<div class="empty-state">暂无阶段计时数据</div>'}
    </div>
    <div class="section">
      <div class="section-title">各次尝试耗时对比（点击跳转至 DAG 节点）</div>
      ${perAttempt || '<div class="empty-state">暂无尝试记录</div>'}
    </div>`;
}

function selectAttempt(id) {
  if (state.foldLeaves && terminalLeaves().has(id)) state.foldLeaves = false;
  state.selectedId = id;
  if (state.view !== 'dag') state.drawerForcedInAltView = true;
  renderDag();
  renderDrawer();
  if (state.view === 'timeline') renderTimeline();
}

function focusAttempt(id) {
  const p = state.nodePos && state.nodePos[id];
  const vpEl = document.getElementById('dag-viewport');
  if (!p || !vpEl) return;
  const vw = vpEl.clientWidth || 800;
  const vh = vpEl.clientHeight || 600;
  const targetScale = Math.max(state.scale, 1.0);
  state.scale = Math.min(1.4, targetScale);
  state.tx = vw / 2 - (p.x + NODE_W / 2) * state.scale;
  state.ty = vh / 2 - (p.y + p.h / 2) * state.scale;
  applyTransform();
}

function closeDrawer() {
  if (state.view !== 'dag') {
    state.drawerForcedInAltView = false;
  } else {
    state.selectedId = null;
  }
  renderDag();
  renderDrawer();
  if (state.view === 'timeline') renderTimeline();
}

function switchView(v) {
  state.view = v;
  state.drawerForcedInAltView = false;
  document.getElementById('tab-dag').classList.toggle('active', v === 'dag');
  document.getElementById('tab-timeline').classList.toggle('active', v === 'timeline');
  document.getElementById('tab-prof').classList.toggle('active', v === 'profiling');
  document.getElementById('dag-viewport').style.display = v === 'dag' ? 'block' : 'none';
  document.getElementById('timeline-view').classList.toggle('hidden', v !== 'timeline');
  document.getElementById('profiling-view').classList.toggle('hidden', v !== 'profiling');
  renderDrawer();
  if (v === 'timeline') renderTimeline();
  if (v === 'profiling') renderProfiling();
}

function switchDrawerTab(t) {
  state.drawerTab = t;
  renderDrawer();
}

function toggleBestPath() {
  state.highlightBest = !state.highlightBest;
  document.getElementById('btn-best').classList.toggle('active', state.highlightBest);
  renderDag();
}

function toggleRefEdges() {
  state.showRefEdges = !state.showRefEdges;
  const btn = document.getElementById('btn-ref-edges');
  if (btn) btn.classList.toggle('active', state.showRefEdges);
  renderDag();
}

function toggleLive() {
  state.liveEnabled = !state.liveEnabled;
  renderHeader();
}

function applyTransform() {
  const stage = document.getElementById('canvas-stage');
  if (stage) {
    stage.style.transform = `translate(${state.tx}px, ${state.ty}px) scale(${state.scale})`;
  }
  const vpEl = document.getElementById('dag-viewport');
  if (vpEl) {
    const step = Math.max(10, 24 * state.scale);
    vpEl.style.backgroundSize = `100% 100%, ${step}px ${step}px`;
    vpEl.style.backgroundPosition = `0 0, ${state.tx}px ${state.ty}px`;
  }
  const pct = document.getElementById('zoom-pct');
  if (pct) pct.textContent = Math.round(state.scale * 100) + '%';
}

function fitToView() {
  const vpEl = document.getElementById('dag-viewport');
  if (!vpEl) return;
  const vw = vpEl.clientWidth || 900;
  const vh = vpEl.clientHeight || 620;
  const b = state.bounds || { minX: 0, minY: 0, maxX: 800, maxY: 500 };
  const padX = 56, padY = 52;
  const gw = Math.max(1, b.maxX - b.minX);
  const gh = Math.max(1, b.maxY - b.minY);
  const s = Math.min(1.12, Math.max(0.25, Math.min((vw - padX * 2) / gw, (vh - padY * 2) / gh)));
  state.scale = s;
  state.tx = (vw - gw * s) / 2 - b.minX * s;
  state.ty = Math.max(32, (vh - gh * s) / 2 - b.minY * s);
  applyTransform();
}

function resetZoom() {
  const vpEl = document.getElementById('dag-viewport');
  const vw = (vpEl && vpEl.clientWidth) || 900;
  const b = state.bounds || { minX: 0, minY: 0, maxX: 800, maxY: 500 };
  const gw = Math.max(1, b.maxX - b.minX);
  state.scale = 1;
  state.tx = Math.max(40, (vw - gw) / 2 - b.minX);
  state.ty = 40 - b.minY;
  applyTransform();
}

function zoomAt(clientX, clientY, factor) {
  const vpEl = document.getElementById('dag-viewport');
  if (!vpEl) return;
  const rect = vpEl.getBoundingClientRect();
  const mx = clientX - rect.left;
  const my = clientY - rect.top;
  const nextScale = Math.min(2.5, Math.max(0.2, state.scale * factor));
  const worldX = (mx - state.tx) / state.scale;
  const worldY = (my - state.ty) / state.scale;
  state.scale = nextScale;
  state.tx = mx - worldX * nextScale;
  state.ty = my - worldY * nextScale;
  applyTransform();
}

function zoomBy(factor) {
  const vpEl = document.getElementById('dag-viewport');
  if (!vpEl) return;
  const rect = vpEl.getBoundingClientRect();
  zoomAt(rect.left + rect.width / 2, rect.top + rect.height / 2, factor);
}

// Smooth Pan, Zoom-to-Cursor, Click-to-Deselect, and Middle/Space Panning
const vp = document.getElementById('dag-viewport');
vp.addEventListener('mousedown', e => {
  if (e.target.closest('.zoom-hud') || e.target.closest('.legend')) return;
  const isMiddle = e.button === 1;
  const isLeft = e.button === 0;
  if (!isMiddle && !isLeft) return;
  const onCard = Boolean(e.target.closest('.node-card'));
  if (onCard && !isMiddle && !state.spaceDown) return;
  if (isMiddle) e.preventDefault();
  state.panCandidate = true;
  state.dragging = false;
  state.dragMoved = false;
  state.dragStartClientX = e.clientX;
  state.dragStartClientY = e.clientY;
  state.dragOriginTx = state.tx;
  state.dragOriginTy = state.ty;
});

window.addEventListener('mousemove', e => {
  if (state.tlScrubbing) {
    setTimelinePlayheadAtClientX(e.clientX);
    updateTimelineHoverDom(e.clientX);
    return;
  }
  if (state.tlPanning) {
    const scroller = document.querySelector('#timeline-view .tl-scroll');
    if (scroller) {
      const dx = e.clientX - state.tlPanStartX;
      const dy = e.clientY - state.tlPanStartY;
      if (Math.hypot(dx, dy) >= 3) state.tlPanMoved = true;
      scroller.scrollLeft = Math.max(0, state.tlPanOriginLeft - dx);
      scroller.scrollTop = Math.max(0, state.tlPanOriginTop - dy);
    }
    return;
  }
  if (state.resizingDrawer) {
    const minW = 300;
    const maxW = Math.min(window.innerWidth * 0.78, 1080);
    const nextW = Math.round(Math.min(maxW, Math.max(minW, window.innerWidth - e.clientX)));
    state.drawerWidth = nextW;
    const drawer = document.getElementById('detail-drawer');
    if (drawer) drawer.style.width = nextW + 'px';
    return;
  }
  if (!state.panCandidate) return;
  const dx = e.clientX - state.dragStartClientX;
  const dy = e.clientY - state.dragStartClientY;
  if (!state.dragging && Math.hypot(dx, dy) >= 4) {
    state.dragging = true;
    state.dragMoved = true;
    vp.classList.add('dragging');
    document.body.classList.add('panning-canvas');
  }
  if (state.dragging) {
    state.tx = state.dragOriginTx + dx;
    state.ty = state.dragOriginTy + dy;
    applyTransform();
  }
});

window.addEventListener('mouseup', e => {
  if (state.tlScrubbing) {
    state.tlScrubbing = false;
    return;
  }
  if (state.tlPanning) {
    const suppress = state.tlPanButton === 0 && state.tlPanMoved;
    state.tlPanning = false;
    state.tlPanMoved = false;
    state.tlSuppressNextClick = suppress;
    if (suppress) setTimeout(() => { state.tlSuppressNextClick = false; }, 0);
    const scroller = document.querySelector('#timeline-view .tl-scroll');
    if (scroller) scroller.classList.remove('panning');
    return;
  }
  if (state.resizingDrawer) {
    state.resizingDrawer = false;
    document.body.classList.remove('resizing-drawer');
    return;
  }
  if (state.panCandidate) {
    const wasMoved = state.dragMoved;
    const onCard = Boolean(e.target && e.target.closest && e.target.closest('.node-card'));
    const onHud = Boolean(e.target && e.target.closest && (e.target.closest('.zoom-hud') || e.target.closest('.legend')));
    state.panCandidate = false;
    state.dragging = false;
    state.dragMoved = false;
    vp.classList.remove('dragging');
    document.body.classList.remove('panning-canvas');
    // Plain click on empty canvas clears selection cleanly.
    if (!wasMoved && !onCard && !onHud && e.button === 0 && state.selectedId) {
      closeDrawer();
    }
  }
});

vp.addEventListener('wheel', e => {
  e.preventDefault();
  const intensity = e.ctrlKey ? 0.008 : 0.0014;
  const factor = Math.exp(-e.deltaY * intensity);
  zoomAt(e.clientX, e.clientY, factor);
}, { passive: false });

// Resizable Right Drawer Splitter
const resizerEl = document.getElementById('drawer-resizer');
if (resizerEl) {
  resizerEl.addEventListener('mousedown', e => {
    if (e.button !== 0) return;
    e.preventDefault();
    state.resizingDrawer = true;
    document.body.classList.add('resizing-drawer');
  });
}

// Custom Hover Tooltip for Edges
const edgeTipEl = document.getElementById('edge-tooltip');
document.getElementById('edges-layer').addEventListener('mousemove', e => {
  const hit = e.target.closest('.edge-hit');
  if (!hit || !edgeTipEl) {
    if (edgeTipEl) edgeTipEl.style.display = 'none';
    return;
  }
  const head = hit.getAttribute('data-tip-head') || '';
  const body = hit.getAttribute('data-tip-body') || '';
  edgeTipEl.innerHTML = `<div class="et-head">${esc(head)}</div>${body ? `<div>${esc(body)}</div>` : ''}`;
  edgeTipEl.style.display = 'block';
  edgeTipEl.style.left = Math.min(window.innerWidth - 360, e.clientX + 14) + 'px';
  edgeTipEl.style.top = Math.min(window.innerHeight - 90, e.clientY + 14) + 'px';
});
document.getElementById('edges-layer').addEventListener('mouseleave', () => {
  if (edgeTipEl) edgeTipEl.style.display = 'none';
});

// Keyboard shortcuts (+ / - / 0 / Esc / Space-pan / Arrow playhead nudge)
window.addEventListener('keydown', e => {
  if (e.target && (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA' || e.target.tagName === 'SELECT')) return;
  if (e.code === 'Space') { state.spaceDown = true; vp.style.cursor = 'grab'; }
  else if (e.key === 'Escape') {
    if (state.selectedId) closeDrawer();
    else if (state.view === 'timeline' && state.tlPlayheadMs != null) {
      state.tlPlayheadMs = null;
      updateTimelinePlayheadDom();
    }
  }
  else if (e.key === '=' || e.key === '+') {
    if (state.view === 'timeline') applyTimelineZoom(1.25, null);
    else zoomBy(1.15);
  }
  else if (e.key === '-') {
    if (state.view === 'timeline') applyTimelineZoom(0.8, null);
    else zoomBy(0.87);
  }
  else if (e.key === '0') {
    if (state.view === 'timeline') resetTimelineView();
    else fitToView();
  }
  else if (state.view === 'timeline' && state.tlAxis && state.tlPlayheadMs != null && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) {
    e.preventDefault();
    const scroller = document.querySelector('#timeline-view .tl-scroll');
    const stepPx = Math.max(8, ((scroller ? scroller.clientWidth : 800) - TL_SESSION_W) * 0.02);
    const curX = state.tlAxis.timeToX(state.tlPlayheadMs);
    const nextX = curX + (e.key === 'ArrowRight' ? stepPx : -stepPx);
    state.tlPlayheadMs = state.tlAxis.xToTime(nextX);
    updateTimelinePlayheadDom();
  }
});
window.addEventListener('keyup', e => {
  if (e.code === 'Space') { state.spaceDown = false; vp.style.cursor = ''; }
});

// Delegated click & double-click handlers for attempt selection (avoids inline JS interpolation / XSS)
document.getElementById('nodes-layer').addEventListener('click', e => {
  if (state.spaceDown) return;
  const card = e.target.closest('[data-attempt-id]');
  if (card) selectAttempt(card.getAttribute('data-attempt-id'));
});
document.getElementById('nodes-layer').addEventListener('dblclick', e => {
  const card = e.target.closest('[data-attempt-id]');
  if (card) {
    const id = card.getAttribute('data-attempt-id');
    selectAttempt(id);
    focusAttempt(id);
  }
});
document.getElementById('drawer-body').addEventListener('click', e => {
  const tabBtn = e.target.closest('[data-switch-tab]');
  if (tabBtn) {
    switchDrawerTab(tabBtn.getAttribute('data-switch-tab'));
    return;
  }
  const cmBtn = e.target.closest('[data-code-mode]');
  if (cmBtn) {
    const fKey = cmBtn.getAttribute('data-code-mode');
    const modeVal = cmBtn.getAttribute('data-mode-val');
    if (fKey && modeVal) {
      state.codeFileMode[fKey] = modeVal;
      renderDrawer();
    }
    return;
  }
  const srBtn = e.target.closest('[data-single-run]');
  if (srBtn) {
    const aid = srBtn.getAttribute('data-single-run');
    state.activeSingleRun[aid] = !state.activeSingleRun[aid];
    renderDrawer();
    return;
  }
  const lpBtn = e.target.closest('[data-loop-block]');
  if (lpBtn) {
    const bid = lpBtn.getAttribute('data-loop-block');
    const itNo = Number(lpBtn.getAttribute('data-loop-iter'));
    state.activeLoopIter[bid] = (state.activeLoopIter[bid] === itNo) ? null : itNo;
    renderDrawer();
    return;
  }
  const brBtn = e.target.closest('[data-tree-block]');
  if (brBtn) {
    const bid = brBtn.getAttribute('data-tree-block');
    const bname = brBtn.getAttribute('data-tree-branch');
    state.activeTreeBranch[bid] = (state.activeTreeBranch[bid] === bname) ? null : bname;
    renderDrawer();
    return;
  }
  const card = e.target.closest('[data-attempt-id]');
  if (card) {
    const id = card.getAttribute('data-attempt-id');
    selectAttempt(id);
    focusAttempt(id);
  }
});
const tlViewEl = document.getElementById('timeline-view');
tlViewEl.addEventListener('mousedown', e => {
  if (e.target.closest('.tl-toolbar')) return;
  const scroller = tlViewEl.querySelector('.tl-scroll');
  if (!scroller) return;
  if (e.button === 1 || (e.button === 0 && state.spaceDown)) {
    e.preventDefault();
    state.tlPanning = true;
    state.tlPanButton = e.button;
    state.tlPanMoved = false;
    state.tlPanStartX = e.clientX;
    state.tlPanStartY = e.clientY;
    state.tlPanOriginLeft = scroller.scrollLeft;
    state.tlPanOriginTop = scroller.scrollTop;
    scroller.classList.add('panning');
    return;
  }
  if (e.button === 0 && e.target.closest('.tl-ruler-track')) {
    e.preventDefault();
    state.tlScrubbing = true;
    setTimelinePlayheadAtClientX(e.clientX);
  }
});
tlViewEl.addEventListener('click', e => {
  const clearPhBtn = e.target.closest('[data-tl-clear-playhead]');
  if (clearPhBtn) {
    state.tlPlayheadMs = null;
    updateTimelinePlayheadDom();
    return;
  }
  const compBtn = e.target.closest('[data-tl-compress]');
  if (compBtn) {
    const anchorMs = state.tlPlayheadMs;
    const scroller = tlViewEl.querySelector('.tl-scroll');
    let anchorScreenX = null;
    if (anchorMs != null && state.tlAxis && scroller) {
      const curX = state.tlAxis.timeToX(anchorMs) - scroller.scrollLeft;
      const visW = Math.max(120, scroller.clientWidth - TL_SESSION_W);
      anchorScreenX = (curX >= 0 && curX <= visW) ? curX : visW * 0.5;
    }
    state.tlCompressGaps = !state.tlCompressGaps;
    renderTimeline(anchorMs != null ? { anchorMs, anchorScreenX } : {});
    return;
  }
  const fitBtn = e.target.closest('[data-tl-fit]');
  if (fitBtn) {
    resetTimelineView();
    return;
  }
  if (state.tlSuppressNextClick) {
    state.tlSuppressNextClick = false;
    return;
  }
  if (state.spaceDown) return;
  // Click anywhere in the lanes or ruler places/moves the video-editor playhead line.
  if (e.target.closest('.tl-lane') || e.target.closest('.tl-ruler-track')) {
    setTimelinePlayheadAtClientX(e.clientX);
  }
  const hit = e.target.closest('[data-attempt-id]');
  if (hit) {
    selectAttempt(hit.getAttribute('data-attempt-id'));
  }
});
tlViewEl.addEventListener('dblclick', e => {
  const brk = e.target.closest('.tl-break-head, .tl-break-band');
  if (brk && state.tlCompressGaps) {
    const midMs = Number(brk.getAttribute('data-tl-break-mid'));
    state.tlCompressGaps = false;
    if (isFinite(midMs)) {
      state.tlPlayheadMs = midMs;
      renderTimeline({ anchorMs: midMs });
    } else {
      renderTimeline();
    }
  }
});
tlViewEl.addEventListener('mousemove', e => {
  if (e.target.closest('.tl-lane') || e.target.closest('.tl-ruler-track')) {
    updateTimelineHoverDom(e.clientX);
  } else {
    updateTimelineHoverDom(null);
  }
  const tipTarget = e.target.closest('.tl-bar, .tl-break-band, .tl-break-head');
  if (!tipTarget || !edgeTipEl) {
    if (edgeTipEl) edgeTipEl.style.display = 'none';
    return;
  }
  const head = tipTarget.getAttribute('data-tl-head') || '';
  const body = tipTarget.getAttribute('data-tl-body') || '';
  edgeTipEl.innerHTML = `<div class="et-head">${esc(head)}</div>${body ? `<div>${esc(body)}</div>` : ''}`;
  edgeTipEl.style.display = 'block';
  edgeTipEl.style.left = Math.min(window.innerWidth - 360, e.clientX + 14) + 'px';
  edgeTipEl.style.top = Math.min(window.innerHeight - 100, e.clientY + 14) + 'px';
});
tlViewEl.addEventListener('mouseleave', () => {
  if (edgeTipEl) edgeTipEl.style.display = 'none';
  updateTimelineHoverDom(null);
});
// macOS Trackpad two-finger scroll (deltaX / deltaY without ctrlKey) flows natively through .tl-scroll.
// Trackpad two-finger pinch-to-zoom (wheel with ctrlKey=true) and Ctrl/Cmd+Wheel zoom smoothly around
// the active playhead cross-section line (or cursor if no playhead is placed yet).
tlViewEl.addEventListener('wheel', e => {
  if (!e.ctrlKey && !e.metaKey) return;
  const scroller = tlViewEl.querySelector('.tl-scroll');
  if (!scroller || !state.tlAxis) return;
  e.preventDefault();
  let dy = e.deltaY;
  if (e.deltaMode === 1) dy *= 16;
  else if (e.deltaMode === 2) dy *= 400;
  if (!isFinite(dy) || dy === 0) return;
  dy = Math.max(-120, Math.min(120, dy));
  const factor = Math.exp(-dy * 0.01);
  scheduleTimelineZoom(factor, e.clientX);
}, { passive: false });
// Safari WebKit trackpad pinch-to-zoom support via gesture events.
tlViewEl.addEventListener('gesturestart', e => {
  e.preventDefault();
  state.tlGestureLastScale = e.scale || 1;
}, { passive: false });
tlViewEl.addEventListener('gesturechange', e => {
  e.preventDefault();
  const cur = e.scale || 1;
  const prev = state.tlGestureLastScale || 1;
  state.tlGestureLastScale = cur;
  const ratio = cur / prev;
  if (isFinite(ratio) && ratio > 0 && Math.abs(ratio - 1) > 0.0005) {
    scheduleTimelineZoom(ratio, e.clientX);
  }
}, { passive: false });
tlViewEl.addEventListener('gestureend', e => {
  e.preventDefault();
  state.tlGestureLastScale = 1;
}, { passive: false });

document.getElementById('profiling-view').addEventListener('click', e => {
  const row = e.target.closest('[data-attempt-id]');
  if (row) {
    if (row.getAttribute('data-switch-dag') === '1') switchView('dag');
    const id = row.getAttribute('data-attempt-id');
    selectAttempt(id);
    focusAttempt(id);
  }
});

function renderAll() {
  renderHeader();
  renderDag();
  renderDrawer();
  if (state.view === 'timeline') renderTimeline();
  if (state.view === 'profiling') renderProfiling();
}

function defaultSelectedAttemptId() {
  const attempts = DAG.attempts || [];
  if (!attempts.length) return null;
  if (DAG.best_attempt_id && attempts.some(a => a.id === DAG.best_attempt_id)) {
    return DAG.best_attempt_id;
  }
  return attempts[attempts.length - 1].id;
}

state.foldLeaves = terminalLeaves().size >= 3 && terminalLeaves().size < (DAG.attempts || []).length;
state.selectedId = defaultSelectedAttemptId();
if (state.foldLeaves && terminalLeaves().has(state.selectedId)) state.selectedId = null;
renderAll();
fitToView();
if (typeof requestAnimationFrame === 'function') {
  requestAnimationFrame(() => fitToView());
}

if (LIVE_API) {
  setInterval(async () => {
    if (!state.liveEnabled) return;
    try {
      const res = await fetch(LIVE_API, { cache: 'no-store' });
      if (!res.ok) return;
      const fresh = await res.json();
      if (fresh.event_count !== DAG.event_count) {
        DAG = fresh;
        renderAll();
      }
    } catch (_) {}
  }, 2000);
}
</script>
</body>
</html>
"""
