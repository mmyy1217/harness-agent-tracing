function renderHeader() {
  document.getElementById('tab-materials').style.display = ohData() ? '' : 'none';
  const meta = DAG.meta || {};
  const titleEl = document.getElementById('trace-title');
  const titleTxt = meta.title || meta.trace_id || 'Agent Tracing';
  const targetTxt = [meta.operator, meta.target].filter(Boolean).join(' · ');
  titleEl.textContent = titleTxt;
  titleEl.title = targetTxt ? `${titleTxt} (${targetTxt})` : titleTxt;
  const targetEl = document.getElementById('meta-target');
  if (targetEl) {
    targetEl.textContent = targetTxt;
    targetEl.title = targetTxt;
    targetEl.style.display = (!ohData() && targetTxt) ? 'inline-block' : 'none';
  }

  const gp = DAG.global_profiling || {};
  const measuredTotalS = gp.measured_total_s != null
    ? Number(gp.measured_total_s || 0)
    : Object.entries(gp.by_phase || {}).filter(([k]) => k !== 'unattributed').reduce((s, [, v]) => s + Number(v || 0), 0);
  const hasMeasuredTiming = measuredTotalS > 0 || (DAG.attempts || []).some(a => (a.timeline || []).length > 0);
  const covTxt = timingCoverage(DAG.attempts || []);
  const countsEl = document.getElementById('meta-counts');
  const htl = harnessTimelineData();
  if (DAG.status && DAG.operator_harness) {
    countsEl.textContent = '追踪已开启';
    countsEl.title = '';
  } else if (htl && htl.summary && htl.runs.length) {
    const sm = htl.summary;
    const rs = sm.reservation_summary || {};
    const recS = sm.receipt_summary || {};
    const openPart = sm.open_run_count ? `，${sm.open_run_count} 未收尾` : '';
    countsEl.textContent =
      `任务调度窗覆盖 ${fmtDur(sm.active_wall_union_s || 0)} (${sm.timed_run_count || 0}/${sm.run_count || 0} 个任务有计时${openPart})`;
    const tipLines = [
      `候选数: ${(DAG.attempts || []).length}`,
      `任务调度窗覆盖（调度窗并集）: ${fmtDur(sm.active_wall_union_s || 0)}`,
      `最早准入到最晚结束跨度: ${fmtDur(sm.wall_clock_span_s || 0)}`,
      `任务累计时长（含并行重叠）: ${fmtDur(sm.cumulative_run_s || 0)}`,
      `计时覆盖: ${sm.timed_run_count || 0}/${sm.run_count || 0} 个任务有计时${openPart}（未计时或漏采任务未计入）`,
    ];
    if (rs.count > 0) tipLines.push(`已预留设备时段: ${rs.count} 次 (${fmtDur(rs.total_s || 0)}) · 执行请求 ${rs.job_count || 0} 次 (${fmtDur(rs.total_job_s || 0)})`);
    if (recS.count > 0 && Number(recS.total_s || 0) > 0) tipLines.push(`验证执行回执: ${recS.count} 条 (${fmtDur(recS.total_s || 0)})`);
    tipLines.push(covTxt);
    if (!sm.timed_run_count) countsEl.textContent = `${htl.runs.length} 个任务 · 尚无完整调度计时${openPart}`;
    countsEl.title = tipLines.join('\n');
  } else {
    countsEl.textContent =
      `${(DAG.attempts || []).length} 次尝试 · ${hasMeasuredTiming ? '任务调度窗覆盖 ' + fmtDur(measuredTotalS) : covTxt}`;
    const unattrTipParts = [`${(DAG.edges || []).length} 条边`, covTxt];
    if ((gp.unattributed_timed_attempts_s || 0) > 0) unattrTipParts.push(`阶段间未归类间隔: ${fmtDur(gp.unattributed_timed_attempts_s)}`);
    if ((gp.unattributed_untimed_attempts_s || 0) > 0) unattrTipParts.push(`未计时尝试推断活跃间隔: ${fmtDur(gp.unattributed_untimed_attempts_s)}（不计入任务调度窗覆盖）`);
    countsEl.title = unattrTipParts.join(' · ');
  }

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
  const ohCur = ohData();
  const cmpGroups = (ohCur && Array.isArray(ohCur.comparison_groups)) ? ohCur.comparison_groups : [];
  if (cmpGroups.length > 0) {
    const parts = [];
    const tips = [];
    const promId = DAG.promoted_attempt_id || null;
    const selId = DAG.selected_attempt_id || null;
    const pGrp = promId ? cmpGroups.find(g => g.promoted_candidate_id === promId) : null;
    const singleGrp = cmpGroups.length === 1 ? cmpGroups[0] : null;
    const singleFastestVer = singleGrp ? singleGrp.fastest_verified_candidate_id : null;
    const singleFastestRaw = singleGrp ? singleGrp.fastest_candidate_id : null;
    const allThreeSame = Boolean(
      singleGrp && pGrp === singleGrp && promId && selId && singleFastestVer
      && promId === selId && promId === singleFastestVer
      && (!singleFastestRaw || singleFastestRaw === singleFastestVer)
    );
    const mergedGroupIds = new Set();

    if (allThreeSame) {
      parts.push(`✓ 当前交付 · ⬆ promoted ${promId} (${singleGrp.group_id} fastest)`);
      mergedGroupIds.add(singleGrp.group_id);
    } else {
      if (selId) {
        parts.push(`✓ 当前交付 ${selId}`);
      }
      if (promId) {
        const matchesGrpFastest = Boolean(
          pGrp && pGrp.fastest_verified_candidate_id === promId
          && (!pGrp.fastest_candidate_id || pGrp.fastest_candidate_id === promId)
        );
        if (matchesGrpFastest) {
          parts.push(`⬆ promoted ${promId} (${pGrp.group_id})`);
          mergedGroupIds.add(pGrp.group_id);
        } else {
          parts.push(`⬆ promoted ${promId}${pGrp ? ' (' + pGrp.group_id + ')' : ''}`);
        }
      }
    }
    for (const g of cmpGroups) {
      const fVer = g.fastest_verified_candidate_id;
      const fRaw = g.fastest_candidate_id;
      if (fRaw && !mergedGroupIds.has(g.group_id)) {
        if (fVer && fVer !== fRaw) {
          parts.push(`${g.group_id} fastest: ${fVer} （原始指标最优 ${fRaw}）`);
        } else if (fVer) {
          parts.push(`${g.group_id} fastest: ${fVer}`);
        } else {
          parts.push(`${g.group_id} 指标最优 ${fRaw}（无全项达标候选）`);
        }
      }
      tips.push(`${g.group_id} [${String(g.comparison_identity || '').slice(0, 8)}]: ${g.backend || '-'} / ${g.metric} / ${g.statistic} (${(g.cases || []).length} cases)`);
    }
    if (parts.length) {
      bestEl.style.display = 'inline-flex';
      bestEl.textContent = parts.join(' · ');
      const promTip = promId && DAG.promoted_info && DAG.promoted_info.reason
        ? [`tree.best (promote-candidate ${promId}): ${DAG.promoted_info.reason}`, ...tips]
        : tips;
      bestEl.title = promTip.join('\n');
    } else {
      bestEl.style.display = meta.primary_metric ? 'inline-flex' : 'none';
      bestEl.textContent = '暂无可排名结果 · ' + (meta.primary_metric || '');
      bestEl.title = tips.join('\n');
    }
  } else if (DAG.best_attempt_id || DAG.selected_attempt_id || DAG.promoted_attempt_id) {
    bestEl.style.display = 'inline-flex';
    const parts = [];
    if (DAG.selected_attempt_id) {
      parts.push(`✓ 交付: ${DAG.selected_attempt_id}`);
    }
    if (DAG.promoted_attempt_id) {
      parts.push(`⬆ promoted ${DAG.promoted_attempt_id}`);
    }
    if (DAG.best_attempt_id) {
      if (DAG.best_verified_attempt_id && DAG.best_verified_attempt_id !== DAG.best_attempt_id) {
        parts.push(`★ 最快: ${DAG.best_attempt_id} (未校验) · ✓ 已验证: ${DAG.best_verified_attempt_id}`);
      } else if (DAG.selected_attempt_id && DAG.selected_attempt_id === DAG.best_attempt_id && !DAG.promoted_attempt_id) {
        parts[0] = `★ 交付最优: ${DAG.selected_attempt_id}`;
      } else if (DAG.best_verified_attempt_id === DAG.best_attempt_id) {
        parts.push(`★ 最优(已校验): ${DAG.best_attempt_id}`);
      } else {
        parts.push(`★ 最优: ${DAG.best_attempt_id}`);
      }
    }
    bestEl.textContent = parts.join(' · ');
    bestEl.title = '';
  } else {
    bestEl.style.display = meta.primary_metric ? 'inline-flex' : 'none';
    bestEl.textContent = '暂无可排名结果 · ' + (meta.primary_metric || '');
    bestEl.title = '';
  }

  const deliveryLabels = ((ohCur && ohCur.deliveries) || [])
    .filter(d => d.candidate_id)
    .map(d => `交付 ${d.candidate_id}（${d.id} · ${d.readiness || '状态未知'}）`);
  if (deliveryLabels.length) {
    bestEl.textContent = [...deliveryLabels, bestEl.textContent].filter(Boolean).join(' · ');
    bestEl.style.display = 'inline-flex';
  }

  const sep1 = document.getElementById('meta-sep-1');
  if (sep1) sep1.style.display = (bestEl && bestEl.style.display !== 'none') ? 'inline-block' : 'none';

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

  renderLiveStatus();
  renderOhBar();
}

