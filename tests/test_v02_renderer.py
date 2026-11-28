"""v0.2 renderer regressions: adaptive card heights and nested/empty blocks."""

import json
import re
from pathlib import Path

from agent_tracing.graph import build_dag
from agent_tracing.ingest import ingest_payload
from agent_tracing.renderer import render_html
from agent_tracing.store import TraceStore


def _embedded_dag(html_text: str) -> dict:
    match = re.search(r"let DAG = (.*?);\nconst LIVE_API", html_text, re.S)
    assert match, "embedded DAG JSON not found"
    return json.loads(match.group(1))


def test_adaptive_node_heights_and_delegated_xss_safe_selection(tmp_path: Path):
    dag = {
        "meta": {"title": "Adaptive heights", "trace_id": "adaptive"},
        "attempts": [
            {
                "id": "A1",
                "title": "Short card",
                "status": "passed",
                "actor": "main",
                "layout": {"layer": 0, "order": 0},
                "metrics": {"latency_ms": 1.2},
                "stats": {"total_duration_s": 1.0, "compile_count": 1, "action_count": 2},
                "phase_summary": {"eval": 1.0},
                "items": [],
                "blocks": [],
            },
            {
                "id": "A2",
                "title": "A very tall card with a long title " * 8,
                "status": "improved",
                "actor": "main",
                "layout": {"layer": 1, "order": 0},
                "metrics": {"latency_ms": 0.5, "tflops": 142.5, "memory_mb": 64},
                "stats": {"total_duration_s": 2.0, "compile_count": 2, "action_count": 4},
                "phase_summary": {"compile": 1.0, "eval": 1.0},
                "items": [],
                "blocks": [],
            },
        ],
        "edges": [
            {
                "source": "A1",
                "target": "A2",
                "type": "motivated_by",
                "label": "受启发",
                "color": "#2563eb",
                "kind": "causal",
            }
        ],
        "global_profiling": {"total_s": 3.0, "by_phase": {"eval": 1.0, "compile": 1.0}},
        "best_attempt_id": "A2",
    }

    html_text = render_html(dag)

    # Cards are rendered first, then measured and cumulatively repositioned by real height.
    assert "const measured = el.offsetHeight || NODE_H;" in html_text
    assert "cursorY += rowMaxH + TREE_V_GAP;" in html_text
    assert "cardsById[att.id].style.top = p.y + 'px';" in html_text
    assert "maxY = Math.max(maxY, p.y + p.h + 140);" in html_text

    # SVG edges anchor to each card's measured center/port, not the hardcoded NODE_H.
    assert "const y1 = p1.y + p1.h / 2 + spread;" in html_text
    assert "const y2 = p2.y + p2.h / 2 + spread;" in html_text
    assert "const y1 = p1.y + p1.h;" in html_text
    assert "p1.y + NODE_H / 2" not in html_text
    assert "p2.y + NODE_H / 2" not in html_text

    # Tree-only layout (no layout toggle), PCB orthogonal circuit routing, timeline waterfall, resizable drawer, zoom-to-cursor.
    assert "btn-layout" not in html_text
    assert "function computeTreeX(" in html_text
    assert "function roundedOrthogonalPath(" in html_text
    assert "function mergeParallelEdges(" in html_text
    assert "function renderTimeline(" in html_text
    assert 'id="tab-timeline"' in html_text
    assert 'id="drawer-resizer"' in html_text
    assert "function zoomAt(clientX, clientY, factor)" in html_text
    assert "function fitToView()" in html_text

    # Selection remains delegated through data attributes; no inline executable onclick.
    assert 'onclick="selectAttempt(' not in html_text
    assert "data-attempt-id=" in html_text
    assert "addEventListener('click'" in html_text
    assert _embedded_dag(html_text)["attempts"][1]["id"] == "A2"


