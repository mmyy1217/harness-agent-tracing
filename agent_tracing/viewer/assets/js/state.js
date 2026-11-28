const state = {
  view: 'dag',
  selection: { kind: null, id: null },
  drawerTab: 'flow',
  highlightBest: false,
  showRefEdges: true,
  showAllCodeEdges: false,
  expandedStrategies: {},
  hoveredCandId: null,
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
  subPos: {},
  foldPos: {},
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
const COMPOUND_W = 304;
const NODE_H = 128;
const COL_GAP = 104;
const ROW_GAP = 44;
const TREE_H_GAP = 108;
const TREE_V_GAP = 84;

function isSelected(kind, id) {
  return Boolean(state.selection && state.selection.kind === kind && (id === undefined || state.selection.id === id));
}

function selectedAttemptId() {
  return state.selection && state.selection.kind === 'attempt' ? state.selection.id : null;
}

function selectedStrategyId() {
  return state.selection && state.selection.kind === 'strategy' ? state.selection.id : null;
}

function selectedRunId() {
  return state.selection && state.selection.kind === 'run' ? state.selection.id : null;
}

function hasActiveSelection() {
  return Boolean(state.selection && state.selection.kind);
}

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

const JOB_OUTCOME_META = {
  used_device: { label: '已用卡执行', color: '#0d9488' },
  guard_exited_no_worker: { label: '守卫退出·未启动Worker', color: '#f59e0b' },
  env_or_launch_failed: { label: '环境/启动失败', color: '#ea580c' },
  unacquired: { label: '未获卡(0用量)', color: '#d97706' },
  terminal_unsettled: { label: '已结束待结算', color: '#a78bfa' },
  unknown: { label: '状态未知', color: '#64748b' },
  in_flight: { label: '作业进行中', color: '#3b82f6' },
};

function jobOutcomeMeta(tag) {
  return JOB_OUTCOME_META[tag] || { label: tag || '未知', color: '#64748b' };
}

const TIMING_STATUS_LABELS = {
  timed: '已计时',
  open: '进行中',
  missing_start: '未记录准入',
  reversed_clock: '时钟异常',
  untimed: '未计时',
};

function timingStatusLabel(st) {
  return TIMING_STATUS_LABELS[st] || st || '未计时';
}

function harnessTimelineData() {
  const oh = (typeof ohData === 'function') ? ohData() : (DAG && DAG.operator_harness);
  const tl = oh && oh.execution_timeline;
  if (tl && tl.schema === 'agent-tracing/harness-timeline@1' && Array.isArray(tl.runs) && tl.runs.length > 0) {
    return tl;
  }
  return null;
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
  if (state.foldLeaves) {
    if (typeof ohData === 'function' && ohData() && typeof foldableStrategyLeaves === 'function') {
      const fl = foldableStrategyLeaves();
      if (state.selection && state.selection.kind === 'strategy' && fl.has(state.selection.id)) {
        state.selection = { kind: null, id: null };
      }
    } else if (state.selection && state.selection.kind === 'attempt' && terminalLeaves().has(state.selection.id)) {
      state.selection = { kind: null, id: null };
    }
  }
  renderAll();
  fitToView();
}

function timingCoverage(attempts) {
  const spans = attempts.flatMap(a => a.timeline || []);
  const items = attempts.flatMap(a => a.items || []);
  const timedItems = spans.filter(s => s.source === 'item').length;
  return `已计时步骤 ${timedItems}/${items.length} · ${spans.length ? spans.length + ' 个计时区间' : '实验耗时未知'}`;
}

function measuredAttemptDur(att) {
  if (!att || !(att.timeline || []).length) return 0;
  const st = att.stats || {};
  if (st.measured_duration_s != null) return Number(st.measured_duration_s || 0);
  if (att.measured_phase_summary != null) {
    return Object.values(att.measured_phase_summary).reduce((s, v) => s + Number(v || 0), 0);
  }
  const ps = att.phase_summary || {};
  const psEntries = Object.entries(ps);
  if (psEntries.length) {
    return psEntries.filter(([k]) => k !== 'unattributed').reduce((s, [, v]) => s + Number(v || 0), 0);
  }
  return Number(st.total_duration_s || 0);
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
  if (state.highlightBest) {
    const ohCur = ohData();
    const cmpGroups = (ohCur && Array.isArray(ohCur.comparison_groups)) ? ohCur.comparison_groups : [];
    if (cmpGroups.length > 1) {
      const targets = [];
      if (DAG.promoted_attempt_id) {
        targets.push(DAG.promoted_attempt_id);
      } else {
        for (const g of cmpGroups) {
          const w = g.fastest_verified_candidate_id || g.fastest_candidate_id;
          if (w) targets.push(w);
        }
      }
      if (targets.length) {
        const edgeList = edges || DAG.edges || [];
        const set = new Set(targets);
        const stack = [...targets];
        while (stack.length) {
          const cur = stack.pop();
          for (const e of edgeList) {
            if (e.target === cur && !set.has(e.source)) {
              set.add(e.source);
              stack.push(e.source);
            }
          }
        }
        return set;
      }
    }
    if (DAG.best_path && DAG.best_path.length) {
      return new Set(DAG.best_path);
    }
  }
  const selId = selectedAttemptId();
  if (!selId) return null;
  const set = new Set([selId]);
  const edgeList = edges || DAG.edges || [];
  const up = [selId];
  while (up.length) {
    const cur = up.pop();
    for (const e of edgeList) {
      if (e.target === cur && !set.has(e.source)) { set.add(e.source); up.push(e.source); }
    }
  }
  const down = [selId];
  while (down.length) {
    const cur = down.pop();
    for (const e of edgeList) {
      if (e.source === cur && !set.has(e.target)) { set.add(e.target); down.push(e.target); }
    }
  }
  return set;
}

