function renderStrategyDag() {
  const nodesLayer = document.getElementById('nodes-layer');
  const edgesSvg = document.getElementById('edges-layer');
  const toggle = document.getElementById('fold-leaves');
  if (toggle) toggle.hidden = true;
  const oh = ohData();
  const snodes = (oh && oh.strategy_nodes) || [];
  if (!snodes.length) {
    nodesLayer.innerHTML = '<div class="empty-state">暂无策略节点记录。</div>';
    edgesSvg.innerHTML = '';
    return;
  }

  const kn = oh.knowledge || {};
  const hotById = Object.fromEntries((kn.hot || []).map(h => [h.id, h]));
  const cooledByKey = Object.fromEntries((kn.cooled || []).map(c => [c.key, c]));

  const pseudoAtts = snodes.map(sn => ({ id: sn.id }));
  const stratEdges = [];
  for (const sn of snodes) {
    if (sn.parent && snodes.some(p => p.id === sn.parent)) {
      stratEdges.push({
        source: sn.parent,
        target: sn.id,
        kind: 'code',
        type: 'strategy_child',
        color: '#14b8a6',
        label: sn.mechanism_id || 'branch',
        reason: sn.hypothesis || '',
      });
    }
  }
  const treeInfo = computeTreeX(pseudoAtts, stratEdges);
  const byLayer = {};
  for (const sn of snodes) {
    const lk = Number(treeInfo.depth[sn.id] || 0);
    if (!byLayer[lk]) byLayer[lk] = [];
    byLayer[lk].push(sn);
  }
  const layerKeys = Object.keys(byLayer).map(Number).sort((a, b) => a - b);
  for (const lk of layerKeys) {
    byLayer[lk].sort((a, b) => (treeInfo.xLeft[a.id] || 0) - (treeInfo.xLeft[b.id] || 0));
  }

  const pos = {};
  nodesLayer.innerHTML = snodes.map(sn => {
    const x = treeInfo.xLeft[sn.id] || 0;
    const y = (treeInfo.depth[sn.id] || 0) * (NODE_H + TREE_V_GAP);
    pos[sn.id] = { x, y, h: NODE_H };
    const isSel = state.drawerMode === 'strategy' && state.selectedStrategyId === sn.id;
    const hasWarn = (sn.hot_ids || []).some(hid => hotById[hid] && hotById[hid].drift_status && hotById[hid].drift_status !== 'ok')
      || (sn.cooled_keys || []).some(ck => cooledByKey[ck] && (cooledByKey[ck].successor || cooledByKey[ck].drift_status !== 'ok' || ['needs_revalidation', 'superseded'].includes(cooledByKey[ck].status)))
      || Boolean(sn.plan && sn.plan.drift_status && sn.plan.drift_status !== 'ok');
    const curTag = sn.is_current
      ? '<span class="pill" style="background:rgba(20,184,166,.22);color:#5eead4;border-color:rgba(20,184,166,.5);font-size:10px;padding:0 5px">当前策略</span>'
      : '';
    const mechTag = sn.mechanism_id
      ? `<span class="metric-chip" style="color:#5eead4;border-color:rgba(20,184,166,.35)">机制: ${esc(sn.mechanism_id)}</span>`
      : '';
    const planTag = sn.plan
      ? '<span class="metric-chip">含 search-plan</span>'
      : '';
    const warnTag = hasWarn
      ? '<span class="pill" style="background:rgba(245,158,11,.18);color:#fbbf24;border-color:rgba(245,158,11,.45);font-size:10px;padding:0 5px">⚠</span>'
      : '';
    const ports = '<span class="node-port port-in-tb"></span><span class="node-port port-out-tb"></span><span class="node-port port-in-lr"></span><span class="node-port port-out-lr"></span>';
    return `<div class="node-card strategy-card ${sn.is_current ? 'current-strategy' : ''} ${isSel ? 'selected' : ''}"
      style="left:${x}px;top:${y}px" data-strategy-id="${esc(sn.id)}">
      ${ports}
      <div class="node-head">
        <span class="node-id" style="color:#5eead4">${esc(sn.id)} ${curTag} ${warnTag}</span>
        <span class="status-badge ${statusClass(sn.status || 'open')}">${esc(sn.status || 'open')}</span>
      </div>
      <div class="node-title">${esc(sn.hypothesis || sn.id)}</div>
      ${sn.scope ? `<div style="font-size:11px;color:var(--muted);margin-bottom:6px;line-height:1.35">范围: ${esc(sn.scope)}</div>` : ''}
      <div class="metric-row">${mechTag}${planTag}</div>
      <div class="node-foot">
        <span>候选 ${(sn.candidate_ids || []).length} · 独立Run ${(sn.standalone_run_ids || []).length}</span>
        <span>Hot ${(sn.hot_ids || []).length} · Cooled ${(sn.cooled_keys || []).length}</span>
      </div>
    </div>`;
  }).join('');

  const cardsById = {};
  nodesLayer.querySelectorAll('.strategy-card').forEach(el => {
    const id = el.getAttribute('data-strategy-id');
    if (!id) return;
    cardsById[id] = el;
    if (pos[id]) pos[id].h = el.offsetHeight || NODE_H;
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
      boundMaxX = Math.max(boundMaxX, p.x + NODE_W);
      boundMaxY = Math.max(boundMaxY, p.y + p.h);
      maxX = Math.max(maxX, p.x + NODE_W + 120);
      maxY = Math.max(maxY, p.y + p.h + 120);
    }
    cursorY += rowMaxH + TREE_V_GAP;
  }

  let svgHtml = `<defs>
    <marker id="arr-teal" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">
      <path d="M 0 1.2 L 9 5 L 0 8.8 z" fill="#14b8a6"/>
    </marker>
  </defs>`;
  for (const e of stratEdges) {
    const p1 = pos[e.source], p2 = pos[e.target];
    if (!p1 || !p2) continue;
    const x1 = p1.x + NODE_W / 2;
    const y1 = p1.y + p1.h;
    const x2 = p2.x + NODE_W / 2;
    const y2 = p2.y;
    const busY = y1 + Math.min(TREE_V_GAP * 0.44, (y2 - y1) * 0.44);
    const d = roundedOrthogonalPath([[x1, y1], [x1, busY], [x2, busY], [x2, y2]], 9);
    svgHtml += `<path class="edge-path" d="${d}" stroke="#14b8a6" stroke-width="2.2" fill="none" marker-end="url(#arr-teal)"/>`;
    if (e.label && e.label !== 'branch') {
      const lx = x2;
      const ly = busY + (y2 - busY) * 0.5;
      const bw = Math.min(180, Math.max(44, e.label.length * 7 + 14));
      svgHtml += `<rect x="${lx - bw / 2}" y="${ly - 9}" width="${bw}" height="18" rx="4" fill="#0f172a" stroke="#14b8a6" stroke-opacity="0.55" stroke-width="1"/>`;
      svgHtml += `<text class="edge-label" x="${lx}" y="${ly + 3.5}" text-anchor="middle" fill="#5eead4">${esc(e.label)}</text>`;
    }
  }
  edgesSvg.setAttribute('width', maxX);
  edgesSvg.setAttribute('height', maxY);
  edgesSvg.setAttribute('viewBox', `0 0 ${maxX} ${maxY}`);
  edgesSvg.innerHTML = svgHtml;
  state.nodePos = pos;
  state.bounds = isFinite(minX)
    ? { minX, minY, maxX: boundMaxX, maxY: boundMaxY }
    : { minX: 0, minY: 0, maxX, maxY };
}

