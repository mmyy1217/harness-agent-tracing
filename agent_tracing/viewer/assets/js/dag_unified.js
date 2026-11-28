/* Unified Operator Harness Compound Strategy + Candidate Graph */

function buildUnifiedStrategyModel(oh) {
  const rawNodes = (oh && Array.isArray(oh.strategy_nodes)) ? oh.strategy_nodes : [];
  const allAttempts = DAG.attempts || [];
  const visAttempts = visibleAttempts();
  const visById = new Map(visAttempts.map(a => [a.id, a]));
  const attRegIdx = new Map(allAttempts.map((a, i) => [a.id, i]));

  const assignedCandIds = new Set();
  const nodes = rawNodes.map(sn => {
    const cands = [];
    for (const cid of (sn.candidate_ids || [])) {
      if (visById.has(cid)) {
        cands.push(visById.get(cid));
        assignedCandIds.add(cid);
      }
    }
    return {
      ...sn,
      synthetic: false,
      candidates: cands,
    };
  });

  // Collision-free synthetic bucket for orphan/legacy candidates not listed in any strategy_node.
  const orphans = visAttempts.filter(a => !assignedCandIds.has(a.id));
  if (orphans.length) {
    nodes.push({
      id: '__oh_unassigned__',
      synthetic: true,
      parent: null,
      status: 'open',
      is_current: false,
      hypothesis: '未归属策略的候选版本',
      scope: '',
      mechanism_id: null,
      plan: null,
      candidate_ids: orphans.map(a => a.id),
      standalone_run_ids: [],
      hot_ids: [],
      cooled_keys: [],
      candidates: orphans,
    });
  }

  const nodeById = new Map(nodes.map(n => [n.id, n]));
  const candOwnerNode = new Map();
  for (const n of nodes) {
    for (const c of n.candidates) candOwnerNode.set(c.id, n.id);
  }

  // Group metadata & protected winner sets
  const cmpGroups = (oh && Array.isArray(oh.comparison_groups)) ? oh.comparison_groups : [];
  const candGroupTags = new Map();
  const groupWinnerCands = new Set();
  for (const g of cmpGroups) {
    for (const c of (g.candidates || [])) {
      const arr = candGroupTags.get(c.candidate_id) || [];
      arr.push(g.group_id);
      candGroupTags.set(c.candidate_id, arr);
    }
    if (g.fastest_verified_candidate_id) groupWinnerCands.add(g.fastest_verified_candidate_id);
  }
  const hasCmpGroups = cmpGroups.length > 0;
  const multiCmpGroups = cmpGroups.length > 1;
  const protectedCands = new Set();
  if (DAG.promoted_attempt_id) protectedCands.add(DAG.promoted_attempt_id);
  if (DAG.selected_attempt_id) protectedCands.add(DAG.selected_attempt_id);
  for (const w of groupWinnerCands) protectedCands.add(w);
  if (!hasCmpGroups && DAG.best_attempt_id) protectedCands.add(DAG.best_attempt_id);
  const selAtt = selectedAttemptId();
  if (selAtt) protectedCands.add(selAtt);

  // Extract authoritative `code_from` edges from full DAG.edges for parentage metadata
  // (so actor filtering never mislabels a derived candidate as root `首版`), while
  // restricting canvas-drawn `codeEdges` to visible endpoints.
  const allCodeEdges = (DAG.edges || []).filter(e => e.type === 'code_from');
  const codeEdges = allCodeEdges.filter(e => visById.has(e.source) && visById.has(e.target));
  const codeParentsByCand = new Map();
  for (const e of allCodeEdges) {
    const arr = codeParentsByCand.get(e.target) || [];
    arr.push(e);
    codeParentsByCand.set(e.target, arr);
  }

  // Non-retrospective "ordinary parent" rule:
  // - Subsequent candidate in same strategy: immediately preceding candidate in that strategy.
  // - First candidate in strategy N: last candidate p in N.parent already registered BEFORE C.
  const impliedParentByCand = new Map();
  for (const n of nodes) {
    const pNode = (!n.synthetic && n.parent) ? nodeById.get(n.parent) : null;
    for (let i = 0; i < n.candidates.length; i++) {
      const c = n.candidates[i];
      if (i > 0) {
        impliedParentByCand.set(c.id, n.candidates[i - 1].id);
      } else if (pNode && pNode.candidates.length && attRegIdx.has(c.id)) {
        const curIdx = attRegIdx.get(c.id);
        let bestPrior = null;
        let bestPriorIdx = -1;
        for (const pc of pNode.candidates) {
          const pIdx = attRegIdx.get(pc.id);
          if (pIdx != null && pIdx < curIdx && pIdx > bestPriorIdx) {
            bestPrior = pc.id;
            bestPriorIdx = pIdx;
          }
        }
        impliedParentByCand.set(c.id, bestPrior);
      } else {
        impliedParentByCand.set(c.id, null);
      }
    }
  }

  // Foldable closed/parked leaf strategy nodes (never folds current, selected, or nodes holding protected candidates)
  const parentSet = new Set(nodes.filter(n => !n.synthetic && n.parent && nodeById.has(n.parent)).map(n => n.parent));
  const selStrat = selectedStrategyId();
  const foldableLeaves = new Set();
  for (const n of nodes) {
    if (n.synthetic) continue;
    if (parentSet.has(n.id)) continue;
    if (n.is_current || n.id === selStrat) continue;
    if (n.status !== 'closed' && n.status !== 'parked') continue;
    if (n.candidates.some(c => protectedCands.has(c.id))) continue;
    foldableLeaves.add(n.id);
  }

  return {
    nodes,
    nodeById,
    candOwnerNode,
    cmpGroups,
    hasCmpGroups,
    multiCmpGroups,
    candGroupTags,
    groupWinnerCands,
    protectedCands,
    codeEdges,
    codeParentsByCand,
    impliedParentByCand,
    foldableLeaves,
  };
}