function previewHealthLabel(health) {
  return ({awaiting_first_sync: '等待首次记录', updating: '数据更新中', inactive: '预览已停用',
    missing_tree: '缺少搜索账本', projection_mismatch: '页面与账本不一致',
    sync_error: '数据同步失败', unavailable: '预览数据不可用'})[health.state] || '数据状态待确认';
}

function renderLiveStatus() {
  if (!LIVE_API) return;
  const button = document.getElementById('btn-live');
  button.style.display = 'inline-block';
  const syncSlot = document.getElementById('oh-sync-slot');
  if (syncSlot) syncSlot.hidden = state.liveDisconnected || !state.liveEnabled;
  button.textContent = !state.liveEnabled ? '实时刷新已暂停'
    : state.liveDisconnected ? '预览已断开 · 正在重连' : '预览已连接';
  const health = DAG.preview_health;
  if (state.liveEnabled && !state.liveDisconnected && health && health.state !== 'current') {
    button.textContent = previewHealthLabel(health);
  }
  button.title = health?.error || health?.report || '';
  button.classList.toggle('active', state.liveEnabled && !state.liveDisconnected && (!health || health.state === 'current'));
}

function ohData() {
  return (DAG && typeof DAG.operator_harness === 'object' && DAG.operator_harness) ? DAG.operator_harness : null;
}

