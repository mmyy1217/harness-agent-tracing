/* Unified Operator Harness Compound Strategy + Candidate Graph */

// The graph and the case matrix share these implementation edges. Reference-only
// links never establish adoption. Explicit case origins may name a sibling branch.
function candidateLineageEdges(oh) {
  const edges = (DAG.edges || []).filter(e => e.type === 'code_from' || e.type === 'absorbed');
  const parents = new Map();
  function index(e) {
    if (!parents.has(e.target)) parents.set(e.target, []);
    parents.get(e.target).push(e.source);
  }
  edges.forEach(index);
  function reaches(start, ancestor) {
    const stack = [start], seen = new Set();
    while (stack.length) {
      const cur = stack.pop();
      if (cur === ancestor) return true;
      if (seen.has(cur)) continue;
      seen.add(cur);
      for (const source of parents.get(cur) || []) stack.push(source);
    }
    return false;
  }
  for (const {id} of DAG.attempts || []) {
    const snapshot = oh.candidates?.[id]?.assignments;
    if (!snapshot) continue;
    const sources = new Set();
    for (const [key, row] of Object.entries(snapshot.cases || {})) {
      for (const source of row?.origins || snapshot.reviewed_origins?.[key] || []) sources.add(source);
    }
    for (const source of sources) {
      if (!Object.hasOwn(oh.candidates, source) || reaches(id, source) || reaches(source, id)) continue;
      const edge = {source, target:id, type:'absorbed', reason:'逐用例策略记录明确引用此候选'};
      edges.push(edge);
      index(edge);
    }
  }
  return edges;
}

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
  const candGroupEntries = new Map();
  const groupWinnerCands = new Set();
  for (const g of cmpGroups) {
    for (const c of (g.candidates || [])) {
      const arr = candGroupTags.get(c.candidate_id) || [];
      arr.push(g.group_id);
      candGroupTags.set(c.candidate_id, arr);
      const earr = candGroupEntries.get(c.candidate_id) || [];
      earr.push({ group: g, entry: c });
      candGroupEntries.set(c.candidate_id, earr);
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
  const allCodeEdges = candidateLineageEdges(oh);
  const codeEdges = allCodeEdges.filter(e => visById.has(e.source) && visById.has(e.target));
  const pivotEdges = (DAG.edges || []).filter(e => e.type === 'pivoted_from' && visById.has(e.source) && visById.has(e.target));
  const intraCodeEdgesByOwner = new Map();
  for (const e of codeEdges) {
    if (e.source === e.target) continue;
    const o1 = candOwnerNode.get(e.source);
    if (o1 && o1 === candOwnerNode.get(e.target)) {
      const arr = intraCodeEdgesByOwner.get(o1) || [];
      arr.push(e);
      intraCodeEdgesByOwner.set(o1, arr);
    }
  }
  const intraPivotEdgesByOwner = new Map();
  for (const e of pivotEdges) {
    if (e.source === e.target) continue;
    const o1 = candOwnerNode.get(e.source);
    if (o1 && o1 === candOwnerNode.get(e.target)) {
      const arr = intraPivotEdgesByOwner.get(o1) || [];
      arr.push(e);
      intraPivotEdgesByOwner.set(o1, arr);
    }
  }
  const codeParentsByCand = new Map();
  for (const e of allCodeEdges) {
    if (e.type !== 'code_from') continue;
    const arr = codeParentsByCand.get(e.target) || [];
    arr.push(e);
    codeParentsByCand.set(e.target, arr);
  }

  // Non-retrospective "ordinary parent" rule computed on the FULL unfiltered candidate sequence
  // (so actor filtering never turns an ordinary inheritance into a false cross-branch edge):
  // - Subsequent candidate in same strategy: immediately preceding candidate in that strategy.
  // - First candidate in strategy N: last candidate p in N.parent already registered BEFORE C.
  const allById = new Map(allAttempts.map(a => [a.id, a]));
  const fullCandsByNode = new Map();
  for (const n of nodes) {
    const fullList = (n.candidate_ids || []).filter(cid => allById.has(cid));
    fullCandsByNode.set(n.id, fullList);
  }
  const impliedParentByCand = new Map();
  for (const n of nodes) {
    const fullCands = fullCandsByNode.get(n.id) || [];
    const pFullCands = (!n.synthetic && n.parent && fullCandsByNode.has(n.parent))
      ? fullCandsByNode.get(n.parent)
      : null;
    for (let i = 0; i < fullCands.length; i++) {
      const cid = fullCands[i];
      if (i > 0) {
        impliedParentByCand.set(cid, fullCands[i - 1]);
      } else if (pFullCands && pFullCands.length && attRegIdx.has(cid)) {
        const curIdx = attRegIdx.get(cid);
        let bestPrior = null;
        let bestPriorIdx = -1;
        for (const pcid of pFullCands) {
          const pIdx = attRegIdx.get(pcid);
          if (pIdx != null && pIdx < curIdx && pIdx > bestPriorIdx) {
            bestPrior = pcid;
            bestPriorIdx = pIdx;
          }
        }
        impliedParentByCand.set(cid, bestPrior);
      } else {
        impliedParentByCand.set(cid, null);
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
    candGroupEntries,
    groupWinnerCands,
    protectedCands,
    codeEdges,
    pivotEdges,
    intraCodeEdgesByOwner,
    intraPivotEdgesByOwner,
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

function computeUnifiedFocus(model) {
  const oh = ohData();
  const selAtt = selectedAttemptId();
  const selStrat = selectedStrategyId();

  // Build O(V+E) visible code_from adjacency once for focus walks.
  const visParentsByTarget = new Map();
  const visChildrenBySource = new Map();
  for (const e of (model.codeEdges || [])) {
    const pArr = visParentsByTarget.get(e.target) || [];
    pArr.push(e);
    visParentsByTarget.set(e.target, pArr);
    const cArr = visChildrenBySource.get(e.source) || [];
    cArr.push(e);
    visChildrenBySource.set(e.source, cArr);
  }

  function traceStratAncestors(seedSet, stratsOut, stratEdgesOut) {
    const stack = [...seedSet];
    const seen = new Set();
    while (stack.length) {
      const nid = stack.pop();
      if (!nid || seen.has(nid)) continue;
      seen.add(nid);
      stratsOut.add(nid);
      const sn = model.nodeById.get(nid);
      if (sn && sn.parent && model.nodeById.has(sn.parent)) {
        stratEdgesOut.add(`strat:${sn.parent}->${nid}`);
        if (!seen.has(sn.parent)) stack.push(sn.parent);
      }
    }
  }

  // Priority 1: Selected Candidate `C*` (takes precedence over highlightBest — zero conflicting states).
  if (selAtt && model.candOwnerNode.has(selAtt)) {
    const cands = new Set([selAtt]);
    const ancestorCands = new Set();
    const childCands = new Set();
    const upstreamEdges = new Set();
    const downstreamEdges = new Set();
    const codeEdges = new Set();

    // All upstream code_from ancestors
    const up = [selAtt];
    const seenUp = new Set([selAtt]);
    while (up.length) {
      const cur = up.pop();
      for (const e of (visParentsByTarget.get(cur) || [])) {
        const k = `${e.type}:${e.source}->${e.target}`;
        upstreamEdges.add(k);
        codeEdges.add(k);
        cands.add(e.source);
        if (e.source !== selAtt) ancestorCands.add(e.source);
        if (!seenUp.has(e.source)) {
          seenUp.add(e.source);
          up.push(e.source);
        }
      }
    }

    // Direct 1-hop downstream code_from children
    for (const e of (visChildrenBySource.get(selAtt) || [])) {
      const k = `${e.type}:${e.source}->${e.target}`;
      downstreamEdges.add(k);
      codeEdges.add(k);
      cands.add(e.target);
      if (e.target !== selAtt) childCands.add(e.target);
    }

    // Explicit pivoted_from edges directly touching selAtt
    for (const e of (model.pivotEdges || [])) {
      if (e.target === selAtt) {
        const k = `pivoted_from:${e.source}->${e.target}`;
        upstreamEdges.add(k);
        codeEdges.add(k);
        cands.add(e.source);
        if (e.source !== selAtt) ancestorCands.add(e.source);
      } else if (e.source === selAtt) {
        const k = `pivoted_from:${e.source}->${e.target}`;
        downstreamEdges.add(k);
        codeEdges.add(k);
        cands.add(e.target);
        if (e.target !== selAtt) childCands.add(e.target);
      }
    }

    // Keep owning strategy frames un-dimmed so highlighted candidates are never dimmed by parent opacity,
    // and highlight the strategy ancestry of the selected candidate's owner.
    const strats = new Set();
    const stratEdges = new Set();
    for (const cid of cands) {
      const own = model.candOwnerNode.get(cid);
      if (own) strats.add(own);
    }
    const selOwner = model.candOwnerNode.get(selAtt);
    if (selOwner) traceStratAncestors(new Set([selOwner]), strats, stratEdges);

    return {
      mode: 'attempt',
      primaryCand: selAtt,
      primaryStrat: null,
      cands,
      ancestorCands,
      childCands,
      upstreamEdges,
      downstreamEdges,
      codeEdges,
      strats,
      stratEdges,
    };
  }

  // Priority 2: Selected Strategy `N*`
  if (selStrat && model.nodeById.has(selStrat)) {
    const strats = new Set();
    const stratEdges = new Set();
    traceStratAncestors(new Set([selStrat]), strats, stratEdges);

    const sn = model.nodeById.get(selStrat);
    const localIds = new Set((sn.candidates || []).map(c => c.id));
    const cands = new Set(localIds);
    const upstreamEdges = new Set();
    const downstreamEdges = new Set();
    const codeEdges = new Set();

    for (const e of (model.codeEdges || [])) {
      const srcIn = localIds.has(e.source);
      const dstIn = localIds.has(e.target);
      if (srcIn || dstIn) {
        const k = `${e.type}:${e.source}->${e.target}`;
        codeEdges.add(k);
        if (dstIn) upstreamEdges.add(k);
        else downstreamEdges.add(k);
        cands.add(e.source);
        cands.add(e.target);
        const o1 = model.candOwnerNode.get(e.source);
        const o2 = model.candOwnerNode.get(e.target);
        if (o1) strats.add(o1);
        if (o2) strats.add(o2);
      }
    }
    for (const e of (model.pivotEdges || [])) {
      if (localIds.has(e.source) || localIds.has(e.target)) {
        const k = `pivoted_from:${e.source}->${e.target}`;
        codeEdges.add(k);
        cands.add(e.source);
        cands.add(e.target);
        const o1 = model.candOwnerNode.get(e.source);
        const o2 = model.candOwnerNode.get(e.target);
        if (o1) strats.add(o1);
        if (o2) strats.add(o2);
      }
    }

    return {
      mode: 'strategy',
      primaryCand: null,
      primaryStrat: selStrat,
      cands,
      ancestorCands: new Set(),
      childCands: new Set(),
      upstreamEdges,
      downstreamEdges,
      codeEdges,
      strats,
      stratEdges,
    };
  }

  // Priority 3: Highlight Best Path (active only when no specific C* or N* is selected)
  if (!state.highlightBest) return null;
  const winCands = new Set();
  if (DAG.promoted_attempt_id) winCands.add(DAG.promoted_attempt_id);
  if (DAG.selected_attempt_id) winCands.add(DAG.selected_attempt_id);
  for (const w of model.groupWinnerCands) winCands.add(w);
  if (!model.hasCmpGroups && DAG.best_attempt_id) winCands.add(DAG.best_attempt_id);
  if (!winCands.size) return null;

  const cands = new Set(winCands);
  const upstreamEdges = new Set();
  const codeEdges = new Set();
  const cStack = [...winCands];
  const seenC = new Set(winCands);
  while (cStack.length) {
    const cur = cStack.pop();
    for (const e of (visParentsByTarget.get(cur) || [])) {
      const k = `${e.type}:${e.source}->${e.target}`;
      upstreamEdges.add(k);
      codeEdges.add(k);
      cands.add(e.source);
      if (!seenC.has(e.source)) {
        seenC.add(e.source);
        cStack.push(e.source);
      }
    }
  }

  const seedStrats = new Set();
  for (const cid of cands) {
    const owner = model.candOwnerNode.get(cid);
    if (owner) seedStrats.add(owner);
  }
  if (!seedStrats.size && oh && oh.project && oh.project.current_node) {
    seedStrats.add(oh.project.current_node);
  }
  const strats = new Set();
  const stratEdges = new Set();
  traceStratAncestors(seedStrats, strats, stratEdges);

  return {
    mode: 'best',
    primaryCand: null,
    primaryStrat: null,
    cands,
    ancestorCands: new Set(),
    childCands: new Set(),
    upstreamEdges,
    downstreamEdges: new Set(),
    codeEdges,
    strats,
    stratEdges,
  };
}

function computeUnifiedHighlight(model) {
  return computeUnifiedFocus(model);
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

  const candEntries = (model.candGroupEntries && model.candGroupEntries.get(att.id)) || [];
  const gTags = model.multiCmpGroups && candEntries.length === 1
    ? `<span class="pill" style="font-size:10px;padding:0 5px;color:var(--day-teal, #5eead4);border-color:rgba(20,184,166,.4)" title="所属评测组 ${esc(candEntries[0].group.group_id)}">${esc(candEntries[0].group.group_id)}</span>`
    : '';
  const promTag = isPromoted
    ? `<span class="pill" title="${esc((DAG.promoted_info && DAG.promoted_info.reason) || 'tree.best (promote-candidate)')}" style="background:rgba(139,92,246,.22);color:var(--day-purple, #c4b5fd);border-color:rgba(139,92,246,.5);font-size:10px;padding:0 5px">⬆ promoted</span>`
    : '';
  const selTag = isSelectedDelivery
    ? '<span class="pill" style="background:rgba(59,130,246,.22);color:var(--day-blue, #93c5fd);border-color:rgba(59,130,246,.5);font-size:10px;padding:0 5px">当前交付</span>'
    : '';
  const diagTag = isDiagOnly
    ? '<span class="pill" style="background:rgba(245,158,11,.16);color:var(--day-amber, #fde68a);border-color:rgba(245,158,11,.42);font-size:10px;padding:0 5px">仅诊断</span>'
    : '';
  const blkTag = hasBlocked
    ? '<span class="pill" style="background:rgba(249,115,22,.2);color:var(--day-orange, #fdba74);border-color:rgba(249,115,22,.45);font-size:10px;padding:0 5px">阻塞</span>'
    : '';

  // Show concrete per-group metrics directly instead of hiding behind cryptic multi-group jargon;
  // when a candidate spans >1 comparison group, keep each group on its own labeled line with contract reason.
  let metrics = '';
  if (candEntries.length > 1) {
    const diffReason = describeGroupDiffReason(candEntries.map(x => x.group));
    const shown = candEntries.slice(0, 2);
    const extraCnt = candEntries.length - shown.length;
    const rowsHtml = shown.map(({ group: g, entry: ce }, idx) => {
      const mName = formatGroupMetricName(g);
      const mVal = ce.aggregate_metric != null
        ? formatGroupMetricValue(g, ce.aggregate_metric)
        : (ce.performance_status || '不完整');
      const tip = `${g.group_id}: ${g.backend || '-'} / ${g.metric || '-'} / ${g.statistic || '-'} / ${(g.cases || []).length} 用例 — ${diffReason}`;
      return `<div class="cand-group-row${idx > 0 ? ' secondary' : ''}" title="${esc(tip)}">
        <span class="cand-group-left"><span class="gm-id">${esc(g.group_id)}</span><span class="gm-name">${esc(mName)}</span></span>
        <span class="gm-val">${esc(mVal)}</span>
      </div>`;
    }).join('');
    const extraHtml = extraCnt > 0
      ? `<div class="cand-group-row secondary"><span class="gm-name">另 ${extraCnt} 组评测</span><span style="font-size:10px;color:var(--muted)">点击查看全部</span></div>`
      : '';
    metrics = `<div class="cand-group-metrics">${rowsHtml}${extraHtml}<div class="cand-group-note" title="${esc(diffReason)}">分属 ${candEntries.length} 组评测（不可互比）</div></div>`;
  } else if (candEntries.length === 1 && candEntries[0].entry.aggregate_metric != null) {
    const g = candEntries[0].group;
    const ce = candEntries[0].entry;
    const tip = `${g.group_id}: ${g.backend || '-'} / ${g.metric || '-'} / ${g.statistic || '-'} / ${(g.cases || []).length} 用例`;
    metrics = `<span class="metric-chip" title="${esc(tip)}">${esc(formatGroupMetricName(g))}: ${esc(formatGroupMetricValue(g, ce.aggregate_metric))}</span>`;
  } else {
    metrics = Object.entries(att.metrics || {}).slice(0, 2)
      .map(([k, v]) => `<span class="metric-chip">${esc(k)}: ${esc(fmtVal(v))}</span>`).join('');
  }
  const emptyMetricTxt = vs.perf_state === 'failed'
    ? '<span style="font-size:10.5px;color:var(--day-red, #fca5a5)">测速失败</span>'
    : (vs.perf_state === 'skipped_after_failure'
      ? '<span style="font-size:10.5px;color:var(--day-red, #fca5a5)">前置失败·跳过测速</span>'
      : (vs.perf_state === 'blocked'
        ? '<span style="font-size:10.5px;color:var(--day-orange, #fdba74)">复测阻塞</span>'
        : '<span style="font-size:10.5px;color:var(--muted)">暂无正式测速结果</span>'));

  const codeParents = model.codeParentsByCand.get(att.id) || [];
  const impliedParent = model.impliedParentByCand.get(att.id);
  const myOwner = model.candOwnerNode.get(att.id);
  const myNode = myOwner ? model.nodeById.get(myOwner) : null;
  let parentPill = '';
  if (!codeParents.length) {
    parentPill = '<span class="cand-parent-pill root" title="无父候选代码继承（初始/基线版本）">首版</span>';
  } else {
    const nonTrivial = codeParents.filter(e => e.source !== impliedParent);
    if (nonTrivial.length) {
      const pTxt = nonTrivial.map(e => e.source).join(', ');
      const anyCross = nonTrivial.some(e => {
        const sOwn = model.candOwnerNode.get(e.source);
        return sOwn && myOwner && sOwn !== myOwner && sOwn !== (myNode && myNode.parent);
      });
      const tip = anyCross
        ? `跨策略分支代码继承自 ${pTxt} (code_from)`
        : `代码继承自 ${pTxt} (code_from)`;
      parentPill = `<span class="cand-parent-pill" title="${esc(tip)}">↳ 改自 ${esc(pTxt)}</span>`;
    }
  }

  const diffTxt = (cc.files && cc.files.length)
    ? `<span style="font-family:monospace">+${cc.total_added || 0}/-${cc.total_removed || 0}</span>`
    : '';
  const hasTl = (att.timeline || []).length > 0;
  const durTxt = hasTl ? fmtDur(measuredAttemptDur(att)) : '';
  const footLeft = [diffTxt, durTxt].filter(Boolean).join(' · ') || `动作 ${stats.action_count || 0}`;

  const accuracyPassed = candEntries.length > 0 && candEntries.every(({ entry }) => entry.accuracy_status === 'passed');
  const stBadgeCls = (isDiagOnly && st === 'passed') ? 'st-diagnostic' : statusClass(st);
  const stBadgeTxt = (isDiagOnly && st === 'passed') ? 'passed(诊断)' : harnessCandidateStatus(st);
  const oh = ohData() || {};
  const candidate = (oh.candidates || {})[att.id] || {};
  const batches = candidate.unaccepted_measurements || [];
  const latest = batches[batches.length - 1];
  const row = latest?.rows?.[0];
  const observation = row ? [row.case, row.variant, row.value, row.unit].join(' ') : latest?.run_id;
  const summary = candidate.description || candidate.mechanism_id || '';
  const delivered = (oh.deliveries || []).some(d => d.candidate_id === att.id);
  const isAncestor = Boolean(hl && hl.ancestorCands && hl.ancestorCands.has(att.id));
  const isChild = Boolean(hl && hl.childCands && hl.childCands.has(att.id));
  const subCls = [
    'cand-subcard',
    isSel ? 'selected' : '',
    !isSel && isAncestor ? 'focus-ancestor' : '',
    !isSel && !isAncestor && isChild ? 'focus-child' : '',
    isPromoted ? 'promoted-cand' : (isBest ? 'best-cand' : ''),
    isDim ? 'dimmed' : '',
  ].filter(Boolean).join(' ');

  return `<div class="${subCls}" data-attempt-id="${esc(att.id)}">
    <div class="cand-sub-head">
      <span class="cand-sub-id">${isBest ? '★ ' : ''}${esc(att.id)} ${gTags}${promTag}${selTag}${delivered ? ' · 已交付' : ''}${diagTag}${blkTag}</span>
      <span class="status-badge ${stBadgeCls}">${accuracyPassed && st === 'regressed' ? '精度通过 · ' : ''}${esc(stBadgeTxt)}</span>
    </div>
    ${summary ? `<div class="cand-summary" title="${esc(summary)}">${esc(summary.split('\n')[0])}</div>` : ''}
    <div class="cand-sub-metrics">${metrics || emptyMetricTxt}</div>
    ${st === "missing_run" ? `<div class="item-meta">${esc(candidate.producer_run)} 未登记</div>` : ""}
    ${latest ? `<div class="item-meta">未验收测量 · ${esc(observation)}</div>` : ""}
    <div class="cand-sub-foot"><span>${footLeft}</span>${parentPill}</div>
  </div>`;
}

function computeIntraTrackPlan(sn, model) {
  const cands = sn.candidates || [];
  if (cands.length < 2) return { trackCount: 0, edgeTrack: new Map(), sourceGroups: [] };
  const idxMap = new Map(cands.map((c, i) => [c.id, i]));
  const codeBySrc = new Map();
  const pivotItems = [];

  const localCode = (model.intraCodeEdgesByOwner && model.intraCodeEdgesByOwner.get(sn.id)) || [];
  for (const e of localCode) {
    if (!idxMap.has(e.source) || !idxMap.has(e.target)) continue;
    const arr = codeBySrc.get(e.source) || [];
    arr.push(e);
    codeBySrc.set(e.source, arr);
  }
  const localPivot = (model.intraPivotEdgesByOwner && model.intraPivotEdgesByOwner.get(sn.id)) || [];
  for (const e of localPivot) {
    if (!idxMap.has(e.source) || !idxMap.has(e.target)) continue;
    pivotItems.push(e);
  }

  const groups = [];
  for (const [src, edges] of codeBySrc.entries()) {
    const idxs = [idxMap.get(src), ...edges.map(e => idxMap.get(e.target))];
    groups.push({
      key: `code:${src}`,
      source: src,
      kind: 'code',
      edges,
      lo: Math.min(...idxs),
      hi: Math.max(...idxs),
    });
  }
  for (const e of pivotItems) {
    const sIdx = idxMap.get(e.source);
    const tIdx = idxMap.get(e.target);
    groups.push({
      key: `pivot:${e.source}->${e.target}`,
      source: e.source,
      kind: 'pivot',
      edges: [e],
      lo: Math.min(sIdx, tIdx),
      hi: Math.max(sIdx, tIdx),
    });
  }

  // Left-Edge interval packing: shorter spans stay closer to sub-cards; strictly disjoint intervals share tracks.
  groups.sort((a, b) => (a.hi - a.lo) - (b.hi - b.lo) || a.lo - b.lo);
  const trackIntervals = [];
  const edgeTrack = new Map();
  for (const g of groups) {
    let assigned = -1;
    for (let t = 0; t < trackIntervals.length; t++) {
      const overlaps = trackIntervals[t].some(iv => !(g.hi < iv.lo || g.lo > iv.hi));
      if (!overlaps) {
        assigned = t;
        break;
      }
    }
    if (assigned < 0) {
      assigned = trackIntervals.length;
      trackIntervals.push([]);
    }
    trackIntervals[assigned].push({ lo: g.lo, hi: g.hi });
    g.trackIdx = assigned;
    for (const e of g.edges) {
      edgeTrack.set(`${e.type}:${e.source}->${e.target}`, assigned);
    }
  }
  return { trackCount: trackIntervals.length, edgeTrack, sourceGroups: groups };
}

function renderUnifiedHarnessDag() {
  const nodesLayer = document.getElementById('nodes-layer');
  const edgesSvg = document.getElementById('edges-layer');
  const candEdgesSvg = document.getElementById('cand-edges-layer');
  const stageEl = document.getElementById('canvas-stage');
  const oh = ohData();
  if (!oh) return;

  const model = buildUnifiedStrategyModel(oh);
  const toggle = document.getElementById('fold-leaves');
  if (toggle) {
    toggle.hidden = true;
  }

  const visibleNodes = model.nodes;
  const viewport = document.getElementById('dag-viewport');
  const empty = document.getElementById('harness-empty');
  empty.hidden = visibleNodes.length > 0;
  viewport.classList.toggle('without-nodes', !visibleNodes.length);
  if (!visibleNodes.length) {
    const health = DAG.preview_health || {};
    const issue = health.state && !['awaiting_first_sync', 'updating', 'current'].includes(health.state);
    empty.textContent = issue ? previewHealthLabel(health) + ' · ' + (health.error || health.report || '请检查项目绑定') : '等待首个优化节点';
    nodesLayer.replaceChildren();
    if (edgesSvg) edgesSvg.innerHTML = '';
    if (candEdgesSvg) candEdgesSvg.innerHTML = '';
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

  // Default: all strategy candidates are fully expanded (user can manually collapse huge >8-candidate strategies).
  const foldedCandToStrategy = new Map();
  const intraTrackPlans = new Map();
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
      ? '<span class="pill" style="background:rgba(20,184,166,.22);color:var(--day-teal, #5eead4);border-color:rgba(20,184,166,.5);font-size:10px;padding:0 5px">当前策略</span>'
      : '';
    const warnTag = hasWarn
      ? '<span class="pill" style="background:rgba(245,158,11,.18);color:var(--day-amber, #fbbf24);border-color:rgba(245,158,11,.45);font-size:10px;padding:0 5px">⚠</span>'
      : '';
    const mechTag = sn.mechanism_id
      ? `<span class="metric-chip" style="color:var(--day-teal, #5eead4);border-color:rgba(20,184,166,.35)">${esc(sn.mechanism_id)}</span>`
      : '';

    const cands = sn.candidates || [];
    const isManualFold = Boolean(cands.length > 8 && state.collapsedStrategies && state.collapsedStrategies[sn.id]);
    const intraPlan = isManualFold ? { trackCount: 0, edgeTrack: new Map(), sourceGroups: [] } : computeIntraTrackPlan(sn, model);
    intraTrackPlans.set(sn.id, intraPlan);
    const gutterPad = intraPlan.trackCount > 0 ? (14 + Math.min(3, intraPlan.trackCount) * 12) : 0;

    let candsHtml = '';
    if (!cands.length) {
      const emptyTxt = sn.status === 'closed'
        ? '已证伪/关闭 · 无落地候选'
        : (sn.status === 'parked' ? '已停放 · 暂无候选' : '尚无落地候选');
      candsHtml = `<div class="compound-empty">${emptyTxt}</div>`;
    } else if (isManualFold) {
      const keepIdx = new Set([0, cands.length - 1]);
      cands.forEach((c, idx) => {
        if (model.protectedCands.has(c.id)) keepIdx.add(idx);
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
      if (cands.length > 8) {
        candsHtml += `<button type="button" class="cand-fold-btn" data-expand-strategy="${esc(sn.id)}">收起多余候选 (${cands.length})</button>`;
      }
    }

    const nodeRuns = tlRunsByNode.get(sn.id) || [];
    const runCount = nodeRuns.length || (sn.standalone_run_ids || []).length;
    const closedRuns = nodeRuns.filter(r => r.lifecycle_status === 'closed').length;
    const openRuns = nodeRuns.filter(r => r.lifecycle_status === 'in_flight').length;
    const runMeta = `Run ${runCount}${closedRuns ? ` (${closedRuns}关)` : ''}${openRuns ? ` (${openRuns} 未收尾)` : ''}`;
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
    const gutterStyle = gutterPad > 0 ? ` style="padding-left:${gutterPad}px"` : '';
    return `<div class="${cardCls}" style="left:${x}px;top:${y}px" ${stratAttr} data-compound-id="${esc(sn.id)}">
      <div class="node-head">
        <span class="node-id" style="color:var(--day-teal, #5eead4)">${esc(idLabel)} ${esc(sn.optimization_category || '')} ${curTag}${warnTag}</span>
        <span class="status-badge ${statusClass(sn.status || 'open')}">${esc(sn.status || 'open')}</span>
      </div>
      <div class="node-title" title="${esc(sn.hypothesis || idLabel)}">${esc(sn.title || sn.hypothesis || idLabel)}</div>
      ${mechTag ? `<div class="metric-row" style="margin-bottom:5px">${mechTag}</div>` : ''}
      ${sn.scope ? `<div class="compound-scope" title="${esc(sn.scope)}">范围: ${esc(sn.scope)}</div>` : ''}
      <div class="compound-cands"${gutterStyle}>${candsHtml}</div>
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
  const layerBands = [];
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
    layerBands.push({ lk, top: cursorY, bottom: cursorY + rowMaxH });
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
    intraTrackPlans,
    layerBands,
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

function estimatePillWidth(text) {
  let est = 16;
  for (const ch of String(text || '')) {
    est += ch.charCodeAt(0) > 127 ? 11 : 6.4;
  }
  return Math.min(184, Math.max(76, Math.round(est)));
}

function renderUnifiedSvgEdges() {
  const ctx = state.unifiedRenderCtx;
  const edgesSvg = document.getElementById('edges-layer');
  const candSvg = document.getElementById('cand-edges-layer') || edgesSvg;
  if (!ctx || !edgesSvg) return;
  const {
    model,
    stratEdges,
    hl,
    pos,
    subPos,
    foldPos,
    foldedCandToStrategy,
    intraTrackPlans,
    layerBands,
    minX,
    minY,
    boundMaxX,
    boundMaxY,
    maxX,
    maxY,
  } = ctx;

  // Dual-layer SVG:
  // - `#edges-layer` (z-index: 1, BEHIND cards): teal N* -> N* strategy tree branches.
  // - `#cand-edges-layer` (z-index: 5, IN FRONT of cards): C* -> C* code_from & pivoted_from PCB orthogonal traces
  //   with source dots and target arrowheads directly attached to candidate sub-card borders.
  const stratDefs = `<defs>
    <marker id="arr-teal" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto">
      <path d="M 0 1.2 L 9 5 L 0 8.8 z" fill="#14b8a6"/>
    </marker>
  </defs>`;
  const candDefs = `<defs>
    <marker id="arr-absorbed" viewBox="0 0 10 10" refX="8.8" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="var(--day-green, #34d399)"/></marker>
    <marker id="arr-code" viewBox="0 0 10 10" refX="8.8" refY="5" markerWidth="7.5" markerHeight="7.5" orient="auto">
      <path d="M 0 1.0 L 9.2 5 L 0 9.0 z" fill="#3b82f6"/>
    </marker>
    <marker id="arr-code-soft" viewBox="0 0 10 10" refX="8.8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">
      <path d="M 0 1.2 L 9.0 5 L 0 8.8 z" fill="var(--day-blue, #60a5fa)"/>
    </marker>
    <marker id="arr-code-active" viewBox="0 0 10 10" refX="8.8" refY="5" markerWidth="8.5" markerHeight="8.5" orient="auto">
      <path d="M 0 1.0 L 9.2 5 L 0 9.0 z" fill="var(--day-blue, #60a5fa)"/>
    </marker>
    <marker id="arr-code-child" viewBox="0 0 10 10" refX="8.8" refY="5" markerWidth="7.8" markerHeight="7.8" orient="auto">
      <path d="M 0 1.0 L 9.2 5 L 0 9.0 z" fill="#38bdf8"/>
    </marker>
    <marker id="arr-pivot" viewBox="0 0 10 10" refX="8.8" refY="5" markerWidth="7.5" markerHeight="7.5" orient="auto">
      <path d="M 0 1.0 L 9.2 5 L 0 9.0 z" fill="#ef4444"/>
    </marker>
  </defs>`;

  // Pre-seed vertical/horizontal segment registries with teal strategy edges so blue PCB traces never overlap them.
  const vTracks = [];
  const hTracks = [];
  let stratSvgHtml = stratDefs;

  for (const e of stratEdges) {
    const p1 = pos[e.source], p2 = pos[e.target];
    if (!p1 || !p2) continue;
    const x1 = p1.x + p1.w / 2;
    const y1 = p1.y + p1.h;
    const x2 = p2.x + p2.w / 2;
    const y2 = p2.y;
    const busY = y1 + Math.min(TREE_V_GAP * 0.42, (y2 - y1) * 0.42);
    const d = roundedOrthogonalPath([[x1, y1], [x1, busY], [x2, busY], [x2, y2]], 9);
    const stratKey = `strat:${e.source}->${e.target}`;
    const inStratFocus = Boolean(hl && (hl.stratEdges ? hl.stratEdges.has(stratKey) : (hl.strats.has(e.source) && hl.strats.has(e.target))));
    const dimmed = Boolean(hl && !inStratFocus);
    const stratSw = dimmed ? 1.5 : (hl && hl.mode === 'strategy' && inStratFocus ? 2.5 : 2.0);
    const stratOp = dimmed ? 0.14 : (hl && inStratFocus ? 0.94 : 0.84);
    const tipHead = esc(`${e.source} → ${e.target} · 策略分支${e.label ? ' (' + e.label + ')' : ''}`);
    const tipBody = esc(e.reason || '');
    stratSvgHtml += `<g class="edge-group" opacity="${stratOp}">
      <path class="edge-hit" d="${d}" fill="none" stroke="transparent" stroke-width="14" data-tip-head="${tipHead}" data-tip-body="${tipBody}"></path>
      <path class="edge-line" d="${d}" stroke="#14b8a6" stroke-width="${stratSw}" fill="none" marker-end="url(#arr-teal)"/>
    </g>`;
    vTracks.push({ x: x1, yLo: Math.min(y1, busY), yHi: Math.max(y1, busY), kind: 'teal' });
    vTracks.push({ x: x2, yLo: Math.min(busY, y2), yHi: Math.max(busY, y2), kind: 'teal' });
    if (Math.abs(x2 - x1) > 1) {
      hTracks.push({ y: busY, xLo: Math.min(x1, x2), xHi: Math.max(x1, x2), kind: 'teal' });
    }
  }

  // Geometry helpers for collision-free PCB orthogonal routing
  const cards = Object.entries(pos).map(([id, p]) => ({
    id, x1: p.x, y1: p.y, x2: p.x + p.w, y2: p.y + p.h,
  }));
  const hGaps = [];
  const bands = Array.isArray(layerBands) ? layerBands : [];
  for (let i = 0; i < bands.length - 1; i++) {
    const yMin = bands[i].bottom + 12;
    const yMax = bands[i + 1].top - 12;
    if (yMax > yMin + 4) hGaps.push({ yMin, yMax, mid: (yMin + yMax) / 2 });
  }

  function vClear(x, yLo, yHi, padX = 12, padY = 6) {
    const lo = Math.min(yLo, yHi) - padY;
    const hi = Math.max(yLo, yHi) + padY;
    for (const c of cards) {
      if (x >= c.x1 - padX && x <= c.x2 + padX && c.y2 >= lo && c.y1 <= hi) return false;
    }
    return true;
  }

  function hClear(y, xLo, xHi, ignoreIds, padY = 8, padX = 6) {
    const lo = Math.min(xLo, xHi) - padX;
    const hi = Math.max(xLo, xHi) + padX;
    for (const c of cards) {
      if (ignoreIds && ignoreIds.has(c.id)) continue;
      if (y >= c.y1 - padY && y <= c.y2 + padY && c.x2 >= lo && c.x1 <= hi) return false;
    }
    return true;
  }

  function vFree(x, yLo, yHi, minGap = 13) {
    const lo = Math.min(yLo, yHi) - 8;
    const hi = Math.max(yLo, yHi) + 8;
    for (const t of vTracks) {
      if (Math.abs(t.x - x) < minGap && t.yHi >= lo && t.yLo <= hi) return false;
    }
    return true;
  }

  function hFree(y, xLo, xHi, minGap = 11) {
    const lo = Math.min(xLo, xHi) - 8;
    const hi = Math.max(xLo, xHi) + 8;
    for (const t of hTracks) {
      if (Math.abs(t.y - y) < minGap && t.xHi >= lo && t.xLo <= hi) return false;
    }
    return true;
  }

  const placedPills = [];
  function boxClearOfCards(cx, cy, bw, bh, pad = 6) {
    const x1 = cx - bw / 2 - pad, x2 = cx + bw / 2 + pad;
    const y1 = cy - bh / 2 - pad, y2 = cy + bh / 2 + pad;
    for (const c of cards) {
      if (x2 >= c.x1 && x1 <= c.x2 && y2 >= c.y1 && y1 <= c.y2) return false;
    }
    return true;
  }

  function boxClearOfPills(cx, cy, bw, bh, pad = 4) {
    for (const b of placedPills) {
      if (Math.abs(b.x - cx) < (b.w + bw) / 2 + pad && Math.abs(b.y - cy) < (b.h + bh) / 2 + pad) {
        return false;
      }
    }
    return true;
  }

  function findCleanPillOnPoints(pts, bw, bh) {
    // Score straight exterior segments (skipping tiny port stubs) and find first card-free & pill-free spot.
    const segs = [];
    for (let i = 0; i < pts.length - 1; i++) {
      const a = pts[i], b = pts[i + 1];
      const len = Math.hypot(b[0] - a[0], b[1] - a[1]);
      if (len >= 26) segs.push({ a, b, len, isVert: Math.abs(a[0] - b[0]) < 0.5 });
    }
    segs.sort((s1, s2) => s2.len - s1.len);
    const fracs = [0.5, 0.36, 0.64, 0.24, 0.76, 0.16, 0.84];
    for (const sg of segs) {
      for (const f of fracs) {
        const px = sg.a[0] + (sg.b[0] - sg.a[0]) * f;
        const py = sg.a[1] + (sg.b[1] - sg.a[1]) * f;
        if (boxClearOfCards(px, py, bw, bh, 6) && boxClearOfPills(px, py, bw, bh, 4)) {
          return { x: px, y: py, clear: true };
        }
      }
    }
    // Fallback: try nudging vertically on the longest segment
    if (segs.length) {
      const sg = segs[0];
      const mx = (sg.a[0] + sg.b[0]) / 2;
      const my = (sg.a[1] + sg.b[1]) / 2;
      for (let step = 1; step <= 8; step++) {
        const dy = (step % 2 === 1 ? 1 : -1) * Math.ceil(step / 2) * (bh + 5);
        if (boxClearOfCards(mx, my + dy, bw, bh, 5) && boxClearOfPills(mx, my + dy, bw, bh, 4)) {
          return { x: mx, y: my + dy, clear: true };
        }
      }
      return { x: mx, y: my, clear: false };
    }
    return null;
  }

  function resolveCandAnchor(cid) {
    if (subPos[cid]) return { rect: subPos[cid], folded: false, owner: model.candOwnerNode.get(cid) };
    const foldStrat = foldedCandToStrategy.get(cid);
    if (foldStrat && foldPos[foldStrat]) {
      return { rect: foldPos[foldStrat], folded: true, owner: foldStrat };
    }
    return null;
  }

  function isCrossBranchEdge(e) {
    const srcOwner = model.candOwnerNode.get(e.source);
    const dstOwner = model.candOwnerNode.get(e.target);
    if (!srcOwner || !dstOwner || srcOwner === dstOwner) return false;
    const dstNode = model.nodeById.get(dstOwner);
    return srcOwner !== (dstNode && dstNode.parent);
  }

  // Always draw ALL visible candidate edges (`code_from` + explicit `pivoted_from`).
  // Focus state (`hl`) drives styling ONLY — never geometry — so clicking cards never shifts routes.
  const drawableEdges = [];
  for (const e of (model.codeEdges || [])) {
    const isCrossBranch = isCrossBranchEdge(e) || e.type === 'absorbed';
    const edgeKey = `${e.type}:${e.source}->${e.target}`;
    const srcA = resolveCandAnchor(e.source);
    const dstA = resolveCandAnchor(e.target);
    if (!srcA || !dstA) continue;
    if (srcA.folded && dstA.folded && srcA.owner === dstA.owner) continue;
    drawableEdges.push({
      edge: e,
      edgeKey,
      isPivot: false,
      isCrossBranch,
      intra: srcA.owner === dstA.owner && !srcA.folded && !dstA.folded,
      srcA,
      dstA,
    });
  }
  for (const e of (model.pivotEdges || [])) {
    const edgeKey = `pivoted_from:${e.source}->${e.target}`;
    const srcA = resolveCandAnchor(e.source);
    const dstA = resolveCandAnchor(e.target);
    if (!srcA || !dstA) continue;
    if (srcA.folded && dstA.folded && srcA.owner === dstA.owner) continue;
    drawableEdges.push({
      edge: e,
      edgeKey,
      isPivot: true,
      isCrossBranch: true,
      intra: srcA.owner === dstA.owner && !srcA.folded && !dstA.folded,
      srcA,
      dstA,
    });
  }

  const gMinX = isFinite(minX) ? minX : 0;
  const gMaxX = isFinite(boundMaxX) ? boundMaxX : maxX;
  let routeMinX = gMinX;
  let routeMaxX = gMaxX;
  let routeMinY = isFinite(minY) ? minY : 0;
  let routeMaxY = isFinite(boundMaxY) ? boundMaxY : maxY;

  const routedItems = [];

  // 1) Route intra-strategy edges inside the dedicated left Git-tree gutter (tracks 0..2),
  //    and route any dense overflow tracks (>= 3) cleanly outside the card's left edge without clamping.
  const intraOverflowTrackX = new Map();
  for (const item of drawableEdges.filter(x => x.intra)) {
    const { edge: e, srcA, dstA } = item;
    const plan = intraTrackPlans && intraTrackPlans.get(srcA.owner);
    const trackIdx = (plan && plan.edgeTrack.has(item.edgeKey)) ? plan.edgeTrack.get(item.edgeKey) : 0;
    const r1 = srcA.rect, r2 = dstA.rect;
    const y1 = r1.y + r1.h / 2;
    const y2 = r2.y + r2.h / 2;
    const cardP = pos[srcA.owner];
    let trackX;
    if (trackIdx < 3) {
      trackX = r1.x - 11 - trackIdx * 12;
    } else {
      const overflowKey = `${srcA.owner}:${trackIdx}`;
      if (intraOverflowTrackX.has(overflowKey)) {
        trackX = intraOverflowTrackX.get(overflowKey);
      } else {
        const baseOut = (cardP ? cardP.x : r1.x) - 18;
        let chosen = baseOut - (trackIdx - 3) * 14;
        for (let k = 0; k < 24; k++) {
          const candX = baseOut - k * 14;
          if (vClear(candX, y1, y2, 12, 6) && vFree(candX, y1, y2, 13)) {
            chosen = candX;
            break;
          }
        }
        intraOverflowTrackX.set(overflowKey, chosen);
        trackX = chosen;
      }
      vTracks.push({ x: trackX, yLo: Math.min(y1, y2), yHi: Math.max(y1, y2), kind: 'cand' });
    }
    routedItems.push({
      ...item,
      exitSide: 'left',
      enterSide: 'left',
      sharedOutKey: item.isPivot ? null : `intra:${srcA.owner}:${e.source}`,
      pts: [[r1.x, y1], [trackX, y1], [trackX, y2], [r2.x, y2]],
      pillText: item.isPivot ? '转向 · pivoted_from' : '',
      needLabel: item.isPivot,
      trackX,
    });
  }

  // 2) Route cross-strategy edges using global PCB orthogonal channel router (short/normal inner first,
  //    then true cross-branch/labeled outer with guaranteed room for pills).
  const crossEdges = drawableEdges.filter(x => !x.intra);
  crossEdges.sort((a, b) => {
    const aLbl = (a.isCrossBranch || a.isPivot) ? 1 : 0;
    const bLbl = (b.isCrossBranch || b.isPivot) ? 1 : 0;
    if (aLbl !== bLbl) return aLbl - bLbl;
    const aDist = Math.abs(a.dstA.rect.y - a.srcA.rect.y) + Math.abs(a.dstA.rect.x - a.srcA.rect.x);
    const bDist = Math.abs(b.dstA.rect.y - b.srcA.rect.y) + Math.abs(b.dstA.rect.x - b.srcA.rect.x);
    return aDist - bDist;
  });

  function evaluateCrossRoute(item) {
    const { srcA, dstA } = item;
    const r1 = srcA.rect, r2 = dstA.rect;
    const p1 = pos[srcA.owner] || r1;
    const p2 = pos[dstA.owner] || r2;
    const y1 = r1.y + r1.h / 2;
    const y2 = r2.y + r2.h / 2;
    const needLabel = item.isPivot || item.isCrossBranch;
    const pillText = item.edge.type === 'absorbed' ? '吸收优化' : item.isPivot ? '转向 · pivoted_from' : (needLabel ? '代码继承 · code_from' : '');
    const pillW = pillText ? estimatePillWidth(pillText) : 0;
    const pillH = 20;
    const ignSrc = new Set([srcA.owner]);
    const ignDst = new Set([dstA.owner]);
    const candidates = [];

    function pushCandidate(exitSide, enterSide, pts, segsV, segsH, extraBias) {
      let manhattan = 0;
      for (let i = 0; i < pts.length - 1; i++) {
        manhattan += Math.abs(pts[i + 1][0] - pts[i][0]) + Math.abs(pts[i + 1][1] - pts[i][1]);
      }
      const turns = Math.max(0, pts.length - 2);
      let labelPenalty = 0;
      if (pillText) {
        const pillSpot = findCleanPillOnPoints(pts, pillW, pillH);
        if (!pillSpot || !pillSpot.clear) labelPenalty = 480;
      }
      const cost = manhattan + turns * 26 + (extraBias || 0) + labelPenalty;
      candidates.push({ exitSide, enterSide, pts, segsV, segsH, cost, pillText, needLabel });
    }

    // Helper to test a 3-segment Z/C orthogonal route through vertical track `vx`
    function tryThreeSeg(exitSide, enterSide, vx, extraBias) {
      const sx = exitSide === 'right' ? r1.x + r1.w : r1.x;
      const ex = enterSide === 'right' ? r2.x + r2.w : r2.x;
      const srcBorder = exitSide === 'right' ? p1.x + p1.w : p1.x;
      const dstBorder = enterSide === 'right' ? p2.x + p2.w : p2.x;
      // Ensure stub goes strictly outward from its card border
      if (exitSide === 'right' && vx < srcBorder + 12) return false;
      if (exitSide === 'left' && vx > srcBorder - 12) return false;
      if (enterSide === 'right' && vx < dstBorder + 12) return false;
      if (enterSide === 'left' && vx > dstBorder - 12) return false;

      if (!vClear(vx, y1, y2, 12, 6)) return false;
      if (!vFree(vx, y1, y2, 13)) return false;
      if (!hClear(y1, srcBorder, vx, ignSrc, 8, 4)) return false;
      if (!hClear(y2, dstBorder, vx, ignDst, 8, 4)) return false;
      if (!hFree(y1, srcBorder, vx, 10)) return false;
      if (!hFree(y2, dstBorder, vx, 10)) return false;

      const pts = [[sx, y1], [vx, y1], [vx, y2], [ex, y2]];
      pushCandidate(
        exitSide,
        enterSide,
        pts,
        [{ x: vx, yLo: Math.min(y1, y2), yHi: Math.max(y1, y2) }],
        [
          { y: y1, xLo: Math.min(srcBorder, vx), xHi: Math.max(srcBorder, vx) },
          { y: y2, xLo: Math.min(dstBorder, vx), xHi: Math.max(dstBorder, vx) },
        ],
        extraBias
      );
      return true;
    }

    // Type 1a: direct inter-column channel (right -> left)
    if (p2.x >= p1.x + p1.w + 28) {
      const midX = (p1.x + p1.w + p2.x) / 2;
      for (let k = 0; k < 9; k++) {
        const dx = k === 0 ? 0 : (k % 2 === 1 ? 1 : -1) * Math.ceil(k / 2) * 14;
        if (tryThreeSeg('right', 'left', midX + dx, 0)) break;
      }
    }
    // Type 1b: direct inter-column channel (left -> right)
    if (p1.x >= p2.x + p2.w + 28) {
      const midX = (p2.x + p2.w + p1.x) / 2;
      for (let k = 0; k < 9; k++) {
        const dx = k === 0 ? 0 : (k % 2 === 1 ? 1 : -1) * Math.ceil(k / 2) * 14;
        if (tryThreeSeg('left', 'right', midX + dx, 0)) break;
      }
    }
    // Type 1c: local right-side PCB gutter (right -> right)
    const baseRight = Math.max(p1.x + p1.w, p2.x + p2.w) + 22;
    let foundRight = 0;
    for (let k = 0; k < 18 && foundRight < 2; k++) {
      if (tryThreeSeg('right', 'right', baseRight + k * 14, 18)) foundRight++;
    }
    // Type 1d: local left-side PCB gutter (left -> left)
    const baseLeft = Math.min(p1.x, p2.x) - 22;
    let foundLeft = 0;
    for (let k = 0; k < 18 && foundLeft < 2; k++) {
      if (tryThreeSeg('left', 'left', baseLeft - k * 14, 18)) foundLeft++;
    }

    // Type 2: 5-segment dogleg through an inter-layer horizontal gap (handles diagonal cross-layer routing cleanly!)
    if (hGaps.length && Math.abs(p1.y - p2.y) > 20) {
      // Pick gap immediately adjacent to destination layer on the side facing source
      const targetGap = y2 > y1
        ? [...hGaps].reverse().find(g => g.mid < p2.y && g.mid > p1.y + p1.h - 4)
        : hGaps.find(g => g.mid > p2.y + p2.h && g.mid < p1.y + 4);
      if (targetGap) {
        const exitSide = (p2.x + p2.w / 2 >= p1.x + p1.w / 2) ? 'right' : 'left';
        const enterSide = exitSide === 'right' ? 'left' : 'right';
        const sx = exitSide === 'right' ? r1.x + r1.w : r1.x;
        const ex = enterSide === 'right' ? r2.x + r2.w : r2.x;
        const srcBorder = exitSide === 'right' ? p1.x + p1.w : p1.x;
        const dstBorder = enterSide === 'right' ? p2.x + p2.w : p2.x;
        const dir1 = exitSide === 'right' ? 1 : -1;
        const dir2 = enterSide === 'right' ? 1 : -1;

        // Prefer lower/upper offset away from teal busY (~42% of gap)
        const candYs = [
          targetGap.yMin + (targetGap.yMax - targetGap.yMin) * 0.72,
          targetGap.yMin + (targetGap.yMax - targetGap.yMin) * 0.24,
          targetGap.mid,
          targetGap.yMax - 6,
          targetGap.yMin + 6,
        ];
        for (const hy of candYs) {
          let vx1 = null;
          for (let k = 0; k < 10; k++) {
            const tx = srcBorder + dir1 * (20 + k * 14);
            if (vClear(tx, y1, hy, 12, 5) && vFree(tx, y1, hy, 13) && hClear(y1, srcBorder, tx, ignSrc, 8, 4)) {
              vx1 = tx; break;
            }
          }
          let vx2 = null;
          for (let k = 0; k < 10; k++) {
            const tx = dstBorder + dir2 * (20 + k * 14);
            if (vClear(tx, hy, y2, 12, 5) && vFree(tx, hy, y2, 13) && hClear(y2, dstBorder, tx, ignDst, 8, 4)) {
              vx2 = tx; break;
            }
          }
          if (vx1 != null && vx2 != null && hClear(hy, vx1, vx2, null, 8, 4) && hFree(hy, vx1, vx2, 11)) {
            const pts = [[sx, y1], [vx1, y1], [vx1, hy], [vx2, hy], [vx2, y2], [ex, y2]];
            pushCandidate(
              exitSide,
              enterSide,
              pts,
              [
                { x: vx1, yLo: Math.min(y1, hy), yHi: Math.max(y1, hy) },
                { x: vx2, yLo: Math.min(hy, y2), yHi: Math.max(hy, y2) },
              ],
              [
                { y: y1, xLo: Math.min(srcBorder, vx1), xHi: Math.max(srcBorder, vx1) },
                { y: hy, xLo: Math.min(vx1, vx2), xHi: Math.max(vx1, vx2) },
                { y: y2, xLo: Math.min(dstBorder, vx2), xHi: Math.max(dstBorder, vx2) },
              ],
              10
            );
            break;
          }
        }
      }
    }

    // Type 3: guaranteed outer left/right canvas highway fallback (also gives wide pill room for cross-branch edges!)
    const preferLeftOuter = (p1.x + p2.x) <= (gMinX + gMaxX - p1.w);
    const outerTries = preferLeftOuter
      ? [{ side: 'left', base: gMinX - 42, dir: -1 }, { side: 'right', base: gMaxX + 42, dir: 1 }]
      : [{ side: 'right', base: gMaxX + 42, dir: 1 }, { side: 'left', base: gMinX - 42, dir: -1 }];
    for (const ot of outerTries) {
      for (let k = 0; k < 24; k++) {
        const vx = ot.base + ot.dir * k * 16;
        if (!vFree(vx, y1, y2, 14)) continue;
        const sx = ot.side === 'right' ? r1.x + r1.w : r1.x;
        const ex = ot.side === 'right' ? r2.x + r2.w : r2.x;
        const srcBorder = ot.side === 'right' ? p1.x + p1.w : p1.x;
        const dstBorder = ot.side === 'right' ? p2.x + p2.w : p2.x;
        if (!hClear(y1, srcBorder, vx, ignSrc, 8, 4) || !hClear(y2, dstBorder, vx, ignDst, 8, 4)) continue;
        const pts = [[sx, y1], [vx, y1], [vx, y2], [ex, y2]];
        pushCandidate(
          ot.side,
          ot.side,
          pts,
          [{ x: vx, yLo: Math.min(y1, y2), yHi: Math.max(y1, y2) }],
          [
            { y: y1, xLo: Math.min(srcBorder, vx), xHi: Math.max(srcBorder, vx) },
            { y: y2, xLo: Math.min(dstBorder, vx), xHi: Math.max(dstBorder, vx) },
          ],
          55
        );
        break;
      }
    }

    if (!candidates.length) {
      // Absolute last-resort outer lane
      const vx = gMinX - 60 - vTracks.length * 14;
      const pts = [[r1.x, y1], [vx, y1], [vx, y2], [r2.x, y2]];
      pushCandidate('left', 'left', pts, [{ x: vx, yLo: Math.min(y1, y2), yHi: Math.max(y1, y2) }], [], 200);
    }

    candidates.sort((a, b) => a.cost - b.cost);
    const chosen = candidates[0];
    for (const seg of chosen.segsV) vTracks.push({ ...seg, kind: 'cand' });
    for (const seg of chosen.segsH) hTracks.push({ ...seg, kind: 'cand' });
    return { ...item, ...chosen };
  }

  for (const item of crossEdges) {
    routedItems.push(evaluateCrossRoute(item));
  }

  // 3) Spread ports along each rendered anchor's left/right borders (grouping by fold anchor when folded)
  //    so dots and arrows never stack or cross!
  const portGroups = new Map();
  function addPortSlot(anc, candId, side, refY, groupKey, setter) {
    if (!anc) return;
    const anchorKey = anc.folded ? `fold:${anc.owner}` : `cand:${candId}`;
    const k = `${anchorKey}::${side}`;
    if (!portGroups.has(k)) portGroups.set(k, { rect: anc.rect, slotMap: new Map() });
    const sub = portGroups.get(k).slotMap;
    if (!sub.has(groupKey)) {
      sub.set(groupKey, { refY, setters: [] });
    }
    const entry = sub.get(groupKey);
    entry.refY = Math.min(entry.refY, refY);
    entry.setters.push(setter);
  }

  routedItems.forEach((it, idx) => {
    const srcKey = it.sharedOutKey || `out:${idx}`;
    const dstKey = `in:${idx}`;
    const pts = it.pts;
    const srcRefY = pts.length >= 3 ? pts[2][1] : pts[pts.length - 1][1];
    const dstRefY = pts.length >= 3 ? pts[pts.length - 3][1] : pts[0][1];
    addPortSlot(it.srcA, it.edge.source, it.exitSide, srcRefY, srcKey, newY => {
      pts[0][1] = newY;
      if (pts.length >= 2) pts[1][1] = newY;
    });
    addPortSlot(it.dstA, it.edge.target, it.enterSide, dstRefY, dstKey, newY => {
      pts[pts.length - 1][1] = newY;
      if (pts.length >= 2) pts[pts.length - 2][1] = newY;
    });
  });

  for (const { rect: r, slotMap } of portGroups.values()) {
    const slots = [...slotMap.values()];
    if (slots.length <= 1) continue;
    slots.sort((a, b) => a.refY - b.refY);
    const pad = Math.min(14, r.h * 0.24);
    const usable = Math.max(8, r.h - pad * 2);
    const step = usable / (slots.length - 1);
    slots.forEach((sl, i) => {
      const py = r.y + pad + i * step;
      for (const fn of sl.setters) fn(py);
    });
  }

  // 4) Emit foreground candidate SVG paths, source anchor dots, and collision-free pill labels.
  // Styling is strictly driven by the single unified focus `hl` (Zero conflict between selection and highlightBest).
  let candSvgHtml = candDefs;
  let pillsHtml = '';

  function edgeFocusState(it) {
    if (!hl) return { focused: false, upstream: false, downstream: false, dimmed: false };
    const focused = Boolean(hl.codeEdges && hl.codeEdges.has(it.edgeKey));
    const upstream = Boolean(hl.upstreamEdges && hl.upstreamEdges.has(it.edgeKey));
    const downstream = Boolean(hl.downstreamEdges && hl.downstreamEdges.has(it.edgeKey));
    return { focused, upstream, downstream, dimmed: !focused };
  }

  // Draw dimmed edges first, then normal/cross-branch, then focused lineage on top so active paths always win!
  routedItems.sort((a, b) => {
    const fa = edgeFocusState(a);
    const fb = edgeFocusState(b);
    const aPri = fa.focused ? (fa.upstream ? 4 : 3) : (fa.dimmed ? 0 : ((a.isPivot || a.isCrossBranch) ? 2 : 1));
    const bPri = fb.focused ? (fb.upstream ? 4 : 3) : (fb.dimmed ? 0 : ((b.isPivot || b.isCrossBranch) ? 2 : 1));
    return aPri - bPri;
  });

  for (const it of routedItems) {
    const { edge: e, pts, srcA, dstA } = it;
    for (const pt of pts) {
      routeMinX = Math.min(routeMinX, pt[0] - 18);
      routeMaxX = Math.max(routeMaxX, pt[0] + 18);
      routeMinY = Math.min(routeMinY, pt[1] - 16);
      routeMaxY = Math.max(routeMaxY, pt[1] + 16);
    }

    const d = roundedOrthogonalPath(pts, it.intra ? 6 : 10);
    // Keep hit-target slightly trimmed off sub-card interior by starting at a 4px outward stub
    const hitPts = pts.map(p => [p[0], p[1]]);
    if (hitPts.length >= 2) {
      const dx0 = Math.sign(hitPts[1][0] - hitPts[0][0]);
      if (Math.abs(hitPts[1][0] - hitPts[0][0]) > 6) hitPts[0][0] += dx0 * 4;
      const last = hitPts.length - 1;
      const dx1 = Math.sign(hitPts[last - 1][0] - hitPts[last][0]);
      if (Math.abs(hitPts[last - 1][0] - hitPts[last][0]) > 6) hitPts[last][0] += dx1 * 4;
    }
    const dHit = roundedOrthogonalPath(hitPts, it.intra ? 6 : 10);

    const fs = edgeFocusState(it);
    const dimmed = fs.dimmed;

    let strokeCol, arrId, sw, opacity, dotR, dashAttr;
    if (it.isPivot) {
      strokeCol = '#ef4444';
      arrId = 'arr-pivot';
      sw = fs.focused ? 2.5 : (dimmed ? 1.6 : 2.0);
      opacity = dimmed ? 0.14 : (fs.focused ? 1.0 : 0.90);
      dotR = fs.focused ? 3.8 : 3.2;
      dashAttr = 'stroke-dasharray="5,4"';
    } else if (fs.focused && fs.upstream) {
      strokeCol = 'var(--day-blue, #60a5fa)';
      arrId = 'arr-code-active';
      sw = 2.6;
      opacity = 1.0;
      dotR = 4.0;
      dashAttr = '';
    } else if (fs.focused && fs.downstream) {
      strokeCol = '#38bdf8';
      arrId = 'arr-code-child';
      sw = 2.2;
      opacity = 0.94;
      dotR = 3.5;
      dashAttr = '';
    } else if (fs.focused) {
      strokeCol = 'var(--day-blue, #60a5fa)';
      arrId = 'arr-code-active';
      sw = 2.3;
      opacity = 0.96;
      dotR = 3.6;
      dashAttr = '';
    } else if (it.isCrossBranch) {
      strokeCol = '#3b82f6';
      arrId = 'arr-code';
      sw = dimmed ? 1.6 : 2.3;
      opacity = dimmed ? 0.14 : 0.96;
      dotR = dimmed ? 2.8 : 3.6;
      dashAttr = '';
    } else {
      strokeCol = 'var(--day-blue, #60a5fa)';
      arrId = 'arr-code-soft';
      sw = dimmed ? 1.5 : 1.8;
      opacity = dimmed ? 0.14 : 0.72;
      dotR = dimmed ? 2.6 : 3.1;
      dashAttr = '';
    }

    const foldNote = (srcA.folded || dstA.folded) ? '（含已折叠端点，点击展开）' : '';
    if (e.type === 'absorbed') { strokeCol = 'var(--day-green, #34d399)'; arrId = 'arr-absorbed'; }
    const kindLbl = e.type === 'absorbed' ? '吸收优化 (absorbed)' : it.isPivot ? '失败转向 (pivoted_from)' : '代码继承 (code_from)';
    const tipHead = esc(`${e.source} → ${e.target} · ${kindLbl}${foldNote}`);
    const tipBody = esc(e.reason || (it.isPivot ? `转向自 ${e.source}` : `代码继承自 ${e.source}`));

    candSvgHtml += `<g class="edge-group" opacity="${opacity}" style="color:${strokeCol}">
      <path class="edge-hit" d="${dHit}" fill="none" stroke="transparent" stroke-width="10" data-tip-head="${tipHead}" data-tip-body="${tipBody}"></path>
      <path class="edge-line" d="${d}" stroke="${strokeCol}" stroke-width="${sw}" ${dashAttr} fill="none" marker-end="url(#${arrId})"/>
      <circle cx="${pts[0][0].toFixed(1)}" cy="${pts[0][1].toFixed(1)}" r="${dotR}" fill="${strokeCol}" stroke="var(--day-canvas, #0b101b)" stroke-width="1.4" style="pointer-events:none"/>
    </g>`;

    const touchesPrimaryAttempt = Boolean(
      hl && hl.mode === 'attempt' && (e.source === hl.primaryCand || e.target === hl.primaryCand)
    );
    const showPillText = it.pillText || (touchesPrimaryAttempt ? (e.type === 'absorbed' ? '吸收优化' : it.isPivot ? '转向 · pivoted_from' : '代码继承 · code_from') : '');
    if (showPillText && !it.intra && !dimmed) {
      const bw = estimatePillWidth(showPillText);
      const bh = 20;
      const spot = findCleanPillOnPoints(pts, bw, bh);
      if (spot && spot.clear) {
        placedPills.push({ x: spot.x, y: spot.y, w: bw, h: bh });
        routeMinX = Math.min(routeMinX, spot.x - bw / 2 - 14);
        routeMaxX = Math.max(routeMaxX, spot.x + bw / 2 + 14);
        routeMinY = Math.min(routeMinY, spot.y - bh / 2 - 12);
        routeMaxY = Math.max(routeMaxY, spot.y + bh / 2 + 12);
        const textCol = it.isPivot ? 'var(--day-red, #fecaca)' : 'var(--day-blue, #dbeafe)';
        pillsHtml += `<g opacity="${opacity}" style="pointer-events:none">
          <rect x="${(spot.x - bw / 2).toFixed(1)}" y="${(spot.y - bh / 2).toFixed(1)}" width="${bw}" height="${bh}" rx="10" fill="var(--day-paper, #0d1424)" stroke="${strokeCol}" stroke-opacity="0.78" stroke-width="1.15"/>
          <text class="edge-label" x="${spot.x.toFixed(1)}" y="${spot.y.toFixed(1)}" text-anchor="middle" fill="${textCol}">${esc(showPillText)}</text>
        </g>`;
      }
    }
  }

  candSvgHtml += pillsHtml;

  const svgMinX = Math.min(0, Math.floor(routeMinX - 40));
  const svgMaxX = Math.max(maxX, Math.ceil(routeMaxX + 60));
  const svgMinY = Math.min(0, Math.floor(routeMinY - 24));
  const svgMaxY = Math.max(maxY, Math.ceil(routeMaxY + 40));
  const svgW = svgMaxX - svgMinX;
  const svgH = svgMaxY - svgMinY;

  function syncSvgBox(svgEl, htmlStr) {
    if (!svgEl) return;
    svgEl.setAttribute('width', svgW);
    svgEl.setAttribute('height', svgH);
    svgEl.setAttribute('viewBox', `${svgMinX} ${svgMinY} ${svgW} ${svgH}`);
    svgEl.style.left = `${svgMinX}px`;
    svgEl.style.top = `${svgMinY}px`;
    svgEl.innerHTML = htmlStr;
  }

  if (candSvg === edgesSvg) {
    syncSvgBox(edgesSvg, stratSvgHtml + candSvgHtml);
  } else {
    syncSvgBox(edgesSvg, stratSvgHtml);
    syncSvgBox(candSvg, candSvgHtml);
  }

  state.bounds = isFinite(minX)
    ? { minX: routeMinX, minY: routeMinY, maxX: routeMaxX, maxY: routeMaxY }
    : { minX: 0, minY: 0, maxX, maxY };
}