function foldableStrategyLeaves() {
  const oh = ohData();
  if (!oh) return new Set();
  return buildUnifiedStrategyModel(oh).foldableLeaves;
}

function computeUnifiedHighlight(model) {
  if (!state.highlightBest) return null;
  const oh = ohData();
  const winCands = new Set();
  if (DAG.promoted_attempt_id) winCands.add(DAG.promoted_attempt_id);
  if (DAG.selected_attempt_id) winCands.add(DAG.selected_attempt_id);
  for (const w of model.groupWinnerCands) winCands.add(w);
  if (!model.hasCmpGroups && DAG.best_attempt_id) winCands.add(DAG.best_attempt_id);

  // Trace candidate code_from ancestors
  const hlCands = new Set(winCands);
  const cStack = [...winCands];
  while (cStack.length) {
    const cur = cStack.pop();
    for (const e of (model.codeParentsByCand.get(cur) || [])) {
      if (!hlCands.has(e.source)) {
        hlCands.add(e.source);
        cStack.push(e.source);
      }
    }
  }

  // Trace owning strategy nodes + strategy parent ancestors
  const hlStrats = new Set();
  const seedStrats = new Set();
  for (const cid of hlCands) {
    const owner = model.candOwnerNode.get(cid);
    if (owner) seedStrats.add(owner);
  }
  if (!seedStrats.size && oh && oh.project && oh.project.current_node) {
    seedStrats.add(oh.project.current_node);
  }
  const sStack = [...seedStrats];
  while (sStack.length) {
    const nid = sStack.pop();
    if (hlStrats.has(nid)) continue;
    hlStrats.add(nid);
    const sn = model.nodeById.get(nid);
    if (sn && sn.parent && model.nodeById.has(sn.parent) && !hlStrats.has(sn.parent)) {
      sStack.push(sn.parent);
    }
  }
  return { cands: hlCands, strats: hlStrats };
}

