"""v0.2 renderer regressions: adaptive card heights and nested/empty blocks."""

import json
import re
from pathlib import Path

from harness_tracer.graph import build_dag
from harness_tracer.ingest import ingest_payload
from harness_tracer.renderer import render_html
from harness_tracer.store import TraceStore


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
    assert "已折叠无区间记录时段" in html_text


def test_viewer_assets_one_pass_substitution_atomic_write_and_js_syntax(tmp_path: Path):
    import shutil
    import subprocess
    from importlib import resources
    from harness_tracer.renderer import JS_ASSETS, VIEWER_ASSETS_SIG, write_html_atomic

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
        js_dir = resources.files("harness_tracer.viewer").joinpath("assets/js")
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
        js_dir = resources.files("harness_tracer.viewer").joinpath("assets/js")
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
            if (!htmlC4.includes('⬆ promoted')) throw new Error('Promoted C4 should display promotion pill');

            // Verify job outcome factual copy: guard_exited_no_worker defaults to `执行前退出，任务未启动`,
            // and only reports `设备被占用，本次未启动` when structured conflict evidence exists.
            const oDefault = describeJobOutcome({ job_id: 'j1', outcome_tag: 'guard_exited_no_worker', observation: { guard_exit: 75, device_worker_started: false } }, []);
            if (oDefault.label !== '执行前退出，任务未启动' || oDefault.startedWorker !== false) {
              throw new Error('Unexpected default guard outcome: ' + JSON.stringify(oDefault));
            }
            const oConflict = describeJobOutcome(
              { job_id: 'j2', outcome_tag: 'guard_exited_no_worker', observation: { guard_exit: 75, device_worker_started: false } },
              [{ matched_job_id: 'j2', device_conflicts: 1 }]
            );
            if (oConflict.label !== '设备被占用，本次未启动' || oConflict.startedWorker !== false) {
              throw new Error('Unexpected conflict guard outcome: ' + JSON.stringify(oConflict));
            }
            const oUsed = describeJobOutcome({ job_id: 'j3', outcome_tag: 'used_device', observation: { device_worker_started: true } }, []);
            if (oUsed.label !== '已执行设备任务' || oUsed.startedWorker !== true) {
              throw new Error('Unexpected used_device outcome: ' + JSON.stringify(oUsed));
            }
            const oUsedInferred = describeJobOutcome({ job_id: 'j4', outcome_tag: 'used_device' }, []);
            if (oUsedInferred.label !== '已执行设备任务' || oUsedInferred.startedWorker !== null) {
              throw new Error('Inferred used_device without observation must keep startedWorker=null: ' + JSON.stringify(oUsedInferred));
            }

            // Multi-group candidate sub-card renders concrete labeled metrics per evaluation group (not opaque `多口径`)
            const multiOh = {
              ...DAG.operator_harness,
              comparison_groups: [
                {
                  group_id: 'G1', backend: 'torch_npu', metric: 'mean_device_busy_union_ms', statistic: 'median',
                  cases: [{ id: 'seq2048' }, { id: 'seq8192' }],
                  fastest_verified_candidate_id: 'C4',
                  candidates: [{ candidate_id: 'C4', aggregate_metric: 0.85, performance_status: 'passed' }],
                },
                {
                  group_id: 'G2', backend: 'cpu', metric: 'cpu_wall_ms', statistic: 'mean',
                  cases: [{ id: 'seq2048' }],
                  fastest_verified_candidate_id: 'C4',
                  candidates: [{ candidate_id: 'C4', aggregate_metric: 14.4, performance_status: 'passed' }],
                },
              ],
            };
            const multiModel = buildUnifiedStrategyModel(multiOh);
            const htmlMultiC4 = renderCandidateSubCardHtml(DAG.attempts[3], multiModel, null);
            if (!htmlMultiC4.includes('NPU 设备耗时') || !htmlMultiC4.includes('0.85 ms')) {
              throw new Error('Multi-group card missing G1 NPU metric: ' + htmlMultiC4);
            }
            if (!htmlMultiC4.includes('CPU 墙钟') || !htmlMultiC4.includes('14.4 ms')) {
              throw new Error('Multi-group card missing G2 CPU metric: ' + htmlMultiC4);
            }
            if (!htmlMultiC4.includes('分属 2 组评测（不可互比）')) {
              throw new Error('Multi-group card missing non-comparable note: ' + htmlMultiC4);
            }
            const diffReason = describeGroupDiffReason(multiOh.comparison_groups);
            if (!diffReason.includes('torch_npu vs cpu') || !diffReason.includes('median vs mean')) {
              throw new Error('Unexpected diffReason: ' + diffReason);
            }

            // Verify dual-layer SVG rendering:
            // - `#edges-layer` (background) renders teal strategy edges without repeating mechanism_id
            // - `#cand-edges-layer` (foreground) renders ALL code_from edges by default (solid blue + source dot)
            //   plus crisp `代码继承 · code_from` pill on cross-branch edge, with intra-strategy left-gutter tracks!
            let capturedStratSvg = '';
            let capturedCandSvg = '';
            const makeFakeSvg = (setter) => ({
              style: {},
              setAttribute() {},
              set innerHTML(v) { setter(v); },
              get innerHTML() { return ''; },
            });
            const fakeStratSvg = makeFakeSvg(v => { capturedStratSvg = v; });
            const fakeCandSvg = makeFakeSvg(v => { capturedCandSvg = v; });
            const origGetEl = document.getElementById;
            document.getElementById = (id) => {
              if (id === 'edges-layer') return fakeStratSvg;
              if (id === 'cand-edges-layer') return fakeCandSvg;
              return origGetEl(id);
            };
            const intraPlans = new Map();
            for (const sn of multiModel.nodes) {
              intraPlans.set(sn.id, computeIntraTrackPlan(sn, multiModel));
            }
            state.unifiedRenderCtx = {
              model: multiModel,
              stratEdges: [{ source: 'N0', target: 'N1', label: 'dup-mech-id', reason: 'Branch hypothesis' }],
              hl: null,
              pos: {
                N0: { x: 0, y: 0, w: 316, h: 190 },
                N1: { x: 0, y: 284, w: 316, h: 140 },
                N2: { x: 448, y: 284, w: 316, h: 140 },
              },
              subPos: {
                C1: { x: 38, y: 56, w: 266, h: 56 },
                C3: { x: 38, y: 120, w: 266, h: 56 },
                C2: { x: 12, y: 340, w: 292, h: 64 },
                C4: { x: 460, y: 340, w: 292, h: 64 },
              },
              foldPos: {},
              foldedCandToStrategy: new Map(),
              intraTrackPlans: intraPlans,
              layerBands: [
                { lk: 0, top: 0, bottom: 190 },
                { lk: 1, top: 284, bottom: 424 },
              ],
              minX: 0, minY: 0, boundMaxX: 764, boundMaxY: 424, maxX: 924, maxY: 564,
            };
            renderUnifiedSvgEdges();
            document.getElementById = origGetEl;
            if (!capturedCandSvg.includes('代码继承 · code_from')) {
              throw new Error('Cross-branch code_from edge missing pill label on foreground cand-edges-layer');
            }
            if (!capturedCandSvg.includes('<circle ')) {
              throw new Error('code_from edge missing source anchor dot on foreground cand-edges-layer');
            }
            if (!capturedCandSvg.includes('C1 → C2') || !capturedCandSvg.includes('C1 → C3') || !capturedCandSvg.includes('C1 → C4')) {
              throw new Error('All code_from edges (intra + ordinary + cross-branch) should render by default: ' + capturedCandSvg);
            }
            if (capturedCandSvg.includes('stroke-dasharray="5,4" fill="none" marker-end="url(#arr-code')) {
              throw new Error('code_from edge should be solid, not dashed');
            }
            if (capturedStratSvg.includes('>dup-mech-id<')) {
              throw new Error('Teal strategy edge should not duplicate mechanism_id text label');
            }
            if (capturedStratSvg.includes('C1 → C4')) {
              throw new Error('Candidate code_from edges must live on foreground cand-edges-layer, not background edges-layer');
            }
            // Strict focus state machine checks:
            // 1) Selecting C2 overrides highlightBest cleanly (C4 is dimmed; C1 is ancestor; C2->C4 is NOT lit)
            state.highlightBest = true;
            state.selection = { kind: 'attempt', id: 'C2' };
            const fC2 = computeUnifiedFocus(model);
            if (!fC2 || fC2.mode !== 'attempt' || fC2.primaryCand !== 'C2') {
              throw new Error('Expected attempt focus for C2, got ' + JSON.stringify(fC2));
            }
            if (!fC2.cands.has('C2') || !fC2.ancestorCands.has('C1') || fC2.cands.has('C4')) {
              throw new Error('C2 focus should highlight C2+C1 and dim C4 even when highlightBest is ON');
            }
            if (!fC2.upstreamEdges.has('code_from:C1->C2') || fC2.codeEdges.has('code_from:C1->C4')) {
              throw new Error('C2 focus should light C1->C2 and dim C1->C4');
            }
            // 2) Switching click to C4 immediately clears C2 highlight and lights C1->C4 only
            state.selection = { kind: 'attempt', id: 'C4' };
            const fC4 = computeUnifiedFocus(model);
            if (!fC4 || fC4.mode !== 'attempt' || fC4.cands.has('C2') || !fC4.cands.has('C4') || !fC4.ancestorCands.has('C1')) {
              throw new Error('Switching selection to C4 must immediately un-highlight C2');
            }
            if (fC4.codeEdges.has('code_from:C1->C2') || !fC4.upstreamEdges.has('code_from:C1->C4')) {
              throw new Error('Switching selection to C4 must dim C1->C2 and highlight C1->C4');
            }
            // 3) Selecting strategy N1 highlights N1 + parent N0 + C2 + C1->C2
            state.selection = { kind: 'strategy', id: 'N1' };
            const fN1 = computeUnifiedFocus(model);
            if (!fN1 || fN1.mode !== 'strategy' || !fN1.strats.has('N1') || !fN1.strats.has('N0') || !fN1.codeEdges.has('code_from:C1->C2')) {
              throw new Error('Strategy focus N1 failed: ' + JSON.stringify(fN1));
            }
            // 4) Clearing selection restores highlightBest cleanly; turning off highlightBest returns idle (null)
            state.selection = { kind: null, id: null };
            const fBest = computeUnifiedFocus(model);
            if (!fBest || fBest.mode !== 'best' || !fBest.cands.has('C4')) {
              throw new Error('Clearing selection should restore highlightBest');
            }
            state.highlightBest = false;
            if (computeUnifiedFocus(model) !== null) {
              throw new Error('Idle state should return null focus');
            }
            console.log('NODE_UNIFIED_OK');
            """,
        ])
        runner = tmp_path / "test_unified_runtime.js"
        runner.write_text(harness, encoding="utf-8")
        proc = subprocess.run(["node", str(runner)], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr + proc.stdout
        assert "NODE_UNIFIED_OK" in proc.stdout


def test_native_operator_harness_drawers_runtime(tmp_path):
    """Verify native Operator Harness N*/C* drawers & fallback for orphan attempts."""
    import shutil
    import subprocess
    from importlib import resources

    if not shutil.which("node"):
        pytest.skip("node not installed")

    dag = {
        "meta": {"title": "Native Drawer Test", "trace_id": "oh-drawer"},
        "attempts": [
            {
                "id": "C1",
                "title": "Baseline kernel",
                "status": "passed",
                "actor": "main",
                "metrics": {"latency_ms": 2.0},
                "items": [],
                "blocks": [],
            },
            {
                "id": "C7",
                "title": "UB prefetch + vectorized score",
                "status": "improved",
                "actor": "main",
                "metrics": {"latency_ms": 0.72},
                "items": [
                    {
                        "id": "it-manifest-old",
                        "kind": "artifact",
                        "title": "CANDIDATE.md",
                        "superseded": True,
                        "artifacts": [{"kind": "candidate_manifest", "snapshot": "old_manifest.md"}],
                    },
                    {
                        "id": "it-manifest-new",
                        "kind": "artifact",
                        "title": "CANDIDATE.md",
                        "superseded": False,
                        "artifacts": [{"kind": "candidate_manifest", "snapshot": "active_manifest.md"}],
                    },
                    {
                        "id": "it-fake-step",
                        "kind": "action",
                        "title": "write_kernel",
                        "status": "ok",
                    },
                ],
                "blocks": [],
                "code_changes": {
                    "files": [
                        {
                            "path": "kernels/c7.py",
                            "status": "modified",
                            "base_attempt_id": "C1",
                            "diff": "@@ -1 +1 @@\n-old()\n+new()\n",
                            "content": "def new(): pass\n",
                        }
                    ],
                    "notes": [],
                    "total_added": 1,
                    "total_removed": 1,
                },
            },
            {
                "id": "C_ORPHAN",
                "title": "Unregistered attempt",
                "status": "running",
                "actor": "main",
                "metrics": {},
                "items": [],
                "blocks": [],
            },
        ],
        "edges": [
            {"source": "C1", "target": "C7", "type": "code_from", "kind": "code"},
        ],
        "promoted_attempt_id": "C7",
        "operator_harness": {
            "schema": "agent-tracing/operator-harness-view@1",
            "project": {"project_id": "mla_test", "current_node": "N2"},
            "candidates": {
                "C1": {
                    "candidate_id": "C1",
                    "search_node_id": "N0",
                    "parent_candidate": None,
                    "producer_run": "R0001",
                    "source": ["kernels/c1.py"],
                    "source_sha256": "1111222233334444",
                    "manifest_path": "/tmp/c1/CANDIDATE.md",
                    "description": "Initial baseline kernel.",
                },
                "C7": {
                    "candidate_id": "C7",
                    "contract": "operator-harness/candidate@1",
                    "search_node_id": "N2",
                    "parent_candidate": "C1",
                    "producer_run": "R0007",
                    "declared_source": "kernels/c7_index.json",
                    "source": ["kernels/c7_a.py", "kernels/c7_b.py"],
                    "source_sha256": "abcdef1234567890",
                    "manifest_path": "/tmp/active/CANDIDATE.md",
                    "description": "Prefetch KV pages into UB before score GEMM.",
                },
            },
            "strategy_nodes": [
                {
                    "id": "N0",
                    "parent": None,
                    "status": "open",
                    "is_current": False,
                    "hypothesis": "Baseline reference",
                    "candidate_ids": ["C1"],
                    "standalone_run_ids": [],
                    "hot_ids": [],
                    "cooled_keys": [],
                },
                {
                    "id": "N2",
                    "parent": "N0",
                    "status": "open",
                    "is_current": True,
                    "hypothesis": "UB prefetch hides MTE2 stall",
                    "scope": "score stage",
                    "mechanism_id": "ub-prefetch",
                    "plan": {
                        "mechanism_id": "ub-prefetch",
                        "expected": "latency < 0.8ms",
                        "falsifier": "UB spill > 192KB",
                        "keep": "pass accuracy and beat baseline",
                        "discard": "accuracy fail or slower",
                        "prior_nodes": ["N0"],
                    },
                    "candidate_ids": ["C7"],
                    "standalone_run_ids": [],
                    "hot_ids": [],
                    "cooled_keys": [],
                },
            ],
            "standalone_runs": [],
            "knowledge": {"hot": [], "cooled": [], "warnings": []},
            "comparison_groups": [
                {
                    "group_id": "G1",
                    "backend": "torch_npu",
                    "metric": "mean_device_busy_union_ms",
                    "statistic": "median",
                    "cases": [{"id": "seq2048"}],
                    "fastest_verified_candidate_id": "C7",
                    "candidates": [
                        {
                            "candidate_id": "C7",
                            "run_id": "R0007",
                            "aggregate_metric": 0.72,
                            "accuracy_status": "passed",
                            "performance_status": "passed",
                            "verified": True,
                            "cases": {
                                "seq2048": {
                                    "stat_value": 0.72,
                                    "outputs": {"allclose": True},
                                    "samples_count": 5,
                                    "samples_sufficient": True,
                                    "threshold_passed": True,
                                }
                            },
                        }
                    ],
                },
                {
                    "group_id": "G2",
                    "backend": "cpu",
                    "metric": "cpu_wall_ms",
                    "statistic": "mean",
                    "cases": [{"id": "seq512_cpu"}],
                    "fastest_verified_candidate_id": "C7",
                    "candidates": [
                        {
                            "candidate_id": "C7",
                            "run_id": "R0008",
                            "aggregate_metric": 12.3,
                            "accuracy_status": "passed",
                            "performance_status": "passed",
                            "verified": True,
                            "cases": {
                                "seq512_cpu": {
                                    "stat_value": 12.3,
                                    "outputs": {"allclose": True},
                                    "samples_count": 3,
                                    "samples_sufficient": True,
                                    "threshold_passed": True,
                                }
                            },
                        }
                    ],
                },
            ],
            "execution_timeline": {
                "schema": "agent-tracing/harness-timeline@1",
                "runs": [
                    {
                        "run_id": "R0007",
                        "search_node_id": "N2",
                        "stage": "eval",
                        "operation": "eval",
                        "status": "passed",
                        "produced_candidate_ids": ["C7"],
                        "evaluated_candidate_id": "C7",
                        "summary": "NPU validation passed at 0.72ms.",
                        "jobs": [{"job_id": "j7", "status": "succeeded", "outcome_tag": "used_device"}],
                    },
                    {
                        "run_id": "R0008",
                        "search_node_id": "N2",
                        "stage": "eval",
                        "operation": "verify-only",
                        "status": "passed",
                        "evaluated_candidate_id": "C7",
                        "input_candidate_id": "C7",
                        "summary": "CPU sanity check passed.",
                        "jobs": [],
                    },
                ],
            },
        },
    }

    js_dir = resources.files("harness_tracer.viewer").joinpath("assets/js")
    harness = "\n".join([
        f"let DAG = {json.dumps(dag)};",
        "const LIVE_API = null;",
        """
        function makeEl() {
          const classes = new Set();
          return {
            value: '',
            textContent: '',
            innerHTML: '',
            className: '',
            style: {},
            classList: {
              add(c) { classes.add(c); },
              remove(c) { classes.delete(c); },
              toggle(c, on) { if (on === undefined ? !classes.has(c) : on) classes.add(c); else classes.delete(c); },
              contains(c) { return classes.has(c); },
            },
            addEventListener() {},
            querySelector() { return makeEl(); },
            querySelectorAll() { return []; },
          };
        }
        const els = {};
        const document = {
          getElementById(id) {
            if (!els[id]) els[id] = makeEl();
            return els[id];
          },
        };
        """,
        "function ohData() { return DAG.operator_harness || null; }",
        js_dir.joinpath("state.js").read_text(encoding="utf-8"),
        js_dir.joinpath("layout.js").read_text(encoding="utf-8"),
        js_dir.joinpath("dag_unified.js").read_text(encoding="utf-8"),
        js_dir.joinpath("case_strategies.js").read_text(encoding="utf-8"),
        js_dir.joinpath("drawer.js").read_text(encoding="utf-8"),
        js_dir.joinpath("matrix.js").read_text(encoding="utf-8"),
        js_dir.joinpath("timeline.js").read_text(encoding="utf-8"),
        """
        // 1) Registered Harness candidate C7 uses native 2-tab drawer
        state.selection = { kind: 'attempt', id: 'C7' };
        renderDrawer();
        const c7Html = els['drawer-body'].innerHTML;
        if (els['dtab-flow'].textContent !== '概览与验收' || !els['dtab-code'].textContent.startsWith('代码 Diff')) {
          throw new Error('Harness candidate drawer missing 2 native tabs: ' + els['dtab-flow'].textContent + ' / ' + els['dtab-code'].textContent);
        }
        if (els['dtab-timing'].style.display !== 'none' || els['dtab-links'].style.display !== 'none') {
          throw new Error('Harness candidate drawer should hide timing and links tabs');
        }
        if (c7Html.includes('write_kernel') || c7Html.includes('编译未采集')) {
          throw new Error('Harness candidate drawer leaked non-native steps/compile noise: ' + c7Html);
        }
        if (!c7Html.includes('<span>candidate@1</span>') || c7Html.includes('<span>candidate@2</span>')) {
          throw new Error('Harness candidate drawer must show actual manifest contract version (candidate@1): ' + c7Html);
        }
        if (!c7Html.includes('Prefetch KV pages into UB') || !c7Html.includes('active_manifest.md')) {
          throw new Error('Harness candidate drawer missing CANDIDATE.md prose or active manifest snapshot: ' + c7Html);
        }
        const histIdx = c7Html.indexOf('历史修订记录（已覆盖 1 条）');
        if (histIdx < 0) {
          throw new Error('Harness candidate drawer must preserve superseded revision history section');
        }
        if (c7Html.slice(0, histIdx).includes('old_manifest.md')) {
          throw new Error('Active manifest header must not pick superseded manifest artifact');
        }
        if (!c7Html.slice(histIdx).includes('old_manifest.md')) {
          throw new Error('Superseded revision history section should retain access to old_manifest.md');
        }
        if (!c7Html.includes('seq2048') || !c7Html.includes('seq512_cpu')) {
          throw new Error('Harness candidate drawer must render inline case rows for BOTH G1 and G2');
        }
        if (!c7Html.includes('R0007') || !c7Html.includes('R0008') || !c7Html.includes('NPU validation passed at 0.72ms.')) {
          throw new Error('Harness candidate drawer missing directly expanded runs + RESULT.md summary');
        }
        // Unscoped legacy groups with identical metrics/cases must say unverified contract, not differing contracts
        const unscopedReason = describeGroupDiffReason([
          { group_id: 'G1', backend: 'torch_npu', metric: 'mean_device_busy_union_ms', statistic: 'median', cases: [{ id: 's1' }], comparable_contract: false, comparison_source: 'unscoped' },
          { group_id: 'G2', backend: 'torch_npu', metric: 'mean_device_busy_union_ms', statistic: 'median', cases: [{ id: 's1' }], comparable_contract: false, comparison_source: 'unscoped' },
        ]);
        if (!unscopedReason.includes('缺少可验证的冻结评测契约') || unscopedReason.includes('不同，分属')) {
          throw new Error('Unexpected unscoped group reason: ' + unscopedReason);
        }

        // 2) Unregistered / orphan attempt C_ORPHAN falls back to generic 4-tab Attempt drawer
        state.selection = { kind: 'attempt', id: 'C_ORPHAN' };
        renderDrawer();
        if (els['dtab-flow'].textContent !== '执行流' || els['dtab-timing'].style.display === 'none' || els['dtab-links'].style.display === 'none') {
          throw new Error('Orphan attempt should fall back to generic 4-tab Attempt drawer: ' + els['dtab-flow'].textContent);
        }

        // 3) Strategy drawer N2 shows native search_node + all runs, and falls back to DAG.edges code_from when oh.candidates is absent
        const savedCands = DAG.operator_harness.candidates;
        delete DAG.operator_harness.candidates;
        state.selection = { kind: 'strategy', id: 'N2' };
        renderDrawer();
        DAG.operator_harness.candidates = savedCands;
        const n2Html = els['drawer-body'].innerHTML;
        if (!n2Html.includes('UB prefetch hides MTE2 stall') || !n2Html.includes('UB spill &gt; 192KB')) {
          throw new Error('Strategy drawer missing native search-plan@1 fields');
        }
        if (!n2Html.includes('parent: C1')) {
          throw new Error('Strategy drawer missing DAG.edges code_from fallback when oh.candidates is absent: ' + n2Html);
        }
        if (!n2Html.includes('R0007') || !n2Html.includes('R0008')) {
          throw new Error('Strategy drawer missing all runs of search_node N2');
        }
        if (n2Html.includes('独立 Run')) {
          throw new Error('Strategy drawer should not invent 独立 Run terminology');
        }
        if (n2Html.includes('无引用热知识') || n2Html.includes('无关联冷却知识')) {
          throw new Error('Strategy drawer should omit empty hot/cooled boilerplate boxes');
        }
        // Live displayTitle derives from oh.candidates description even if att.title is stale
        if (displayTitle(DAG.attempts[1]) !== 'Prefetch KV pages into UB before score GEMM.') {
          throw new Error('displayTitle should prefer live oh.candidates description over stale att.title: ' + displayTitle(DAG.attempts[1]));
        }
        // Source digest pairs with declared_source (artifact-index), expanded members listed separately
        if (!c7Html.includes('<code>kernels/c7_index.json</code>') || !c7Html.includes('sha256:abcdef123456') || !c7Html.includes('展开成员:') || !c7Html.includes('kernels/c7_b.py')) {
          throw new Error('Harness candidate drawer must pair source_sha256 with declared_source and list expanded members separately: ' + c7Html);
        }
        // hasBestHighlightTarget matches computeUnifiedFocus: raw-only unverified winner does NOT enable Best button
        const savedOh = DAG.operator_harness;
        const savedProm = DAG.promoted_attempt_id;
        DAG.promoted_attempt_id = null;
        DAG.selected_attempt_id = null;
        DAG.operator_harness = {
          ...savedOh,
          comparison_groups: [
            { group_id: 'G1', fastest_candidate_id: 'C7', fastest_verified_candidate_id: null, candidates: [] },
          ],
        };
        if (hasBestHighlightTarget() !== false) {
          throw new Error('hasBestHighlightTarget must be false when group has only unverified fastest_candidate_id');
        }
        DAG.operator_harness = null;
        DAG.best_path = [];
        const hasBestEmpty = hasBestHighlightTarget();
        DAG.operator_harness = savedOh;
        DAG.promoted_attempt_id = savedProm;
        if (hasBestEmpty !== false) {
          throw new Error('hasBestHighlightTarget should be false when no best_path exists');
        }
        // Pre-resync legacy trace without oh.candidates falls back to att.code_changes.notes walkthrough
        const savedCands2 = DAG.operator_harness.candidates;
        delete DAG.operator_harness.candidates;
        DAG.attempts[1].code_changes.notes = [{ title: 'write_kernel', detail: 'Legacy walkthrough from write_kernel note.' }];
        state.selection = { kind: 'attempt', id: 'C7' };
        renderDrawer();
        DAG.operator_harness.candidates = savedCands2;
        if (!els['drawer-body'].innerHTML.includes('Legacy walkthrough from write_kernel note.')) {
          throw new Error('Legacy pre-resync candidate drawer must preserve walkthrough from att.code_changes.notes');
        }
        // Matrix view collapses evaluation-plan@1 audit details and uses `⬆ promoted`
        DAG.operator_harness.comparison_groups[0].candidates[0].promoted = true;
        renderMatrix();
        const mxHtml = els['matrix-view'].innerHTML;
        if (!mxHtml.includes('<details class="mx-contract-details">') || !mxHtml.includes('⬆ promoted') || mxHtml.includes('Harness 已晋升')) {
          throw new Error('Matrix view missing collapsed contract details or native promoted badge: ' + mxHtml);
        }
        // Harness timing breakdown embedded below timeline lanes uses real producer schema (wall_clock_span_s + 0s measured durations)
        const tlWithDur = {
          summary: { wall_clock_span_s: 20.0 },
          runs: [
            { run_id: 'R0007', search_node_id: 'N2', stage: 'develop', operation: 'eval', timing_status: 'timed', duration_s: 28.5, lifecycle_status: 'accepted', produced_candidate_ids: ['C7'], jobs: [{ job_id: 'j7', duration_s: 0.0, outcome_tag: 'used_device' }], receipt_spans: [{ duration_s: 5.0 }] },
            { run_id: 'R0008', search_node_id: 'N2', stage: 'analysis', operation: 'profile', timing_status: 'untimed', duration_s: null, lifecycle_status: 'accepted', jobs: [], receipt_spans: [] },
          ],
        };
        const timingHtml = renderHarnessTimingSectionHtml(tlWithDur);
        if (!timingHtml.includes('已计时 1 / 2 runs') || !timingHtml.includes('20.0s') || !timingHtml.includes('并发度 1.4x') || !timingHtml.includes('>0s<') || !timingHtml.includes('另有 1 条未计时 run')) {
          throw new Error('Harness timing section missing wall_clock_span_s, concurrency, measured 0s, or untimed footnote: ' + timingHtml);
        }
        // An overnight run, a nested phase, an unaligned receipt and a job with no completion.
        const hour = 3600000, start = Date.parse('2026-11-30T21:00:00Z');
        const at = h => new Date(start + h * hour).toISOString();
        const openJob = {job_id: 'j', open: true, timing_status: 'open', duration_s: null,
          intent_at: at(0), last_event_at: at(1), outcome_tag: 'in_flight'};
        const overnight = {run_id: 'r', stage: 'develop', timing_status: 'timed',
          admitted_at: at(0), ended_at: at(12), duration_s: 43200, jobs: [openJob],
          coordinator_activities: [{started_at: at(0), ended_at: at(1), label: '修改代码'}],
          phase_spans: [{aligned: true, phase: 'compile', started_at: at(0.1), ended_at: at(0.2), duration_s: 360},
            {aligned: false, phase: 'benchmark', started_at: at(3), ended_at: at(11), duration_s: 28800}]};
        renderTimelineEngine = (_el, _opts, config) => {
          const gaps = config.allSpans.filter(x => x.layer === 'gap');
          if (gaps.length !== 1 || gaps[0].startMs !== start + hour || gaps[0].endMs !== start + 12 * hour)
            throw new Error('Unobserved gap must use only aligned, run-specific activity');
          const job = config.allSpans.find(x => x.layer === 'job');
          if (job.endMs !== start + hour) throw new Error('Open job extended past its last record');
          const ctx = {minMs: start, timeToX: ms => (ms-start)/hour*120, spanCrossesBreak: () => false};
          const html = config.rows[0].renderRow(ctx, '', 1440);
          if (!html.includes('耗时未知') || !html.includes('等待终态回执') || !html.includes('任务跨度'))
            throw new Error('Missing job evidence must stay distinct from measured zero time');
        };
        renderHarnessTimeline({}, {reference_end_at: at(12), runs: [overnight], summary: {timed_run_count: 1}});
        const native = {...overnight, jobs: [], coordinator_activities: [], phase_spans: [
          {source: 'tilelang_bench', aligned: true, phase: 'benchmark', evaluation_id: 'ev1',
           started_at: at(1), ended_at: at(2), duration_s: 3600, status: 'failed'},
          {source: 'tilelang_bench', aligned: true, phase: 'profile', evaluation_id: 'ev2',
           started_at: at(3), ended_at: null, duration_s: null, status: 'end_unknown'},
        ]};
        renderTimelineEngine = (_el, _opts, config) => {
          const phases = config.allSpans.filter(x => x.layer === 'worker');
          if (phases.length !== 2 || phases[0].label !== '成对测速' || !phases[0].color.includes('rose')
              || !phases[1].isPoint || phases[1].duration_s !== null)
            throw new Error('Native bench phases must distinguish failed spans and unmatched starts');
          const ctx = {minMs: start, timeToX: ms => (ms-start)/hour*120, spanCrossesBreak: () => false};
          const html = config.rows[0].renderRow(ctx, '', 1440);
          for (const label of ['失败', '结束时间未知', '本地 bench', 'ev1', 'ev2']) {
            if (!html.includes(label)) throw new Error('Native timeline missing ' + label);
          }
        };
        renderHarnessTimeline({}, {reference_end_at: at(12), runs: [native], summary: {timed_run_count: 1}});
        const live = {live_phases: [{phase: 'benchmark', elapsed_s: 10}]};
        state.liveEnabled = true;
        state.liveDisconnected = true;
        if (!livePhaseText(live).includes('最后观察到')) throw new Error('Disconnected worker shown as live');
        // Legacy pre-timeline Harness trace (no execution_timeline) preserves active run/result items
        const savedTl = DAG.operator_harness.execution_timeline;
        delete DAG.operator_harness.execution_timeline;
        DAG.attempts[1].items.push({ id: 'it-legacy-run', kind: 'result', title: '[R0007] 正确性校验', status: 'passed', artifacts: [{ label: 'validation.json', snapshot: 'val_legacy.json' }] });
        state.selection = { kind: 'attempt', id: 'C7' };
        renderDrawer();
        DAG.operator_harness.execution_timeline = savedTl;
        if (!els['drawer-body'].innerHTML.includes('runs (legacy)') || !els['drawer-body'].innerHTML.includes('val_legacy.json')) {
          throw new Error('Legacy pre-timeline Harness candidate drawer must preserve active run items and artifact links');
        }
        console.log('NODE_NATIVE_DRAWERS_OK');
        """,
    ])
    runner = tmp_path / "test_native_drawers_runtime.js"
    runner.write_text(harness, encoding="utf-8")
    proc = subprocess.run(["node", str(runner)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "NODE_NATIVE_DRAWERS_OK" in proc.stdout
