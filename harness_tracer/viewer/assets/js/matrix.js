function renderMatrix() {
  const el = document.getElementById('matrix-view');
  if (!el) return;
  const oh = ohData();
  const groups = (oh && Array.isArray(oh.comparison_groups)) ? oh.comparison_groups : [];
  if (!groups.length) {
    el.innerHTML = '<div class="empty-state">暂无带比较契约的候选评测数据。</div>';
    return;
  }

  const isoBanner = groups.length > 1
    ? `<div class="mx-banner">共 <b>${groups.length} 组</b>独立 <code>comparison_identity</code>，已严格分表隔离，禁止跨组互比数值或排名。</div>`
    : '';

  const cardsHtml = groups.map(g => {
    const cases = g.cases || [];
    const cands = g.candidates || [];
    const attInputs = g.attested_inputs || {};
    const inpEntries = Object.entries(attInputs);
    const inpParts = inpEntries.map(([k, v]) =>
      `<span><b>${esc(k)}:</b> <code>${esc(v.path)}</code> <span style="opacity:.75">(${esc(v.sha256 || '')})</span></span>`
    ).join('');
    const metricTitle = formatGroupMetricName(g);
    const headBadges = [
      `<span class="oh-chip primary">${esc(g.group_id)}</span>`,
      `<span style="font-weight:700;color:var(--text-bright);font-size:13px">${esc(metricTitle)}</span>`,
      `<span class="oh-chip">${esc(g.backend || 'unknown')} · ${esc(g.metric || '-')} · ${esc(g.statistic || '-')}</span>`,
      g.comparable_contract ? '' : '<span class="oh-chip warn">legacy / unscoped</span>',
    ].filter(Boolean).join(' ');

    const compIdShort = String(g.comparison_identity || '').slice(0, 12);
    const contractSummary = [
      'evaluation-plan@1',
      compIdShort ? `comparison: ${compIdShort}` : null,
      g.performance_kind ? `perf_kind: ${g.performance_kind}` : null,
      inpEntries.length ? `${inpEntries.length} attested inputs` : '无独立输入快照',
    ].filter(Boolean).join(' · ');

    const thCases = cases.map(cs => {
      const lim = cs.max_latency_ms != null ? `≤ ${esc(fmtVal(cs.max_latency_ms))} ms` : '';
      const ms = cs.min_samples != null ? `n≥${esc(cs.min_samples)}` : '';
      const subBits = [lim, ms].filter(Boolean).join(' · ');
      const outsTip = (cs.outputs || []).length ? `required outputs: ${cs.outputs.join(', ')}` : '';
      return `<th title="${esc(outsTip)}">
        <div>${esc(cs.id)}</div>
        ${subBits ? `<div style="font-weight:400;font-size:10px;color:var(--muted)">${subBits}</div>` : ''}
      </th>`;
    }).join('');

    const rowsHtml = cands.map(c => {
      const isVerifiedFastest = Boolean(g.fastest_verified_candidate_id && c.candidate_id === g.fastest_verified_candidate_id);
      const isRawOnlyFastest = Boolean(!isVerifiedFastest && g.fastest_candidate_id && c.candidate_id === g.fastest_candidate_id);
      const isProm = Boolean(c.promoted);
      const recs = c.device_receipts || [];
      const recBadge = renderHarnessDeviceReceiptBadge(recs, g.backend)
        || '<span class="pill" style="color:var(--muted)">no receipt</span>';
      const aggTxt = c.aggregate_metric != null
        ? `<div class="mx-cell-stat">${esc(formatGroupMetricValue(g, c.aggregate_metric))}</div>`
        : '<div style="font-size:11px;color:var(--muted)">不完整</div>';

      const caseTds = cases.map(cs => {
        const cell = (c.cases || {})[cs.id];
        if (!cell) return '<td style="color:var(--muted);font-size:11px">未测</td>';
        const outEntries = Object.entries(cell.outputs || {});
        const missOuts = cell.missing_outputs || [];
        const outPills = [
          ...outEntries.map(([ok, ov]) => {
            if (ov === true) return `<span class="mx-out ok">✓ ${esc(ok)}</span>`;
            if (ov === false) return `<span class="mx-out fail">✗ ${esc(ok)}</span>`;
            const lbl = ov == null ? '未判定' : String(ov);
            return `<span class="mx-out miss">? ${esc(ok)}: ${esc(lbl)}</span>`;
          }),
          ...missOuts.map(mo => `<span class="mx-out miss">缺 ${esc(mo)}</span>`),
        ].join('');
        let perfHtml = '';
        if (cell.stat_value != null) {
          const threshHit = cell.max_latency_ms != null;
          const threshFail = cell.threshold_passed === false;
          const samplesFail = cell.samples_sufficient === false;
          const okPerf = cell.perf_passed !== false;
          const statColor = (threshHit || samplesFail) ? (okPerf ? 'var(--day-green, #6ee7b7)' : 'var(--day-red, #fca5a5)') : 'var(--text-bright)';
          let threshTag = '';
          if (threshHit) {
            if (threshFail) {
              threshTag = `<span style="font-size:10px;margin-left:3px;color:var(--day-red, #f87171)" title="超过上限 ${esc(fmtVal(cell.max_latency_ms))} ms">✗</span>`;
            } else if (samplesFail) {
              threshTag = `<span style="font-size:10px;margin-left:3px;color:var(--day-amber, #fbbf24)" title="样本不足">✗</span>`;
            } else {
              threshTag = `<span style="font-size:10px;margin-left:3px;color:var(--day-green, #34d399)">✓</span>`;
            }
          } else if (samplesFail) {
            threshTag = `<span style="font-size:10px;margin-left:3px;color:var(--day-amber, #fbbf24)" title="样本不足">✗</span>`;
          }
          let deltaHtml = '';
          if (cell.delta_vs_parent_pct != null && c.parent_candidate) {
            const sign = cell.delta_vs_parent_pct > 0 ? '+' : '';
            const cls = cell.delta_vs_parent_pct === 0 ? '' : (cell.regressed_vs_parent ? 'bad' : 'good');
            deltaHtml = ` <span class="mx-delta ${cls}" title="vs ${esc(c.parent_candidate)}">${sign}${esc(cell.delta_vs_parent_pct)}%</span>`;
          }
          const jitter = (cell.min_ms != null && cell.max_ms != null)
            ? `<div class="mx-cell-jitter">${esc(fmtVal(cell.min_ms))}–${esc(fmtVal(cell.max_ms))} · n=${esc(cell.samples)}${samplesFail ? ' (样本不足)' : ''}</div>`
            : '';
          perfHtml = `<div class="mx-cell-stat" style="color:${statColor}">${esc(fmtVal(cell.stat_value))} ms${threshTag}${deltaHtml}</div>${jitter}`;
        } else if (g.performance_kind !== 'none') {
          perfHtml = '<div style="font-size:11px;color:var(--muted)">无性能样本</div>';
        }
        const failCellBg = (cell.accuracy_passed === false || cell.perf_passed === false)
          ? 'background:rgba(239,68,68,0.08)'
          : (cell.regressed_vs_parent ? 'background:rgba(245,158,11,0.07)' : '');
        return `<td style="${failCellBg}">${outPills ? `<div class="mx-outs">${outPills}</div>` : ''}${perfHtml}</td>`;
      }).join('');

      const promBadge = isProm
        ? '<span class="pill" title="tree.best (promote-candidate)" style="background:rgba(139,92,246,.22);color:var(--day-purple, #c4b5fd);border-color:rgba(139,92,246,.5);font-size:10px;padding:0 5px">⬆ promoted</span>'
        : '';
      const fastBadge = isVerifiedFastest && !isProm
        ? '<span class="pill" style="font-size:10px;padding:0 5px;color:var(--day-green, #34d399);border-color:rgba(16,185,129,.4)">达标最优</span>'
        : (isRawOnlyFastest
          ? '<span class="pill" style="font-size:10px;padding:0 5px;color:var(--day-amber, #fbbf24);border-color:rgba(245,158,11,.45)">原始指标最优</span>'
          : '');
      const metaBits = [
        c.search_node_id ? esc(c.search_node_id) : null,
        c.run_id ? `<code>${esc(c.run_id)}</code>` : null,
        c.latest_run_id && c.latest_run_id !== c.run_id ? `(latest <code>${esc(c.latest_run_id)}</code>)` : null,
        c.parent_candidate ? `← ${esc(c.parent_candidate)}` : null,
      ].filter(Boolean).join(' · ');

      return `<tr class="mx-row">
        <td>
          <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap">
            <button type="button" class="oh-chip-btn" data-jump-attempt="${esc(c.candidate_id)}">${esc(c.candidate_id)}</button>
            ${promBadge}${fastBadge}
          </div>
          <div style="font-size:10.5px;color:var(--muted);margin-top:3px">${metaBits}</div>
          ${isProm && c.promotion_reason ? `<div style="font-size:11px;color:var(--day-purple, #c4b5fd);margin-top:3px">${esc(c.promotion_reason)}</div>` : ''}
        </td>
        <td>
          <div style="display:flex;gap:4px;flex-wrap:wrap;margin-bottom:4px">
            <span class="status-badge ${statusClass(c.accuracy_status)}">acc:${esc(c.accuracy_status)}</span>
            <span class="status-badge ${statusClass(c.performance_status)}">perf:${esc(c.performance_status)}</span>
          </div>
          <div>${recBadge}</div>
        </td>
        <td>${aggTxt}</td>
        ${caseTds}
      </tr>`;
    }).join('');

    return `<div class="mx-group" id="mx-group-${esc(g.group_id)}">
      <div class="mx-group-head">
        <div class="oh-bar-group">${headBadges}</div>
        <div style="font-size:11px;color:var(--muted)">${cands.length} candidates · ${cases.length} cases${g.comparable_contract ? '' : ' · 仅原始数据（不参与排名）'}</div>
      </div>
      <details class="mx-contract-details">
        <summary class="mx-contract-summary">${esc(contractSummary)}</summary>
        <div class="mx-attested">
          <span><b>comparison_identity:</b> <code>${esc(g.comparison_identity || '-')}</code></span>
          ${inpParts || '<span>未登记独立环境/协议输入快照</span>'}
          <span style="color:var(--day-secondary, #94a3b8)">注：comparison_identity 不含物理设备编号；设备回执见各候选列。</span>
        </div>
      </details>
      <div class="mx-scroll">
        <table class="mx-table">
          <thead>
            <tr>
              <th>candidate</th>
              <th>validation · receipt</th>
              <th>aggregate (${esc(g.statistic || '-')})</th>
              ${thCases}
            </tr>
          </thead>
          <tbody>${rowsHtml}</tbody>
        </table>
      </div>
    </div>`;
  }).join('');

  el.innerHTML = isoBanner + cardsHtml;
}