function renderCandidateSubCardHtml(att, model, hl) {
  const st = att.status || 'running';
  const stats = att.stats || {};
  const vs = att.verification_summary || {};
  const cc = att.code_changes || {};
  const isBest = model.hasCmpGroups
    ? model.groupWinnerCands.has(att.id)
    : (att.id === DAG.best_attempt_id);
  const isPromoted = Boolean(DAG.promoted_attempt_id && att.id === DAG.promoted_attempt_id);
  const isSelectedDelivery = Boolean(DAG.selected_attempt_id && att.id === DAG.selected_attempt_id);
  const isDiagOnly = att.evidence_quality === 'diagnostic' || att.evidence_quality === 'insufficient' || vs.perf_state === 'diagnostic_only';
  const blkEvs = att.blocked_events || [];
  const hasBlocked = blkEvs.length > 0 || st === 'blocked' || st === 'timeout' || att.evidence_quality === 'blocked';
  const isSel = isSelected('attempt', att.id);
  const isDim = Boolean(hl && !hl.cands.has(att.id));

  const gTags = model.multiCmpGroups && model.candGroupTags.has(att.id)
    ? model.candGroupTags.get(att.id).map(gid => `<span class="pill" style="font-size:10px;padding:0 5px;color:#5eead4;border-color:rgba(20,184,166,.4)">${esc(gid)}</span>`).join('')
    : '';
  const promTag = isPromoted
    ? `<span class="pill" title="${esc((DAG.promoted_info && DAG.promoted_info.reason) || '协调者晋升')}" style="background:rgba(139,92,246,.22);color:#c4b5fd;border-color:rgba(139,92,246,.5);font-size:10px;padding:0 5px">⬆ 晋升</span>`
    : '';
  const selTag = isSelectedDelivery
    ? '<span class="pill" style="background:rgba(59,130,246,.22);color:#93c5fd;border-color:rgba(59,130,246,.5);font-size:10px;padding:0 5px">交付</span>'
    : '';
  const diagTag = isDiagOnly
    ? '<span class="pill" style="background:rgba(245,158,11,.16);color:#fde68a;border-color:rgba(245,158,11,.42);font-size:10px;padding:0 5px">仅诊断</span>'
    : '';
  const blkTag = hasBlocked
    ? '<span class="pill" style="background:rgba(249,115,22,.2);color:#fdba74;border-color:rgba(249,115,22,.45);font-size:10px;padding:0 5px">阻塞</span>'
    : '';

  // Avoid showing unqualified single latency chip if candidate appears in >1 comparison group with conflicting metrics.
  const candGroups = model.candGroupTags.get(att.id) || [];
  const metrics = candGroups.length > 1
    ? `<span class="metric-chip" title="该候选存在 ${candGroups.length} 组不同评测口径，请在同口径对照表或详情抽屉中分口径查看">多口径 (${esc(candGroups.join('/'))})</span>`
    : Object.entries(att.metrics || {}).slice(0, 2)
      .map(([k, v]) => `<span class="metric-chip">${esc(k)}: ${esc(fmtVal(v))}</span>`).join('');
  const emptyMetricTxt = vs.perf_state === 'failed'
    ? '<span style="font-size:10.5px;color:#fca5a5">测速失败</span>'
    : (vs.perf_state === 'skipped_after_failure'
      ? '<span style="font-size:10.5px;color:#fca5a5">前置失败·跳过测速</span>'
      : (vs.perf_state === 'blocked'
        ? '<span style="font-size:10.5px;color:#fdba74">复测阻塞</span>'
        : '<span style="font-size:10.5px;color:var(--muted)">未上板测速</span>'));

  const codeParents = model.codeParentsByCand.get(att.id) || [];
  const impliedParent = model.impliedParentByCand.get(att.id);
  let parentPill = '';
  if (!codeParents.length) {
    parentPill = '<span class="cand-parent-pill root" title="无父候选代码继承（初始/基线版本）">首版</span>';
  } else {
    const nonTrivial = codeParents.filter(e => e.source !== impliedParent);
    if (nonTrivial.length) {
      const pTxt = nonTrivial.map(e => e.source).join(', ');
      parentPill = `<span class="cand-parent-pill" title="跨分支或非默认代码继承自 ${esc(pTxt)}">↳ 改自 ${esc(pTxt)}</span>`;
    }
  }

  const diffTxt = (cc.files && cc.files.length)
    ? `<span style="font-family:monospace">+${cc.total_added || 0}/-${cc.total_removed || 0}</span>`
    : '';
  const hasTl = (att.timeline || []).length > 0;
  const durTxt = hasTl ? fmtDur(measuredAttemptDur(att)) : '';
  const footLeft = [diffTxt, durTxt].filter(Boolean).join(' · ') || `动作 ${stats.action_count || 0}`;

  const stBadgeCls = (isDiagOnly && st === 'passed') ? 'st-diagnostic' : statusClass(st);
  const stBadgeTxt = (isDiagOnly && st === 'passed') ? 'passed(诊断)' : st;
  const subCls = [
    'cand-subcard',
    isSel ? 'selected' : '',
    isPromoted ? 'promoted-cand' : (isBest ? 'best-cand' : ''),
    isDim ? 'dimmed' : '',
  ].filter(Boolean).join(' ');

  return `<div class="${subCls}" data-attempt-id="${esc(att.id)}">
    <div class="cand-sub-head">
      <span class="cand-sub-id">${isBest ? '★ ' : ''}${esc(att.id)} ${gTags}${promTag}${selTag}${diagTag}${blkTag}</span>
      <span class="status-badge ${stBadgeCls}">${esc(stBadgeTxt)}</span>
    </div>
    <div class="cand-sub-metrics">${metrics || emptyMetricTxt}</div>
    <div class="cand-sub-foot"><span>${footLeft}</span>${parentPill}</div>
  </div>`;
}