function renderOhBar() {
  const oh = ohData();
  const isHarnessDag = Boolean(oh && state.view === 'dag');
  const btnBest = document.getElementById('btn-best');
  const btnRef = document.getElementById('btn-ref-edges');
  const btnFold = document.getElementById('fold-leaves');
  if (btnBest) {
    btnBest.style.display = state.view === 'dag' ? '' : 'none';
    const hasBest = hasBestHighlightTarget();
    btnBest.disabled = !hasBest;
    btnBest.title = hasBest ? '高亮最优候选及其上游血缘路径' : '当前尚无可高亮的最优路径';
    if (!hasBest && state.highlightBest) {
      state.highlightBest = false;
      btnBest.classList.remove('active');
    }
  }
  if (btnRef) {
    if (oh) {
      btnRef.style.display = 'none';
    } else {
      btnRef.style.display = state.view === 'dag' ? '' : 'none';
      btnRef.textContent = '显示思路参考边';
      btnRef.classList.toggle('active', Boolean(state.showRefEdges));
    }
  }
  if (btnFold && oh) {
    btnFold.hidden = true;
  }

  const leg = document.getElementById('dag-legend');
  if (leg) {
    if (isHarnessDag) {
      const hasPivot = (DAG.edges || []).some(e => e.type === 'pivoted_from');
      leg.innerHTML =
        '<div class="legend-item"><span class="legend-line" style="background:#14b8a6"></span>策略分支</div>' +
        '<div class="legend-item"><span class="legend-dot" style="background:#3b82f6"></span><span class="legend-line" style="background:#3b82f6"></span>代码继承 (code_from)</div>' +
        (hasPivot ? '<div class="legend-item"><span class="legend-line dashed-red"></span>失败转向 (pivoted_from)</div>' : '') +
        '<div class="legend-item">点外框看策略 · 点子卡高亮血缘与代码 Diff · 点空白取消</div>';
    } else {
      leg.innerHTML =
        '<div class="legend-item"><span class="legend-line" style="background:#3b82f6"></span>code_from（实线=代码继承）</div>' +
        '<div class="legend-item"><span class="legend-line" style="background:#10b981"></span>absorbed（实线=融合优化）</div>' +
        '<div class="legend-item"><span class="legend-line dashed-blue"></span>motivated_by（虚线=仅思路参考）</div>' +
        '<div class="legend-item"><span class="legend-line dashed-red"></span>pivoted_from（虚线=失败转向）</div>' +
        '<div class="legend-item">滚轮定点缩放 · 拖拽移动 · 双击聚焦</div>';
    }
  }

  const tabProf = document.getElementById('tab-prof');
  if (tabProf) {
    tabProf.style.display = (harnessTimelineData() || DAG.status) ? 'none' : '';
  }
  const tabMatrix = document.getElementById('tab-matrix');
  const mxGroups = (oh && Array.isArray(oh.comparison_groups)) ? oh.comparison_groups : [];
  if (tabMatrix) {
    tabMatrix.style.display = mxGroups.length > 0 ? '' : 'none';
    tabMatrix.textContent = mxGroups.length > 1 ? `对照表 (${mxGroups.length})` : '对照表';
  }

  const syncSlot = document.getElementById('oh-sync-slot');
  const warnSlot = document.getElementById('oh-warn-slot');
  const metaSlot = document.getElementById('oh-meta-slot');
  if (!oh || DAG.status || (DAG.preview_health && DAG.preview_health.state !== 'current')) {
    if (syncSlot) syncSlot.innerHTML = '';
    if (warnSlot) warnSlot.innerHTML = '';
    if (metaSlot) metaSlot.innerHTML = '';
    return;
  }

  const proj = oh.project || {};
  const snodes = oh.strategy_nodes || [];
  const sruns = oh.standalone_runs || [];
  const kn = oh.knowledge || {};
  const warns = kn.warnings || [];
  const hotCount = (kn.hot || []).length;
  const cooledCount = (kn.cooled || []).length;
  const syncDetailLines = [
    `项目: ${proj.project_id || ''}`,
    `账本协议版本: ${proj.tree_schema || 'search'}`,
    `已同步事件: ${proj.upstream_event_count || 0} 条${proj.last_upstream_event_id ? ' (最新 ' + proj.last_upstream_event_id + ')' : ''}`,
    `上次同步时间: ${fmtShortIso(proj.synced_at || kn.checked_at)}（离线视图反映上次 sync-harness 快照）`,
  ];
  const SYNC_ISSUE_KINDS = new Set(['sync_error', 'sync_lag', 'source_conflict', 'trace_id_collision', 'sync_stale']);
  const syncIssueWarn = warns.find(w => SYNC_ISSUE_KINDS.has(String((w && w.kind) || '').toLowerCase()));
  const syncAbnormal = Boolean(
    proj.sync_error
    || proj.source_conflict
    || Number(proj.sync_lag || 0) > 0
    || (proj.sync_status && proj.sync_status !== 'ok')
    || syncIssueWarn
  );
  if (syncSlot) {
    if (syncAbnormal) {
      const issueTxt = proj.source_conflict
        ? `来源冲突: ${proj.source_conflict}`
        : (proj.sync_error
          ? `同步失败: ${proj.sync_error}`
          : (Number(proj.sync_lag || 0) > 0
            ? `同步落后 ${proj.sync_lag} 条`
            : (syncIssueWarn ? (syncIssueWarn.message || syncIssueWarn.kind) : `同步异常 (${proj.sync_status})`)));
      syncSlot.innerHTML = `<button type="button" class="oh-chip danger" data-open-warnings="1" title="${esc(syncDetailLines.join('\n'))}">⚠ ${esc(issueTxt)}</button>`;
    } else {
      syncSlot.innerHTML = `<span class="oh-chip ok" title="${esc(syncDetailLines.join('\n'))}">✓ 已同步</span>`;
    }
  }
  if (warnSlot) {
    warnSlot.innerHTML = warns.length
      ? `<button type="button" class="oh-chip warn" data-open-warnings="1" title="查看 ${warns.length} 条同步与知识提醒">⚠ ${warns.length}</button>`
      : '';
  }
  if (metaSlot) {
    const metaTip = [
      `策略 ${snodes.length} · 候选 ${(DAG.attempts || []).length}${sruns.length ? ' · 独立任务 ' + sruns.length : ''}`,
      `经验记录: Hot ${hotCount} · Cooled ${cooledCount}`,
      ...syncDetailLines,
    ].join('\n');
    metaSlot.innerHTML = `
      <span class="summary-text" style="color:var(--muted)" title="${esc(metaTip)}">${snodes.length} 策略 · ${(DAG.attempts || []).length} 候选</span>
      ${proj.current_node ? `<button type="button" class="oh-chip-btn teal" data-strategy-id="${esc(proj.current_node)}" title="聚焦到当前活跃策略 ${esc(proj.current_node)}">当前策略 ${esc(proj.current_node)} ↗</button>` : ''}`;
  }
}