function renderDag() {
  if (state.dagMode === 'strategy' && ohData()) {
    renderStrategyDag();
    return;
  }
  const nodesLayer = document.getElementById('nodes-layer');
  const edgesSvg = document.getElementById('edges-layer');
  const leaves = terminalLeaves();
  const toggle = document.getElementById('fold-leaves');
  toggle.hidden = !leaves.size || state.view !== 'dag';
  toggle.textContent = (state.foldLeaves ? '展开' : '收起') + '失败/放弃叶节点 (' + leaves.size + ')';
  toggle.setAttribute('aria-pressed', String(state.foldLeaves));
  const attempts = visibleAttempts().filter(a => !state.foldLeaves || !leaves.has(a.id));
  if (!attempts.length) {
    const oh = ohData();
    nodesLayer.innerHTML = oh
      ? '<div class="empty-state">当前项目尚无已登记候选。<button type="button" class="oh-chip-btn teal" style="margin-left:8px" onclick="switchDagMode(\'strategy\')">切换到策略树 →</button></div>'
      : '<div class="empty-state">暂无 Attempt 记录。</div>';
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
  const ohDag = ohData();
  const dagCmpGroups = (ohDag && Array.isArray(ohDag.comparison_groups)) ? ohDag.comparison_groups : [];
  const hasCmpGroups = dagCmpGroups.length > 0;
  const multiCmpGroups = dagCmpGroups.length > 1;
  const candGroupTags = new Map();
  const groupFastestMap = new Map();
  for (const g of dagCmpGroups) {
    for (const c of (g.candidates || [])) {
      const arr = candGroupTags.get(c.candidate_id) || [];
      arr.push(g.group_id);
      candGroupTags.set(c.candidate_id, arr);
    }
    const win = g.fastest_verified_candidate_id;
    if (win) {
      const wins = groupFastestMap.get(win) || [];
      wins.push(g.group_id);
      groupFastestMap.set(win, wins);
    }
  }
  nodesLayer.innerHTML = attempts.map(att => {
    const x = treeInfo.xLeft[att.id] || 0;
    const y = (treeInfo.depth[att.id] || 0) * (NODE_H + TREE_V_GAP);
    pos[att.id] = { x, y, h: NODE_H };
    const st = att.status || 'running';
    const stats = att.stats || {};
    const isBest = hasCmpGroups
      ? groupFastestMap.has(att.id)
      : (att.id === DAG.best_attempt_id);
    const isPromoted = Boolean(DAG.promoted_attempt_id && att.id === DAG.promoted_attempt_id);
    const isSelectedDelivery = Boolean(DAG.selected_attempt_id && att.id === DAG.selected_attempt_id);
    const isVerifiedBest = !hasCmpGroups && Boolean(DAG.best_verified_attempt_id && att.id === DAG.best_verified_attempt_id && DAG.best_verified_attempt_id !== DAG.best_attempt_id);
    const vs = att.verification_summary || {};
    const isDiagOnly = att.evidence_quality === 'diagnostic' || att.evidence_quality === 'insufficient' || vs.perf_state === 'diagnostic_only';
    const blkEvs = att.blocked_events || [];
    const hasBlocked = blkEvs.length > 0 || st === 'blocked' || st === 'timeout' || att.evidence_quality === 'blocked';
    const blkDur = vs.blocked_duration_s || stats.blocked_duration_s || 0;
    const isUnverifiedPerf = (vs.accuracy_state === 'uncollected')
      || (!vs.accuracy_state
        && att.accuracy_status === 'unverified'
        && (st === 'passed' || st === 'improved')
        && (att.items || []).some(it => it.primitive === 'eval_perf'));
    const isWeakAcc = vs.accuracy_state === 'insufficient' || vs.accuracy_state === 'diagnostic';
    const isBlockedAcc = vs.accuracy_state === 'blocked' || vs.accuracy_state === 'timeout';
    const isSkippedAcc = vs.accuracy_state === 'skipped'
      && (st === 'passed' || st === 'improved' || ['measured_primary', 'diagnostic_only', 'measured_unranked'].includes(vs.perf_state));
    const isInconclusiveAcc = vs.accuracy_state === 'inconclusive';
    const isSel = att.id === state.selectedId;
    const isDim = hl && !hl.has(att.id);
    const metrics = Object.entries(att.metrics || {}).slice(0, 3)
      .map(([k, v]) => `<span class="metric-chip">${esc(k)}: ${esc(fmtVal(v))}</span>`).join('');
    const emptyMetricTxt = vs.perf_state === 'failed'
      ? '<span style="font-size:11px;color:#fca5a5">测速失败</span>'
      : (vs.perf_state === 'skipped_after_failure'
        ? '<span style="font-size:11px;color:#fca5a5">前置失败 · 跳过测速</span>'
        : (vs.perf_state === 'blocked'
          ? '<span style="font-size:11px;color:#fdba74">复测阻塞 / 超时</span>'
          : '<span style="font-size:11px;color:var(--muted)">暂无指标</span>'));
    const hasTimeline = (att.timeline || []).length > 0;
    const phaseEntries = hasTimeline
      ? Object.entries(att.measured_phase_summary != null ? att.measured_phase_summary : (att.phase_summary || {})).filter(([k]) => att.measured_phase_summary != null || k !== 'unattributed')
      : [];
    const pTotal = phaseEntries.reduce((s, [, v]) => s + v, 0) || 1;
    const strip = phaseEntries.map(([k, v]) =>
      `<div class="phase-seg" style="width:${(v / pTotal) * 100}%;background:${phaseColor(k)}" title="${esc(phaseLabel(k))}: ${fmtDur(v)}"></div>`
    ).join('');
    const actorTag = multiActor ? `<span class="pill" style="font-size:10px;padding:0 5px">${esc(att.actor)}</span>` : '';
    const gTags = multiCmpGroups && candGroupTags.has(att.id)
      ? candGroupTags.get(att.id).map(gid => `<span class="pill" style="font-size:10px;padding:0 5px;color:#5eead4;border-color:rgba(20,184,166,.4)">${esc(gid)}</span>`).join(' ')
      : '';
    const accInfo = att.accuracy_summary || {};
    const accTip = [accInfo.title, accInfo.detail, accInfo.target].filter(Boolean).join(' | ');
    const promReason = (DAG.promoted_info && DAG.promoted_info.reason) ? DAG.promoted_info.reason : '';
    const promTag = isPromoted
      ? `<span class="pill" title="${esc(promReason)}" style="background:rgba(139,92,246,.22);color:#c4b5fd;border-color:rgba(139,92,246,.5);font-size:10px;padding:0 5px">⬆ 协调者晋升</span>`
      : '';
    const selTag = isSelectedDelivery
      ? '<span class="pill" style="background:rgba(59,130,246,.22);color:#93c5fd;border-color:rgba(59,130,246,.5);font-size:10px;padding:0 5px">交付版本</span>'
      : '';
    const diagTag = isDiagOnly
      ? `<span class="pill" title="${esc(att.evidence_quality_inferred ? '仅记录了非主指标（缺少主指标），属于诊断口径，不参与主指标最优排名' : '标记为诊断/证据不足口径，不可直接等同独占验收结果')}" style="background:rgba(245,158,11,.16);color:#fde68a;border-color:rgba(245,158,11,.42);font-size:10px;padding:0 5px">仅诊断/证据不足</span>`
      : '';
    const blkTag = hasBlocked
      ? `<span class="pill" title="${esc(att.blocked_reason || '等待设备/复测受阻或超时')}" style="background:rgba(249,115,22,.2);color:#fdba74;border-color:rgba(249,115,22,.45);font-size:10px;padding:0 5px">⏱ ${blkDur > 0 ? '阻塞 ' + fmtDur(blkDur) : '阻塞/超时'}</span>`
      : '';
    const accTag = isVerifiedBest
      ? `<span class="pill" title="${esc(accTip)}" style="background:rgba(16,185,129,.18);color:#34d399;border-color:rgba(16,185,129,.4);font-size:10px;padding:0 5px">✓ 已验证</span>`
      : (isWeakAcc
        ? '<span class="pill" title="精度检查已标记为诊断/证据不足，不参与已验证最优排名" style="background:rgba(245,158,11,.16);color:#fde68a;border-color:rgba(245,158,11,.42);font-size:10px;padding:0 5px">精度证据不足</span>'
        : (isBlockedAcc
          ? '<span class="pill" title="精度检查受阻或超时，尚未完成校验" style="background:rgba(249,115,22,.2);color:#fdba74;border-color:rgba(249,115,22,.45);font-size:10px;padding:0 5px">精度阻塞/超时</span>'
          : (isSkippedAcc
            ? '<span class="pill" title="精度校验已跳过，该性能结果尚未通过正确性验证" style="background:rgba(245,158,11,.15);color:#fbbf24;border-color:rgba(245,158,11,.35);font-size:10px;padding:0 5px">精度已跳过</span>'
            : (isInconclusiveAcc
              ? '<span class="pill" title="已记录精度检查事件但结果未定" style="background:rgba(245,158,11,.15);color:#fbbf24;border-color:rgba(245,158,11,.35);font-size:10px;padding:0 5px">精度未定</span>'
              : (isUnverifiedPerf
                ? '<span class="pill" title="已有性能记录但未关联独立 eval_accuracy 事件（测了未录入或尚未校验）" style="background:rgba(245,158,11,.15);color:#fbbf24;border-color:rgba(245,158,11,.35);font-size:10px;padding:0 5px">精度未录入</span>'
                : '')))));
    const compTxt = stats.compile_telemetry_status === 'uncollected'
      ? '编译 未采集'
      : `编译 ${stats.compile_count || 0} 次`;
    const stBadgeCls = (isDiagOnly && st === 'passed') ? 'st-diagnostic' : statusClass(st);
    const stBadgeTxt = (isDiagOnly && st === 'passed') ? 'passed (诊断)' : st;
    const ports = '<span class="node-port port-in-tb"></span><span class="node-port port-out-tb"></span><span class="node-port port-in-lr"></span><span class="node-port port-out-lr"></span>';
    return `<div class="node-card ${isSel ? 'selected' : ''} ${isBest ? 'best-node' : ''} ${isDim ? 'dimmed' : ''}"
      style="left:${x}px;top:${y}px" data-attempt-id="${esc(att.id)}">
      ${ports}
      <div class="node-head">
        <span class="node-id" style="flex-wrap:wrap">${isBest ? '★ ' : ''}${esc(att.id)} ${gTags} ${actorTag} ${promTag} ${selTag} ${diagTag} ${blkTag} ${accTag}</span>
        <span class="status-badge ${stBadgeCls}">${esc(stBadgeTxt)}</span>
      </div>
      <div class="node-title">${esc(displayTitle(att))}</div>
      <div class="metric-row">${metrics || emptyMetricTxt}</div>
      <div class="node-foot">
        <span>${compTxt} · 动作 ${stats.action_count || 0}</span>
        <span title="${hasTimeline ? '' : ((stats.wall_duration_s || 0) > 0 ? esc('未采集阶段计时，事件墙钟跨度约 ' + fmtDur(stats.wall_duration_s)) : '未采集阶段计时')}">${(att.usage && att.usage.total_tokens > 0) ? fmtTokens(att.usage.total_tokens) + ' tok · ' : ''}${hasTimeline ? fmtDur(measuredAttemptDur(att)) : '未计时'}</span>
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