function renderUnifiedHarnessDag() {
  const nodesLayer = document.getElementById('nodes-layer');
  const edgesSvg = document.getElementById('edges-layer');
  const stageEl = document.getElementById('canvas-stage');
  const oh = ohData();
  if (!oh) return;

  const model = buildUnifiedStrategyModel(oh);
  const toggle = document.getElementById('fold-leaves');
  if (toggle) {
    const flCount = model.foldableLeaves.size;
    toggle.hidden = !flCount || state.view !== 'dag';
    toggle.textContent = (state.foldLeaves ? '展开' : '收起') + `关闭/停放分支 (${flCount})`;
    toggle.setAttribute('aria-pressed', String(state.foldLeaves));
  }

  const visibleNodes = model.nodes.filter(n => !state.foldLeaves || !model.foldableLeaves.has(n.id));
  if (!visibleNodes.length) {
    nodesLayer.innerHTML = '<div class="empty-state">暂无策略与候选记录。</div>';
    edgesSvg.innerHTML = '';
    return;
  }

  const visNodeIds = new Set(visibleNodes.map(n => n.id));
  const stratEdges = [];
  for (const sn of visibleNodes) {
    if (!sn.synthetic && sn.parent && visNodeIds.has(sn.parent)) {
      stratEdges.push({
        source: sn.parent,
        target: sn.id,
        kind: 'code',
        type: 'strategy_child',
        color: '#14b8a6',
        label: sn.mechanism_id || '',
        reason: sn.hypothesis || '',
      });
    }
  }

  const hl = computeUnifiedHighlight(model);
  const treeInfo = computeTreeX(visibleNodes, stratEdges, COMPOUND_W);
  const byLayer = {};
  for (const sn of visibleNodes) {
    const lk = Number(treeInfo.depth[sn.id] || 0);
    if (!byLayer[lk]) byLayer[lk] = [];
    byLayer[lk].push(sn);
  }
  const layerKeys = Object.keys(byLayer).map(Number).sort((a, b) => a - b);
  for (const lk of layerKeys) {
    byLayer[lk].sort((a, b) => (treeInfo.xLeft[a.id] || 0) - (treeInfo.xLeft[b.id] || 0));
  }

  const kn = oh.knowledge || {};
  const hotById = Object.fromEntries((kn.hot || []).map(h => [h.id, h]));
  const cooledByKey = Object.fromEntries((kn.cooled || []).map(c => [c.key, c]));
  const tlRunsByNode = new Map();
  const htl = harnessTimelineData();
  if (htl) {
    for (const r of (htl.runs || [])) {
      const nid = r.search_node_id || '';
      const arr = tlRunsByNode.get(nid) || [];
      arr.push(r);
      tlRunsByNode.set(nid, arr);
    }
  }

  // Track which candidates are folded inside each strategy card (when >4 candidates)
  const foldedCandToStrategy = new Map();
  const pos = {};

  nodesLayer.innerHTML = visibleNodes.map(sn => {
    const x = treeInfo.xLeft[sn.id] || 0;
    const y = (treeInfo.depth[sn.id] || 0) * (NODE_H + TREE_V_GAP);
    pos[sn.id] = { x, y, w: COMPOUND_W, h: NODE_H };

    const isSelStrat = !sn.synthetic && isSelected('strategy', sn.id);
    const isDimStrat = Boolean(hl && !hl.strats.has(sn.id));
    const hasWarn = !sn.synthetic && (
      (sn.hot_ids || []).some(hid => hotById[hid] && hotById[hid].drift_status && hotById[hid].drift_status !== 'ok')
      || (sn.cooled_keys || []).some(ck => cooledByKey[ck] && (cooledByKey[ck].successor || cooledByKey[ck].drift_status !== 'ok' || ['needs_revalidation', 'superseded'].includes(cooledByKey[ck].status)))
      || Boolean(sn.plan && sn.plan.drift_status && sn.plan.drift_status !== 'ok')
    );

    const curTag = sn.is_current
      ? '<span class="pill" style="background:rgba(20,184,166,.22);color:#5eead4;border-color:rgba(20,184,166,.5);font-size:10px;padding:0 5px">当前策略</span>'
      : '';
    const warnTag = hasWarn
      ? '<span class="pill" style="background:rgba(245,158,11,.18);color:#fbbf24;border-color:rgba(245,158,11,.45);font-size:10px;padding:0 5px">⚠</span>'
      : '';
    const mechTag = sn.mechanism_id
      ? `<span class="metric-chip" style="color:#5eead4;border-color:rgba(20,184,166,.35)">${esc(sn.mechanism_id)}</span>`
      : '';

    // Fold middle non-protected candidates when a strategy has >4 candidates and is not expanded.
    const cands = sn.candidates || [];
    let candsHtml = '';
    if (!cands.length) {
      const emptyTxt = sn.status === 'closed'
        ? '已证伪/关闭 · 无落地候选'
        : (sn.status === 'parked' ? '已停放 · 暂无候选' : '尚无落地候选');
      candsHtml = `<div class="compound-empty">${emptyTxt}</div>`;
    } else if (cands.length > 4 && !state.expandedStrategies[sn.id]) {
      const keepIdx = new Set([0, cands.length - 1]);
      cands.forEach((c, idx) => {
        if (model.protectedCands.has(c.id) || c.id === state.hoveredCandId) keepIdx.add(idx);
      });
      const hiddenCands = [];
      const chunks = [];
      let foldInserted = false;
      cands.forEach((c, idx) => {
        if (keepIdx.has(idx)) {
          chunks.push(renderCandidateSubCardHtml(c, model, hl));
        } else {
          hiddenCands.push(c);
          foldedCandToStrategy.set(c.id, sn.id);
          if (!foldInserted) {
            chunks.push('__FOLD_SLOT__');
            foldInserted = true;
          }
        }
      });
      const foldBtnHtml = hiddenCands.length
        ? `<button type="button" class="cand-fold-btn" data-expand-strategy="${esc(sn.id)}">展开其余 ${hiddenCands.length} 个候选 (${esc(hiddenCands.map(c => c.id).join(', '))})</button>`
        : '';
      candsHtml = chunks.map(ch => ch === '__FOLD_SLOT__' ? foldBtnHtml : ch).join('');
    } else {
      candsHtml = cands.map(c => renderCandidateSubCardHtml(c, model, hl)).join('');
      if (cands.length > 4 && state.expandedStrategies[sn.id]) {
        candsHtml += `<button type="button" class="cand-fold-btn" data-expand-strategy="${esc(sn.id)}">收起多余候选 (${cands.length})</button>`;
      }
    }

    const nodeRuns = tlRunsByNode.get(sn.id) || [];
    const runCount = nodeRuns.length || (sn.standalone_run_ids || []).length;
    const closedRuns = nodeRuns.filter(r => r.lifecycle_status === 'closed').length;
    const openRuns = nodeRuns.filter(r => r.lifecycle_status === 'in_flight').length;
    const runMeta = `Run ${runCount}${closedRuns ? ` (${closedRuns}关)` : ''}${openRuns ? ` (${openRuns}进行中)` : ''}`;
    const cardCls = [
      'node-card',
      'compound-card',
      sn.is_current ? 'current-strategy' : '',
      isSelStrat ? 'selected-strategy' : '',
      sn.status === 'closed' ? 'closed-strategy' : '',
      isDimStrat ? 'dimmed' : '',
    ].filter(Boolean).join(' ');

    const stratAttr = sn.synthetic ? '' : `data-strategy-id="${esc(sn.id)}"`;
    const idLabel = sn.synthetic ? '未归属候选' : sn.id;
    return `<div class="${cardCls}" style="left:${x}px;top:${y}px" ${stratAttr} data-compound-id="${esc(sn.id)}">
      <div class="node-head">
        <span class="node-id" style="color:#5eead4">${esc(idLabel)} ${curTag}${warnTag}</span>
        <span class="status-badge ${statusClass(sn.status || 'open')}">${esc(sn.status || 'open')}</span>
      </div>
      <div class="node-title" title="${esc(sn.hypothesis || idLabel)}">${esc(sn.hypothesis || idLabel)}</div>
      ${mechTag ? `<div class="metric-row" style="margin-bottom:5px">${mechTag}</div>` : ''}
      ${sn.scope ? `<div class="compound-scope" title="${esc(sn.scope)}">范围: ${esc(sn.scope)}</div>` : ''}
      <div class="compound-cands">${candsHtml}</div>
      ${sn.synthetic ? '' : `<div class="node-foot"><span>${esc(runMeta)}</span><span>Hot ${(sn.hot_ids || []).length} · Cooled ${(sn.cooled_keys || []).length}</span></div>`}
    </div>`;
  }).join('');

  // Pass 2: measure real outer card heights, stack layers cleanly, then measure canvas-local sub-card rects.
  const cardsById = {};
  nodesLayer.querySelectorAll('.compound-card').forEach(el => {
    const id = el.getAttribute('data-compound-id');
    if (!id) return;
    cardsById[id] = el;
    if (pos[id]) {
      pos[id].h = el.offsetHeight || NODE_H;
      pos[id].w = el.offsetWidth || COMPOUND_W;
    }
  });

  let maxX = 800, maxY = 500;
  let minX = Infinity, minY = Infinity, boundMaxX = -Infinity, boundMaxY = -Infinity;
  let cursorY = 0;
  for (const lk of layerKeys) {
    let rowMaxH = NODE_H;
    for (const sn of byLayer[lk]) {
      const p = pos[sn.id];
      p.y = cursorY;
      if (cardsById[sn.id]) cardsById[sn.id].style.top = cursorY + 'px';
      rowMaxH = Math.max(rowMaxH, p.h);
      minX = Math.min(minX, p.x);
      minY = Math.min(minY, p.y);
      boundMaxX = Math.max(boundMaxX, p.x + p.w);
      boundMaxY = Math.max(boundMaxY, p.y + p.h);
      maxX = Math.max(maxX, p.x + p.w + 160);
      maxY = Math.max(maxY, p.y + p.h + 140);
    }
    cursorY += rowMaxH + TREE_V_GAP;
  }

  // Measure sub-cards and fold buttons in canvas-local coordinates (zoom-independent!).
  const subPos = {};
  nodesLayer.querySelectorAll('.cand-subcard').forEach(el => {
    const cid = el.getAttribute('data-attempt-id');
    const r = measureCanvasLocalRect(el, stageEl);
    if (cid && r) subPos[cid] = r;
  });
  const foldPos = {};
  nodesLayer.querySelectorAll('.cand-fold-btn').forEach(el => {
    const nid = el.getAttribute('data-expand-strategy');
    const r = measureCanvasLocalRect(el, stageEl);
    if (nid && r) foldPos[nid] = r;
  });

  state.nodePos = pos;
  state.subPos = subPos;
  state.foldPos = foldPos;
  state.unifiedRenderCtx = {
    model,
    stratEdges,
    hl,
    pos,
    subPos,
    foldPos,
    foldedCandToStrategy,
    minX,
    minY,
    boundMaxX,
    boundMaxY,
    maxX,
    maxY,
  };
  renderUnifiedSvgEdges();
  applyTransform();
}