function findStrategyOwnerOfCandidate(cid) {
  const oh = ohData();
  if (!oh) return null;
  const sn = (oh.strategy_nodes || []).find(n => (n.candidate_ids || []).includes(cid));
  return sn ? sn.id : null;
}

function selectStrategy(nid, focus) {
  if (!ohData() || !nid) return;
  if (state.view !== 'dag') switchView('dag');
  if (state.foldLeaves && foldableStrategyLeaves().has(nid)) state.foldLeaves = false;
  state.highlightBest = false;
  const bestBtn = document.getElementById('btn-best');
  if (bestBtn) bestBtn.classList.remove('active');
  state.selection = { kind: 'strategy', id: nid };
  renderAll();
  if (focus) focusCanvasTarget('strategy', nid);
}

function openWarningsDrawer() {
  if (!ohData()) return;
  state.selection = { kind: 'warnings', id: null };
  if (state.view !== 'dag') state.drawerForcedInAltView = true;
  renderDrawer();
}

function selectRun(runId) {
  if (!harnessTimelineData() || !runId) return;
  state.selection = { kind: 'run', id: runId };
  state.drawerForcedInAltView = true;
  renderDrawer();
  if (state.view === 'dag') renderDag();
  if (state.view === 'timeline') renderTimeline();
}

