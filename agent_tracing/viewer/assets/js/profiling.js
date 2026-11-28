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

  el.innerHTML = `
    ${tokenSection}
    <div class="section" style="margin-bottom:16px">
      <div class="section-title"><span>全局实测阶段耗时分布</span><span>${timingCoverage(DAG.attempts || [])}</span></div>
      ${globalBars || '<div class="empty-state">暂无显式阶段计时数据</div>'}
      ${unattrFoot}
    </div>
    <div class="section">
      <div class="section-title">各次尝试耗时对比（点击跳转至 DAG 节点）</div>
      ${perAttempt || '<div class="empty-state">暂无尝试记录</div>'}
    </div>`;
}