function renderUnifiedSvgEdges() {
  const ctx = state.unifiedRenderCtx;
  const edgesSvg = document.getElementById('edges-layer');
  if (!ctx || !edgesSvg) return;
  const {
    model,
    stratEdges,
    hl,
    pos,
    subPos,
    foldPos,
    foldedCandToStrategy,
    minX,
    minY,
    boundMaxX,
    boundMaxY,
    maxX,
    maxY,
  } = ctx;

  // Pass 3: render Strategy parent-child edges + Candidate `code_from` lineage overlay.
  let svgHtml = `<defs>
    <marker id="arr-teal" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">
      <path d="M 0 1.2 L 9 5 L 0 8.8 z" fill="#14b8a6"/>
    </marker>
    <marker id="arr-code" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6" markerHeight="6" orient="auto">
      <path d="M 0 1.2 L 9 5 L 0 8.8 z" fill="#60a5fa"/>
    </marker>
  </defs>`;

  for (const e of stratEdges) {
    const p1 = pos[e.source], p2 = pos[e.target];
    if (!p1 || !p2) continue;
    const x1 = p1.x + p1.w / 2;
    const y1 = p1.y + p1.h;
    const x2 = p2.x + p2.w / 2;
    const y2 = p2.y;
    const busY = y1 + Math.min(TREE_V_GAP * 0.44, (y2 - y1) * 0.44);
    const d = roundedOrthogonalPath([[x1, y1], [x1, busY], [x2, busY], [x2, y2]], 9);
    const dimmed = Boolean(hl && (!hl.strats.has(e.source) || !hl.strats.has(e.target)));
    const tipHead = esc(`${e.source} → ${e.target}${e.label ? ' · ' + e.label : ''}`);
    const tipBody = esc(e.reason || '');
    svgHtml += `<g class="edge-group" opacity="${dimmed ? 0.16 : 0.92}">
      <path class="edge-hit" d="${d}" fill="none" stroke="transparent" stroke-width="16" data-tip-head="${tipHead}" data-tip-body="${tipBody}"></path>
      <path class="edge-line" d="${d}" stroke="#14b8a6" stroke-width="${dimmed ? 1.5 : 2.3}" fill="none" marker-end="url(#arr-teal)"/>
    </g>`;
    if (e.label) {
      const lx = x2;
      const ly = busY + (y2 - busY) * 0.5;
      const bw = Math.min(200, Math.max(48, e.label.length * 6.8 + 14));
      svgHtml += `<rect x="${lx - bw / 2}" y="${ly - 9}" width="${bw}" height="18" rx="4" fill="#0f172a" stroke="#14b8a6" stroke-opacity="${dimmed ? 0.2 : 0.55}" stroke-width="1"/>`;
      svgHtml += `<text class="edge-label" x="${lx}" y="${ly + 3.5}" text-anchor="middle" fill="#5eead4" opacity="${dimmed ? 0.25 : 0.95}">${esc(e.label)}</text>`;
    }
  }

  // Decide which `code_from` edges to draw:
  // - Non-trivial / cross-branch edges are always shown.
  // - Selected or hovered candidate's direct incoming/outgoing edges are always shown.
  // - All remaining edges are shown when `state.showAllCodeEdges` is toggled ON.
  const activeCand = state.hoveredCandId || selectedAttemptId();
  const gMinX = isFinite(minX) ? minX : 0;
  const gMaxX = isFinite(boundMaxX) ? boundMaxX : maxX;
  let routeMinX = gMinX;
  let routeMaxX = gMaxX;
  let leftLane = 0;
  let rightLane = 0;
  let sameCardLane = 0;

  function resolveCandAnchor(cid) {
    if (subPos[cid]) return { rect: subPos[cid], folded: false, owner: model.candOwnerNode.get(cid) };
    const foldStrat = foldedCandToStrategy.get(cid);
    if (foldStrat && foldPos[foldStrat]) {
      return { rect: foldPos[foldStrat], folded: true, owner: foldStrat };
    }
    return null;
  }

  function verticalClear(x, yA, yB, ignoreOwnerA, ignoreOwnerB) {
    const lo = Math.min(yA, yB) - 6;
    const hi = Math.max(yA, yB) + 6;
    for (const [nid, p] of Object.entries(pos)) {
      if (nid === ignoreOwnerA || nid === ignoreOwnerB) continue;
      if (x >= p.x - 10 && x <= p.x + p.w + 10 && p.y + p.h >= lo && p.y <= hi) return false;
    }
    return true;
  }

  for (const e of model.codeEdges) {
    const isOrdinary = model.impliedParentByCand.get(e.target) === e.source;
    const touchesActive = Boolean(activeCand && (e.source === activeCand || e.target === activeCand));
    if (isOrdinary && !state.showAllCodeEdges && !touchesActive) continue;

    const srcA = resolveCandAnchor(e.source);
    const dstA = resolveCandAnchor(e.target);
    if (!srcA || !dstA) continue;
    if (srcA.folded && dstA.folded && srcA.owner === dstA.owner) continue;

    const r1 = srcA.rect, r2 = dstA.rect;
    const y1 = r1.y + r1.h / 2;
    const y2 = r2.y + r2.h / 2;
    let d = '';

    if (srcA.owner === dstA.owner) {
      const cardP = pos[srcA.owner];
      const gx = (cardP ? (cardP.x + cardP.w) : (r1.x + r1.w)) + 16 + (sameCardLane++ % 4) * 12;
      routeMaxX = Math.max(routeMaxX, gx + 18);
      d = roundedOrthogonalPath([[r1.x + r1.w, y1], [gx, y1], [gx, y2], [r2.x + r2.w, y2]], 8);
    } else {
      const p1Card = pos[srcA.owner];
      const p2Card = pos[dstA.owner];
      const c1Right = p1Card ? p1Card.x + p1Card.w : r1.x + r1.w;
      const c2Left = p2Card ? p2Card.x : r2.x;
      const c1Left = p1Card ? p1Card.x : r1.x;
      const c2Right = p2Card ? p2Card.x + p2Card.w : r2.x + r2.w;

      if (c2Left >= c1Right + 24 && verticalClear((c1Right + c2Left) / 2, y1, y2, srcA.owner, dstA.owner)) {
        const cx = (c1Right + c2Left) / 2;
        d = roundedOrthogonalPath([[r1.x + r1.w, y1], [cx, y1], [cx, y2], [r2.x, y2]], 10);
      } else if (c1Left >= c2Right + 24 && verticalClear((c2Right + c1Left) / 2, y1, y2, srcA.owner, dstA.owner)) {
        const cx = (c2Right + c1Left) / 2;
        d = roundedOrthogonalPath([[r1.x, y1], [cx, y1], [cx, y2], [r2.x + r2.w, y2]], 10);
      } else if (c1Left <= c2Left) {
        const gx = gMinX - 30 - (leftLane++) * 18;
        routeMinX = Math.min(routeMinX, gx - 20);
        d = roundedOrthogonalPath([[r1.x, y1], [gx, y1], [gx, y2], [r2.x, y2]], 10);
      } else {
        const gx = gMaxX + 30 + (rightLane++) * 18;
        routeMaxX = Math.max(routeMaxX, gx + 20);
        d = roundedOrthogonalPath([[r1.x + r1.w, y1], [gx, y1], [gx, y2], [r2.x + r2.w, y2]], 10);
      }
    }

    const dimmed = Boolean(hl && (!hl.cands.has(e.source) || !hl.cands.has(e.target)));
    const opacity = touchesActive ? 0.98 : (dimmed ? 0.14 : 0.78);
    const sw = touchesActive ? 2.4 : 1.7;
    const foldNote = (srcA.folded || dstA.folded) ? '（含已折叠端点，点击展开）' : '';
    const tipHead = esc(`${e.source} → ${e.target} · code_from${foldNote}`);
    const tipBody = esc(e.reason || `代码继承自 ${e.source}`);
    svgHtml += `<g class="edge-group" opacity="${opacity}">
      <path class="edge-hit" d="${d}" fill="none" stroke="transparent" stroke-width="14" data-tip-head="${tipHead}" data-tip-body="${tipBody}"></path>
      <path class="edge-line" d="${d}" stroke="#60a5fa" stroke-width="${sw}" stroke-dasharray="5,4" fill="none" marker-end="url(#arr-code)"/>
    </g>`;
  }

  const svgMinX = Math.min(0, Math.floor(routeMinX - 40));
  const svgMaxX = Math.max(maxX, Math.ceil(routeMaxX + 60));
  const svgW = svgMaxX - svgMinX;
  edgesSvg.setAttribute('width', svgW);
  edgesSvg.setAttribute('height', maxY);
  edgesSvg.setAttribute('viewBox', `${svgMinX} 0 ${svgW} ${maxY}`);
  edgesSvg.style.left = `${svgMinX}px`;
  edgesSvg.innerHTML = svgHtml;

  state.bounds = isFinite(minX)
    ? { minX: routeMinX, minY, maxX: routeMaxX, maxY: boundMaxY }
    : { minX: 0, minY: 0, maxX, maxY };
}