function selectAttempt(id, opts) {
  if (!id) return;
  const o = opts || {};
  if (o.switchToDag && state.view !== 'dag') switchView('dag');
  if (ohData()) {
    const ownerNid = findStrategyOwnerOfCandidate(id);
    if (ownerNid) {
      if (state.foldLeaves && foldableStrategyLeaves().has(ownerNid)) state.foldLeaves = false;
      if (state.collapsedStrategies && state.collapsedStrategies[ownerNid]) {
        state.collapsedStrategies[ownerNid] = false;
      }
    }
  } else if (state.foldLeaves && terminalLeaves().has(id)) {
    state.foldLeaves = false;
  }
  state.highlightBest = false;
  const bestBtn = document.getElementById('btn-best');
  if (bestBtn) bestBtn.classList.remove('active');
  state.selection = { kind: 'attempt', id };
  if (state.view !== 'dag') state.drawerForcedInAltView = true;
  renderDag();
  renderDrawer();
  if (state.view === 'timeline') renderTimeline();
  if (o.focus && state.view === 'dag') focusCanvasTarget('attempt', id);
}

function focusCanvasTarget(kind, id) {
  const p = (kind === 'attempt' && state.subPos && state.subPos[id])
    || (state.nodePos && state.nodePos[id]);
  const vpEl = document.getElementById('dag-viewport');
  if (!p || !vpEl) return;
  const vw = vpEl.clientWidth || 800;
  const vh = vpEl.clientHeight || 600;
  const cardW = p.w || NODE_W;
  const cardH = p.h || NODE_H;
  const targetScale = Math.max(state.scale, 1.0);
  state.scale = Math.min(1.4, targetScale);
  state.tx = vw / 2 - (p.x + cardW / 2) * state.scale;
  state.ty = vh / 2 - (p.y + cardH / 2) * state.scale;
  applyTransform();
}

function focusAttempt(id) {
  focusCanvasTarget('attempt', id);
}

