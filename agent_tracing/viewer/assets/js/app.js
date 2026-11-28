function renderHeader() {
  const meta = DAG.meta || {};
  document.getElementById('trace-title').textContent = meta.title || meta.trace_id || 'Agent Tracing';
  const targetEl = document.getElementById('meta-target');
  const targetTxt = [meta.operator, meta.target].filter(Boolean).join(' · ');
  targetEl.textContent = targetTxt || 'Kernel Optimization';
  targetEl.style.display = targetTxt ? 'inline-flex' : 'none';

  const gp = DAG.global_profiling || {};
  const measuredTotalS = gp.measured_total_s != null
    ? Number(gp.measured_total_s || 0)
    : Object.entries(gp.by_phase || {}).filter(([k]) => k !== 'unattributed').reduce((s, [, v]) => s + Number(v || 0), 0);
  const hasMeasuredTiming = measuredTotalS > 0 || (DAG.attempts || []).some(a => (a.timeline || []).length > 0);
  const covTxt = timingCoverage(DAG.attempts || []);
  const countsEl = document.getElementById('meta-counts');
  const htl = harnessTimelineData();
  if (htl && htl.summary && (htl.summary.timed_run_count > 0 || htl.summary.open_run_count > 0)) {
    const sm = htl.summary;
    const rs = sm.reservation_summary || {};
    const recS = sm.receipt_summary || {};
    const resPart = rs.count > 0 ? ` · 控制预留 ${fmtDur(rs.total_s || 0)} (${rs.count}次)` : '';
    const recPart = (recS.count > 0 && Number(recS.total_s || 0) > 0) ? ` · 回执 ${fmtDur(recS.total_s)}` : '';
    countsEl.textContent =
      `${(DAG.attempts || []).length} 候选 · ${sm.timed_run_count || 0}/${sm.run_count || 0} runs · 活跃墙钟 ${fmtDur(sm.active_wall_union_s || 0)}${resPart}${recPart}`;
    const tipLines = [
      `总墙钟跨度: ${fmtDur(sm.wall_clock_span_s || 0)}`,
      `活跃墙钟(并发去重): ${fmtDur(sm.active_wall_union_s || 0)}`,
      `累加 Run 时长: ${fmtDur(sm.cumulative_run_s || 0)}`,
    ];
    if (rs.count > 0) tipLines.push(`控制面预留: ${rs.count} 次 (${fmtDur(rs.total_s || 0)}) · 作业 ${rs.job_count || 0} 次 (${fmtDur(rs.total_job_s || 0)})`);
    tipLines.push(covTxt);
    countsEl.title = tipLines.join('\n');
  } else {
    countsEl.textContent =
      `${(DAG.attempts || []).length} 次尝试 · ${(DAG.edges || []).length} 条边 · ${hasMeasuredTiming ? '实测耗时 ' + fmtDur(measuredTotalS) : covTxt}`;
    const unattrTipParts = [covTxt];
    if ((gp.unattributed_timed_attempts_s || 0) > 0) unattrTipParts.push(`阶段间未归类间隔: ${fmtDur(gp.unattributed_timed_attempts_s)}`);
    if ((gp.unattributed_untimed_attempts_s || 0) > 0) unattrTipParts.push(`未计时尝试推断活跃间隔: ${fmtDur(gp.unattributed_untimed_attempts_s)}（不计入实测耗时）`);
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
    if (DAG.selected_attempt_id) {
      parts.push(`✓ 交付: ${DAG.selected_attempt_id}`);
    }
    if (DAG.promoted_attempt_id) {
      const pGrp = cmpGroups.find(g => g.promoted_candidate_id === DAG.promoted_attempt_id);
      parts.push(`⬆ 晋升: ${DAG.promoted_attempt_id}${pGrp ? ' (' + pGrp.group_id + ')' : ''}`);
    }
    for (const g of cmpGroups) {
      const fVer = g.fastest_verified_candidate_id;
      const fRaw = g.fastest_candidate_id;
      if (fRaw) {
        if (fVer && fVer !== fRaw) {
          parts.push(`★ ${g.group_id}最快: ${fRaw}(未校验)/✓${fVer}`);
        } else if (fVer) {
          parts.push(`★ ${g.group_id}最快: ${fVer}`);
        } else {
          parts.push(`★ ${g.group_id}最快: ${fRaw}(未校验)`);
        }
      }
      tips.push(`${g.group_id} [${String(g.comparison_identity || '').slice(0, 8)}]: ${g.backend || '-'} / ${g.metric} / ${g.statistic}`);
    }
    if (parts.length) {
      bestEl.style.display = 'inline-flex';
      bestEl.textContent = parts.join(' · ');
      bestEl.title = tips.join('\n');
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
      parts.push(`⬆ 晋升: ${DAG.promoted_attempt_id}`);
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

  renderOhBar();
}

function fmtShortIso(iso) {
  if (!iso) return '未知';
  const s = String(iso);
  return s.replace('T', ' ').replace(/\.\d+/, '').replace('+00:00', 'Z');
}

function ohData() {
  return (DAG && typeof DAG.operator_harness === 'object' && DAG.operator_harness) ? DAG.operator_harness : null;
}

function renderOhBar() {
  const oh = ohData();
  const bar = document.getElementById('oh-bar');
  const isHarnessDag = Boolean(oh && state.view === 'dag');
  const btnBest = document.getElementById('btn-best');
  const btnRef = document.getElementById('btn-ref-edges');
  if (btnBest) btnBest.style.display = state.view === 'dag' ? '' : 'none';
  if (btnRef) {
    btnRef.style.display = state.view === 'dag' ? '' : 'none';
    if (isHarnessDag) {
      btnRef.textContent = '显示全部代码继承边';
      btnRef.classList.toggle('active', Boolean(state.showAllCodeEdges));
    } else {
      btnRef.textContent = '显示思路参考边';
      btnRef.classList.toggle('active', Boolean(state.showRefEdges));
    }
  }

  const leg = document.getElementById('dag-legend');
  if (leg) {
    if (isHarnessDag) {
      leg.innerHTML =
        '<div class="legend-item"><span class="legend-line" style="background:#14b8a6"></span>策略父子演进 (N*)</div>' +
        '<div class="legend-item"><span class="legend-line dashed-blue"></span>跨分支 / 选中代码继承 (code_from)</div>' +
        '<div class="legend-item">点外框看策略与知识 · 点内嵌子卡看候选与代码 Diff · 双击聚焦</div>';
    } else {
      leg.innerHTML =
        '<div class="legend-item"><span class="legend-line" style="background:#3b82f6"></span>code_from（实线=代码继承）</div>' +
        '<div class="legend-item"><span class="legend-line" style="background:#10b981"></span>absorbed（实线=融合优化）</div>' +
        '<div class="legend-item"><span class="legend-line dashed-blue"></span>motivated_by（虚线=仅思路参考）</div>' +
        '<div class="legend-item"><span class="legend-line dashed-red"></span>pivoted_from（虚线=失败转向）</div>' +
        '<div class="legend-item">滚轮定点缩放 · 拖拽移动 · 双击聚焦</div>';
    }
  }

  const tabMatrix = document.getElementById('tab-matrix');
  const mxGroups = (oh && Array.isArray(oh.comparison_groups)) ? oh.comparison_groups : [];
  if (tabMatrix) {
    tabMatrix.style.display = mxGroups.length > 0 ? '' : 'none';
    tabMatrix.textContent = mxGroups.length > 1 ? `同口径对照 (${mxGroups.length}组)` : '同口径对照';
  }
  if (!bar) return;
  if (!oh) {
    bar.style.display = 'none';
    return;
  }
  bar.style.display = 'flex';
  const proj = oh.project || {};
  const snodes = oh.strategy_nodes || [];
  const sruns = oh.standalone_runs || [];
  const kn = oh.knowledge || {};
  const warns = kn.warnings || [];
  const wmTxt = `水位 ${proj.upstream_event_count || 0} 事件${proj.last_upstream_event_id ? ' (' + proj.last_upstream_event_id + ')' : ''}`;
  const warnBtn = warns.length
    ? `<button type="button" class="oh-chip warn" data-open-warnings="1">⚠ ${warns.length} 条知识/漂移提醒</button>`
    : '<span class="oh-chip" style="color:#34d399;border-color:rgba(16,185,129,0.35)">✓ 知识校验正常</span>';
  bar.innerHTML = `
    <div class="oh-bar-group">
      <span class="oh-chip primary">项目 ${esc(proj.project_id || '')}</span>
      <span class="oh-chip">${esc(proj.tree_schema || 'search')}</span>
      ${proj.current_node ? `<button type="button" class="oh-chip-btn teal" data-strategy-id="${esc(proj.current_node)}">当前策略: ${esc(proj.current_node)}</button>` : ''}
      <span>策略 ${snodes.length} · 候选 ${(DAG.attempts || []).length} · 独立Run ${sruns.length} · Hot ${(kn.hot || []).length} · Cooled ${(kn.cooled || []).length}</span>
    </div>
    <div class="oh-bar-group">
      <span>${esc(wmTxt)}</span>
      <span title="离线页面反映上次 sync-harness 检查时的快照状态">截至上次同步 ${esc(fmtShortIso(proj.synced_at || kn.checked_at))}</span>
      ${warnBtn}
    </div>`;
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
      const sn = (ohData().strategy_nodes || []).find(n => n.id === ownerNid);
      if (sn && (sn.candidate_ids || []).length > 4) state.expandedStrategies[ownerNid] = true;
    }
  } else if (state.foldLeaves && terminalLeaves().has(id)) {
    state.foldLeaves = false;
  }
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
  state.view = v;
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
  if (v === 'timeline') renderTimeline();
  if (v === 'profiling') renderProfiling();
  if (v === 'matrix') renderMatrix();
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
  if (ohData() && state.view === 'dag') {
    state.showAllCodeEdges = !state.showAllCodeEdges;
    renderOhBar();
    renderDag();
    return;
  }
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

// Delegated click & double-click handlers for attempt / strategy selection (avoids inline JS interpolation / XSS)
const ohBarEl = document.getElementById('oh-bar');
if (ohBarEl) {
  ohBarEl.addEventListener('click', e => {
    const warnBtn = e.target.closest('[data-open-warnings]');
    if (warnBtn) { openWarningsDrawer(); return; }
    const stratBtn = e.target.closest('[data-strategy-id]');
    if (stratBtn) { selectStrategy(stratBtn.getAttribute('data-strategy-id'), true); }
  });
}
document.getElementById('nodes-layer').addEventListener('click', e => {
  if (state.spaceDown) return;
  // Innermost target wins: fold toggle -> embedded candidate sub-card -> outer strategy card.
  const expandBtn = e.target.closest('[data-expand-strategy]');
  if (expandBtn) {
    const nid = expandBtn.getAttribute('data-expand-strategy');
    if (nid) {
      state.expandedStrategies[nid] = !state.expandedStrategies[nid];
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
document.getElementById('nodes-layer').addEventListener('mouseover', e => {
  if (!ohData() || state.view !== 'dag') return;
  const sub = e.target.closest('.cand-subcard[data-attempt-id]');
  const nextHover = sub ? sub.getAttribute('data-attempt-id') : null;
  if (nextHover !== state.hoveredCandId) {
    state.hoveredCandId = nextHover;
    if (typeof renderUnifiedSvgEdges === 'function') renderUnifiedSvgEdges();
  }
});
document.getElementById('nodes-layer').addEventListener('mouseleave', () => {
  if (!ohData() || state.hoveredCandId == null) return;
  state.hoveredCandId = null;
  if (typeof renderUnifiedSvgEdges === 'function') renderUnifiedSvgEdges();
});
document.getElementById('drawer-body').addEventListener('click', e => {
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
  const fl = foldableStrategyLeaves();
  state.foldLeaves = fl.size >= 3 && fl.size < (ohData().strategy_nodes || []).length;
  const defCand = defaultSelectedAttemptId();
  if (defCand) {
    state.selection = { kind: 'attempt', id: defCand };
  } else if ((ohData().strategy_nodes || []).length) {
    const defStrat = (ohData().project && ohData().project.current_node) || ohData().strategy_nodes[0].id;
    state.selection = { kind: 'strategy', id: defStrat };
  }
} else {
  state.foldLeaves = terminalLeaves().size >= 3 && terminalLeaves().size < (DAG.attempts || []).length;
  const defId = defaultSelectedAttemptId();
  if (defId && !(state.foldLeaves && terminalLeaves().has(defId))) {
    state.selection = { kind: 'attempt', id: defId };
  }
}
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
      const ohChanged = JSON.stringify(fresh.operator_harness || null)
        !== JSON.stringify(DAG.operator_harness || null);
      if (fresh.event_count !== DAG.event_count || ohChanged) {
        DAG = fresh;
        reconcileSelectionAfterRefresh();
        renderAll();
      }
    } catch (_) {}
  }, 2000);
}