def test_empty_explicit_and_nested_parent_blocks(tmp_path: Path):
    store = TraceStore(base_dir=tmp_path / ".agent-tracing", workspace_root=tmp_path)
    store.init_trace("Nested Blocks", trace_id="nested")
    ingest_payload(
        store,
        {
            "schema": "agent-tracing/ingest@1",
            "attempts": [{"id": "A1", "title": "Nested & empty", "status": "running"}],
            "blocks": [
                {"id": "B-PARENT", "kind": "loop", "title": "Parent Loop", "attempt_id": "A1"},
                {
                    "id": "B-CHILD",
                    "kind": "loop",
                    "title": "Child Loop",
                    "attempt_id": "A1",
                    "parent_block_id": "B-PARENT",
                },
                {"id": "B-EMPTY", "kind": "tree", "title": "Empty Tree Block", "attempt_id": "A1"},
                {
                    "id": "B-EMPTY-CHILD",
                    "kind": "loop",
                    "title": "Empty Child Block",
                    "attempt_id": "A1",
                    "parent_block_id": "B-EMPTY",
                },
            ],
            "actions": [
                {
                    "primitive": "write_kernel",
                    "title": "Parent action",
                    "attempt_id": "A1",
                    "block_id": "B-PARENT",
                    "iteration": 1,
                },
                {
                    "primitive": "compile",
                    "title": "Child action",
                    "attempt_id": "A1",
                    "block_id": "B-CHILD",
                    "iteration": 1,
                },
            ],
        },
    )

    dag = build_dag(store)
    blocks = dag["attempts"][0]["blocks"]
    by_id = {blk["id"]: blk for blk in blocks}
    assert by_id["B-CHILD"]["parent_block_id"] == "B-PARENT"
    assert by_id["B-EMPTY-CHILD"]["parent_block_id"] == "B-EMPTY"
    assert by_id["B-EMPTY"]["item_ids"] == []

    html_text = render_html(dag)
    embedded = _embedded_dag(html_text)
    embedded_blocks = {blk["id"]: blk for blk in embedded["attempts"][0]["blocks"]}
    assert embedded_blocks["B-CHILD"]["parent_block_id"] == "B-PARENT"
    assert embedded_blocks["B-EMPTY"]["item_ids"] == []
    assert "Empty Tree Block" in html_text

    # Nested blocks are attached to their parent and rendered recursively, never duplicated
    # at the top level. Empty explicit blocks still render with a subtle placeholder.
    assert "const childrenByParent = {};" in html_text
    assert "const topBlocks = blocks.filter(blk => !blk.parent_block_id || !blockById[blk.parent_block_id]);" in html_text
    assert "function renderBlock(blk, itemLookup, childrenByParent, visited)" in html_text
    assert "if (childBlocks.length) {" in html_text
    assert "renderBlock(child, itemLookup, childMap, seen)" in html_text
    assert "暂无记录" in html_text
    assert 'data-block-id="${esc(blk.id)}"' in html_text

    # XSS protections remain in place for all drawer-rendered content.
    assert 'onclick="selectAttempt(' not in html_text
    assert "data-attempt-id=" in html_text


