function fmtClock(ms) {
  if (!isFinite(ms)) return '';
  const d = new Date(ms);
  const pad = n => String(n).padStart(2, '0');
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

const TL_SESSION_W = 248;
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

function runActivity(run) {
  const stages = {
    'prepare-environment': '准备环境', 'establish-baseline': '确定评测基线',
    'port-baseline': '移植基线', analysis: '分析优化方案', develop: '开发候选',
  };
  const operations = {'verify-only': '复测候选', 'collect-only': '采集诊断数据', 'implement-and-validate': '开发与验证'};
  const activity = operations[run.operation] || stages[run.stage] || run.stage || '任务';
  const outputs = run.produced_candidate_ids || [];
  const candidates = [run.input_candidate_id, outputs.join('、')].filter(Boolean).join(' → ');
  return [activity, candidates || run.evaluated_candidate_id].filter(Boolean).join(' · ');
}

const workerPhaseLabels = {
  guard_compile: '设备外层日志 JIT 编译', setup: '加载评测计划与模块', cleanup: '同步与释放资源', prepare: '准备输入与资源', compile: 'JIT 编译', accuracy: '精度校验', benchmark: '正式测速',
  fallback: 'Fallback 检查', profile: 'Profiler 采集', diagnostics: '诊断采集', transfer: '传输', guard: '守卡', analysis: '分析', edit: '修改代码', report: '整理结果',
};

function phaseStatusLabel(status) {
  return ({unobserved: '未观测到边界', end_unknown: '只有开始记录', failed: '失败', interrupted: '中断', completed: '完成'})[status] || status || '';
}

function observedPhaseLabel(span) {
  if (span.source === 'tilelang_bench' && span.phase === 'benchmark') return '成对测速';
  const key = span.scope === 'guard' && span.phase === 'compile' ? 'guard_compile' : span.phase;
  return workerPhaseLabels[key] || key;
}

function requestPurpose(run, job) {
  if ((run.receipt_spans || []).some(r => r.matched_job_id === job.job_id)) {
    return `执行评测${run.evaluated_candidate_id ? ' · ' + run.evaluated_candidate_id : ''}`;
  }
  return job.observation?.purpose || (job.pool === 'device' ? '设备执行请求（用途未记录）' : '进程执行请求（用途未记录）');
}

function taskClockRange(start, end, fallback) {
  const a = new Date(start), b = new Date(end);
  const differentDays = start && end && a.toDateString() !== b.toDateString();
  const label = d => (differentDays ? d.toLocaleDateString() + ' ' : '') + fmtClock(d.getTime());
  return (start ? label(a) : '起点未知') + '–' + (end ? label(b) : fallback);
}

function phaseDuration(seconds) {
  if (!Number.isFinite(seconds)) return '耗时未知';
  if (seconds > 0 && seconds < 0.01) return (seconds * 1000).toPrecision(2) + ' ms';
  return seconds >= 60 ? fmtDur(seconds) : seconds.toFixed(2) + ' s';
}

function phaseTotals(run) {
  const totals = new Map();
  const notes = new Set();
  for (const span of run.phase_spans || []) {
    const name = observedPhaseLabel(span) + (span.source === 'tilelang_bench' ? '（本地 bench）' : '');
    if (span.status === 'unobserved') {
      notes.add(span.reason === 'info_disabled' ? '未观测到编译（INFO 日志关闭）' : '未观测到编译边界');
      continue;
    }
    if (span.status === 'end_unknown') {
      notes.add(name + '已开始，结束时间未知');
      continue;
    }
    if (span.inside_phase || !Number.isFinite(span.duration_s)) continue;
    const total = totals.get(name) || { seconds: 0, nested: null, approximate: false };
    total.seconds += span.duration_s;
    if (span.compile_wall_s != null) total.nested = (total.nested || 0) + span.compile_wall_s;
    total.approximate ||= span.source === 'jit_log_seconds';
    totals.set(name, total);
  }
  const labels = [...totals].map(([name, v]) => {
    const value = v.approximate ? '约 ' + Math.round(v.seconds) + ' s' : phaseDuration(v.seconds);
    const included = v.nested == null ? '' : '（其中编译 ' + phaseDuration(v.nested) + '）';
    return name + ' ' + value + included;
  });
  return [...labels, ...notes].join(' · ');
}

function livePhaseText(run) {
  return (run.live_phases || []).map(s => {
    const name = [workerPhaseLabels[s.phase] || s.phase, s.case_id].filter(Boolean).join(' · ');
    const expired = Number.isFinite(s.observed_at) && Date.now() / 1000 - s.observed_at > 12;
    const stale = s.stale || expired || !state.liveEnabled || state.liveDisconnected
      || (DAG.preview_health && DAG.preview_health.state !== 'current');
    const clock = Number.isFinite(s.observed_at) ? ' · ' + new Date(s.observed_at * 1000).toLocaleString() : '';
    return (stale ? '最后观察到' : '正在') + name + ' · 已观察 ' + phaseDuration(s.elapsed_s)
      + (stale ? clock + '（等待新回执）' : '');
  }).join(' / ');
}

function livePhaseLabel(run) {
  const text = livePhaseText(run);
  return `<div class="tl-task-clock" data-live-phases="${esc(run.run_id)}" ${text ? '' : 'hidden'}>${esc(text)}</div>`;
}

function refreshLivePhases(dag) {
  const runs = new Map((dag.operator_harness?.execution_timeline?.runs || []).map(r => [r.run_id, r]));
  for (const el of document.querySelectorAll('[data-live-phases]')) {
    const text = livePhaseText(runs.get(el.dataset.livePhases) || {});
    el.textContent = text;
    el.hidden = !text;
  }
}

// Partition the task window by observed request and reservation boundaries (parallel windows count once).
function taskIntervals(run) {
  const start = Date.parse(run.admitted_at), end = Date.parse(run.ended_at);
  if (!(end > start)) return [];
  const windows = [];
  function add(a, b, label) {
    const s = Math.max(start, Date.parse(a)), e = Math.min(end, Date.parse(b));
    if (e > s) windows.push({ s, e, label });
  }
  for (const activity of run.coordinator_activities || []) add(activity.started_at, activity.ended_at, activity.label);
  for (const j of run.jobs || []) add(j.intent_at, j.terminal_at, requestPurpose(run, j) + ' · ' + j.job_id);
  for (const r of run.reservations || []) add(r.reserved_at, r.settled_at, '资源已预留');
  const edges = [...new Set([start, end, ...windows.flatMap(w => [w.s, w.e])])].sort((a,b) => a-b);
  return edges.slice(1).map((e, i) => {
    const s = edges[i], labels = [...new Set(windows.filter(w => w.s <= s && w.e >= e).map(w => w.label))];
    if (labels.length === 1 && labels[0] === '资源已预留') labels.push('内部活动未计时');
    return {s, e, label: labels.join(' · ') || '任务已派发，内部活动未计时'};
  });
}

function renderSliceActivities(axis, time) {
  const active = axis.allSpans.filter(sp => sp.startMs <= time && (time < sp.endMs || ((sp.open || sp.isPoint) && time === sp.endMs)));
  if (!active.length) return '此刻没有可定位的活动记录';
  return active.map(sp => {
    const owner = sp.runId || sp.attemptId;
    let label = sp.label || phaseLabel(sp.phase);
    if (sp.layer === 'reservation') label = '预留资源 · ' + (sp.res.pool || sp.res.reservation_id);
    if (sp.layer === 'job') label = sp.label + ' · ' + sp.job.job_id;
    if (sp.layer === 'receipt') label = '验证回执 · ' + sp.rec.request_id;
    const end = sp.open ? '未收到结束记录' : fmtClock(sp.endMs);
    return `<span><b>${esc(owner)}</b>　${esc(label)}　<time>${esc(fmtClock(sp.startMs))}–${esc(end)}</time></span>`;
  }).join('');
}

function renderTimelinePlayheadStatusHtml() {
  const axis = state.tlAxis;
  if (!axis || state.tlPlayheadMs == null || !isFinite(state.tlPlayheadMs)) {
    return '<span class="pill" title="点击时间线任意位置放置时间截面线，双指捏合或 Ctrl+滚轮将围绕截面线缩放">点击放置截面线 · 双指/Ctrl+滚轮缩放</span>';
  }
  const t = Math.max(axis.minMs, Math.min(axis.maxMs, state.tlPlayheadMs));
  const rel = fmtTimecode((t - axis.minMs) / 1000);
  const abs = fmtClock(t);
  const zoomStr = state.tlZoom >= 10 ? `${Math.round(state.tlZoom)}x` : `${state.tlZoom.toFixed(1).replace(/\.0$/, '')}x`;
  return `<span class="pill" style="border-color:rgba(244,63,94,0.55);color:var(--day-rose, #fda4af);background:rgba(244,63,94,0.12)" title="当前缩放围绕截面线锁定（←/→ 微调，Esc 清除）">截面 ${esc(rel)} (${esc(abs)}) · ${esc(zoomStr)} <button type="button" data-tl-clear-playhead="1" style="margin-left:4px;padding:0 4px;border:none;background:transparent;color:var(--day-rose, #fda4af);font-size:11px;cursor:pointer">✕</button></span>`;
}

function updateTimelinePlayheadDom() {
  const axis = state.tlAxis;
  const activities = document.getElementById('tl-slice-activities');
  if (activities) {
    activities.hidden = !axis || state.tlPlayheadMs == null;
    if (!activities.hidden) activities.innerHTML = renderSliceActivities(axis, state.tlPlayheadMs);
  }
  const line = document.getElementById('tl-playhead-line');
  const cap = document.getElementById('tl-playhead-cap');
  const statusEl = document.getElementById('tl-playhead-status');
  if (statusEl) statusEl.innerHTML = renderTimelinePlayheadStatusHtml();
  if (!axis || !line || !cap || state.tlPlayheadMs == null || !isFinite(state.tlPlayheadMs)) {
    if (line) line.style.display = 'none';
    if (cap) cap.style.display = 'none';
    return;
  }
  const t = Math.max(axis.minMs, Math.min(axis.maxMs, state.tlPlayheadMs));
  const x = axis.timeToX(t);
  line.style.display = 'block';
  line.style.left = `${(TL_SESSION_W + x).toFixed(2)}px`;
  cap.style.display = 'block';
  cap.style.left = `${x.toFixed(2)}px`;
  const tag = cap.querySelector('.tl-playhead-tag');
  if (tag) {
    tag.textContent = `${fmtTimecode((t - axis.minMs) / 1000)} · ${fmtClock(t)}`;
    tag.classList.toggle('flip-left', x > axis.trackW - 140);
  }
}

function updateTimelineHoverDom(clientX) {
  const axis = state.tlAxis;
  const scroller = document.querySelector('#timeline-view .tl-scroll');
  const line = document.getElementById('tl-hover-line');
  const tag = document.getElementById('tl-hover-tag');
  if (!axis || !scroller || !line || !tag || clientX == null) {
    if (line) line.style.display = 'none';
    if (tag) tag.style.display = 'none';
    state.tlHoverMs = null;
    return;
  }
  const rect = scroller.getBoundingClientRect();
  const trackX = clientX - rect.left + scroller.scrollLeft - TL_SESSION_W;
  if (trackX < 0 || trackX > axis.trackW) {
    line.style.display = 'none';
    tag.style.display = 'none';
    state.tlHoverMs = null;
    return;
  }
  const t = axis.xToTime(trackX);
  state.tlHoverMs = t;
  line.style.display = 'block';
  line.style.left = `${(TL_SESSION_W + trackX).toFixed(2)}px`;
  tag.style.display = 'block';
  tag.textContent = `${fmtTimecode((t - axis.minMs) / 1000)} (${fmtClock(t)})`;
  const flip = trackX > axis.trackW - 145;
  tag.classList.toggle('flip-left', flip);
  tag.style.left = flip ? 'auto' : `${(trackX + 6).toFixed(1)}px`;
  tag.style.right = flip ? `${Math.max(4, axis.trackW - trackX + 6).toFixed(1)}px` : 'auto';
}

function setTimelinePlayheadAtClientX(clientX) {
  const axis = state.tlAxis;
  const scroller = document.querySelector('#timeline-view .tl-scroll');
  if (!axis || !scroller) return;
  const rect = scroller.getBoundingClientRect();
  const trackX = Math.max(axis.startX, Math.min(axis.endX, clientX - rect.left + scroller.scrollLeft - TL_SESSION_W));
  state.tlPlayheadMs = axis.xToTime(trackX);
  updateTimelinePlayheadDom();
}

function applyTimelineZoom(factor, clientX) {
  const axis = state.tlAxis;
  const scroller = document.querySelector('#timeline-view .tl-scroll');
  if (!axis || !scroller || !isFinite(factor) || factor <= 0) return;
  const nextZoom = Math.max(TL_MIN_ZOOM, Math.min(TL_MAX_ZOOM, state.tlZoom * factor));
  if (Math.abs(nextZoom - state.tlZoom) < 1e-4) return;

  const rect = scroller.getBoundingClientRect();
  const visibleW = Math.max(120, scroller.clientWidth - TL_SESSION_W);
  let anchorMs = null;
  let anchorScreenX = null;

  if (state.tlPlayheadMs != null && isFinite(state.tlPlayheadMs)) {
    anchorMs = Math.max(axis.minMs, Math.min(axis.maxMs, state.tlPlayheadMs));
    const curX = axis.timeToX(anchorMs) - scroller.scrollLeft;
    anchorScreenX = (curX >= 0 && curX <= visibleW) ? curX : visibleW * 0.5;
  } else if (clientX != null && isFinite(clientX)) {
    const localX = clientX - rect.left - TL_SESSION_W;
    anchorScreenX = Math.max(0, Math.min(visibleW, localX));
    anchorMs = axis.xToTime(anchorScreenX + scroller.scrollLeft);
  } else {
    anchorScreenX = visibleW * 0.5;
    anchorMs = axis.xToTime(anchorScreenX + scroller.scrollLeft);
  }

  state.tlZoom = nextZoom;
  renderTimeline({ anchorMs, anchorScreenX });
  if (clientX != null) updateTimelineHoverDom(clientX);
}

function scheduleTimelineZoom(factor, clientX) {
  if (!isFinite(factor) || factor <= 0) return;
  state.tlPendingZoomFactor *= factor;
  if (clientX != null && isFinite(clientX)) state.tlPendingZoomClientX = clientX;
  if (state.tlZoomRafId != null) return;
  const flush = () => {
    state.tlZoomRafId = null;
    const f = state.tlPendingZoomFactor;
    const cx = state.tlPendingZoomClientX;
    state.tlPendingZoomFactor = 1;
    state.tlPendingZoomClientX = null;
    if (Math.abs(f - 1) > 1e-4) applyTimelineZoom(f, cx);
  };
  if (typeof requestAnimationFrame === 'function') state.tlZoomRafId = requestAnimationFrame(flush);
  else flush();
}

function resetTimelineView() {
  state.tlZoom = 1;
  renderTimeline({ resetScroll: true });
}

function renderTimelineEngine(el, opts, config) {
  const options = opts || {};
  const allSpans = config.allSpans || [];
  const rows = config.rows || [];
  const legendItems = config.legendItems || [];
  const cornerLabel = config.cornerLabel || `Session (${rows.length})`;
  const rightMetaHtml = config.rightMetaHtml || '';
  const bottomHtml = config.bottomHtml || '';

  if (!allSpans.length) {
    state.tlAxis = null;
    if (config.allowUntimedRows && rows.length) {
      const untimedRowsHtml = rows.map(r => r.renderRow(null, '', 360)).join('');
      el.innerHTML = `<div class="tl-toolbar"><div class="tl-legend">${legendItems.join('')}</div><div class="tl-controls">${rightMetaHtml}</div></div>
        <div class="tl-scroll"><div class="tl-grid-wrap" style="width:${TL_SESSION_W + 360}px">
          <div class="tl-ruler-row"><div class="tl-corner"><span>${esc(cornerLabel)}</span><span>耗时</span></div><div class="tl-ruler-track" style="width:360px"></div></div>
          ${untimedRowsHtml}
        </div>${bottomHtml ? `<div class="tl-bottom">${bottomHtml}</div>` : ''}</div>`;
      return;
    }
    el.innerHTML = config.emptyHtml || '<div class="empty-state">暂无计时区间。运行时用 harness-tracer run 包装每个阶段，或用 phase start/end 记录编辑和分析。</div>';
    return;
  }

  const minMs = Math.min(...allSpans.map(s => s.startMs));
  const maxMs = Math.max(...allSpans.map(s => s.endMs));
  const totalSpanSec = Math.max(0.1, (maxMs - minMs) / 1000);

  if (state.tlPlayheadMs != null && isFinite(state.tlPlayheadMs)) {
    state.tlPlayheadMs = Math.max(minMs, Math.min(maxMs, state.tlPlayheadMs));
  }

  const boundarySet = new Set([minMs, maxMs]);
  for (const sp of allSpans) {
    boundarySet.add(sp.startMs);
    boundarySet.add(sp.endMs);
  }
  const boundaries = [...boundarySet].sort((a, b) => a - b);

  const sweepEvents = [];
  for (const sp of allSpans) {
    if (sp.isPoint || ['gap', 'run'].includes(sp.layer)) continue;
    const lbl = sp.sweepLabel || `${sp.attemptId || sp.runId || ''}(${phaseLabel(sp.phase)})`;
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
    const compressThreshold = 12;
    const compressed = Boolean(state.tlCompressGaps && !active && dtSec > compressThreshold);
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

  const tickStepSec = pickNiceTickStep(92 / Math.max(0.001, pxPerSec));
  const tickStepMs = tickStepSec * 1000;
  const gridTicks = [];
  let lastTickX = -999;
  const breakBands = [];
  const tickLabel = ms => config.wallClock && tickStepSec >= 1
    ? fmtClock(ms)
    : fmtTickLabel((ms - minMs) / 1000, tickStepSec);

  for (const sg of axisSegs) {
    if (sg.compressed) {
      breakBands.push(sg);
      lastTickX = sg.x1;
      continue;
    }
    if (sg.x0 - lastTickX >= 78) {
      gridTicks.push({ x: sg.x0, label: tickLabel(sg.s) });
      lastTickX = sg.x0;
    }
    const firstMultiple = Math.ceil((sg.s - minMs) / tickStepMs) * tickStepMs;
    for (let relMs = firstMultiple; minMs + relMs < sg.e; relMs += tickStepMs) {
      const tms = minMs + relMs;
      if (tms <= sg.s) continue;
      const tx = sg.x0 + ((tms - sg.s) / (sg.e - sg.s)) * sg.w;
      if (tx - lastTickX >= 74 && sg.x1 - tx >= 24) {
        gridTicks.push({ x: tx, label: tickLabel(tms) });
        lastTickX = tx;
      }
    }
  }
  if (endX - lastTickX >= 58) {
    gridTicks.push({ x: endX, label: tickLabel(maxMs) });
  }

  function breakTipAttrs(sg) {
    const kindTxt = sg.active ? '已折叠超长连续时段' : '已折叠无区间记录时段';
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

  const ctx = { minMs, maxMs, timeToX, spanCrossesBreak };
  const rowsHtml = rows.map(r => r.renderRow(ctx, bgGridHtml, trackW)).join('');

  const toolbarHtml = `
    <div class="tl-legend">${legendItems.join('')}</div>
    <div class="tl-controls">
      <span id="tl-playhead-status">${renderTimelinePlayheadStatusHtml()}</span>
      ${rightMetaHtml}
      <span class="pill" title="协调者时间轴总跨度">${esc(fmtClock(minMs))} → ${esc(fmtClock(maxMs))} (${fmtDur((maxMs - minMs) / 1000)})</span>
      <button type="button" class="${state.tlCompressGaps ? 'active' : ''}" data-tl-compress="1">折叠空白时段</button>
      <button type="button" data-tl-fit="1" title="重置缩放并适应窗口 (0)">适应视图</button>
    </div>
    <div id="tl-slice-activities" class="tl-slice-activities" aria-label="截面活动" hidden></div>`;

  const gridInnerHtml = `
    <div class="tl-ruler-row">
      <div class="tl-corner"><span>${esc(cornerLabel)}</span><span>${config.wallClock ? '本地时间' : '耗时'}</span></div>
      <div class="tl-ruler-track" style="width:${trackW}px">${rulerHtml}</div>
    </div>
    ${rowsHtml}
    <div id="tl-hover-line" class="tl-hover-line" style="display:none"></div>
    <div id="tl-playhead-line" class="tl-playhead-line" style="display:none"></div>`;

  let toolbarEl = el.querySelector(':scope > .tl-toolbar');
  let scrollerEl = el.querySelector(':scope > .tl-scroll');
  let gridWrapEl = scrollerEl ? scrollerEl.querySelector(':scope > .tl-grid-wrap') : null;
  let bottomEl = scrollerEl ? scrollerEl.querySelector(':scope > .tl-bottom') : null;
  if (!toolbarEl || !scrollerEl || !gridWrapEl) {
    el.innerHTML = `<div class="tl-toolbar"></div><div class="tl-scroll"><div class="tl-grid-wrap"></div><div class="tl-bottom" style="display:none"></div></div>`;
    toolbarEl = el.querySelector(':scope > .tl-toolbar');
    scrollerEl = el.querySelector(':scope > .tl-scroll');
    gridWrapEl = scrollerEl.querySelector(':scope > .tl-grid-wrap');
    bottomEl = scrollerEl.querySelector(':scope > .tl-bottom');
  } else if (!bottomEl) {
    bottomEl = document.createElement('div');
    bottomEl.className = 'tl-bottom';
    scrollerEl.appendChild(bottomEl);
  }
  toolbarEl.innerHTML = toolbarHtml;
  gridWrapEl.style.width = `${TL_SESSION_W + trackW}px`;
  gridWrapEl.innerHTML = gridInnerHtml;
  if (bottomEl) {
    bottomEl.innerHTML = bottomHtml;
    bottomEl.style.display = bottomHtml ? 'block' : 'none';
  }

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

function renderHarnessTimingSectionHtml(tl) {
  const runs = Array.isArray(tl && tl.runs) ? tl.runs : [];
  if (!runs.length) return '';
  const summary = (tl && tl.summary) || {};
  const timedRuns = runs.filter(r => r && r.timing_status === 'timed' && r.duration_s != null && Number(r.duration_s) >= 0);
  const untimedRuns = runs.filter(r => !r || r.timing_status !== 'timed' || r.duration_s == null || Number(r.duration_s) < 0);
  const totalRunSec = timedRuns.reduce((s, r) => s + Number(r.duration_s || 0), 0);
  const rawWallSpan = summary.wall_clock_span_s != null ? summary.wall_clock_span_s : summary.wall_span_s;
  const wallSpanSec = (timedRuns.length && rawWallSpan != null && Number(rawWallSpan) >= 0) ? Number(rawWallSpan) : null;

  let totalJobSec = 0;
  let totalJobCount = 0;
  let timedJobCount = 0;
  let conflictJobCount = 0;
  let totalRecSec = 0;
  let totalRecCount = 0;
  let timedRecCount = 0;
  const stageTotals = new Map();
  const nodeTotals = new Map();

  for (const r of runs) {
    const jobs = Array.isArray(r.jobs) ? r.jobs : [];
    const recs = Array.isArray(r.receipt_spans) ? r.receipt_spans : [];
    for (const j of jobs) {
      totalJobCount += 1;
      if (j && j.duration_s != null && Number(j.duration_s) >= 0) {
        totalJobSec += Number(j.duration_s);
        timedJobCount += 1;
      }
      const om = describeJobOutcome(j, recs);
      if (om.hasExplicitConflict) conflictJobCount += 1;
    }
    for (const rec of recs) {
      totalRecCount += 1;
      if (rec && rec.duration_s != null && Number(rec.duration_s) >= 0) {
        totalRecSec += Number(rec.duration_s);
        timedRecCount += 1;
      }
    }
    if (r.timing_status === 'timed' && r.duration_s != null && Number(r.duration_s) >= 0) {
      const dur = Number(r.duration_s);
      const stgKey = r.stage || 'other';
      const stgCur = stageTotals.get(stgKey) || { sec: 0, count: 0 };
      stgCur.sec += dur;
      stgCur.count += 1;
      stageTotals.set(stgKey, stgCur);

      const nodeKey = r.search_node_id || '(未归属)';
      const nodeCur = nodeTotals.get(nodeKey) || { sec: 0, count: 0 };
      nodeCur.sec += dur;
      nodeCur.count += 1;
      nodeTotals.set(nodeKey, nodeCur);
    }
  }

  const rankedRuns = [...timedRuns].sort((a, b) => Number(b.duration_s || 0) - Number(a.duration_s || 0));
  const topRun = rankedRuns[0] || null;
  const stageRows = [...stageTotals.entries()].sort((a, b) => b[1].sec - a[1].sec);
  const nodeRows = [...nodeTotals.entries()].sort((a, b) => b[1].sec - a[1].sec);
  const stagePalette = {
    analysis: 'var(--day-purple, #a78bfa)',
    develop: '#3b82f6',
    validate: '#10b981',
    eval: '#10b981',
    profile: '#f59e0b',
    other: '#64748b',
  };
  const stageColor = s => stagePalette[String(s || '').toLowerCase()] || 'var(--day-blue, #60a5fa)';

  const concTxt = (wallSpanSec && wallSpanSec > 0 && totalRunSec > wallSpanSec * 1.05)
    ? `并发度 ${(totalRunSec / wallSpanSec).toFixed(1)}x`
    : (wallSpanSec != null ? '协调者首尾跨度' : '缺少起止时间');

  const kpiCards = `
    <div class="tl-kpi-row">
      <div class="kpi-card">
        <div class="kpi-label">任务调度时长之和</div>
        <div class="kpi-value">${timedRuns.length ? esc(fmtDur(totalRunSec)) : '未计时'}</div>
        <div class="kpi-sub">已计时 ${timedRuns.length} / ${runs.length} runs${untimedRuns.length ? `（${untimedRuns.length} 未计入）` : ''}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">时间轴跨度 (wall span)</div>
        <div class="kpi-value">${wallSpanSec != null ? esc(fmtDur(wallSpanSec)) : '-'}</div>
        <div class="kpi-sub">${esc(concTxt)}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">执行请求与进程回执</div>
        <div class="kpi-value">${timedJobCount > 0 ? esc(fmtDur(totalJobSec)) : (timedRecCount > 0 ? esc(fmtDur(totalRecSec)) : '-')}</div>
        <div class="kpi-sub">${totalJobCount} 个请求 · ${totalRecCount} 份回执${timedRecCount > 0 && timedJobCount > 0 ? `（回执合计 ${esc(fmtDur(totalRecSec))}）` : ''}${conflictJobCount ? ` · ⚠ ${conflictJobCount} 冲突` : ''}</div>
      </div>
      <div class="kpi-card"${topRun ? ` data-run-id="${esc(topRun.run_id)}" style="cursor:pointer"` : ''}>
        <div class="kpi-label">最长任务调度窗</div>
        <div class="kpi-value">${topRun ? esc(fmtDur(topRun.duration_s)) : '-'}</div>
        <div class="kpi-sub">${topRun ? `${esc(topRun.run_id)} · ${esc(topRun.stage || '-')}${topRun.search_node_id ? ' · ' + esc(topRun.search_node_id) : ''}` : '无已计时 run'}</div>
      </div>
    </div>`;

  if (!timedRuns.length) {
    return `
      <div class="tl-bottom-head">
        <span>耗时分析 (runs · stage · device)</span>
        <span class="pill">0 / ${runs.length} runs 已计时</span>
      </div>
      ${kpiCards}
      <div style="font-size:12px;color:var(--muted);margin-top:8px">当前 ${runs.length} 条 runs 均未记录完整调度起止时刻（timing_status != timed），不估算总耗时。</div>`;
  }

  const renderDistBars = (entries, isNode) => entries.map(([key, info]) => {
    const pct = totalRunSec > 0 ? Math.round((info.sec / totalRunSec) * 100) : 0;
    const barColor = isNode ? '#14b8a6' : stageColor(key);
    const labelHtml = isNode && key !== '(未归属)'
      ? `<button type="button" class="oh-chip-btn teal" data-strategy-id="${esc(key)}" style="padding:1px 6px;font-size:11px">${esc(key)}</button>`
      : `<span style="font-family:monospace;font-weight:600;color:var(--text-bright)">${esc(key)}</span>`;
    return `<div style="display:flex;align-items:center;gap:8px;margin-bottom:7px;font-size:12px">
      <div style="width:92px;flex-shrink:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${labelHtml}</div>
      <div class="bar-track" style="flex:1"><div class="bar-fill" style="width:${Math.max(2, pct)}%;background:${barColor}"></div></div>
      <div style="width:118px;flex-shrink:0;text-align:right;font-family:monospace;font-size:11px;color:var(--muted)">
        <b style="color:var(--text-bright)">${esc(fmtDur(info.sec))}</b> · ${pct}% (${info.count})
      </div>
    </div>`;
  }).join('');

  const gaps = [...(summary.task_window_gaps || [])].sort((a, b) => b.duration_s - a.duration_s);
  const milestones = {'release-workspace': '释放工作区', 'control-extend': '调整控制预算', enqueue: '任务入队'};
  const gapDetails = gaps.length ? `<details class="prof-card"><summary>已完成任务之间的空档 · ${gaps.length} 段</summary>
    ${gaps.map(g => `<div class="item-meta">${esc(fmtClock(Date.parse(g.started_at)))}–${esc(fmtClock(Date.parse(g.ended_at)))}
      · ${esc(phaseDuration(g.duration_s))} · ${g.events.length ? g.events.map(e => esc(fmtClock(Date.parse(e.at)) + ' ' + (milestones[e.operation] || e.operation))).join('，') : '无协调者事件'}</div>`).join('')}
    </details>` : '';
  const maxRunSec = Math.max(0.001, Number((topRun && topRun.duration_s) || 0));
  const tableRows = rankedRuns.slice(0, 15).map(r => {
    const dur = Number(r.duration_s || 0);
    const pct = Math.max(2, Math.round((dur / maxRunSec) * 100));
    const timedJobs = (r.jobs || []).filter(j => j && j.duration_s != null && Number(j.duration_s) >= 0);
    const jDur = timedJobs.reduce((s, j) => s + Number(j.duration_s || 0), 0);
    const timedRecs = (r.receipt_spans || []).filter(sp => sp && sp.duration_s != null && Number(sp.duration_s) >= 0);
    const recDur = timedRecs.reduce((s, sp) => s + Number(sp.duration_s || 0), 0);
    const stTxt = r.disposition ? `closed:${r.disposition}` : (r.lifecycle_status || 'accepted');
    const candRoles = formatRunCandRolesHtml(r);
    return `<tr data-run-id="${esc(r.run_id)}" style="cursor:pointer">
      <td><b style="color:var(--day-blue, #93c5fd)">${esc(r.run_id)}</b></td>
      <td>${r.search_node_id ? `<button type="button" class="oh-chip-btn teal" data-strategy-id="${esc(r.search_node_id)}" style="padding:1px 6px;font-size:10.5px">${esc(r.search_node_id)}</button>` : '<span style="color:var(--muted)">-</span>'}</td>
      <td><code>${esc(r.stage || '-')}${r.operation ? ' / ' + esc(r.operation) : ''}</code></td>
      <td>${candRoles || '<span style="color:var(--muted)">-</span>'}</td>
      <td>
        <div style="display:flex;align-items:center;gap:6px">
          <div class="bar-track" style="width:76px;flex-shrink:0"><div class="bar-fill" style="width:${pct}%;background:${stageColor(r.stage)}"></div></div>
          <span style="font-family:monospace;font-weight:700;color:var(--text-bright)">${esc(fmtDur(dur))}</span>
        </div>
      </td>
      <td style="font-family:monospace;color:var(--muted)">${timedJobs.length ? esc(fmtDur(jDur)) : '-'}</td>
      <td style="font-family:monospace;color:var(--muted)">${timedRecs.length ? esc(fmtDur(recDur)) : '-'}</td>
      <td><span class="status-badge ${statusClass(r.lifecycle_status)}">${esc(stTxt)}</span></td>
    </tr>`;
  }).join('');

  return `
    <div class="tl-bottom-head">
      <span>耗时分析 (runs · stage · device)</span>
      <span class="pill">已计时 ${timedRuns.length} / ${runs.length} runs</span>
    </div>
    ${kpiCards}
    ${gapDetails}
    <div class="tl-timing-grid">
      <div class="prof-card">
        <div class="prof-card-title">按 stage 耗时分布</div>
        ${renderDistBars(stageRows, false)}
      </div>
      <div class="prof-card">
        <div class="prof-card-title">按 search_node 耗时分布</div>
        ${renderDistBars(nodeRows, true)}
      </div>
    </div>
    <div class="prof-card" style="margin-top:12px">
      <div class="prof-card-title" style="display:flex;justify-content:space-between;align-items:center">
        <span>Run 耗时明细（按调度时长降序，点击行查看 Run 详情）</span>
        ${rankedRuns.length > 15 ? `<span style="font-size:11px;color:var(--muted)">显示前 15 / ${rankedRuns.length} 条</span>` : ''}
      </div>
      <div style="overflow-x:auto">
        <table class="prof-table">
          <thead>
            <tr>
              <th>run_id</th>
              <th>search_node</th>
              <th>stage / operation</th>
              <th>candidates</th>
              <th>run 耗时</th>
              <th>执行请求</th>
              <th>进程回执</th>
              <th>status</th>
            </tr>
          </thead>
          <tbody>${tableRows}</tbody>
        </table>
      </div>
      ${untimedRuns.length ? `<div style="font-size:11px;color:var(--muted);margin-top:8px">另有 ${untimedRuns.length} 条未计时 run（${untimedRuns.map(r => esc(r.run_id)).join(', ')}），不计入上方总耗时。</div>` : ''}
    </div>`;
}

function renderHarnessTimeline(el, tl, opts) {
  const runs = tl.runs || [];
  const summary = tl.summary || {};
  const refEndMs = tl.reference_end_at ? Date.parse(tl.reference_end_at) : NaN;
  const allSpans = [];
  const usedOutcomes = new Map();
  let hasReservations = false;
  let hasAlignedReceipts = false;
  let hasBenchPhases = false;

  const rowModels = runs.map(run => {
    const bars = [];
    const runStartMs = run.admitted_at ? Date.parse(run.admitted_at) : NaN;
    const runEndMsRaw = run.ended_at ? Date.parse(run.ended_at) : NaN;
    const runEndMs = run.timing_status === 'timed'
      ? runEndMsRaw
      : (run.timing_status === 'open' && isFinite(runStartMs)
        ? (isFinite(refEndMs) && refEndMs >= runStartMs ? refEndMs : runStartMs)
        : NaN);

    if (isFinite(runStartMs) && isFinite(runEndMs) && runEndMs >= runStartMs) {
      const isPoint = runEndMs === runStartMs;
      const entry = {
        layer: 'run',
        runId: run.run_id,
        phase: run.phase || 'other',
        color: phaseColor(run.phase || 'other'),
        label: '任务跨度 · ' + runActivity(run),
        open: run.timing_status === 'open',
        isPoint,
        duration_s: run.duration_s,
        startMs: runStartMs,
        endMs: Math.max(runEndMs, runStartMs + 1),
        sweepLabel: `${run.run_id}(${run.stage})`,
      };
      bars.push(entry);
      allSpans.push(entry);
    }

    for (const res of (run.reservations || [])) {
      const sMs = res.reserved_at ? Date.parse(res.reserved_at) : NaN;
      const eMsRaw = res.settled_at ? Date.parse(res.settled_at) : NaN;
      const eMs = res.timing_status === 'timed'
        ? eMsRaw
        : (res.timing_status === 'open' && isFinite(sMs)
          ? (isFinite(refEndMs) && refEndMs >= sMs ? refEndMs : sMs)
          : NaN);
      if (isFinite(sMs) && isFinite(eMs) && eMs >= sMs) {
        hasReservations = true;
        const entry = {
          layer: 'reservation',
          runId: run.run_id,
          res,
          phase: 'wait_device',
          color: '#f59e0b',
          open: Boolean(res.open),
          isPoint: eMs === sMs,
          duration_s: res.duration_s,
          startMs: sMs,
          endMs: Math.max(eMs, sMs + 1),
          sweepLabel: `${run.run_id}(res:${res.pool || 'pool'})`,
        };
        bars.push(entry);
        allSpans.push(entry);
      }
    }

    for (const job of (run.jobs || [])) {
      const sMs = job.intent_at ? Date.parse(job.intent_at) : NaN;
      const eMsRaw = job.terminal_at ? Date.parse(job.terminal_at) : NaN;
      const lastJobMs = Date.parse(job.last_event_at || job.submitted_at || job.intent_at);
      const eMs = job.timing_status === 'timed'
        ? eMsRaw
        : (job.timing_status === 'open' && isFinite(sMs)
          ? (isFinite(lastJobMs) && lastJobMs >= sMs ? lastJobMs : sMs)
          : NaN);
      if (isFinite(sMs) && isFinite(eMs) && eMs >= sMs) {
        const om = describeJobOutcome(job, run.receipt_spans);
        usedOutcomes.set(om.label, om.color);
        const entry = {
          layer: 'job',
          runId: run.run_id,
          job,
          label: requestPurpose(run, job),
          outcome: om,
          phase: 'wait_device',
          color: om.color,
          open: Boolean(job.open),
          isPoint: eMs === sMs,
          duration_s: job.duration_s,
          startMs: sMs,
          endMs: Math.max(eMs, sMs + 1),
          sweepLabel: `${job.job_id}(${om.label})`,
        };
        bars.push(entry);
        allSpans.push(entry);
      }
    }

    // Overlay receipts ONLY when clock_domain === 'coordinator_aligned'; elapsed_only / host_local stay numeric.
    for (const rec of (run.receipt_spans || [])) {
      if (rec.clock_domain !== 'coordinator_aligned') continue;
      const sMs = rec.started_at ? Date.parse(rec.started_at) : NaN;
      const eMs = rec.ended_at ? Date.parse(rec.ended_at) : NaN;
      if (isFinite(sMs) && isFinite(eMs) && eMs >= sMs) {
        hasAlignedReceipts = true;
        const entry = {
          layer: 'receipt',
          runId: run.run_id,
          rec,
          phase: 'eval_perf',
          color: '#10b981',
          open: false,
          isPoint: eMs === sMs,
          duration_s: rec.duration_s,
          startMs: sMs,
          endMs: Math.max(eMs, sMs + 1),
          sweepLabel: `${run.run_id}(回执)`,
        };
        bars.push(entry);
        allSpans.push(entry);
      }
    }

    for (const activity of run.coordinator_activities || []) {
      const startMs = Date.parse(activity.started_at);
      const endMs = activity.ended_at ? Date.parse(activity.ended_at) : startMs;
      if (!Number.isFinite(startMs) || !Number.isFinite(endMs)) continue;
      const label = activity.label + (activity.ended_at ? '' : '（只记录到开始）');
      const entry = {layer: 'activity', runId: run.run_id, phase: 'activity', label, startMs, endMs,
        isPoint: startMs === endMs, color: 'var(--day-purple, #c4b5fd)', duration_s: (endMs - startMs)/1000, sweepLabel: label};
      bars.push(entry);
      allSpans.push(entry);
    }
    for (const span of run.phase_spans || []) {
      if (!span.aligned) continue;
      const nativeBench = span.source === 'tilelang_bench';
      const open = nativeBench && span.status === 'end_unknown';
      const startMs = Date.parse(span.started_at), endMs = open ? startMs : Date.parse(span.ended_at);
      if (!Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs < startMs) continue;
      hasBenchPhases ||= nativeBench;
      const label = [observedPhaseLabel(span), span.case_id].filter(Boolean).join(' · ');
      const entry = {layer: 'worker', runId: run.run_id, phase: span.phase, label, span,
        color: nativeBench && span.status === 'failed' ? 'var(--day-rose, #fda4af)'
          : ({compile: 'var(--day-amber, #fbbf24)', accuracy: 'var(--day-teal, #2dd4bf)', benchmark: 'var(--day-blue, #60a5fa)', diagnostics: 'var(--day-purple, #c4b5fd)'})[span.phase] || 'var(--day-secondary, #94a3b8)', startMs, endMs,
        duration_s: span.duration_s, open, isPoint: startMs === endMs, sweepLabel: label};
      bars.push(entry);
      allSpans.push(entry);
    }

    // Mark gaps using only timestamped activity on this run's coordinator clock.
    // Submission, reservations and a remote process lifetime do not identify its internal phases.
    if (runEndMs > runStartMs) {
      let cursor = runStartMs;
      const observed = bars.filter(b => ['worker', 'activity'].includes(b.layer) && !b.isPoint)
        .sort((a, b) => a.startMs - b.startMs);
      function addGap(endMs) {
        if (endMs <= cursor) return;
        const gap = {layer: 'gap', runId: run.run_id, startMs: cursor, endMs, label: '无可定位的活动记录', sweepLabel: '无活动记录'};
        bars.push(gap);
        allSpans.push(gap);
      }
      for (const span of observed) {
        addGap(Math.min(span.startMs, runEndMs));
        cursor = Math.max(cursor, Math.min(span.endMs, runEndMs));
        if (cursor >= runEndMs) break;
      }
      addGap(runEndMs);
    }

    const layerOrder = { run: 0, gap: 1, reservation: 1, job: 2, receipt: 3, worker: 4, activity: 5 };
    bars.sort((a, b) => (layerOrder[a.layer] - layerOrder[b.layer]) || (a.startMs - b.startMs));
    return { run, bars };
  });

  const legendItems = [];
  legendItems.push('<span class="tl-legend-item">任务调度窗</span>');
  if (hasReservations) legendItems.push('<span class="tl-legend-item"><i class="tl-dot" style="background:#f59e0b"></i>资源预留</span>');
  for (const [label, color] of usedOutcomes) {
    legendItems.push(`<span class="tl-legend-item"><i class="tl-dot" style="background:${color}"></i>执行请求 · ${esc(label)}</span>`);
  }
  if (hasAlignedReceipts) legendItems.push('<span class="tl-legend-item">已对齐回执</span>');
  if (hasBenchPhases) legendItems.push('<span class="tl-legend-item">TileLang 本地 bench 阶段</span>');

  const uncovered = Math.max(0, summary.wall_clock_span_s - summary.active_wall_union_s);
  const covPill = !summary.timed_run_count ? '<span class="pill">尚无完整任务计时</span>' : `<span class="pill" title="取有起止时间的任务，重叠区间只算一次。未覆盖时段的实际活动未知。">${summary.timed_run_count || 0}/${summary.run_count || 0} 个任务有计时 · 调度窗覆盖 ${fmtDur(summary.active_wall_union_s || 0)} · 窗外 ${fmtDur(uncovered)} · 任务累计 ${fmtDur(summary.cumulative_run_s || 0)}</span>`;

  const renderableRows = rowModels.map(({ run, bars }) => ({
    renderRow(ctx, bgGridHtml, trackW) {
      const isSel = isSelected('run', run.run_id);
      const durTxt = run.timing_status === 'timed' && run.duration_s != null
        ? '任务跨度 ' + fmtDur(run.duration_s)
        : timingStatusLabel(run.timing_status);
      const pendingJobs = (run.jobs || []).filter(j => j.open);
      const jobUpdates = pendingJobs.map(j => Date.parse(j.last_event_at || j.submitted_at || j.intent_at)).filter(Number.isFinite);
      const lastJob = jobUpdates.length ? ' · 最近记录 ' + new Date(Math.max(...jobUpdates)).toLocaleString() : '';
      const unalignedRecDur = (run.receipt_spans || [])
        .filter(r => r.clock_domain !== 'coordinator_aligned' && r.duration_s != null)
        .reduce((s, r) => s + Number(r.duration_s || 0), 0);
      const recChip = unalignedRecDur > 0
        ? `<span class="tl-mini-chip amber" title="仅记录进程耗时或远端时钟，未推测起止时刻叠加到协调者轴">回执仅有耗时 ${fmtDur(unalignedRecDur)}</span>`
        : '';

      let barsHtml = '';
      if (ctx) {
        barsHtml = bars.map(sp => {
          const x1 = ctx.timeToX(sp.startMs);
          const x2 = ctx.timeToX(sp.endMs);
          const w = sp.isPoint ? 5 : Math.max(3, x2 - x1);
          const hasBreak = ctx.spanCrossesBreak(sp.startMs, sp.endMs);
          const relStart = fmtDur((sp.startMs - ctx.minMs) / 1000);
          const relEnd = fmtDur((sp.endMs - ctx.minMs) / 1000);
          let cls = 'tl-bar';
          let bgStyle = `background-color:${sp.color}`;
          let tipHead = '';
          let tipBody = '';
          let inlineTxt = '';

          if (sp.layer === 'run') {
            cls += ' source-run';
            bgStyle = '';
            tipHead = `${run.run_id} · ${sp.label} (${sp.open ? '尚未收尾' : fmtDur(sp.duration_s)})`;
            tipBody = `协调者调度窗: +${relStart} → +${relEnd} (${fmtClock(sp.startMs)} → ${fmtClock(sp.endMs)})${sp.open ? ' · 末端为最近的项目记录' : ''}`;
            inlineTxt = '';
          } else if (sp.layer === 'gap') {
            cls += ' source-gap';
            bgStyle = '';
            tipHead = sp.label;
            tipBody = fmtClock(sp.startMs) + '–' + fmtClock(sp.endMs) + ' · ' + phaseDuration((sp.endMs - sp.startMs)/1000);
            inlineTxt = w >= 100 ? sp.label : '';
          } else if (sp.layer === 'reservation') {
            cls += ' source-res';
            bgStyle = '';
            const r = sp.res;
            const unitTxt = r.unit ? ` ${r.unit}` : '';
            tipHead = `已预留设备时段 ${r.reservation_id} (${r.pool || '-'}) · ${r.open ? '未结算' : fmtDur(r.duration_s || 0)}`;
            tipBody = `实际用量: used=${r.used != null ? r.used : '-'} / 预留额度=${r.amount != null ? r.amount : '-'}${unitTxt} · ${fmtClock(sp.startMs)} → ${fmtClock(sp.endMs)}`;
          } else if (sp.layer === 'job') {
            cls += ' source-job';
            const j = sp.job;
            const om = sp.outcome || describeJobOutcome(j, run.receipt_spans);
            const obs = j.observation || {};
            const obsParts = [];
            if (obs.guard_exit != null) obsParts.push(`guard_exit=${obs.guard_exit}`);
            if (obs.query_exit != null) obsParts.push(`query_exit=${obs.query_exit}`);
            if (obs.device_guard_started != null) obsParts.push(`guard_started=${obs.device_guard_started}`);
            if (obs.device_worker_started != null) obsParts.push(`worker_started=${obs.device_worker_started}`);
            const duration = phaseDuration(j.duration_s);
            const last = j.last_event_at || j.submitted_at || j.intent_at;
            if (j.open && last) obsParts.unshift('最近作业记录 ' + fmtShortIso(last));
            tipHead = `${sp.label} · ${j.job_id} · ${om.label} (${duration})`;
            tipBody = `终态=${j.final_status} · pool=${j.pool || '-'}${obsParts.length ? ' · ' + obsParts.join(', ') : ''}${obs.diagnostic_excerpt ? ' · ' + obs.diagnostic_excerpt : ''}`;
            inlineTxt = w >= 64 ? `${sp.label} · ${j.open ? '等待回执' : duration}` : (w >= 30 ? duration : '');
          } else if (sp.layer === 'activity') {
            cls += ' source-activity';
            tipHead = sp.label;
            tipBody = sp.isPoint ? fmtClock(sp.startMs) : fmtClock(sp.startMs) + ' → ' + fmtClock(sp.endMs);
            inlineTxt = sp.label;
          } else if (sp.layer === 'worker') {
            cls += sp.phase === 'compile' ? ' source-compile' : ' source-worker';
            tipHead = sp.label;
            tipBody = `${fmtClock(sp.startMs)} → ${sp.open ? '结束时间未知' : fmtClock(sp.endMs)} · ${phaseDuration(sp.duration_s)} · ${phaseStatusLabel(sp.span.status)}`;
            if (sp.span.source === 'tilelang_bench') tipBody += ` · 本地 bench · ${sp.span.evaluation_id}`;
            inlineTxt = sp.label;
          } else if (sp.layer === 'receipt') {
            cls += ' source-receipt';
            const r = sp.rec;
            tipHead = `验证回执 ${r.request_id || ''} (${r.backend || '-'}) · ${fmtDur(r.duration_s || 0)}`;
            tipBody = `status=${r.status || '-'} · valid=${r.valid} · clock=${r.clock_domain}`;
            inlineTxt = w >= 54 ? `回执 ${fmtDur(r.duration_s || 0)}` : '';
          }
          if (sp.open) cls += ' is-open';
          if (sp.isPoint) cls += ' is-point';
          if (hasBreak) cls += ' has-break';

          return `<div class="${cls}" style="left:${x1.toFixed(2)}px;width:${w.toFixed(2)}px;${bgStyle}" data-run-id="${esc(run.run_id)}" data-tl-head="${esc(tipHead)}" data-tl-body="${esc(tipBody)}"><span class="tl-bar-text">${esc(inlineTxt)}</span></div>`;
        }).join('');
      }

      const emptyLaneMsg = !bars.length
        ? `<div class="tl-untimed-msg">${esc(timingStatusLabel(run.timing_status))}${run.ended_at ? ' · 终态于 ' + esc(fmtShortIso(run.ended_at)) : ''}（缺少可定位区间）</div>`
        : '';

      return `<div class="tl-row ${isSel ? 'selected' : ''}">
        <div class="tl-session-cell tl-task-label">
          <div class="tl-session-top"><strong>${esc(runActivity(run))}</strong>
            <button type="button" class="tl-detail-link" data-run-id="${esc(run.run_id)}" aria-label="${esc(run.run_id)} 详情">详情</button>
          </div>
          <div class="tl-task-clock">${esc(run.run_id)} · ${esc(durTxt)}</div>
          <div class="tl-task-clock">${esc(taskClockRange(run.admitted_at, run.ended_at, timingStatusLabel(run.timing_status)))}</div>
          ${recChip}
          ${pendingJobs.length ? `<div class="tl-task-clock">等待终态回执${esc(lastJob)}</div>` : ''}
          ${livePhaseLabel(run)}
          ${(run.phase_spans || []).length ? `<div class="tl-task-clock">${esc(phaseTotals(run))}</div>` : ''}
        </div>
        <div class="tl-lane tl-task-lane ${bars.some(s => s.layer === 'worker') ? 'has-worker-phases' : ''} ${bars.some(s => s.layer === 'activity') ? 'has-activities' : ''}" style="width:${trackW}px">${bgGridHtml || ''}${barsHtml}${emptyLaneMsg}</div>
      </div>`;
    },
  }));

  const controls = (tl.lifecycle_events || []).map(event => ({
    startMs: Date.parse(event.at), endMs: Date.parse(event.at), isPoint: true,
    label: [event.label, event.owner].filter(Boolean).join(' · '), runId: '项目',
  })).filter(point => Number.isFinite(point.startMs));
  if (controls.length) {
    allSpans.push(...controls);
    renderableRows.unshift({renderRow(ctx, grid, width) {
      const points = controls.map(p => `<div class="tl-bar is-point source-control" style="left:${ctx.timeToX(p.startMs)}px" data-tl-head="${esc(p.label)}" data-tl-body="${esc(fmtClock(p.startMs))}"></div>`).join('');
      return `<div class="tl-row"><div class="tl-session-cell">项目交接与暂停</div><div class="tl-lane" style="width:${width}px">${grid}${points}</div></div>`;
    }});
  }
  const recovered = tl.session_evidence;
  const sessionGroups = new Map();
  for (const sp of recovered?.spans || []) {
    if (!Number.isFinite(sp.startMs) || !Number.isFinite(sp.endMs) || sp.endMs < sp.startMs) continue;
    if (!sessionGroups.has(sp.group)) sessionGroups.set(sp.group, []);
    sessionGroups.get(sp.group).push(sp);
    allSpans.push({...sp, sweepLabel: sp.group + ' · ' + sp.label});
  }
  for (const [group, spans] of sessionGroups) {
    renderableRows.push({renderRow(ctx, grid, width) {
      const bars = spans.map(sp => {
        const x = ctx.timeToX(sp.startMs);
        const title = sp.label+' · '+sp.status+' · '+fmtClock(sp.startMs)+'–'+fmtClock(sp.endMs)+' · 会话行 '+sp.line+'–'+sp.resultLine;
        return '<div class="tl-bar" title="'+esc(title)+'" style="left:'+x+'px;width:'+Math.max(2,ctx.timeToX(sp.endMs)-x)+'px;background:'+ (sp.status==='中止'?'#b76464':'#487e89')+'"><span class="tl-bar-text">'+esc(sp.label)+'</span></div>';
      }).join('');
      return '<div class="tl-row"><div class="tl-session-cell">'+esc(group)+'<small> · pi 会话</small></div><div class="tl-lane" style="width:'+width+'px">'+grid+bars+'</div></div>';
    }});
  }
  if (sessionGroups.size) legendItems.push('<span title="'+esc(recovered.source)+'">pi 会话恢复 · 工具调用墙钟时间 · 红色为中止</span>');
  renderTimelineEngine(el, opts, {
    allSpans,
    rows: renderableRows,
    legendItems,
    cornerLabel: sessionGroups.size ? "任务 / 会话活动" : `任务（${runs.length}）`,
    wallClock: true,
    rightMetaHtml: !runs.length && sessionGroups.size ? esc(recovered.spans.length + " 次工具调用") : covPill,
    allowUntimedRows: true,
    bottomHtml: renderHarnessTimingSectionHtml(tl),
    emptyHtml: '<div class="empty-state">暂无可绘制的 Run 时间线记录。</div>',
  });
}

function renderTimeline(opts) {
  const el = document.getElementById('timeline-view');
  if (!el) return;

  // Operator Harness execution timeline dispatches BEFORE visibleAttempts() empty check
  // so 0-candidate projects with runs still render full run & control timelines.
  const harnessTl = harnessTimelineData();
  if (ohData() && !harnessTl && !DAG.attempts?.length) {
    state.tlAxis = null;
    el.innerHTML = '<div class="empty-state">尚无任务时间记录</div>';
    return;
  }
  if (harnessTl) {
    renderHarnessTimeline(el, harnessTl, opts);
    const missing = harnessTl.missing_timeline_runs || [];
    if (missing.length) {
      const notice = document.createElement('div');
      notice.className = 'tl-toolbar';
      notice.textContent = missing.length + ' 个阶段有结果报告，缺少正式运行记录：' + missing.join('、');
      el.prepend(notice);
    }
    return;
  }

  const attempts = visibleAttempts();
  if (!attempts.length) {
    state.tlAxis = null;
    el.innerHTML = '<div class="empty-state">暂无 Attempt 记录。</div>';
    return;
  }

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
    rowSpans.sort((a, b) => (a.source === 'phase' ? 0 : 1) - (b.source === 'phase' ? 0 : 1) || a.startMs - b.startMs);
    rows.push({ att, spans: rowSpans });
  }

  const legendItems = [...usedPhases].map(ph =>
    `<span class="tl-legend-item"><span class="tl-dot" style="background:${phaseColor(ph)}"></span>${esc(phaseLabel(ph))}</span>`
  );

  const renderableRows = rows.map(({ att, spans }) => ({
    renderRow(ctx, bgGridHtml, trackW) {
      const isBest = att.id === DAG.best_attempt_id;
      const isSel = isSelected('attempt', att.id);
      const dur = measuredAttemptDur(att);
      const barsHtml = spans.map(sp => {
        const x1 = ctx.timeToX(sp.startMs);
        const x2 = ctx.timeToX(sp.endMs);
        const w = Math.max(2, x2 - x1);
        const hasBreak = ctx.spanCrossesBreak(sp.startMs, sp.endMs);
        const relStart = fmtDur((sp.startMs - ctx.minMs) / 1000);
        const relEnd = fmtDur((sp.endMs - ctx.minMs) / 1000);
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
    },
  }));

  renderTimelineEngine(el, opts, {
    allSpans,
    rows: renderableRows,
    legendItems,
    cornerLabel: `Session (${rows.length})`,
    allowUntimedRows: false,
  });
}
