function renderProfiling() {
  const el = document.getElementById('profiling-view');
  const gp = DAG.global_profiling || {};
  const measuredMap = gp.measured_by_phase != null
    ? gp.measured_by_phase
    : Object.fromEntries(Object.entries(gp.by_phase || {}).filter(([k]) => k !== 'unattributed'));
  const entries = Object.entries(measuredMap);
  const measuredTotal = gp.measured_total_s != null
    ? Number(gp.measured_total_s || 0)
    : entries.reduce((s, [, v]) => s + Number(v || 0), 0);
  const totalDenom = measuredTotal || 1;
  const globalBars = entries.map(([k, v]) => `
    <div class="bar-row" title="${esc(k)}">
      <span style="font-weight:600">${esc(phaseLabel(k))}</span>
      <div class="bar-track"><div class="bar-fill" style="width:${(v / totalDenom) * 100}%;background:${phaseColor(k)}"></div></div>
      <span style="text-align:right;font-family:monospace">${fmtDur(v)} (${((v / totalDenom) * 100).toFixed(1)}%)</span>
    </div>`).join('');

  const unattrNotes = [];
  if ((gp.unattributed_timed_attempts_s || 0) > 0) {
    unattrNotes.push(`已计时尝试的阶段间未归类间隔: <b>${esc(fmtDur(gp.unattributed_timed_attempts_s))}</b>`);
  }
  if ((gp.unattributed_untimed_attempts_s || 0) > 0) {
    const uCnt = gp.untimed_attempt_count || (DAG.attempts || []).filter(a => !(a.timeline || []).length).length;
    unattrNotes.push(`${uCnt} 个未计时尝试的推断活跃间隔 ≈ <b>${esc(fmtDur(gp.unattributed_untimed_attempts_s))}</b>（已排除长停顿与重叠时段，不计入实测阶段占比）`);
  }
  const unattrFoot = unattrNotes.length
    ? `<div style="margin-top:8px;padding:7px 10px;border-radius:6px;background:rgba(148,163,184,0.08);border:1px solid rgba(148,163,184,0.2);font-size:11.5px;color:var(--muted);line-height:1.45">${unattrNotes.join(' · ')}</div>`
    : '';

  const maxAttDur = Math.max(0.01, ...(DAG.attempts || []).map(measuredAttemptDur));
  const perAttempt = (DAG.attempts || []).map(att => {
    const hasTl = (att.timeline || []).length > 0;
    const stats = att.stats || {};
    const measDur = measuredAttemptDur(att);
    const unattrDur = stats.unattributed_duration_s != null
      ? stats.unattributed_duration_s
      : ((att.phase_summary || {}).unattributed || 0);
    const wallDur = stats.wall_duration_s || 0;
    const measPhases = att.measured_phase_summary != null
      ? Object.entries(att.measured_phase_summary)
      : Object.entries(att.phase_summary || {}).filter(([k]) => k !== 'unattributed');
    const segs = hasTl
      ? measPhases
          .map(([k, v]) => `<div style="width:${(v / maxAttDur) * 100}%;background:${phaseColor(k)}" title="${esc(phaseLabel(k))}: ${fmtDur(v)}"></div>`)
          .join('')
      : '';
    const durLabel = hasTl
      ? (fmtDur(measDur) + (unattrDur > 0 ? ` (+未归类 ${fmtDur(unattrDur)})` : ''))
      : ('未计时' + (wallDur > 0 ? ` · 墙钟跨度≈${fmtDur(wallDur)}` : ''));
    return `<div style="margin-bottom:10px;cursor:pointer" data-attempt-id="${esc(att.id)}" data-switch-dag="1">
      <div style="display:flex;justify-content:space-between;margin-bottom:3px">
        <span><b>${esc(att.id)}</b>: ${esc(displayTitle(att))}</span>
        <span style="font-family:monospace;color:${hasTl ? 'var(--text)' : 'var(--muted)'}">${esc(durLabel)}</span>
      </div>
      <div class="stack-bar">${segs}</div>
    </div>`;
  }).join('');

  const gu = DAG.global_usage || {};
  let tokenSection = '';
  if (gu.total_tokens > 0) {
    const maxAttTok = Math.max(1, ...(DAG.attempts || []).map(a => (a.usage && a.usage.total_tokens) || 0));
    const perAttTok = (DAG.attempts || []).map(att => {
      const u = att.usage || {};
      const tot = u.total_tokens || 0;
      const pct = (tot / maxAttTok) * 100;
      return `<div style="margin-bottom:9px;cursor:pointer" data-attempt-id="${esc(att.id)}" data-switch-dag="1">
        <div style="display:flex;justify-content:space-between;margin-bottom:3px">
          <span><b>${esc(att.id)}</b>: ${esc(displayTitle(att))}</span>
          <span style="font-family:monospace">${fmtTokens(tot)} (in ${fmtTokens(u.input_tokens || 0)} / out ${fmtTokens(u.output_tokens || 0)})</span>
        </div>
        <div class="bar-track"><div class="bar-fill" style="width:${pct}%;background:#3b82f6"></div></div>
      </div>`;
    }).join('');
    tokenSection = `
    <div class="section" style="margin-bottom:16px">
      <div class="section-title">
        <span>Token 消耗分布</span>
        <span>总计 ${fmtTokens(gu.total_tokens)} · 输入 ${fmtTokens(gu.input_tokens)} · 输出 ${fmtTokens(gu.output_tokens)} · 缓存读取 ${fmtTokens(gu.cache_read_tokens || 0)}</span>
      </div>
      ${perAttTok}
    </div>`;
  }

  const harnessTl = harnessTimelineData();
  let harnessSection = '';
  if (harnessTl && harnessTl.summary) {
    const sm = harnessTl.summary;
    const stageEntries = Object.entries(sm.by_stage_s || {});
    const cumDenom = Number(sm.cumulative_run_s || 0) || 1;
    const stageBars = stageEntries.map(([st, v]) => `
      <div class="bar-row" title="${esc(st)}">
        <span style="font-weight:600">${esc(st)}</span>
        <div class="bar-track"><div class="bar-fill" style="width:${(v / cumDenom) * 100}%;background:${phaseColor(st === 'analysis' ? 'analysis' : (st === 'develop' ? 'edit' : 'preflight'))}"></div></div>
        <span style="text-align:right;font-family:monospace">${fmtDur(v)} (${((v / cumDenom) * 100).toFixed(1)}%)</span>
      </div>`).join('');
    const rs = sm.reservation_summary || {};
    const recS = sm.receipt_summary || {};
    const poolRows = (rs.by_pool || []).map(p => {
      const ocTxt = Object.entries(p.by_outcome || {}).map(([k, cnt]) => `${jobOutcomeMeta(k).label}:${cnt}`).join(' · ');
      return `<div class="item-meta" style="margin-top:4px">
        <b>${esc(p.pool)}</b>${p.unit ? ` (${esc(p.unit)})` : ''}:
        预留 ${p.reservations} 次 (已计时 ${fmtDur(p.total_reservation_s || 0)}, used=${esc(p.used_total || 0)}) ·
        执行请求 ${p.jobs} 次 (累计 ${fmtDur(p.total_job_s || 0)})${ocTxt ? ' · ' + esc(ocTxt) : ''}
      </div>`;
    }).join('');
    harnessSection = `
    <div class="section" style="margin-bottom:16px">
      <div class="section-title">
        <span>Operator Harness 调度与控制面耗时汇总</span>
        <span>${sm.timed_run_count || 0}/${sm.run_count || 0} runs 已计时${sm.open_run_count ? ' · ' + sm.open_run_count + ' 进行中' : ''}</span>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px">
        <span class="pill" title="已闭合调度窗的时间并集">任务调度窗覆盖(并发去重): ${fmtDur(sm.active_wall_union_s || 0)}</span>
        <span class="pill" title="最早准入到最晚结束的总墙钟跨度">总墙钟跨度: ${fmtDur(sm.wall_clock_span_s || 0)}</span>
        <span class="pill" title="各已计时任务时长直接相加（阶段占比分母）">任务累计时长: ${fmtDur(sm.cumulative_run_s || 0)}</span>
        <span class="pill" title="独立分母：按每个设备预留 reserve→settle 计一次">已预留设备时段: ${rs.count || 0} 次 / ${fmtDur(rs.total_s || 0)} (执行请求 ${rs.job_count || 0} 次 / ${fmtDur(rs.total_job_s || 0)})</span>
        <span class="pill" title="独立分母：去重后的验证进程回执耗时">验证回执: ${recS.count || 0} 条 / ${fmtDur(recS.total_s || 0)}</span>
      </div>
      ${stageBars || '<div class="empty-state">暂无已完成计时的任务</div>'}
      ${poolRows ? `<div style="margin-top:8px;padding-top:8px;border-top:1px solid var(--border)"><div style="font-size:11.5px;font-weight:600;color:var(--muted)">按资源池 (Pool) 资源预留与执行请求明细（独立口径，不混入阶段占比）</div>${poolRows}</div>` : ''}
    </div>`;
  }

  el.innerHTML = `
    ${harnessSection}
    ${tokenSection}
    <div class="section" style="margin-bottom:16px">
      <div class="section-title"><span>全局实测阶段耗时分布（验证回执 / 显式计时）</span><span>${timingCoverage(DAG.attempts || [])}</span></div>
      ${globalBars || '<div class="empty-state">暂无显式阶段计时数据</div>'}
      ${unattrFoot}
    </div>
    <div class="section">
      <div class="section-title">各次尝试耗时对比（点击跳转至 DAG 节点）</div>
      ${perAttempt || '<div class="empty-state">暂无尝试记录</div>'}
    </div>`;
}