def test_timeline_nle_playhead_trackpad_zoom_and_clean_styling():
    dag = {
        "meta": {"title": "NLE Timeline", "trace_id": "nle-tl"},
        "attempts": [
            {
                "id": "A1",
                "title": "Long run with gap",
                "status": "passed",
                "actor": "main",
                "layout": {"layer": 0, "order": 0},
                "metrics": {"latency_ms": 1.0},
                "stats": {"total_duration_s": 25.0, "compile_count": 1, "action_count": 2},
                "phase_summary": {"compile": 10.0, "eval": 15.0},
                "timeline": [
                    {
                        "span_id": "s1",
                        "phase": "compile",
                        "label": "compile",
                        "source": "phase",
                        "started_at": "2026-11-27T01:00:00+00:00",
                        "ended_at": "2026-11-27T01:00:10+00:00",
                        "duration_s": 10.0,
                        "open": False,
                        "color": "#3b82f6",
                    },
                    {
                        "span_id": "s2",
                        "phase": "eval",
                        "label": "eval",
                        "source": "item",
                        "started_at": "2026-11-27T01:05:00+00:00",
                        "ended_at": "2026-11-27T01:05:15+00:00",
                        "duration_s": 15.0,
                        "open": False,
                        "color": "#10b981",
                    },
                ],
                "items": [],
                "blocks": [],
            }
        ],
        "edges": [],
        "global_profiling": {"total_s": 25.0, "by_phase": {"compile": 10.0, "eval": 15.0}},
        "best_attempt_id": "A1",
    }
    html_text = render_html(dag)

    # 1) No preset 1x/2x/4x/8x/16x/32x zoom buttons and no dashed borders in timeline CSS.
    assert "data-tl-zoom" not in html_text
    tl_css_start = html_text.index(".tl-toolbar {")
    tl_css_end = html_text.index("</style>", tl_css_start)
    tl_css = html_text[tl_css_start:tl_css_end]
    assert "dashed" not in tl_css
    assert "overscroll-behavior-x: contain" in tl_css

    # 2) NLE playhead cross-section line + playhead-centered zoom + Safari/Chrome trackpad pinch & native pan.
    assert "function setTimelinePlayheadAtClientX(" in html_text
    assert "function applyTimelineZoom(" in html_text
    assert "function updateTimelinePlayheadDom(" in html_text
    assert "tl-playhead-line" in html_text
    assert "tl-playhead-cap" in html_text
    assert "if (!e.ctrlKey && !e.metaKey) return;" in html_text
    assert "addEventListener('gesturechange'" in html_text
    assert "Math.max(3, availLinearW / normalTotalSec)" not in html_text

    # 3) Compressed gap bands & heads both carry hover detail tooltips and double-click expand.
    assert "closest('.tl-bar, .tl-break-band, .tl-break-head')" in html_text
    assert "data-tl-break-mid=" in html_text
    assert "已省略空闲时段" in html_text