function closeDrawer() {
  state.selection = { kind: null, id: null };
  state.drawerForcedInAltView = false;
  renderDag();
  renderDrawer();
  if (state.view === 'timeline') renderTimeline();
}


function switchView(v) {
  if (v === 'profiling' && harnessTimelineData()) v = 'timeline';
  if (state.view === 'materials' && v !== 'materials' && location.hash.startsWith('#materials')) {
    history.replaceState(null, '', location.pathname + location.search);
  }
  state.view = v;
  document.getElementById('tab-materials').classList.toggle('active', v === 'materials');
  document.getElementById('materials-view').classList.toggle('hidden', v !== 'materials');
  state.drawerForcedInAltView = false;
  document.getElementById('tab-dag').classList.toggle('active', v === 'dag');
  document.getElementById('tab-timeline').classList.toggle('active', v === 'timeline');
  document.getElementById('tab-prof').classList.toggle('active', v === 'profiling');
  const tabMx = document.getElementById('tab-matrix');
  if (tabMx) tabMx.classList.toggle('active', v === 'matrix');
  document.getElementById('dag-viewport').style.display = v === 'dag' ? 'block' : 'none';
  document.getElementById('timeline-view').classList.toggle('hidden', v !== 'timeline');
  document.getElementById('profiling-view').classList.toggle('hidden', v !== 'profiling');
  const mxEl = document.getElementById('matrix-view');
  if (mxEl) mxEl.classList.toggle('hidden', v !== 'matrix');
  renderOhBar();
  if (v === 'dag') renderDag();
  renderDrawer();
  if (v === 'materials') renderMaterials();
  if (v === 'timeline') renderTimeline();
  if (v === 'profiling') renderProfiling();
  if (v === 'matrix') renderMatrix();
}

function switchDrawerTab(t) {
  state.drawerTab = t;
  renderDrawer();
}

