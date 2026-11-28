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
    ? `<div class="mx-banner">检测到 <b>${groups.length} 个不同的 comparison_identity 口径组</b>（例如 case 集合、统计量 mean/median、输入摘要或 backend/metric 不同），已严格分表隔离，禁止跨组直接对比数值；页头“最快”已按组标注。</div>`
    : '';

  const cardsHtml = groups.map(g => {
    const cases = g.cases || [];
    const cands = g.candidates || [];
    const attInputs = g.attested_inputs || {};
    const inpParts = Object.entries(attInputs).map(([k, v]) =>
      `<span><b>${esc(k)}:</b> <code>${esc(v.path)}</code> (${esc(v.sha256 || '')})</span>`
    ).join('');
    const headBadges = [
      `<span class="oh-chip primary">${esc(g.group_id)}</span>`,
      `<span class="oh-chip" title="${esc(g.comparison_identity)}">comparison: ${esc(String(g.comparison_identity || '').slice(0, 12))}</span>`,
      `<span class="oh-chip">${esc(g.backend || 'unknown')} · ${esc(g.metric || '')}</span>`,
      `<span class="oh-chip">冻结统计量: ${esc(g.statistic || '-')}</span>`,
      `<span class="oh-chip">${esc(g.performance_kind || '')}</span>`,
      g.comparable_contract ? '' : '<span class="oh-chip warn">legacy/未绑定完整契约</span>',
    ].filter(Boolean).join(' ');

    const thCases = cases.map(cs => {
      const lim = cs.max_latency_ms != null ? `≤ ${esc(fmtVal(cs.max_latency_ms))} ms` : '无阈值';
      const ms = cs.min_samples != null ? `n≥${esc(cs.min_samples)}` : '';
      const outs = (cs.outputs || []).length ? `输出: ${esc(cs.outputs.join(','))}` : '';
      return `<th>
        <div>${esc(cs.id)}</div>
        <div style="font-weight:400;font-size:10px;color:var(--muted)">${lim}${ms ? ' · ' + ms : ''}${outs ? '<br>' + outs : ''}</div>
      </th>`;
    }).join('');

    const rowsHtml = cands.map(c => {
      const isVerifiedFastest = Boolean(g.fastest_verified_candidate_id && c.candidate_id === g.fastest_verified_candidate_id);
      const isRawOnlyFastest = Boolean(!isVerifiedFastest && g.fastest_candidate_id && c.candidate_id === g.fastest_candidate_id);
      const isProm = Boolean(c.promoted);
      const recs = c.device_receipts || [];
      const devRecs = recs.filter(r => r.has_device_receipt);
      const isDevRecOk = r => (
        r.device_identity_ok === true
        && r.device_conflicts_valid === true
        && r.device_status === 'released'
        && r.device_conflicts === 0
        && r.device_exits_ok === true
      );
      const badDevRec = devRecs.find(r => !isDevRecOk(r));
      const badDevReason = badDevRec
        ? (badDevRec.device_identity_ok !== true
          ? (badDevRec.device_status || 'identity_mismatch')
          : (badDevRec.device_conflicts_valid !== true
            ? 'malformed_conflicts'
            : (badDevRec.device_conflicts > 0
              ? `conflicts:${badDevRec.device_conflicts}`
              : (badDevRec.device_exits_ok !== true
                ? 'nonzero_exit'
                : (badDevRec.device_status || '异常')))))
        : '';
      const recBadge = devRecs.length
        ? (!badDevRec
          ? `<span class="pill" style="font-size:10px;padding:0 5px;color:#34d399;border-color:rgba(16,185,129,.4)">✓ device_receipt (${devRecs.length})</span>`
          : `<span class="pill" style="font-size:10px;padding:0 5px;color:#fbbf24;border-color:rgba(245,158,11,.45)">⚠ device_receipt (${esc(badDevReason)})</span>`)
        : (recs.length
          ? `<span class="pill" style="font-size:10px;padding:0 5px">回执 ${recs.length} (${esc(recs[0].backend || g.backend || '')})</span>`
          : '<span class="pill" style="font-size:10px;padding:0 5px;color:var(--muted)">未附回执</span>');
      const aggTxt = c.aggregate_metric != null
        ? `<div class="mx-cell-stat">${esc(fmtVal(c.aggregate_metric))}</div><div class="mx-cell-jitter">${esc(g.statistic)} (${esc(g.metric)})</div>`
        : '<div style="font-size:11px;color:var(--muted)">不完整 · 省略排名</div>';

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
          const statColor = (threshHit || samplesFail) ? (okPerf ? '#6ee7b7' : '#fca5a5') : 'var(--text-bright)';
          let threshTag = '';
          if (threshHit) {
            if (threshFail) {
              threshTag = `<span style="font-size:10px;margin-left:4px;color:#f87171">✗ >${esc(fmtVal(cell.max_latency_ms))}</span>`;
            } else if (samplesFail) {
              threshTag = `<span style="font-size:10px;margin-left:4px;color:#fbbf24">✗ 样本不足</span>`;
            } else {
              threshTag = `<span style="font-size:10px;margin-left:4px;color:#34d399">✓</span>`;
            }
          } else if (samplesFail) {
            threshTag = `<span style="font-size:10px;margin-left:4px;color:#fbbf24">✗ 样本不足</span>`;
          }
          const jitter = (cell.min_ms != null && cell.max_ms != null)
            ? `<div class="mx-cell-jitter">波动 ${esc(fmtVal(cell.min_ms))}–${esc(fmtVal(cell.max_ms))} · n=${esc(cell.samples)}${samplesFail ? ' (样本不足)' : ''}</div>`
            : '';
          let deltaHtml = '';
          if (cell.delta_vs_parent_pct != null && c.parent_candidate) {
            const sign = cell.delta_vs_parent_pct > 0 ? '+' : '';
            const cls = cell.delta_vs_parent_pct === 0 ? '' : (cell.regressed_vs_parent ? 'bad' : 'good');
            deltaHtml = `<div><span class="mx-delta ${cls}">${sign}${esc(cell.delta_vs_parent_pct)}% vs ${esc(c.parent_candidate)}</span></div>`;
          }
          perfHtml = `<div class="mx-cell-stat" style="color:${statColor}">${esc(fmtVal(cell.stat_value))}${threshTag}</div>${jitter}${deltaHtml}`;
        } else if (g.performance_kind !== 'none') {
          perfHtml = '<div style="font-size:11px;color:var(--muted)">无性能样本</div>';
        }
        const failCellBg = (cell.accuracy_passed === false || cell.perf_passed === false)
          ? 'background:rgba(239,68,68,0.08)'
          : (cell.regressed_vs_parent ? 'background:rgba(245,158,11,0.07)' : '');
        return `<td style="${failCellBg}">${outPills ? `<div class="mx-outs">${outPills}</div>` : ''}${perfHtml}</td>`;
      }).join('');

      return `<tr class="mx-row">
        <td>
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
            <button type="button" class="oh-chip-btn" data-jump-attempt="${esc(c.candidate_id)}">${isVerifiedFastest ? '★ ' : ''}${esc(c.candidate_id)}</button>
            ${isProm ? '<span class="pill" style="background:rgba(139,92,246,.22);color:#c4b5fd;border-color:rgba(139,92,246,.5);font-size:10px;padding:0 5px">⬆ 协调者晋升</span>' : ''}
            ${isVerifiedFastest ? `<span class="pill best" style="font-size:10px;padding:0 5px">${esc(g.group_id)} 最快(达标)</span>` : ''}
            ${isRawOnlyFastest ? `<span class="pill" style="font-size:10px;padding:0 5px;color:#fbbf24;border-color:rgba(245,158,11,.45)">${esc(g.group_id)} 原始最快(未达标)</span>` : ''}
          </div>
          <div style="font-size:10.5px;color:var(--muted);margin-top:3px">
            策略 ${esc(c.search_node_id || '-')} · run <code>${esc(c.run_id)}</code>${c.latest_run_id && c.latest_run_id !== c.run_id ? ` (另有更新 run <code>${esc(c.latest_run_id)}</code>)` : ''}${c.parent_candidate ? ' · ← ' + esc(c.parent_candidate) : ''}
          </div>
          ${isProm && c.promotion_reason ? `<div style="font-size:11px;color:#c4b5fd;margin-top:3px">晋升依据: ${esc(c.promotion_reason)}</div>` : ''}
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
        <div style="font-size:11px;color:var(--muted)">${g.comparable_contract
          ? `${cands.length} 个同口径候选 · 阈值严格按冻结 ${esc(g.statistic || '-')} 判定`
          : `${cands.length} 条无冻结比较契约记录（仅展示原始数据，不参与排名或父子回退对比）`}</div>
      </div>
      <div class="mx-attested">
        ${inpParts || '<span>未登记独立环境/协议输入快照</span>'}
        <span style="margin-left:auto;color:#94a3b8">注：comparison_identity 不含物理设备编号；具体设备回执见各候选状态列。</span>
      </div>
      <div class="mx-scroll">
        <table class="mx-table">
          <thead>
            <tr>
              <th>候选 / 晋升理由</th>
              <th>验收状态 &amp; 回执凭证</th>
              <th>综合成绩</th>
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