def test_viewer_assets_one_pass_substitution_atomic_write_and_js_syntax(tmp_path: Path):
    import shutil
    import subprocess
    from importlib import resources
    from agent_tracing.renderer import JS_ASSETS, VIEWER_ASSETS_SIG, write_html_atomic

    assert isinstance(VIEWER_ASSETS_SIG, str) and len(VIEWER_ASSETS_SIG) == 12
    assert len(JS_ASSETS) >= 8

    dag = {
        "meta": {"title": "Placeholder __DAG_JSON__ __APP_JS__ <!-- </script>", "trace_id": "onepass"},
        "attempts": [
            {
                "id": "A1",
                "title": "__LIVE_API__ __STYLES__ __TITLE__",
                "status": "passed",
                "actor": "main",
                "metrics": {"bad_nan": float("nan"), "bad_inf": float("inf")},
                "items": [],
                "blocks": [],
            }
        ],
        "edges": [],
    }
    html_text = render_html(dag, live_api="/api/__DAG_JSON__")
    embedded = _embedded_dag(html_text)
    assert embedded["meta"]["title"] == "Placeholder __DAG_JSON__ __APP_JS__ <!-- </script>"
    assert embedded["attempts"][0]["title"] == "__LIVE_API__ __STYLES__ __TITLE__"
    assert embedded["attempts"][0]["metrics"] == {"bad_nan": None, "bad_inf": None}
    assert "const LIVE_API = \"/api/__DAG_JSON__\";" in html_text

    out_path = tmp_path / "nested" / "index.html"
    write_html_atomic(out_path, html_text)
    assert out_path.read_text(encoding="utf-8") == html_text
    assert list(out_path.parent.iterdir()) == [out_path]
    # Preserve explicit file permissions and follow symlink destinations.
    import os, stat
    os.chmod(out_path, 0o644)
    write_html_atomic(out_path, html_text)
    assert stat.S_IMODE(out_path.stat().st_mode) == 0o644
    link_path = tmp_path / "published.html"
    link_path.symlink_to(out_path)
    write_html_atomic(link_path, html_text + "\n")
    assert link_path.is_symlink()
    assert out_path.read_text(encoding="utf-8") == html_text + "\n"

    if shutil.which("node"):
        js_dir = resources.files("agent_tracing.viewer").joinpath("assets/js")
        for idx, name in enumerate(JS_ASSETS):
            mod_file = tmp_path / f"mod_{idx}_{name}"
            mod_file.write_text(js_dir.joinpath(name).read_text(encoding="utf-8"), encoding="utf-8")
            proc = subprocess.run(["node", "--check", str(mod_file)], capture_output=True, text=True)
            assert proc.returncode == 0, f"{name}: {proc.stderr}"
        m = re.search(r"<script>(.*)</script>", html_text, re.S)
        assert m is not None
        assembled = tmp_path / "assembled.js"
        assembled.write_text(m.group(1), encoding="utf-8")
        proc = subprocess.run(["node", "--check", str(assembled)], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr


def test_unified_compound_graph_runtime_model_and_non_retrospective_lineage(tmp_path: Path):
    """Exercise unified compound graph JS logic directly in Node:
    - Non-retrospective ordinary parent rule: adding C3 later to parent N0 does NOT flip N1/C2's
      earlier derivation from C1 into a fake cross-branch edge!
    - 0-candidate closed strategy N_closed is foldable while current/promoted strategies are protected.
    - Orphan candidate not listed in any strategy_node lands in collision-free synthetic bucket.
    - Canvas-local rect measurement is zoom-independent.
    """
    import shutil
    import subprocess
    from importlib import resources

    dag = {
        "meta": {"title": "Unified Compound Test", "trace_id": "oh-unified"},
        "attempts": [
            {"id": "C1", "title": "Base C1", "status": "passed", "actor": "main", "metrics": {"latency_ms": 2.0}, "items": [], "blocks": []},
            {"id": "C2", "title": "Child C2", "status": "improved", "actor": "main", "metrics": {"latency_ms": 1.1}, "items": [], "blocks": []},
            {"id": "C3", "title": "Later parent C3", "status": "passed", "actor": "main", "metrics": {"latency_ms": 1.8}, "items": [], "blocks": []},
            {"id": "C4", "title": "Cross branch C4", "status": "passed", "actor": "main", "metrics": {"latency_ms": 0.9}, "items": [], "blocks": []},
            {"id": "C_ORPHAN", "title": "Orphan cand", "status": "running", "actor": "main", "metrics": {}, "items": [], "blocks": []},
        ],
        "edges": [
            {"source": "C1", "target": "C2", "type": "code_from", "kind": "code"},
            {"source": "C1", "target": "C3", "type": "code_from", "kind": "code"},
            {"source": "C1", "target": "C4", "type": "code_from", "kind": "code"},
        ],
        "promoted_attempt_id": "C4",
        "operator_harness": {
            "schema": "agent-tracing/operator-harness-view@1",
            "project": {"project_id": "uproj", "current_node": "N2"},
            "strategy_nodes": [
                {"id": "N0", "parent": None, "status": "open", "is_current": False, "hypothesis": "Root", "candidate_ids": ["C1", "C3"], "standalone_run_ids": [], "hot_ids": [], "cooled_keys": []},
                {"id": "N1", "parent": "N0", "status": "open", "is_current": False, "hypothesis": "Branch 1", "candidate_ids": ["C2"], "standalone_run_ids": [], "hot_ids": [], "cooled_keys": []},
                {"id": "N2", "parent": "N1", "status": "open", "is_current": True, "hypothesis": "Branch 2", "candidate_ids": ["C4"], "standalone_run_ids": [], "hot_ids": [], "cooled_keys": []},
                {"id": "N_CLOSED", "parent": "N0", "status": "closed", "is_current": False, "hypothesis": "Dead end", "candidate_ids": [], "standalone_run_ids": [], "hot_ids": [], "cooled_keys": []},
            ],
            "standalone_runs": [],
            "knowledge": {"hot": [], "cooled": [], "warnings": []},
            "comparison_groups": [],
        },
    }
    html_text = render_html(dag)
    assert "dag-mode-tabs" not in html_text
    assert "function renderUnifiedHarnessDag()" in html_text
    assert "function measureCanvasLocalRect(" in html_text

    if shutil.which("node"):
        js_dir = resources.files("agent_tracing.viewer").joinpath("assets/js")
        harness = "\n".join([
            f"let DAG = {json.dumps(dag)};",
            "const LIVE_API = null;",
            "const document = { getElementById: () => ({ value: '' }) };",
            "function ohData() { return DAG.operator_harness || null; }",
            "function harnessTimelineData() { return null; }",
            js_dir.joinpath("state.js").read_text(encoding="utf-8"),
            js_dir.joinpath("layout.js").read_text(encoding="utf-8"),
            js_dir.joinpath("dag_unified.js").read_text(encoding="utf-8"),
            """
            const model = buildUnifiedStrategyModel(DAG.operator_harness);
            // Non-retrospective check: C2 was registered BEFORE C3, so its implied parent in N0 is C1 (NOT C3)!
            if (model.impliedParentByCand.get('C2') !== 'C1') {
              throw new Error('Expected impliedParent(C2)=C1, got ' + model.impliedParentByCand.get('C2'));
            }
            // Cross-branch check: C4 is in N2 (parent N1 has C2), so impliedParent(C4)=C2 while actual code_from is C1!
            if (model.impliedParentByCand.get('C4') !== 'C2') {
              throw new Error('Expected impliedParent(C4)=C2, got ' + model.impliedParentByCand.get('C4'));
            }
            // Orphan bucket exists and is synthetic
            const orphanNode = model.nodes.find(n => n.synthetic);
            if (!orphanNode || orphanNode.candidates[0].id !== 'C_ORPHAN') {
              throw new Error('Missing synthetic orphan bucket');
            }
            // Closed empty leaf is foldable; current node N2 is protected
            if (!model.foldableLeaves.has('N_CLOSED') || model.foldableLeaves.has('N2')) {
              throw new Error('Unexpected foldableLeaves: ' + [...model.foldableLeaves]);
            }
            // Best path highlight covers promoted C4, code ancestor C1, and strategy chain N2->N1->N0
            state.highlightBest = true;
            const hl = computeUnifiedHighlight(model);
            for (const c of ['C4', 'C1']) {
              if (!hl.cands.has(c)) throw new Error('Missing highlighted cand ' + c);
            }
            for (const s of ['N2', 'N1', 'N0']) {
              if (!hl.strats.has(s)) throw new Error('Missing highlighted strat ' + s);
            }
            if (hl.strats.has('N_CLOSED')) throw new Error('Dead end should not be highlighted');
            // Canvas-local measurement walks offsetParent chain cleanly
            const stage = {};
            const card = { offsetLeft: 100, offsetTop: 50, offsetParent: stage };
            const sub = { offsetLeft: 12, offsetTop: 40, offsetWidth: 280, offsetHeight: 72, offsetParent: card };
            const r = measureCanvasLocalRect(sub, stage);
            if (r.x !== 112 || r.y !== 90 || r.w !== 280 || r.h !== 72) {
              throw new Error('Bad canvas-local rect: ' + JSON.stringify(r));
            }
            // Non-trivial C4 subcard renders explicit parent pill `↳ 改自 C1`; ordinary C2 does not; root C1 shows `首版`
            const htmlC1 = renderCandidateSubCardHtml(DAG.attempts[0], model, null);
            const htmlC2 = renderCandidateSubCardHtml(DAG.attempts[1], model, null);
            const htmlC4 = renderCandidateSubCardHtml(DAG.attempts[3], model, null);
            if (!htmlC1.includes('首版')) throw new Error('C1 should display root pill');
            if (htmlC2.includes('改自')) throw new Error('Ordinary C2 should hide redundant parent pill');
            if (!htmlC4.includes('↳ 改自 C1')) throw new Error('Cross-branch C4 should display explicit parent pill');
            console.log('NODE_UNIFIED_OK');
            """,
        ])
        runner = tmp_path / "test_unified_runtime.js"
        runner.write_text(harness, encoding="utf-8")
        proc = subprocess.run(["node", str(runner)], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr + proc.stdout
        assert "NODE_UNIFIED_OK" in proc.stdout