function toggleBestPath() {
  if (!state.highlightBest && !hasBestHighlightTarget()) return;
  state.highlightBest = !state.highlightBest;
  const bestBtn = document.getElementById('btn-best');
  if (bestBtn) bestBtn.classList.toggle('active', state.highlightBest);
  if (state.highlightBest && hasActiveSelection()) {
    state.selection = { kind: null, id: null };
    state.drawerForcedInAltView = false;
    renderDrawer();
  }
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
  state.liveDisconnected = true;
  refreshLivePhases(DAG);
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
  if (e.target.closest('.zoom-hud') || e.target.closest('.canvas-hud') || e.target.closest('.legend')) return;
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
    const onHud = Boolean(e.target && e.target.closest && (e.target.closest('.zoom-hud') || e.target.closest('.canvas-hud') || e.target.closest('.legend')));
    state.panCandidate = false;
    state.dragging = false;
    state.dragMoved = false;
    vp.classList.remove('dragging');
    document.body.classList.remove('panning-canvas');
    // Plain click on empty canvas clears any active selection/drawer cleanly.
    if (!wasMoved && !onCard && !onHud && e.button === 0 && hasActiveSelection()) {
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

// Custom Hover Tooltip for Edges (both background strategy layer and foreground candidate layer)
const edgeTipEl = document.getElementById('edge-tooltip');
function bindEdgeTooltipLayer(svgEl) {
  if (!svgEl) return;
  svgEl.addEventListener('mousemove', e => {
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
  svgEl.addEventListener('mouseleave', () => {
    if (edgeTipEl) edgeTipEl.style.display = 'none';
  });
}
bindEdgeTooltipLayer(document.getElementById('edges-layer'));
bindEdgeTooltipLayer(document.getElementById('cand-edges-layer'));

// Keyboard shortcuts (+ / - / 0 / Esc / Space-pan / Arrow playhead nudge)
window.addEventListener('keydown', e => {
  if (e.target && (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA' || e.target.tagName === 'SELECT')) return;
  if (e.code === 'Space') { state.spaceDown = true; vp.style.cursor = 'grab'; }
  else if (e.key === 'Escape') {
    const drawerEl = document.getElementById('detail-drawer');
    const drawerOpen = Boolean(drawerEl && !drawerEl.classList.contains('hidden'));
    if (drawerOpen) closeDrawer();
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

// Delegated click & double-click handlers for header status, summary bar, and attempt / strategy selection
function bindOhActionClicks(el) {
  if (!el) return;
  el.addEventListener('click', e => {
    const warnBtn = e.target.closest('[data-open-warnings]');
    if (warnBtn) { openWarningsDrawer(); return; }
    const stratBtn = e.target.closest('[data-strategy-id]');
    if (stratBtn) { selectStrategy(stratBtn.getAttribute('data-strategy-id'), true); }
  });
}
bindOhActionClicks(document.getElementById('oh-bar'));
bindOhActionClicks(document.querySelector('header'));
document.getElementById('nodes-layer').addEventListener('click', e => {
  if (state.spaceDown) return;
  // Innermost target wins: fold toggle -> embedded candidate sub-card -> outer strategy card.
  const expandBtn = e.target.closest('[data-expand-strategy]');
  if (expandBtn) {
    const nid = expandBtn.getAttribute('data-expand-strategy');
    if (nid) {
      state.collapsedStrategies[nid] = !state.collapsedStrategies[nid];
      renderDag();
    }
    return;
  }
  const candCard = e.target.closest('[data-attempt-id]');
  if (candCard) {
    selectAttempt(candCard.getAttribute('data-attempt-id'));
    return;
  }
  const stratCard = e.target.closest('[data-strategy-id]');
  if (stratCard) {
    selectStrategy(stratCard.getAttribute('data-strategy-id'), false);
  }
});
document.getElementById('nodes-layer').addEventListener('dblclick', e => {
  if (e.target.closest('[data-expand-strategy]')) return;
  const candCard = e.target.closest('[data-attempt-id]');
  if (candCard) {
    selectAttempt(candCard.getAttribute('data-attempt-id'), { focus: true });
    return;
  }
  const stratCard = e.target.closest('[data-strategy-id]');
  if (stratCard) {
    selectStrategy(stratCard.getAttribute('data-strategy-id'), true);
  }
});
document.getElementById('drawer-body').addEventListener('click', e => {
  if (e.target.closest('a.artifact-link')) return;
  const runJump = e.target.closest('[data-jump-run]');
  if (runJump) {
    selectRun(runJump.getAttribute('data-jump-run'));
    return;
  }
  const stratJump = e.target.closest('[data-strategy-id]');
  if (stratJump) {
    selectStrategy(stratJump.getAttribute('data-strategy-id'), true);
    return;
  }
  const mxJump = e.target.closest('[data-open-matrix-group]');
  if (mxJump) {
    const gid = mxJump.getAttribute('data-open-matrix-group');
    switchView('matrix');
    const grpEl = gid ? document.getElementById('mx-group-' + gid) : null;
    if (grpEl && typeof grpEl.scrollIntoView === 'function') grpEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
    return;
  }
  const candJump = e.target.closest('[data-jump-attempt]');
  if (candJump) {
    const cid = candJump.getAttribute('data-jump-attempt');
    selectAttempt(cid, { switchToDag: true, focus: true });
    return;
  }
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
  if (e.target.closest('.tl-toolbar, .tl-bottom')) return;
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
  if (e.button === 0 && e.target.closest('.tl-ruler-track, .tl-lane')) {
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
    return;
  }
  const stratHit = e.target.closest('[data-strategy-id]');
  if (stratHit) {
    selectStrategy(stratHit.getAttribute('data-strategy-id'));
    return;
  }
  const runHit = e.target.closest('[data-run-id]');
  if (runHit) {
    selectRun(runHit.getAttribute('data-run-id'));
    return;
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
  if (e.target.closest('.tl-bottom')) return;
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
const mxViewEl = document.getElementById('matrix-view');
if (mxViewEl) {
  mxViewEl.addEventListener('click', e => {
    const jump = e.target.closest('[data-jump-attempt]');
    if (jump) {
      selectAttempt(jump.getAttribute('data-jump-attempt'), { switchToDag: true, focus: true });
    }
  });
}

function reconcileSelectionAfterRefresh() {
  const sel = state.selection || { kind: null, id: null };
  if (sel.kind === 'attempt') {
    if (!(DAG.attempts || []).some(a => a.id === sel.id)) state.selection = { kind: null, id: null };
  } else if (sel.kind === 'strategy') {
    const oh = ohData();
    if (!oh || !(oh.strategy_nodes || []).some(n => n.id === sel.id)) state.selection = { kind: null, id: null };
  } else if (sel.kind === 'run') {
    const htl = harnessTimelineData();
    if (!htl || !(htl.runs || []).some(r => r.run_id === sel.id)) state.selection = { kind: null, id: null };
  } else if (sel.kind === 'warnings' && !ohData()) {
    state.selection = { kind: null, id: null };
  }
}

function renderAll() {
  if (state.view === 'materials') renderMaterials();
  renderHeader();
  renderDag();
  renderDrawer();
  if (state.view === 'timeline') renderTimeline();
  if (state.view === 'profiling') renderProfiling();
  if (state.view === 'matrix') renderMatrix();
}

function defaultSelectedAttemptId() {
  const attempts = DAG.attempts || [];
  if (!attempts.length) return null;
  const ohCur = ohData();
  const cmpGroups = (ohCur && Array.isArray(ohCur.comparison_groups)) ? ohCur.comparison_groups : [];
  if (cmpGroups.length > 1 && DAG.promoted_attempt_id && attempts.some(a => a.id === DAG.promoted_attempt_id)) {
    return DAG.promoted_attempt_id;
  }
  if (DAG.best_attempt_id && attempts.some(a => a.id === DAG.best_attempt_id)) {
    return DAG.best_attempt_id;
  }
  return attempts[attempts.length - 1].id;
}

if (ohData()) {
  // Start Operator Harness in full-width clean overview (`idle`) so the entire strategy + candidate
  // graph and all code_from edges are immediately readable without dimming or drawer occlusion.
  state.foldLeaves = false;
  state.selection = { kind: null, id: null };
} else {
  state.foldLeaves = terminalLeaves().size >= 3 && terminalLeaves().size < (DAG.attempts || []).length;
  const defId = defaultSelectedAttemptId();
  if (defId && !(state.foldLeaves && terminalLeaves().has(defId))) {
    state.selection = { kind: 'attempt', id: defId };
  }
}
renderAll();
routeMaterials();
fitToView();
if (typeof requestAnimationFrame === 'function') {
  requestAnimationFrame(() => fitToView());
}

if (LIVE_API) {
  let polling = false;
  async function pollPreview() {
    if (!state.liveEnabled || polling) return;
    polling = true;
    try {
      const res = await fetch(LIVE_API, { cache: 'no-store', signal: AbortSignal.timeout(8000) });
      if (!res.ok) {
        state.liveDisconnected = false;
        DAG.preview_health = {state: 'unavailable', error: '预览服务返回 HTTP ' + res.status};
        refreshLivePhases(DAG);
        renderAll();
        return;
      }
      const fresh = await res.json();
      state.liveDisconnected = false;
      const sig = fresh.meta?.operator_harness_sig;
      const ohChanged = sig ? sig !== DAG.meta?.operator_harness_sig
        : JSON.stringify(fresh.operator_harness || null) !== JSON.stringify(DAG.operator_harness || null);
      const redraw = fresh.event_count !== DAG.event_count || ohChanged || fresh.status !== DAG.status
        || JSON.stringify(fresh.preview_health) !== JSON.stringify(DAG.preview_health);
      DAG = fresh;
      if (redraw) {
        reconcileSelectionAfterRefresh();
        renderAll();
      } else {
        refreshLivePhases(fresh);
      }
    } catch (_) {
      state.liveDisconnected = true;
      refreshLivePhases(DAG);
    } finally {
      polling = false;
      renderLiveStatus();
    }
  }
  setInterval(pollPreview, 2000);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) {
      refreshLivePhases(DAG);
      pollPreview();
    }
  });
}


function updateThemeButton() {
  const button = document.getElementById('theme-toggle');
  const label = document.documentElement.dataset.theme === 'light' ? '切换 Dark V2' : '切换白日主题';
  button.title = (document.documentElement.dataset.theme === 'light' ? '白日模式' : 'Dark V2') + ' · ' + label;
  button.setAttribute('aria-label', label);
}
function toggleViewerTheme() {
  const root = document.documentElement;
  root.dataset.theme = root.dataset.theme === 'light' ? 'dark-v2' : 'light';
  try { localStorage.setItem('agent-tracing.theme', root.dataset.theme); } catch (_) {}
  updateThemeButton();
}
updateThemeButton();
