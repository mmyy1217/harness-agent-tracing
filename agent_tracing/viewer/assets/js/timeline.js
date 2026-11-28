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
    el.innerHTML = '<div class="empty-state">暂无计时区间。运行时用 agent-trace run 包装每个阶段，或用 phase start/end 记录编辑和分析。</div>';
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
    const dur = measuredAttemptDur(att);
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

