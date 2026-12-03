function artifactHref(snapshotName) {
  if (!snapshotName || /[\/\\]|\.\./.test(snapshotName)) return null;
  const encoded = encodeURIComponent(snapshotName);
  return LIVE_API ? `/artifacts/${encoded}` : `artifacts/${encoded}`;
}

function inferTriggerCommand(it) {
  const k = String(it.kind || '').toLowerCase();
  if (k === 'action') return 'harness-tracer action';
  if (k === 'evidence') return 'harness-tracer evidence';
  if (k === 'result') {
    const hasCmdLog = (it.artifacts || []).some(a => a && a.kind === 'command_log');
    return hasCmdLog ? 'harness-tracer run' : 'harness-tracer result';
  }
  return k ? `harness-tracer ${k}` : '';
}

function renderMeasurementsTable(rows, primaryMetric) {
  if (!Array.isArray(rows) || !rows.length) return '';
  const priority = ['case', 'shape', 'name', 'rows', 'width', 'hidden', 'k', 'dtype', 'input', 'dist'];
  const keySet = new Set();
  for (const row of rows) {
    if (row && typeof row === 'object') {
      for (const k of Object.keys(row)) keySet.add(k);
    }
  }
  const cols = [];
  for (const k of priority) {
    if (keySet.has(k)) { cols.push(k); keySet.delete(k); }
  }
  if (primaryMetric && keySet.has(primaryMetric)) {
    cols.push(primaryMetric); keySet.delete(primaryMetric);
  }
  for (const k of keySet) cols.push(k);
  if (!cols.length) return '';
  const isNumCol = {};
  for (const c of cols) {
    const vals = rows.map(r => r && r[c]).filter(v => v !== undefined && v !== null);
    isNumCol[c] = vals.length > 0 && vals.every(v => typeof v === 'number');
  }
  const head = cols.map(c => {
    const cls = [isNumCol[c] ? 'num' : '', c === primaryMetric ? 'primary-col' : ''].filter(Boolean).join(' ');
    return `<th${cls ? ` class="${cls}"` : ''}>${esc(c)}</th>`;
  }).join('');
  const body = rows.map(r => {
    const tds = cols.map(c => {
      const v = r ? r[c] : undefined;
      const cls = [isNumCol[c] ? 'num' : '', c === primaryMetric ? 'primary-col' : ''].filter(Boolean).join(' ');
      let txt = '-';
      let titleAttr = '';
      if (v !== undefined && v !== null) {
        if (Array.isArray(v)) {
          const allPrim = v.every(x => x === null || typeof x !== 'object');
          txt = allPrim ? v.map(x => fmtVal(x)).join(', ') : JSON.stringify(v);
        } else if (typeof v === 'object') {
          txt = JSON.stringify(v);
        } else {
          txt = fmtVal(v);
          if (typeof v === 'number' && String(v) !== txt) {
            titleAttr = ` title="${esc(String(v))}"`;
          }
        }
      }
      return `<td${cls ? ` class="${cls}"` : ''}${titleAttr}>${esc(txt)}</td>`;
    }).join('');
    return `<tr>${tds}</tr>`;
  }).join('');
  return `<div class="meas-wrap"><table class="meas-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div><details style="margin-top:4px"><summary style="cursor:pointer;font-size:11px;color:var(--muted)">原始 JSON</summary><pre style="margin-top:4px">${esc(JSON.stringify(rows, null, 2))}</pre></details>`;
}

function renderDiffHtml(diffText) {
  if (!diffText) return '<div style="padding:10px;color:var(--muted);font-size:12px">与父节点内容完全一致，无行级差异。</div>';
  const rawLines = String(diffText).split('\n');
  let inHunk = false;
  const lines = rawLines.map((ln, idx) => {
    let cls = 'diff-ctx';
    if (ln.startsWith('diff --git ') || ln.startsWith('index ')) {
      inHunk = false;
      cls = 'diff-meta';
    } else if (ln.startsWith('--- ') && idx + 1 < rawLines.length && rawLines[idx + 1].startsWith('+++ ')) {
      inHunk = false;
      cls = 'diff-meta';
    } else if (ln.startsWith('+++ ') && !inHunk) {
      cls = 'diff-meta';
    } else if (ln.startsWith('@@')) {
      inHunk = true;
      cls = 'diff-hunk';
    } else if (inHunk && ln.startsWith('+')) {
      cls = 'diff-add';
    } else if (inHunk && ln.startsWith('-')) {
      cls = 'diff-del';
    }
    return `<span class="diff-line ${cls}">${esc(ln)}</span>`;
  }).join('');
  return `<div class="diff-pre">${lines}</div>`;
}

function renderSourceHtml(sourceText) {
  if (!sourceText) return '<div style="padding:10px;color:var(--muted);font-size:12px">暂无内联源码内容。</div>';
  const lines = String(sourceText).split('\n').map((ln, idx) =>
    `<span class="diff-line diff-ctx"><span class="code-ln">${idx + 1}</span>${esc(ln)}</span>`
  ).join('');
  return `<div class="diff-pre">${lines}</div>`;
}

function renderItemCard(it) {
  const cs = catStyle(it.category);
  const metrics = Object.entries(it.metrics || {})
    .map(([k, v]) => `<span class="metric-chip">${esc(k)}=${esc(fmtVal(v))}</span>`).join(' ');
  const dur = it.duration_s != null ? `<span class="pill">${fmtDur(it.duration_s)}</span>` : '';
  const trig = inferTriggerCommand(it);
  const trigHtml = trig ? `<span class="trigger-cmd" title="触发该记录的 CLI 命令">${esc(trig)}</span>` : '';
  const target = it.target ? `<div class="item-meta">目标/命令: <code>${esc(it.target)}</code></div>` : '';
  const detail = it.detail ? `<div class="item-meta" style="white-space:pre-wrap;line-height:1.5">${esc(it.detail)}</div>` : '';
  const err = it.error ? `<div class="item-error">${esc(it.error)}</div>` : '';
  const arts = (it.artifacts || []).length
    ? `<div class="item-meta">产物: ${(it.artifacts || []).map(a => {
        const href = a && a.snapshot ? artifactHref(a.snapshot) : null;
        const lbl = esc(a.label || a.path);
        return href ? `<a class="artifact-link" href="${esc(href)}" target="_blank" rel="noopener">${lbl} ↗</a>` : `<code>${lbl}</code>`;
      }).join(' ')}</div>`
    : '';
  const eqBadge = it.evidence_quality
    ? `<span class="pill" style="font-size:10px;padding:0 5px;color:${it.evidence_quality === 'exclusive' ? 'var(--day-green, #34d399)' : 'var(--day-amber, #fde68a)'};border-color:${it.evidence_quality === 'exclusive' ? 'rgba(16,185,129,0.4)' : 'rgba(245,158,11,0.45)'}">${esc(it.evidence_quality)}</span>`
    : '';
  const roleBadge = (it.role === 'reference' || it.role === 'control')
    ? `<span class="pill" title="作为基线对照复测的 span，不覆盖本尝试自身指标与结论" style="font-size:10px;padding:0 5px;color:var(--day-teal, #5eead4);border-color:rgba(20,184,166,0.4)">对照复测</span>`
    : '';
  const caseBadge = it.case
    ? `<span class="pill" style="font-size:10px;padding:0 5px;color:var(--day-ink, #cbd5e1);border-color:rgba(148,163,184,0.35)">${esc(it.case)}</span>`
    : '';
  const supBadge = it.superseded ? '<span class="pill" style="color:var(--muted);border-color:rgba(148,163,184,0.35)">已修订覆盖</span>' : '';
  const supStyle = it.superseded ? ';opacity:0.62' : '';
  return `<div class="item-card" style="border-left-color:${cs.color}${supStyle}">
    <div class="item-top">
      <span class="prim-badge" style="background:${cs.bg};color:${cs.color};border:1px solid ${cs.border}" title="${esc(it.primitive_label || it.primitive)}">${esc(it.primitive || 'custom')}</span>
      <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">${roleBadge}${caseBadge}${eqBadge}${supBadge}${trigHtml}${dur}<span class="status-badge ${statusClass(it.status)}">${esc(it.status || 'ok')}</span></div>
    </div>
    <div class="item-title">${esc(it.title)}</div>
    ${target}${detail}
    ${Array.isArray(it.measurements) && it.measurements.length ? `<details${it.measurements.length <= 10 ? ' open' : ''}><summary style="cursor:pointer;font-size:11.5px;color:var(--muted);margin-top:4px">${it.measurements.length} 行测量数据</summary>${renderMeasurementsTable(it.measurements, (DAG.meta || {}).primary_metric)}</details>` : ''}
    ${metrics ? `<div class="metric-row" style="margin-top:5px;margin-bottom:0">${metrics}</div>` : ''}
    ${arts}${err}
  </div>`;
}

function renderHotCardHtml(hot, highlightNodeId) {
  const revs = hot.revisions || [];
  const latest = revs[revs.length - 1] || {};
  const hasWarn = hot.drift_status && hot.drift_status !== 'ok';
  const nodesHtml = (hot.all_nodes || hot.nodes || []).map(nid =>
    `<button type="button" class="oh-chip-btn teal" data-strategy-id="${esc(nid)}" style="${nid === highlightNodeId ? 'box-shadow:0 0 0 1px var(--day-teal, #5eead4)' : ''}">${esc(nid)}</button>`
  ).join(' ');
  const evCandsHtml = (hot.evidence_candidate_ids || []).length
    ? `<div class="oh-kv-row" style="margin-top:4px"><span class="oh-kv-key">证据指向候选:</span><span class="oh-kv-val">${hot.evidence_candidate_ids.map(cid => `<button type="button" class="oh-chip-btn" data-jump-attempt="${esc(cid)}">${esc(cid)}</button>`).join(' ')}</span></div>`
    : '';
  const revsHtml = revs.map(r => {
    const rWarn = r.drift_status && r.drift_status !== 'ok'
      ? `<div class="oh-warn-box">⚠ ${esc(r.drift_status === 'missing' ? '源文件缺失' : '摘要漂移')}（保留上次已验证内容 · 检查于 ${esc(fmtShortIso(r.checked_at))}）：${esc(r.drift_error || '')}</div>`
      : '';
    const snaps = (r.evidence_snapshots || []).map(sp => {
      const okTag = sp.verified ? '<span style="color:var(--day-green, #34d399)">✓</span>' : '<span style="color:var(--day-amber, #fbbf24)">⚠ 漂移</span>';
      return `<div style="font-size:11px;color:var(--muted)">${okTag} <code>${esc(sp.path)}</code></div>`;
    }).join('');
    const srcs = (r.evidence_sources || []).map(s => `<code>${esc(s)}</code>`).join(' ');
    return `<div class="oh-rev-card">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:4px">
        <span style="font-weight:700;font-size:11.5px;color:var(--day-ink, #e2e8f0)">r${esc(r.revision)} · ${esc(r.kind || 'observation')}</span>
        <span style="font-size:10.5px;color:var(--muted)">策略: ${esc((r.nodes || []).join(', ') || '-')}</span>
      </div>
      <div style="font-size:12px;color:var(--text-bright);line-height:1.5;white-space:pre-wrap">${esc(r.statement || '')}</div>
      ${r.applicability ? `<div class="item-meta"><b>适用条件:</b> ${esc(r.applicability)}</div>` : ''}
      ${r.limitations ? `<div class="item-meta"><b>局限/边界:</b> ${esc(r.limitations)}</div>` : ''}
      ${srcs ? `<div class="item-meta"><b>原始证据路径:</b> ${srcs}</div>` : ''}
      ${snaps}
      ${rWarn}
    </div>`;
  }).join('');
  return `<div class="oh-kb-card ${hasWarn ? 'has-warn' : ''}">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:5px">
      <span style="font-weight:700;color:var(--day-teal, #5eead4)">Hot ${esc(hot.id)} (最新 r${esc(hot.latest_revision || revs.length)})</span>
      <span class="pill" style="font-size:10.5px;${hasWarn ? 'color:var(--day-amber, #fbbf24);border-color:rgba(245,158,11,.45)' : 'color:var(--day-ink, #cbd5e1)'}">${esc(hot.readiness_label || '待审阅')}</span>
    </div>
    <div class="oh-kv-row"><span class="oh-kv-key">关联策略:</span><span class="oh-kv-val">${nodesHtml || '-'}</span></div>
    ${evCandsHtml}
    ${revs.length > 1
      ? `<details open><summary style="cursor:pointer;font-size:11px;color:var(--muted);margin-top:6px">共 ${revs.length} 个修订版本</summary>${revsHtml}</details>`
      : revsHtml}
  </div>`;
}

function renderCooledCardHtml(c) {
  const succs = Array.isArray(c.successors) && c.successors.length ? c.successors : (c.successor ? [c.successor] : []);
  const hasWarn = Boolean(succs.length || (c.drift_status && c.drift_status !== 'ok') || ['needs_revalidation', 'superseded'].includes(c.status));
  const rev = c.review || {};
  const prov = c.provenance || {};
  const succWarn = succs.length
    ? succs.map(s => `<div class="oh-warn-box">⚠ 截至上次同步（${esc(fmtShortIso(c.checked_at))}）：该版本已被后继 <code>${esc(s.version)}</code> 标记为 <b>${esc(s.status)}</b>${s.reason ? ' — ' + esc(s.reason) : ''}</div>`).join('')
    : (['needs_revalidation', 'superseded'].includes(c.status)
      ? `<div class="oh-warn-box">⚠ 截至上次同步（${esc(fmtShortIso(c.checked_at))}）：当前状态为 <b>${esc(c.status)}</b></div>`
      : '');
  const driftWarn = (c.drift_status && c.drift_status !== 'ok')
    ? `<div class="oh-warn-box">⚠ 源文件${esc(c.drift_status === 'missing' ? '缺失' : '漂移')}（保留上次已验证内容 · 检查于 ${esc(fmtShortIso(c.checked_at))}）：${esc(c.drift_error || '')}</div>`
    : '';
  return `<div class="oh-kb-card cooled ${hasWarn ? 'has-warn' : ''}">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:5px">
      <span style="font-weight:700;color:var(--day-purple, #c4b5fd)">Cooled ${esc(c.id)}${c.version ? ' · ' + esc(c.version) : ''}</span>
      <span class="status-badge ${c.status === 'active' && !succs.length ? 'st-passed' : 'st-parked'}">${esc(succs.length ? succs[0].status : (c.status || 'active'))}</span>
    </div>
    ${c.reason ? `<div class="item-meta"><b>绑定理由:</b> ${esc(c.reason)}</div>` : ''}
    ${c.statement ? `<div style="font-size:12px;color:var(--text-bright);margin-top:4px;line-height:1.5">${esc(c.statement)}</div>` : ''}
    ${c.applicability ? `<div class="item-meta"><b>适用条件:</b> ${esc(c.applicability)}</div>` : ''}
    ${c.limitations ? `<div class="item-meta"><b>局限/边界:</b> ${esc(c.limitations)}</div>` : ''}
    ${c.evidence_summary ? `<div class="item-meta"><b>独立复核摘要:</b> ${esc(c.evidence_summary)}</div>` : ''}
    ${rev.reviewer ? `<div class="item-meta"><b>人工审批:</b> ${esc(rev.reviewer)} · ${esc(rev.reviewed_at || '')}${rev.delivery ? ' · delivery=' + esc(rev.delivery) : ''}${c.approval_sha256 ? ' · approval_sha=' + esc(String(c.approval_sha256).slice(0, 12)) : ''}</div>` : ''}
    ${prov.hot_id ? `<div class="item-meta"><b>来源 Hot:</b> ${esc(prov.hot_id)} r${esc(prov.revision || '')}${prov.operator ? ' (' + esc(prov.operator) + ')' : ''}</div>` : ''}
    <div class="item-meta"><b>文件:</b> <code>${esc(c.path)}</code></div>
    ${succWarn}${driftWarn}
  </div>`;
}

function formatRunCandRolesHtml(r) {
  const inId = r.input_candidate_id || null;
  const evId = r.evaluated_candidate_id || null;
  const prods = Array.isArray(r.produced_candidate_ids) ? r.produced_candidate_ids : [];
  const chips = [];
  if (!prods.length && evId && (!inId || inId === evId)) {
    chips.push(`<span class="tl-mini-chip green">复测 ${esc(evId)}</span>`);
  } else if (inId && prods.length) {
    chips.push(`<span class="tl-mini-chip blue">输入 ${esc(inId)} → 产出 ${esc(prods.join(','))}</span>`);
    if (evId) chips.push(`<span class="tl-mini-chip green">评测 ${esc(evId)}</span>`);
  } else if (!inId && prods.length) {
    chips.push(`<span class="tl-mini-chip blue">产出 ${esc(prods.join(','))}</span>`);
    if (evId) chips.push(`<span class="tl-mini-chip green">评测 ${esc(evId)}</span>`);
  } else if (inId && !evId && !prods.length) {
    chips.push(`<span class="tl-mini-chip">基于 ${esc(inId)}</span>`);
  } else {
    if (inId) chips.push(`<span class="tl-mini-chip">输入 ${esc(inId)}</span>`);
    if (evId) chips.push(`<span class="tl-mini-chip green">评测 ${esc(evId)}</span>`);
  }
  return chips.join(' ');
}

function renderHarnessDeviceReceiptBadge(recs, fallbackBackend) {
  const list = Array.isArray(recs) ? recs : [];
  const devRecs = list.filter(r => r && r.has_device_receipt);
  if (devRecs.length) {
    const isOk = r => (
      r.device_identity_ok === true
      && r.device_conflicts_valid === true
      && r.device_status === 'released'
      && r.device_conflicts === 0
      && r.device_exits_ok === true
    );
    const bad = devRecs.find(r => !isOk(r));
    if (!bad) {
      return `<span class="pill" style="font-size:10px;padding:0 5px;color:var(--day-green, #34d399);border-color:rgba(16,185,129,.4)">✓ device_receipt (${devRecs.length})</span>`;
    }
    const reason = bad.device_identity_ok !== true
      ? (bad.device_status || 'identity_mismatch')
      : (bad.device_conflicts_valid !== true
        ? 'malformed_conflicts'
        : (bad.device_conflicts > 0
          ? `conflicts:${bad.device_conflicts}`
          : (bad.device_exits_ok !== true ? 'nonzero_exit' : `期望 released，实际 ${bad.device_status || '缺失'}`)));
    return `<span class="pill" style="font-size:10px;padding:0 5px;color:var(--day-amber, #fbbf24);border-color:rgba(245,158,11,.45)">⚠ device_receipt (${esc(reason)})</span>`;
  }
  if (list.length) {
    return `<span class="pill" style="font-size:10px;padding:0 5px">execution_receipt (${list.length} · ${esc(list[0].backend || fallbackBackend || '')})</span>`;
  }
  return '';
}

function renderHarnessCandidateGroupMetricsHtml(cid, oh) {
  const groups = (oh && Array.isArray(oh.comparison_groups)) ? oh.comparison_groups : [];
  const rows = [];
  for (const g of groups) {
    const ce = (g.candidates || []).find(c => c.candidate_id === cid);
    if (ce) rows.push({ group: g, entry: ce });
  }
  if (!rows.length) return '';
  return `<div class="cand-group-metrics" style="margin-top:4px;margin-bottom:2px">${rows.map(({ group: g, entry: ce }, idx) => {
    const mName = formatGroupMetricName(g);
    const mVal = ce.aggregate_metric != null
      ? formatGroupMetricValue(g, ce.aggregate_metric)
      : (ce.performance_status || '不完整');
    return `<div class="cand-group-row${idx > 0 ? ' secondary' : ''}">
      <span class="cand-group-left"><span class="gm-id">${esc(g.group_id)}</span><span class="gm-name">${esc(mName)} (${esc(g.statistic || '-')})</span></span>
      <span class="gm-val">${esc(mVal)}</span>
    </div>`;
  }).join('')}</div>`;
}

function renderHarnessRunCardHtml(r, opts) {
  const o = opts || {};
  const stTxt = r.disposition ? `closed:${r.disposition}` : (r.lifecycle_status || r.status || 'accepted');
  const durTxt = r.timing_status === 'timed' && r.duration_s != null
    ? fmtDur(r.duration_s)
    : (r.timing_status ? timingStatusLabel(r.timing_status) : '');
  const roleBadges = (o.roleBadges || []).map(b =>
    `<span class="pill" style="font-size:10px;padding:0 5px;${b.style || ''}">${esc(b.text)}</span>`
  ).join(' ');
  const candRolesHtml = o.showCandRoles ? formatRunCandRolesHtml(r) : '';
  const jobChips = (r.jobs || []).map(j => {
    const om = describeJobOutcome(j, r.receipt_spans || []);
    return `<span class="pill" style="font-size:10px;padding:0 5px;color:${om.color};border-color:${om.color}">${esc(om.label)}</span>`;
  }).join(' ');
  const recDur = (r.receipt_spans || [])
    .filter(sp => sp && sp.duration_s != null)
    .reduce((s, sp) => s + Number(sp.duration_s || 0), 0);
  const recChip = recDur > 0 ? `<span class="pill" style="font-size:10px;padding:0 5px">receipt ${esc(fmtDur(recDur))}</span>` : '';
  const arts = (o.artifacts || r.artifacts || []).map(a => {
    const href = a && a.snapshot ? artifactHref(a.snapshot) : null;
    const lbl = esc(a.label || a.path);
    return href ? `<a class="artifact-link" href="${esc(href)}" target="_blank" rel="noopener">${lbl} ↗</a>` : `<code>${lbl}</code>`;
  }).join(' ');
  const canJump = Boolean(harnessTimelineData() && (harnessTimelineData().runs || []).some(tr => tr.run_id === r.run_id));
  const jumpAttr = canJump ? ` data-jump-run="${esc(r.run_id)}" style="cursor:pointer;border-left-color:var(--day-blue, #60a5fa)"` : ' style="border-left-color:var(--day-blue, #60a5fa)"';
  return `<div class="item-card"${jumpAttr}>
    <div class="item-top">
      <div style="display:flex;gap:5px;align-items:center;flex-wrap:wrap">
        <span style="font-weight:700;color:var(--day-blue, #93c5fd)">${esc(r.run_id)}</span>
        <span class="prim-badge" style="background:rgba(96,165,250,0.14);color:var(--day-blue, #93c5fd);border:1px solid rgba(96,165,250,0.35)">${esc(r.stage)}${r.operation ? ' / ' + esc(r.operation) : ''}</span>
        ${roleBadges}
      </div>
      <div style="display:flex;gap:5px;align-items:center;flex-wrap:wrap">
        ${durTxt ? `<span class="pill" style="font-size:10px;padding:0 5px;font-family:monospace">${esc(durTxt)}</span>` : ''}
        <span class="status-badge ${statusClass(r.lifecycle_status || r.status)}">${esc(stTxt)}</span>
      </div>
    </div>
    ${(candRolesHtml || jobChips || recChip) ? `<div style="display:flex;gap:4px;flex-wrap:wrap;margin-top:4px;align-items:center">${candRolesHtml}${jobChips}${recChip}</div>` : ''}
    ${r.summary ? `<div class="item-meta" style="color:var(--text);white-space:pre-wrap;line-height:1.48;margin-top:4px">${esc(r.summary)}</div>` : ''}
    ${r.task_path ? `<div class="item-meta">TASK: <code>${esc(r.task_path)}</code>${r.result_path ? ' · RESULT: <code>' + esc(r.result_path) + '</code>' : ''}</div>` : ''}
    ${arts ? `<div class="item-meta">产物: ${arts}</div>` : ''}
    ${canJump ? '<div class="item-meta" style="color:var(--day-blue, #60a5fa);font-size:10.5px">点击查看 Run 调度、预留与设备回执 →</div>' : ''}
  </div>`;
}

function renderStrategyDrawer(sn) {
  const drawer = document.getElementById('detail-drawer');
  const resizer = document.getElementById('drawer-resizer');
  const oh = ohData();
  if (!sn || !oh) {
    drawer.classList.add('hidden');
    if (resizer) resizer.classList.add('hidden');
    return;
  }
  drawer.classList.remove('hidden');
  if (resizer) resizer.classList.remove('hidden');
  drawer.style.width = state.drawerWidth + 'px';

  document.getElementById('drawer-title').textContent = `${sn.id}: ${sn.title || sn.hypothesis || sn.id}`;
  const stEl = document.getElementById('drawer-status');
  if (stEl) {
    stEl.textContent = sn.status || 'open';
    stEl.className = `status-badge ${statusClass(sn.status || 'open')}`;
  }
  const subParts = [
    sn.parent ? `parent: ${sn.parent}` : 'root search_node',
    sn.mechanism_id ? `mechanism_id: ${sn.mechanism_id}` : null,
    sn.is_current ? 'current_node' : null,
  ].filter(Boolean);
  document.getElementById('drawer-sub').textContent = subParts.join(' · ');
  const tabsBar = drawer.querySelector('.drawer-tabs');
  if (tabsBar) tabsBar.style.display = 'none';

  const body = document.getElementById('drawer-body');
  const kn = oh.knowledge || {};
  const ohCands = oh.candidates || {};
  const attById = Object.fromEntries((DAG.attempts || []).map(a => [a.id, a]));
  const srunById = Object.fromEntries((oh.standalone_runs || []).map(r => [r.run_id, r]));
  const hotById = Object.fromEntries((kn.hot || []).map(h => [h.id, h]));
  const cooledByKey = Object.fromEntries((kn.cooled || []).map(c => [c.key, c]));

  let html = '';
  // 1. Native search_node + search-plan@1
  const plan = sn.plan;
  const planHtml = plan ? `
    <div class="oh-kv-grid" style="margin-top:8px;padding-top:8px;border-top:1px solid var(--border)">
      <div class="oh-kv-row"><span class="oh-kv-key">mechanism_id:</span><span class="oh-kv-val"><code>${esc(plan.mechanism_id || sn.mechanism_id || '')}</code></span></div>
      ${plan.expected ? `<div class="oh-kv-row"><span class="oh-kv-key">expected:</span><span class="oh-kv-val">${esc(plan.expected)}</span></div>` : ''}
      ${plan.falsifier ? `<div class="oh-kv-row"><span class="oh-kv-key">falsifier:</span><span class="oh-kv-val" style="color:var(--day-red, #fca5a5)">${esc(plan.falsifier)}</span></div>` : ''}
      ${plan.keep ? `<div class="oh-kv-row"><span class="oh-kv-key">keep:</span><span class="oh-kv-val" style="color:var(--day-green, #6ee7b7)">${esc(plan.keep)}</span></div>` : ''}
      ${plan.discard ? `<div class="oh-kv-row"><span class="oh-kv-key">discard:</span><span class="oh-kv-val" style="color:var(--day-amber, #fcd34d)">${esc(plan.discard)}</span></div>` : ''}
      ${plan.simplification ? `<div class="oh-kv-row"><span class="oh-kv-key">simplification:</span><span class="oh-kv-val">${esc(plan.simplification)}</span></div>` : ''}
      ${plan.changed_conditions ? `<div class="oh-kv-row"><span class="oh-kv-key">changed_conditions:</span><span class="oh-kv-val">${esc(plan.changed_conditions)}</span></div>` : ''}
      ${(plan.prior_nodes || []).length ? `<div class="oh-kv-row"><span class="oh-kv-key">prior_nodes:</span><span class="oh-kv-val">${plan.prior_nodes.map(pid => `<button type="button" class="oh-chip-btn teal" data-strategy-id="${esc(pid)}">${esc(pid)}</button>`).join(' ')}</span></div>` : ''}
      ${plan.drift_status && plan.drift_status !== 'ok' ? `<div class="oh-warn-box">⚠ search-plan@1 漂移（${esc(fmtShortIso(plan.checked_at))}）：${esc(plan.drift_error || '')}</div>` : ''}
    </div>` : '';
  const selReasons = (sn.select_reasons || []).map(sr => `<div class="item-meta">· ${esc(sr.reason)}${sr.at ? ' (' + esc(fmtShortIso(sr.at)) + ')' : ''}</div>`).join('');
  html += `<div class="section">
    <div class="section-title"><span>search_node · search-plan@1</span>${sn.parent ? `<button type="button" class="oh-chip-btn teal" data-strategy-id="${esc(sn.parent)}">↑ parent ${esc(sn.parent)}</button>` : ''}</div>
    <div class="oh-kv-grid">
      <div class="oh-kv-row"><span class="oh-kv-key">策略假设</span><span class="oh-kv-val">${esc(sn.hypothesis || '-')}</span></div>
      ${sn.scope ? `<div class="oh-kv-row"><span class="oh-kv-key">scope:</span><span class="oh-kv-val">${esc(sn.scope)}</span></div>` : ''}
      ${sn.status_reason ? `<div class="oh-kv-row"><span class="oh-kv-key">status_reason:</span><span class="oh-kv-val">${esc(sn.status_reason)}</span></div>` : ''}
    </div>
    ${selReasons ? `<div style="margin-top:6px"><div style="font-size:11px;color:var(--muted);font-weight:600">select:</div>${selReasons}</div>` : ''}
    ${planHtml}
  </div>`;

  // 2. Candidates under this search_node
  const cids = sn.candidate_ids || [];
  const candRows = cids.map(cid => {
    const a = attById[cid];
    const ohC = ohCands[cid] || {};
    if (!a) return `<div class="item-card"><div class="item-title">${esc(cid)}</div></div>`;
    const prom = DAG.promoted_attempt_id === cid ? '<span class="pill" title="tree.best (promote-candidate)" style="background:rgba(139,92,246,.22);color:var(--day-purple, #c4b5fd);border-color:rgba(139,92,246,.5);font-size:10px;padding:0 5px">⬆ promoted</span>' : '';
    const edgeParent = (DAG.edges || []).find(e => e.type === 'code_from' && e.target === cid);
    const parentId = ohC.parent_candidate || (edgeParent ? edgeParent.source : null);
    const parentPill = parentId
      ? `<span class="cand-parent-pill">parent: ${esc(parentId)}</span>`
      : '<span class="cand-parent-pill root">root</span>';
    const grpMetrics = renderHarnessCandidateGroupMetricsHtml(cid, oh);
    const desc = ohC.description || displayTitle(a);
    return `<div class="item-card" data-jump-attempt="${esc(cid)}" style="cursor:pointer;border-left-color:#3b82f6">
      <div class="item-top">
        <span style="display:inline-flex;align-items:center;gap:5px;flex-wrap:wrap;font-weight:700;color:var(--day-blue, #93c5fd)">${esc(cid)} ${parentPill} ${prom}</span>
        <span class="status-badge ${statusClass(a.status)}">${esc(harnessCandidateStatus(a.status || 'ok'))}</span>
      </div>
      <div class="item-title">${esc(desc)}</div>
      ${grpMetrics}
      ${a.summary && a.summary !== desc ? `<div class="item-meta">${esc(a.summary)}</div>` : ''}
    </div>`;
  }).join('');
  html += `<div class="section">
    <div class="section-title"><span>candidates</span><span>${cids.length}</span></div>
    ${candRows || '<div style="font-size:12px;color:var(--muted)">该节点尚无已登记 candidate。</div>'}
  </div>`;

  // 3. All Runs (`runs`) belonging to this search_node (no invented "独立 Run" split!)
  const htl = harnessTimelineData();
  const nodeRuns = htl
    ? (htl.runs || []).filter(r => r.search_node_id === sn.id)
    : (sn.standalone_run_ids || []).map(rid => srunById[rid]).filter(Boolean);
  if (nodeRuns.length) {
    const runRows = nodeRuns.map(r => {
      const srun = srunById[r.run_id];
      return renderHarnessRunCardHtml(r, {
        showCandRoles: true,
        artifacts: srun ? srun.artifacts : [],
      });
    }).join('');
    html += `<div class="section">
      <div class="section-title"><span>runs</span><span>${nodeRuns.length}</span></div>
      ${runRows}
    </div>`;
  }

  // 4 & 5. Hot & Cooled knowledge (omit empty boilerplate boxes)
  const hids = sn.hot_ids || [];
  if (hids.length) {
    const hotHtml = hids.map(hid => hotById[hid] ? renderHotCardHtml(hotById[hid], sn.id) : '').join('');
    html += `<div class="section">
      <div class="section-title"><span>hot</span><span>${hids.length}</span></div>
      ${hotHtml}
    </div>`;
  }
  const ckeys = sn.cooled_keys || [];
  if (ckeys.length) {
    const cooledHtml = ckeys.map(ck => cooledByKey[ck] ? renderCooledCardHtml(cooledByKey[ck]) : '').join('');
    html += `<div class="section">
      <div class="section-title"><span>cooled</span><span>${ckeys.length}</span></div>
      ${cooledHtml}
    </div>`;
  }
  if (!hids.length && !ckeys.length && !nodeRuns.length) {
    html += '<div style="font-size:11.5px;color:var(--muted);padding:2px 4px">该节点暂无关联 runs 或 hot / cooled 知识记录。</div>';
  } else if (!hids.length && !ckeys.length) {
    html += '<div style="font-size:11.5px;color:var(--muted);padding:2px 4px">该节点暂无关联 hot / cooled 知识记录。</div>';
  }

  body.innerHTML = html;
}

function renderWarningsDrawer() {
  const drawer = document.getElementById('detail-drawer');
  const resizer = document.getElementById('drawer-resizer');
  const oh = ohData();
  if (!oh) return;
  drawer.classList.remove('hidden');
  if (resizer) resizer.classList.remove('hidden');
  drawer.style.width = state.drawerWidth + 'px';

  const kn = oh.knowledge || {};
  const proj = oh.project || {};
  const baseWarns = Array.isArray(kn.warnings) ? kn.warnings : [];
  const projWarns = [];
  if (proj.source_conflict) {
    projWarns.push({ kind: 'source_conflict', message: `来源冲突: ${proj.source_conflict}`, checked_at: proj.synced_at || kn.checked_at });
  }
  if (proj.sync_error) {
    projWarns.push({ kind: 'sync_error', message: `同步失败: ${proj.sync_error}`, checked_at: proj.synced_at || kn.checked_at });
  }
  if (Number(proj.sync_lag || 0) > 0) {
    projWarns.push({ kind: 'sync_lag', message: `同步落后 ${proj.sync_lag} 条事件`, checked_at: proj.synced_at || kn.checked_at });
  }
  if (proj.sync_status && proj.sync_status !== 'ok' && !projWarns.length) {
    projWarns.push({ kind: 'sync_status', message: `同步状态异常: ${proj.sync_status}`, checked_at: proj.synced_at || kn.checked_at });
  }
  const warns = [...projWarns, ...baseWarns];
  document.getElementById('drawer-title').textContent = `同步与知识提醒 (${warns.length})`;
  const stEl = document.getElementById('drawer-status');
  if (stEl) {
    stEl.textContent = warns.length ? 'warning' : 'ok';
    stEl.className = `status-badge ${warns.length ? 'st-parked' : 'st-passed'}`;
  }
  document.getElementById('drawer-sub').textContent = `账本协议 ${proj.tree_schema || 'search'} · 已同步 ${proj.upstream_event_count || 0} 条事件${proj.last_upstream_event_id ? ' (' + proj.last_upstream_event_id + ')' : ''} · 上次同步 ${fmtShortIso(proj.synced_at || kn.checked_at)}`;
  const tabsBar = drawer.querySelector('.drawer-tabs');
  if (tabsBar) tabsBar.style.display = 'none';

  const body = document.getElementById('drawer-body');
  if (!warns.length) {
    body.innerHTML = '<div class="section"><div style="color:var(--day-green, #34d399);font-size:12px">截至上次同步，所有已引用知识与计划文件均通过校验。</div></div>';
    return;
  }
  body.innerHTML = `<div class="section">
    <div class="section-title"><span>告警列表（保留上次已验证内容）</span><span>${warns.length} 条</span></div>
    ${warns.map(w => {
      const nids = w.search_node_ids || (w.search_node_id ? [w.search_node_id] : []);
      const jump = nids.map(nid => `<button type="button" class="oh-chip-btn teal" data-strategy-id="${esc(nid)}">查看策略 ${esc(nid)}</button>`).join(' ');
      return `<div class="oh-kb-card has-warn">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:4px">
          <span style="font-weight:700;color:var(--day-amber, #fbbf24)">${esc(w.kind || 'warning')}</span>
          <span style="font-size:10.5px;color:var(--muted)">${esc(fmtShortIso(w.checked_at))}</span>
        </div>
        <div style="font-size:12px;color:var(--text-bright);line-height:1.45">${esc(w.message || '')}</div>
        ${w.target ? `<div class="item-meta">目标: <code>${esc(w.target)}</code></div>` : ''}
        ${jump ? `<div style="margin-top:6px;display:flex;gap:6px;flex-wrap:wrap">${jump}</div>` : ''}
      </div>`;
    }).join('')}
  </div>`;
}

function renderRunDrawer(run) {
  const drawer = document.getElementById('detail-drawer');
  const resizer = document.getElementById('drawer-resizer');
  if (!run) {
    drawer.classList.add('hidden');
    if (resizer) resizer.classList.add('hidden');
    return;
  }
  drawer.classList.remove('hidden');
  if (resizer) resizer.classList.remove('hidden');
  drawer.style.width = state.drawerWidth + 'px';

  document.getElementById('drawer-title').textContent = `Run ${run.run_id}`;
  const stEl = document.getElementById('drawer-status');
  if (stEl) {
    const stTxt = run.disposition ? `closed:${run.disposition}` : (run.lifecycle_status || 'in_flight');
    stEl.textContent = stTxt;
    stEl.className = `status-badge ${statusClass(run.lifecycle_status || 'in_flight')}`;
  }
  const subParts = [
    run.stage,
    run.operation || null,
    run.timing_status === 'timed' && run.duration_s != null ? `调度时长 ${fmtDur(run.duration_s)}` : timingStatusLabel(run.timing_status),
  ].filter(Boolean);
  document.getElementById('drawer-sub').textContent = subParts.join(' · ');
  const tabsBar = drawer.querySelector('.drawer-tabs');
  if (tabsBar) tabsBar.style.display = 'none';

  const stratBtn = run.search_node_id
    ? `<button type="button" class="oh-chip-btn teal" data-strategy-id="${esc(run.search_node_id)}">策略 ${esc(run.search_node_id)} →</button>`
    : '-';
  const inBtn = run.input_candidate_id
    ? `<button type="button" class="oh-chip-btn" data-jump-attempt="${esc(run.input_candidate_id)}">输入 ${esc(run.input_candidate_id)}</button>`
    : '<span style="color:var(--muted)">无</span>';
  const evBtn = run.evaluated_candidate_id
    ? `<button type="button" class="oh-chip-btn" data-jump-attempt="${esc(run.evaluated_candidate_id)}">评测 ${esc(run.evaluated_candidate_id)}</button>`
    : '<span style="color:var(--muted)">无</span>';
  const prodBtns = Array.isArray(run.produced_candidate_ids) && run.produced_candidate_ids.length
    ? run.produced_candidate_ids.map(cid => `<button type="button" class="oh-chip-btn" data-jump-attempt="${esc(cid)}">产出 ${esc(cid)}</button>`).join(' ')
    : '<span style="color:var(--muted)">无</span>';

  let html = '';
  const intervals = taskIntervals(run);
  if (intervals.length) {
    html += `<div class="section"><div class="section-title">从派发到接收或关闭 · 本地时间</div>
      ${intervals.map(w => `<div class="item-meta">${esc(fmtClock(w.s))}–${esc(fmtClock(w.e))} · ${phaseDuration((w.e-w.s)/1000)} · ${esc(w.label)}</div>`).join('')}</div>`;
  }
  const incomplete = (run.coordinator_activities || []).filter(a => !a.ended_at);
  if (incomplete.length) html += `<div class="section"><div class="section-title">只有开始记录的活动</div>
    ${incomplete.map(a => `<div class="item-meta">${esc(fmtClock(Date.parse(a.started_at)))} · ${esc(a.label)}</div>`).join('')}</div>`;
  const spans = run.phase_spans || [];
  html += `<div class="section"><div class="section-title">执行器阶段耗时</div>
    ${livePhaseLabel(run)}
    <div>${esc(phaseTotals(run) || '暂无阶段耗时记录')}</div>
    ${['compile','accuracy','benchmark'].filter(k => !spans.some(s => s.phase === k)).map(k => `<div class="item-meta">${workerPhaseLabels[k]} · 未采到独立边界</div>`).join('')}
    ${spans.length ? `<div class="item-meta">主机墙钟耗时。懒编译可包含在精度或测速阶段中，阶段不能直接相加。</div>
    <details><summary>逐次记录（${spans.length}）</summary>${spans.map(s => {
      const phase = observedPhaseLabel(s);
      let clock = '仅有耗时';
      if (s.source === 'jit_log_seconds') {
        const log = s.scope === 'guard' ? '设备守护日志' : '评测进程日志';
        const range = s.log_window ? s.log_window.slice(1).map(t => t.slice(11)).join('–') : '';
        clock = `${log} ${range}（源时钟，秒级）`;
      } else if (s.started_at) {
        const end = s.ended_at ? fmtClock(Date.parse(s.ended_at)) : '结束未知';
        clock = `${fmtClock(Date.parse(s.started_at))}–${end}${s.aligned ? '' : '（执行端，未对齐）'}`;
      }
      const text = [phase, s.case_id || s.request_id, phaseDuration(s.duration_s), clock, phaseStatusLabel(s.status)];
      if (s.source === 'tilelang_bench') text.push('TileLang 本地 bench', s.evaluation_id, s.source_path);
      return `<div class="item-meta">${esc(text.filter(Boolean).join(' · '))}</div>`;
    }).join('')}</details>` : ''}</div>`;
  html += `<div class="section">
    <div class="section-title"><span>任务与候选</span><span>${esc(timingStatusLabel(run.timing_status))}</span></div>
    <div class="oh-kv-grid">
      <div class="oh-kv-row"><span class="oh-kv-key">所属策略:</span><span class="oh-kv-val">${stratBtn}</span></div>
      <div class="oh-kv-row"><span class="oh-kv-key">阶段/模式:</span><span class="oh-kv-val"><code>${esc(run.stage)}${run.operation ? ' / ' + esc(run.operation) : ''}</code>${run.queue_item_id ? ` · queue=${esc(run.queue_item_id)}` : ''}${run.batch_id ? ` · batch=${esc(run.batch_id)}` : ''}</span></div>
      <div class="oh-kv-row"><span class="oh-kv-key">候选角色:</span><span class="oh-kv-val" style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">输入:${inBtn} · 评测:${evBtn} · 产出:${prodBtns}</span></div>
      <div class="oh-kv-row"><span class="oh-kv-key">协调者时间:</span><span class="oh-kv-val">${run.admitted_at ? esc(fmtShortIso(run.admitted_at)) : '未记录准入'} → ${run.ended_at ? esc(fmtShortIso(run.ended_at)) : (run.open ? '尚未收尾' : '未记录终态')}${run.duration_s != null ? ` (<b>${esc(fmtDur(run.duration_s))}</b>)` : ''}</span></div>
      ${run.summary ? `<div class="oh-kv-row"><span class="oh-kv-key">摘要:</span><span class="oh-kv-val" style="white-space:pre-wrap">${esc(run.summary)}</span></div>` : ''}
      ${run.task_path ? `<div class="oh-kv-row"><span class="oh-kv-key">TASK:</span><span class="oh-kv-val">${(ohData()?.materials || []).some(f => f.group === 'tasks' && f.path === run.task_path)
        ? `<a href="${esc(materialLink('tasks',run.task_path))}">阅读任务契约</a>` : `<code>${esc(run.task_path)}</code>`}</span></div>` : ''}
      ${run.result_path ? `<div class="oh-kv-row"><span class="oh-kv-key">RESULT:</span><span class="oh-kv-val"><code>${esc(run.result_path)}</code></span></div>` : ''}
    </div>
  </div>`;

  const reservations = run.reservations || [];
  if (reservations.length) {
    const resRows = reservations.map(r => `<div class="item-card" style="border-left-color:#f59e0b">
      <div class="item-top">
        <span style="font-weight:700;color:var(--day-amber, #fde68a)">${esc(r.reservation_id)}</span>
        <span class="pill">${esc(r.pool || '-')} · ${r.duration_s != null ? esc(fmtDur(r.duration_s)) : esc(timingStatusLabel(r.timing_status))}</span>
      </div>
      <div class="item-meta">额度: used=<b>${esc(r.used != null ? r.used : '-')}</b> / amount=${esc(r.amount != null ? r.amount : '-')}${r.unit ? ' ' + esc(r.unit) : ''} · ${r.settled ? '已结算' : '未结算'}</div>
      <div class="item-meta">${r.reserved_at ? esc(fmtShortIso(r.reserved_at)) : '-'} → ${r.settled_at ? esc(fmtShortIso(r.settled_at)) : (r.open ? '未结算' : '-')}</div>
    </div>`).join('');
    html += `<div class="section">
      <div class="section-title"><span>已预留设备时段 (Reservations)</span><span>${reservations.length} 条</span></div>
      ${resRows}
    </div>`;
  }

  const receipts = run.receipt_spans || [];
  const jobs = run.jobs || [];
  if (jobs.length) {
    const jobRows = jobs.map(j => {
      const om = describeJobOutcome(j, receipts);
      const obs = j.observation || {};
      const obsBits = [];
      if (obs.device_guard_started != null) obsBits.push(`guard_started=${obs.device_guard_started}`);
      if (obs.device_worker_started != null) obsBits.push(`worker_started=${obs.device_worker_started}`);
      if (obs.guard_exit != null) obsBits.push(`guard_exit=${obs.guard_exit}`);
      if (obs.supervisor_exit != null) obsBits.push(`supervisor_exit=${obs.supervisor_exit}`);
      if (obs.query_exit != null) obsBits.push(`query_exit=${obs.query_exit}`);
      const workerVerdict = om.startedWorker === true
        ? '<span class="pill" style="color:var(--day-green, #34d399);border-color:rgba(16,185,129,.42);font-size:10px;padding:0 5px">✓ 已启动设备任务</span>'
        : (om.startedWorker === false
          ? '<span class="pill" style="color:var(--day-amber, #fbbf24);border-color:rgba(245,158,11,.45);font-size:10px;padding:0 5px">未启动设备任务</span>'
          : '');
      return `<div class="item-card" style="border-left-color:${om.color}">
        <div class="item-top">
          <span style="font-weight:700;color:var(--text-bright)">${esc(requestPurpose(run, j))} · ${esc(j.job_id)}</span>
          <div style="display:flex;gap:5px;align-items:center;flex-wrap:wrap">
            ${workerVerdict}
            <span class="pill" style="color:${om.color};border-color:${om.color}">${esc(om.label)}</span>
            <span class="status-badge ${statusClass(j.final_status)}">${esc(j.final_status)}</span>
          </div>
        </div>
        <div class="item-meta">预留: <code>${esc(j.reservation_id || '-')}</code> · Pool: <code>${esc(j.pool || '-')}</code> · 耗时: ${j.duration_s != null ? esc(fmtDur(j.duration_s)) : esc(timingStatusLabel(j.timing_status))}</div>
        <div class="item-meta">intent=${j.intent_at ? esc(fmtShortIso(j.intent_at)) : '-'}${j.submitted_at ? ' · submitted=' + esc(fmtShortIso(j.submitted_at)) : ''}${j.terminal_at ? ' · terminal=' + esc(fmtShortIso(j.terminal_at)) : ''}</div>
        ${obsBits.length ? `<div class="item-meta">验证观测: <code>${esc(obsBits.join(' · '))}</code></div>` : ''}
        ${obs.diagnostic_excerpt ? `<div class="item-meta" style="color:var(--day-amber, #fde68a)">${esc(obs.diagnostic_excerpt)}</div>` : ''}
      </div>`;
    }).join('');
    html += `<div class="section">
      <div class="section-title"><span>执行请求与设备使用记录</span><span>${jobs.length} 条</span></div>
      ${jobRows}
    </div>`;
  }

  if (receipts.length) {
    const recRows = receipts.map(r => `<div class="item-card" style="border-left-color:#10b981">
      <div class="item-top">
        <span style="font-weight:700;color:var(--day-green, #6ee7b7)">${esc(r.request_id || '(anonymous)')}</span>
        <div style="display:flex;gap:5px;align-items:center">
          <span class="pill">${esc(r.clock_domain)}</span>
          <span class="status-badge ${statusClass(r.status)}">${esc(r.status || 'ok')}</span>
        </div>
      </div>
      <div class="item-meta">Backend: <code>${esc(r.backend || '-')}</code> · 耗时: <b>${r.duration_s != null ? esc(fmtDur(r.duration_s)) : '-'}</b> · valid=${esc(r.valid)}${r.matched_job_id ? ` · 关联执行请求=${esc(r.matched_job_id)}` : ''}</div>
      ${r.started_at || r.ended_at ? `<div class="item-meta">${r.started_at ? esc(fmtShortIso(r.started_at)) : '-'} → ${r.ended_at ? esc(fmtShortIso(r.ended_at)) : '-'}</div>` : ''}
      ${r.device_status ? `<div class="item-meta">设备回执: <code>${esc(r.device_status)}</code> (exits_ok=${esc(r.device_exits_ok)})</div>` : ''}
    </div>`).join('');
    html += `<div class="section">
      <div class="section-title"><span>验证执行回执 (Execution Receipts)</span><span>${receipts.length} 条</span></div>
      ${recRows}
    </div>`;
  }

  document.getElementById('drawer-body').innerHTML = html;
}

function renderHarnessGroupCasesTableHtml(g, ce) {
  const planCases = Array.isArray(g.cases) && g.cases.length
    ? g.cases
    : Object.keys(ce.cases || {}).map(id => ({ id }));
  if (!planCases.length) return '';
  const hasDelta = planCases.some(cs => {
    const cell = (ce.cases || {})[cs.id];
    return cell && cell.delta_vs_parent_pct != null && ce.parent_candidate;
  });
  const rowsHtml = planCases.map(cs => {
    const cell = (ce.cases || {})[cs.id];
    if (!cell) {
      return `<tr><td><code>${esc(cs.id)}</code></td><td colspan="${hasDelta ? 4 : 3}" style="color:var(--muted)">未测</td></tr>`;
    }
    const outPills = [
      ...Object.entries(cell.outputs || {}).map(([ok, ov]) => {
        if (ov === true) return `<span class="mx-out ok">✓ ${esc(ok)}</span>`;
        if (ov === false) return `<span class="mx-out fail">✗ ${esc(ok)}</span>`;
        return `<span class="mx-out miss">? ${esc(ok)}: ${esc(ov == null ? '未判定' : String(ov))}</span>`;
      }),
      ...(cell.missing_outputs || []).map(mo => `<span class="mx-out miss">缺 ${esc(mo)}</span>`),
    ].join(' ');
    let valHtml = '<span style="color:var(--muted)">-</span>';
    if (cell.stat_value != null) {
      const threshFail = cell.threshold_passed === false;
      const sampFail = cell.samples_sufficient === false;
      const okPerf = cell.perf_passed !== false;
      const col = (cell.max_latency_ms != null || sampFail) ? (okPerf ? 'var(--day-green, #6ee7b7)' : 'var(--day-red, #fca5a5)') : 'var(--text-bright)';
      const flag = threshFail
        ? ` <span style="color:var(--day-red, #f87171);font-size:10px">✗ &gt;${esc(fmtVal(cell.max_latency_ms))}</span>`
        : (sampFail
          ? ' <span style="color:var(--day-amber, #fbbf24);font-size:10px">✗ 样本不足</span>'
          : (cell.max_latency_ms != null ? ' <span style="color:var(--day-green, #34d399);font-size:10px">✓</span>' : ''));
      valHtml = `<span style="color:${col};font-weight:700">${esc(fmtVal(cell.stat_value))} ms</span>${flag}`;
    }
    const rangeTxt = (cell.min_ms != null && cell.max_ms != null)
      ? `${fmtVal(cell.min_ms)}–${fmtVal(cell.max_ms)} (n=${cell.samples})`
      : '-';
    const deltaTd = hasDelta
      ? `<td class="num">${cell.delta_vs_parent_pct != null && ce.parent_candidate
        ? `<span class="mx-delta ${cell.delta_vs_parent_pct === 0 ? '' : (cell.regressed_vs_parent ? 'bad' : 'good')}">${cell.delta_vs_parent_pct > 0 ? '+' : ''}${esc(cell.delta_vs_parent_pct)}%</span>`
        : '<span style="color:var(--muted)">-</span>'}</td>`
      : '';
    return `<tr>
      <td><code>${esc(cs.id)}</code></td>
      <td><div class="mx-outs" style="margin-bottom:0">${outPills || '<span style="color:var(--muted)">-</span>'}</div></td>
      <td class="num">${valHtml}</td>
      <td class="num" style="color:var(--muted)">${esc(rangeTxt)}</td>
      ${deltaTd}
    </tr>`;
  }).join('');
  return `<div class="meas-wrap" style="margin-top:6px"><table class="meas-table">
    <thead><tr>
      <th>case</th>
      <th>accuracy (outputs)</th>
      <th class="num">${esc(g.statistic || 'stat')}</th>
      <th class="num">min–max (n)</th>
      ${hasDelta ? `<th class="num">vs ${esc(ce.parent_candidate)}</th>` : ''}
    </tr></thead>
    <tbody>${rowsHtml}</tbody>
  </table></div>`;
}

function renderHarnessCandidateDrawer(att, oh) {
  const drawer = document.getElementById('detail-drawer');
  const resizer = document.getElementById('drawer-resizer');
  drawer.classList.remove('hidden');
  if (resizer) resizer.classList.remove('hidden');
  drawer.style.width = state.drawerWidth + 'px';

  const ohCand = (oh.candidates && oh.candidates[att.id]) || {};
  const parentStrat = (oh.strategy_nodes || []).find(n => (n.candidate_ids || []).includes(att.id)) || null;
  const searchNodeId = ohCand.search_node_id || (parentStrat ? parentStrat.id : null);
  const codeEdgeParent = (DAG.edges || []).find(e => e.type === 'code_from' && e.target === att.id);
  const parentCandId = ohCand.parent_candidate || (codeEdgeParent ? codeEdgeParent.source : null);
  const childCandIds = (DAG.edges || [])
    .filter(e => e.type === 'code_from' && e.source === att.id)
    .map(e => e.target);
  const htl = harnessTimelineData();
  const allTlRuns = htl ? (htl.runs || []) : [];
  const producerRunId = ohCand.producer_run || (
    (allTlRuns.find(r => (r.produced_candidate_ids || []).includes(att.id)) || {}).run_id || null
  );

  const legacyWalkthrough = ((att.code_changes && att.code_changes.notes) || [])
    .map(n => String((n && n.detail) || '').trim())
    .filter(Boolean)
    .join('\n\n');
  const candDesc = ohCand.description || ohCand.mechanism_id || legacyWalkthrough || '';
  const descSource = ohCand.description ? 'CANDIDATE.md 说明' : (ohCand.mechanism_id ? '开发任务 · mechanism_id' : '追踪记录');
  const firstDescLine = candDesc ? (candDesc.split('\n').map(s => s.trim()).find(Boolean) || '') : '';
  const headTitle = firstDescLine || displayTitle(att);
  document.getElementById('drawer-title').textContent = `${att.id}: ${headTitle}`;
  const stEl = document.getElementById('drawer-status');
  if (stEl) {
    const st = att.status || 'running';
    stEl.textContent = harnessCandidateStatus(st);
    stEl.className = `status-badge ${statusClass(st)}`;
  }
  const subBits = [
    searchNodeId ? `search_node: ${searchNodeId}` : null,
    parentCandId ? `parent_candidate: ${parentCandId}` : 'parent_candidate: root',
    producerRunId ? `producer_run: ${producerRunId}` : null,
  ].filter(Boolean);
  document.getElementById('drawer-sub').textContent = subBits.join(' · ');

  // Harness candidate drawer uses 2 native tabs: `概览与验收` (flow) and `代码 Diff` (code).
  const tabsBar = drawer.querySelector('.drawer-tabs');
  if (tabsBar) tabsBar.style.display = 'flex';
  const flowTabEl = document.getElementById('dtab-flow');
  const codeTabEl = document.getElementById('dtab-code');
  const timingTabEl = document.getElementById('dtab-timing');
  const linksTabEl = document.getElementById('dtab-links');
  if (flowTabEl) flowTabEl.textContent = '概览与验收';
  if (timingTabEl) timingTabEl.style.display = 'none';
  if (linksTabEl) linksTabEl.style.display = 'none';
  if (state.drawerTab !== 'code') state.drawerTab = 'flow';

  const cc = att.code_changes || { files: [], notes: [], total_added: 0, total_removed: 0 };
  if (codeTabEl) {
    codeTabEl.textContent = (cc.files || []).length > 0
      ? `代码 Diff (+${cc.total_added || 0} -${cc.total_removed || 0})`
      : '代码 Diff';
  }
  if (flowTabEl) flowTabEl.classList.toggle('active', state.drawerTab === 'flow');
  if (codeTabEl) codeTabEl.classList.toggle('active', state.drawerTab === 'code');

  const body = document.getElementById('drawer-body');
  if (state.drawerTab === 'code') {
    const files = cc.files || [];
    const descHtml = candDesc
      ? `<div class="code-note-item"><div class="code-note-title">${descSource}</div><div class="code-note-body">${esc(candDesc)}</div></div>`
      : '';
    const filesHtml = files.length
      ? files.map((f, idx) => {
          const fKey = `${att.id}::${f.path}::${idx}`;
          const hasDiff = Boolean(f.diff);
          const hasSrc = Boolean(f.content);
          const defaultMode = (f.status === 'modified' || f.status === 'git_diff' || (hasDiff && !hasSrc)) ? 'diff' : 'source';
          const curMode = state.codeFileMode[fKey] || defaultMode;
          const crossSuffix = (f.cross_path && f.base_path) ? ` (${esc(f.base_path)})` : '';
          const stBadge = f.status === 'modified' && (f.base_label || f.base_attempt_id)
            ? `<span class="pill">vs ${esc(f.base_label || f.base_attempt_id)}${crossSuffix}</span>`
            : (f.status === 'added'
              ? '<span class="pill" style="color:var(--day-green, #86efac);border-color:rgba(16,185,129,0.4)">基线源码</span>'
              : (f.status === 'unchanged'
                ? `<span class="pill">与 ${esc(f.base_label || f.base_attempt_id || 'parent_candidate')}${crossSuffix} 一致</span>`
                : `<span class="pill">vs ${esc(f.base_label || 'git HEAD')}</span>`));
          const modeBtns = (hasDiff && hasSrc)
            ? `<button type="button" class="code-mode-btn ${curMode === 'diff' ? 'active' : ''}" data-code-mode="${esc(fKey)}" data-mode-val="diff">Diff</button>
               <button type="button" class="code-mode-btn ${curMode === 'source' ? 'active' : ''}" data-code-mode="${esc(fKey)}" data-mode-val="source">完整源码</button>`
            : '';
          const snapLink = f.snapshot
            ? `<a class="artifact-link" href="${esc(artifactHref(f.snapshot))}" target="_blank" rel="noopener">原文件 ↗</a>`
            : '';
          const truncNote = (curMode === 'diff' && f.diff_truncated) || (curMode === 'source' && f.content_truncated)
            ? '<div style="padding:4px 10px;font-size:11px;color:var(--day-amber, #fbbf24);border-top:1px solid var(--border)">内容较长已内联截断，请点击右上角「原文件 ↗」查看完整内容。</div>'
            : '';
          const bodyView = (curMode === 'diff' && (hasDiff || f.status === 'unchanged'))
            ? renderDiffHtml(f.diff)
            : renderSourceHtml(f.content);
          return `<div class="diff-card">
            <div class="diff-head">
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                <span class="diff-path">${esc(f.path)}</span>
                ${stBadge}
                <span class="diff-stat-add">+${f.added || 0}</span>
                <span class="diff-stat-del">-${f.removed || 0}</span>
              </div>
              <div style="display:flex;align-items:center;gap:6px">${modeBtns}${snapLink}</div>
            </div>
            ${bodyView}${truncNote}
          </div>`;
        }).join('')
      : '<div style="color:var(--muted);font-size:12px">该 candidate@2 未记录可展示的源码快照。</div>';
    body.innerHTML = `
      ${descHtml ? `<div class="section"><div class="section-title"><span>候选优化说明</span></div>${descHtml}</div>` : ''}
      <div class="section"><div class="section-title"><span>源码与父子差异 (source vs parent_candidate)</span><span>${files.length} 个文件 · +${cc.total_added || 0} / -${cc.total_removed || 0}</span></div>${filesHtml}</div>`;
    return;
  }

  // Tab 1: `概览与验收` — 100% Operator Harness native primitives, all expanded by default.
  let html = renderCaseStrategies(oh, att.id);
  for (const result of (ohCand.bench_results || []).slice().reverse()) {
    const rows = Object.entries(result.cases).map(([name, [base, measured, speedup]]) =>
      `<tr><th>${esc(name)}</th><td>${base.toFixed(3)}</td><td>${measured.toFixed(3)}</td><td>${speedup.toFixed(2)}×</td></tr>`).join('');
    html += `<section class="section"><div class="section-title">配对实测 · ${esc(result.run)}</div><table><thead><tr><th>用例</th><th>基线 ms</th><th>候选 ms</th><th>加速</th></tr></thead><tbody>${rows}</tbody></table></section>`;
  }

  // 1. Candidate manifest (`candidate@2`) + native lineage + promotion (`tree.best`)
  const isPromoted = Boolean(DAG.promoted_attempt_id && DAG.promoted_attempt_id === att.id);
  const promInfo = isPromoted ? (DAG.promoted_info || {}) : null;
  const manifestArt = (att.items || [])
    .filter(it => it && !it.superseded)
    .flatMap(it => it.artifacts || [])
    .find(a => a && a.kind === 'candidate_manifest' && a.snapshot);
  const manifestLink = manifestArt
    ? `<a class="artifact-link" href="${esc(artifactHref(manifestArt.snapshot))}" target="_blank" rel="noopener">CANDIDATE.md ↗</a>`
    : (ohCand.manifest_path ? `<code>${esc(ohCand.manifest_path)}</code>` : '');
  const srcFiles = Array.isArray(ohCand.source) ? ohCand.source.filter(Boolean) : [];
  const declaredSrc = String(ohCand.declared_source || '').trim();
  const shaChip = ohCand.source_sha256 ? ` <span style="color:var(--muted);font-family:monospace;font-size:10.5px">sha256:${esc(String(ohCand.source_sha256).slice(0, 12))}</span>` : '';
  let sourceRowHtml = '';
  let expandedMembersRowHtml = '';
  if (declaredSrc) {
    sourceRowHtml = `<div class="oh-kv-row"><span class="oh-kv-key">source:</span><span class="oh-kv-val"><code>${esc(declaredSrc)}</code>${shaChip}</span></div>`;
    const isSingleSame = srcFiles.length === 1 && srcFiles[0] === declaredSrc;
    if (srcFiles.length && !isSingleSame) {
      expandedMembersRowHtml = `<div class="oh-kv-row"><span class="oh-kv-key">展开成员:</span><span class="oh-kv-val">${srcFiles.map(p => `<code>${esc(p)}</code>`).join(' ')}</span></div>`;
    }
  } else if (srcFiles.length) {
    const inlineSha = srcFiles.length === 1 ? shaChip : '';
    sourceRowHtml = `<div class="oh-kv-row"><span class="oh-kv-key">source:</span><span class="oh-kv-val">${srcFiles.map(p => `<code>${esc(p)}</code>`).join(' ')}${inlineSha}</span></div>`;
  }
  const stratChip = searchNodeId
    ? `<button type="button" class="oh-chip-btn teal" data-strategy-id="${esc(searchNodeId)}">${esc(searchNodeId)}${parentStrat && parentStrat.mechanism_id ? ' · ' + esc(parentStrat.mechanism_id) : ''} →</button>`
    : '<span style="color:var(--muted)">-</span>';
  const parentChip = parentCandId
    ? `<button type="button" class="oh-chip-btn" data-jump-attempt="${esc(parentCandId)}">← ${esc(parentCandId)}</button>`
    : '<span class="pill" style="font-size:10.5px">root (无父候选)</span>';
  const prodRunChip = producerRunId
    ? (allTlRuns.some(r => r.run_id === producerRunId)
      ? `<button type="button" class="oh-chip-btn" data-jump-run="${esc(producerRunId)}">${esc(producerRunId)} →</button>`
      : `<code>${esc(producerRunId)}</code>`)
    : '<span style="color:var(--muted)">-</span>';
  const childChips = childCandIds.length
    ? childCandIds.map(cid => `<button type="button" class="oh-chip-btn" data-jump-attempt="${esc(cid)}">→ ${esc(cid)}</button>`).join(' ')
    : '';
  const codeBtn = (cc.files || []).length > 0
    ? `<button type="button" class="code-shortcut" data-switch-tab="code">
        <span><b>source 变更:</b> ${cc.files.length} 个文件 (<span class="diff-stat-add">+${cc.total_added || 0}</span> / <span class="diff-stat-del">-${cc.total_removed || 0}</span>)${parentCandId ? ` · 对比 ${esc(parentCandId)}` : ''}</span>
        <span style="color:var(--day-blue, #93c5fd);font-weight:600">查看代码 Diff →</span>
      </button>`
    : '';
  const promBox = promInfo
    ? `<div class="oh-kb-card cooled" style="margin-top:8px;margin-bottom:0">
        <div style="font-weight:700;color:var(--day-purple, #c4b5fd);font-size:11.5px;margin-bottom:3px">⬆ promoted · tree.best</div>
        <div style="font-size:12px;color:var(--text-bright);line-height:1.48">${esc(promInfo.reason || 'tree.best (promote-candidate)')}</div>
        ${promInfo.run_id ? `<div class="item-meta">run: ${allTlRuns.some(r => r.run_id === promInfo.run_id) ? `<button type="button" class="oh-chip-btn" data-jump-run="${esc(promInfo.run_id)}">${esc(promInfo.run_id)} →</button>` : `<code>${esc(promInfo.run_id)}</code>`}</div>` : ''}
      </div>`
    : '';

  const rawContract = String(ohCand.contract || '').trim();
  const shortContract = rawContract ? rawContract.replace(/^operator-harness\//, '') : '';
  const manifestHeading = shortContract ? esc(shortContract) : 'CANDIDATE.md';

  html += `<div class="section">
    <div class="section-title"><span>${manifestHeading}</span>${manifestLink}</div>
    <div class="oh-kv-grid">
      <div class="oh-kv-row"><span class="oh-kv-key">search_node:</span><span class="oh-kv-val">${stratChip}</span></div>
      <div class="oh-kv-row"><span class="oh-kv-key">parent_candidate:</span><span class="oh-kv-val" style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">${parentChip}${childChips ? `<span style="color:var(--muted);font-size:11px;margin-left:4px">派生:</span> ${childChips}` : ''}</span></div>
      <div class="oh-kv-row"><span class="oh-kv-key">producer_run:</span><span class="oh-kv-val">${prodRunChip}</span></div>
      ${candDesc ? `<div class="oh-kv-row"><span class="oh-kv-key">说明:</span><span class="oh-kv-val" style="color:var(--text-bright);white-space:pre-wrap">${esc(candDesc)}</span></div>` : ''}
      ${sourceRowHtml}
      ${expandedMembersRowHtml}
    </div>
    ${(oh.deliveries || []).filter(d => d.candidate_id === att.id).map(d =>
      `<div class="item-meta">交付 ${esc(d.id)} · ${esc(d.readiness || '')} ${d.snapshot ? `<a class="artifact-link" href="${esc(artifactHref(d.snapshot))}" target="_blank" rel="noopener">交付理由与实测 ↗</a>` : ''}</div>`
    ).join('')}
    ${(ohCand.unaccepted_measurements || []).map(batch => `<details><summary>未验收测量 · ${esc(batch.run_id)} · ${batch.rows.length} 条</summary>
      <div class="item-meta">${batch.snapshot ? `<a href="${esc(artifactHref(batch.snapshot))}" target="_blank" rel="noopener">${esc(batch.source)}</a>` : esc(batch.source)}</div>
      ${batch.rows.length ? `<table><thead><tr><th>Case / Shape</th><th>变体</th><th>测量值</th></tr></thead><tbody>${batch.rows.map(row => `<tr><td>${esc(row.case)}</td><td>${esc(row.variant)}</td><td>${esc(row.value)} ${esc(row.unit)}</td></tr>`).join('')}</tbody></table>` : '原始测量文件，未提取结构化行'}
      </details>`).join('')}
    ${promBox}
    ${codeBtn}
  </div>`;

  // 2. Unified Validation Results (`validation@1` x `evaluation-plan@1`) grouped by `comparison_groups`
  const candGrpRows = (oh.comparison_groups || [])
    .map(g => {
      const ce = (g.candidates || []).find(c => c.candidate_id === att.id);
      return ce ? { group: g, entry: ce } : null;
    })
    .filter(Boolean);
  if (candGrpRows.length) {
    const diffNote = candGrpRows.length > 1
      ? `<div class="oh-warn-box" style="margin-top:0;margin-bottom:8px">⚠ <b>为什么不能直接互比：</b>${esc(describeGroupDiffReason(candGrpRows.map(x => x.group)))}。</div>`
      : '';
    const grpCards = candGrpRows.map(({ group: g, entry: ce }) => {
      const valStr = ce.aggregate_metric != null
        ? formatGroupMetricValue(g, ce.aggregate_metric)
        : (ce.performance_status || '不完整');
      const recBadge = renderHarnessDeviceReceiptBadge(ce.device_receipts, g.backend);
      const runLink = ce.run_id && allTlRuns.some(r => r.run_id === ce.run_id)
        ? `<button type="button" class="oh-chip-btn" data-jump-run="${esc(ce.run_id)}" style="padding:1px 6px;font-size:10.5px">${esc(ce.run_id)} →</button>`
        : `<code>${esc(ce.run_id || '-')}</code>`;
      const casesTbl = renderHarnessGroupCasesTableHtml(g, ce);
      return `<div class="item-card" style="border-left-color:#14b8a6">
        <div class="item-top" style="flex-wrap:wrap">
          <span style="font-weight:700;color:var(--day-teal, #5eead4)">${esc(g.group_id)} · ${esc(formatGroupMetricName(g))}</span>
          <div style="display:flex;gap:5px;align-items:center;flex-wrap:wrap">
            <span style="font-family:monospace;font-weight:700;color:var(--text-bright)">${esc(valStr)}</span>
            <span class="status-badge ${statusClass(ce.accuracy_status)}">acc:${esc(ce.accuracy_status)}</span>
            <span class="status-badge ${statusClass(ce.performance_status)}">perf:${esc(ce.performance_status)}</span>
            <button type="button" class="oh-chip-btn teal" data-open-matrix-group="${esc(g.group_id)}">对照表 →</button>
          </div>
        </div>
        <div class="item-meta" style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-top:4px">
          <span>backend: <code>${esc(g.backend || '-')}</code> · metric: <code>${esc(g.metric || '-')}</code> · statistic: <code>${esc(g.statistic || '-')}</code></span>
          <span>· run: ${runLink}</span>
          ${recBadge}
        </div>
        ${casesTbl}
      </div>`;
    }).join('');
    html += `<div class="section">
      <div class="section-title"><span>validation@1</span><span>${candGrpRows.length} 组评测</span></div>
      ${diffNote}${grpCards}
    </div>`;
  } else {
    html += `<div class="section">
      <div class="section-title"><span>validation@1</span><span>暂无</span></div>
      <div style="font-size:12px;color:var(--muted)">该候选尚未完成已接收的 validation@1 验收。</div>
    </div>`;
  }

  // 3. Linked Execution Runs (`runs`) — directly expanded by default (replaces collapsed fake CLI items!)
  const srunById = Object.fromEntries((oh.standalone_runs || []).map(r => [r.run_id, r]));
  const relatedRuns = allTlRuns.filter(r =>
    (r.produced_candidate_ids || []).includes(att.id)
    || r.evaluated_candidate_id === att.id
    || r.input_candidate_id === att.id
  );
  // Collect artifact links attached to each run_id from att.items / standalone_runs
  const artsByRun = new Map();
  for (const it of (att.items || [])) {
    if (!it || it.superseded) continue;
    const m = /^\[([^\]]+)\]/.exec(String(it.title || ''));
    if (!m) continue;
    const rid = m[1];
    const list = artsByRun.get(rid) || [];
    for (const a of (it.artifacts || [])) {
      if (a && !list.some(x => x.path === a.path)) list.push(a);
    }
    artsByRun.set(rid, list);
  }
  for (const sr of (oh.standalone_runs || [])) {
    if (!sr || !sr.run_id) continue;
    const list = artsByRun.get(sr.run_id) || [];
    for (const a of (sr.artifacts || [])) {
      if (a && !list.some(x => x.path === a.path)) list.push(a);
    }
    artsByRun.set(sr.run_id, list);
  }

  if (relatedRuns.length) {
    const runCards = relatedRuns.map(r => {
      const roles = [];
      if ((r.produced_candidate_ids || []).includes(att.id)) {
        roles.push({ text: 'producer_run', style: 'background:rgba(59,130,246,.18);color:var(--day-blue, #93c5fd);border-color:rgba(59,130,246,.45)' });
      }
      if (r.evaluated_candidate_id === att.id) {
        const isVerOnly = r.operation === 'verify-only' && !(r.produced_candidate_ids || []).includes(att.id);
        roles.push({ text: isVerOnly ? 'verify-only 复测' : 'validation 验收', style: 'background:rgba(16,185,129,.16);color:var(--day-green, #6ee7b7);border-color:rgba(16,185,129,.42)' });
      }
      if (r.input_candidate_id === att.id && !roles.length) {
        roles.push({ text: 'input_candidate', style: 'color:var(--day-ink, #cbd5e1);border-color:rgba(148,163,184,.35)' });
      }
      return renderHarnessRunCardHtml(r, {
        roleBadges: roles,
        showCandRoles: false,
        artifacts: artsByRun.get(r.run_id) || (srunById[r.run_id] ? srunById[r.run_id].artifacts : []),
      });
    }).join('');
    html += `<div class="section">
      <div class="section-title"><span>runs</span><span>${relatedRuns.length}</span></div>
      ${runCards}
    </div>`;
  } else if (!htl) {
    // Legacy pre-timeline Harness trace fallback: preserve active run/result items and artifact links.
    const legacyRunItems = (att.items || []).filter(it =>
      it && !it.superseded && (
        /^\[[^\]]+\]/.test(String(it.title || ''))
        || ['result', 'evidence'].includes(String(it.kind || '').toLowerCase())
      )
    );
    if (legacyRunItems.length) {
      html += `<div class="section">
        <div class="section-title"><span>runs (legacy)</span><span>${legacyRunItems.length}</span></div>
        ${legacyRunItems.map(it => renderItemCard(it)).join('')}
      </div>`;
    }
  }

  // 4. Hot knowledge citing this candidate's evidence (only when present)
  const evHots = ((oh.knowledge || {}).hot || []).filter(h => (h.evidence_candidate_ids || []).includes(att.id));
  if (evHots.length) {
    html += `<div class="section">
      <div class="section-title"><span>hot</span><span>${evHots.length}</span></div>
      ${evHots.map(h => renderHotCardHtml(h, searchNodeId)).join('')}
    </div>`;
  }

  // 5. Superseded candidate revisions (preserve historical audit access without mixing into current results)
  const supersededItems = (att.items || []).filter(it => it && it.superseded);
  if (supersededItems.length) {
    html += `<div class="section">
      <details>
        <summary style="cursor:pointer;font-size:11.5px;color:var(--muted);font-weight:600">历史修订记录（已覆盖 ${supersededItems.length} 条）</summary>
        <div style="margin-top:6px">${supersededItems.map(it => renderItemCard(it)).join('')}</div>
      </details>
    </div>`;
  }

  body.innerHTML = html;
}

function renderDrawer() {
  const drawer = document.getElementById('detail-drawer');
  const resizer = document.getElementById('drawer-resizer');
  const sel = state.selection || { kind: null, id: null };
  if (state.view === 'materials') {
    drawer.classList.add('hidden');
    if (resizer) resizer.classList.add('hidden');
    return;
  }
  if (sel.kind === 'warnings' && ohData()) {
    renderWarningsDrawer();
    return;
  }
  if (sel.kind === 'run' && harnessTimelineData()) {
    const run = (harnessTimelineData().runs || []).find(r => r.run_id === sel.id);
    if (!run) {
      drawer.classList.add('hidden');
      if (resizer) resizer.classList.add('hidden');
      return;
    }
    renderRunDrawer(run);
    return;
  }
  if (sel.kind === 'strategy' && ohData()) {
    const sn = (ohData().strategy_nodes || []).find(n => n.id === sel.id);
    const hideInAltView = state.view !== 'dag' && !state.drawerForcedInAltView;
    if (!sn || hideInAltView) {
      drawer.classList.add('hidden');
      if (resizer) resizer.classList.add('hidden');
      return;
    }
    renderStrategyDrawer(sn);
    return;
  }
  const att = sel.kind === 'attempt' ? (DAG.attempts || []).find(a => a.id === sel.id) : null;
  const hideInAltView = state.view !== 'dag' && !state.drawerForcedInAltView;
  if (!att || hideInAltView) {
    drawer.classList.add('hidden');
    if (resizer) resizer.classList.add('hidden');
    return;
  }
  const ohCur = ohData();
  const isRegisteredHarnessCand = Boolean(
    ohCur && (
      (ohCur.candidates && Object.prototype.hasOwnProperty.call(ohCur.candidates, att.id))
      || (ohCur.strategy_nodes || []).some(n => (n.candidate_ids || []).includes(att.id))
    )
  );
  if (isRegisteredHarnessCand) {
    renderHarnessCandidateDrawer(att, ohCur);
    return;
  }
  const tabsBar = drawer.querySelector('.drawer-tabs');
  if (tabsBar) tabsBar.style.display = 'flex';
  const flowTabEl = document.getElementById('dtab-flow');
  const timingTabEl = document.getElementById('dtab-timing');
  const linksTabEl = document.getElementById('dtab-links');
  if (flowTabEl) flowTabEl.textContent = '执行流';
  if (timingTabEl) timingTabEl.style.display = '';
  if (linksTabEl) linksTabEl.style.display = '';
  drawer.classList.remove('hidden');
  if (resizer) resizer.classList.remove('hidden');
  drawer.style.width = state.drawerWidth + 'px';

  document.getElementById('drawer-title').textContent = `${att.id}: ${displayTitle(att)}`;
  const stEl = document.getElementById('drawer-status');
  if (stEl) {
    const st = att.status || 'running';
    stEl.textContent = st;
    stEl.className = `status-badge ${statusClass(st)}`;
  }
  const git = att.git || {};
  const gitTxt = git.commit ? ` · git ${git.commit.slice(0, 8)}${git.dirty ? ' (dirty)' : ''}` : '';
  const tokTxt = (att.usage && att.usage.total_tokens > 0) ? ` · Token: ${fmtTokens(att.usage.total_tokens)}` : '';
  document.getElementById('drawer-sub').textContent =
    `Actor: ${att.actor} · ${timingCoverage([att])}${tokTxt}${gitTxt}`;

  if (state.drawerTab === 'buckets') state.drawerTab = 'flow';
  const cc = att.code_changes || { files: [], notes: [], total_added: 0, total_removed: 0 };
  const codeTabEl = document.getElementById('dtab-code');
  if (codeTabEl) {
    if ((cc.files || []).length > 0) {
      codeTabEl.textContent = `代码变更 (+${cc.total_added || 0} -${cc.total_removed || 0})`;
    } else if ((cc.notes || []).length > 0) {
      codeTabEl.textContent = `代码变更 (${cc.notes.length})`;
    } else {
      codeTabEl.textContent = '代码变更';
    }
  }
  ['flow', 'code', 'timing', 'links'].forEach(t => {
    const el = document.getElementById('dtab-' + t);
    if (el) el.classList.toggle('active', state.drawerTab === t);
  });

  const body = document.getElementById('drawer-body');
  const itemLookup = Object.fromEntries((att.items || []).map(it => [it.id, it]));

  if (state.drawerTab === 'flow') {
    let html = '';
    const hasCodeFiles = (cc.files || []).length > 0;
    const hasCodeNotes = (cc.notes || []).some(n => (n.detail || '').trim());
    const isPromotedAtt = Boolean(DAG.promoted_attempt_id && DAG.promoted_attempt_id === att.id);
    const promInfo = isPromotedAtt ? (DAG.promoted_info || {}) : null;
    const oh = ohData();
    const parentStrat = oh ? (oh.strategy_nodes || []).find(n => (n.candidate_ids || []).includes(att.id)) : null;
    const vs = att.verification_summary || {};
    const blkEvs = att.blocked_events || [];
    if (att.hypothesis || att.summary || att.abandon_reason || att.blocked_reason || blkEvs.length || vs.accuracy_state || hasCodeFiles || promInfo || parentStrat) {
      const cmpLabel = cc.comparison_label || cc.base_attempt_id;
      const codeBtn = hasCodeFiles
        ? `<button type="button" class="code-shortcut" data-switch-tab="code">
            <span><b>代码变更:</b> ${cc.files.length} 个文件 (<span class="diff-stat-add">+${cc.total_added || 0}</span> / <span class="diff-stat-del">-${cc.total_removed || 0}</span>)${cmpLabel ? ` · 对比 ${esc(cmpLabel)}` : ''}${hasCodeNotes ? ' · 含改动解读' : ''}</span>
            <span style="color:var(--day-blue, #93c5fd);font-weight:600">查看代码与 Diff →</span>
          </button>`
        : '';
      const promRow = promInfo
        ? `<div class="overview-row" style="color:var(--day-purple, #c4b5fd)"><b>协调者晋升依据:</b> ${esc(promInfo.reason || '已晋升')}${promInfo.run_id ? ` <span style="color:var(--muted)">(run: ${esc(promInfo.run_id)})</span>` : ''}</div>`
        : '';
      const stratBtn = parentStrat
        ? `<div class="overview-row"><span class="overview-label">所属策略:</span><button type="button" class="oh-chip-btn teal" data-strategy-id="${esc(parentStrat.id)}">${esc(parentStrat.id)}${parentStrat.mechanism_id ? ' · ' + esc(parentStrat.mechanism_id) : ''} →</button></div>`
        : '';
      const accMap = {
        passed: '✓ 精度已验',
        failed: '✗ 精度失败',
        insufficient: '⚠ 精度证据不足',
        diagnostic: '⚠ 精度仅诊断',
        blocked: '⏱ 精度阻塞',
        timeout: '⏱ 精度超时',
        skipped: '精度已跳过',
        inconclusive: '⚠ 精度未定',
        uncollected: '⚠ 精度未录入独立事件',
        not_run: '精度未测',
      };
      const perfMap = {
        measured_primary: '✓ 主指标已测',
        measured_unranked: '已测（无排名指标）',
        diagnostic_only: '⚠ 仅诊断口径 / 证据不足',
        blocked: '⏱ 复测阻塞 / 超时',
        failed: '✗ 测速失败',
        skipped_after_failure: '前置失败 · 跳过测速',
        not_run: '性能未测',
      };
      const compMap = { collected: `编译 ${(att.stats || {}).compile_count || 0} 次`, uncollected: '编译未采集', none: '无编译记录' };
      const accPillStyle = vs.accuracy_state === 'passed'
        ? 'color:var(--day-green, #34d399);border-color:rgba(16,185,129,.4)'
        : (vs.accuracy_state === 'failed'
          ? 'color:var(--day-red, #f87171);border-color:rgba(239,68,68,.4)'
          : (vs.accuracy_state === 'blocked' || vs.accuracy_state === 'timeout'
            ? 'color:var(--day-orange, #fdba74);border-color:rgba(249,115,22,.45)'
            : (['uncollected', 'insufficient', 'diagnostic', 'inconclusive'].includes(vs.accuracy_state)
              ? 'color:var(--day-amber, #fbbf24);border-color:rgba(245,158,11,.4)'
              : '')));
      const perfPillStyle = vs.perf_state === 'measured_primary'
        ? 'color:var(--day-green, #34d399);border-color:rgba(16,185,129,.4)'
        : (vs.perf_state === 'failed'
          ? 'color:var(--day-red, #f87171);border-color:rgba(239,68,68,.4)'
          : (vs.perf_state === 'diagnostic_only'
            ? 'color:var(--day-amber, #fde68a);border-color:rgba(245,158,11,.42)'
            : (vs.perf_state === 'blocked' ? 'color:var(--day-orange, #fdba74);border-color:rgba(249,115,22,.45)' : '')));
      const verChips = (vs.accuracy_state || vs.perf_state)
        ? `<div class="overview-row" style="display:flex;gap:5px;flex-wrap:wrap;align-items:center">
            <span class="overview-label">证据状态:</span>
            <span class="pill" style="${accPillStyle}">${esc(accMap[vs.accuracy_state] || vs.accuracy_state || '-')}</span>
            <span class="pill" style="${perfPillStyle}">${esc(perfMap[vs.perf_state] || vs.perf_state || '-')}</span>
            ${vs.compile_telemetry_status ? `<span class="pill">${esc(compMap[vs.compile_telemetry_status] || vs.compile_telemetry_status)}</span>` : ''}
          </div>`
        : '';
      const blkRows = (blkEvs.length || att.blocked_reason)
        ? `<div class="oh-warn-box" style="margin-top:6px">
            <b>⏱ 阻塞 / 超时记录${vs.blocked_duration_s > 0 ? ` (${esc(fmtDur(vs.blocked_duration_s))})` : ''}:</b>
            ${att.blocked_reason ? `<div>${esc(att.blocked_reason)}</div>` : ''}
            ${blkEvs.map(b => `<div style="font-size:11px;margin-top:3px">• [${esc(b.status)}] ${esc(b.title)}${b.duration_s != null ? ` (${esc(fmtDur(b.duration_s))})` : ''}${b.error ? ` — ${esc(b.error)}` : ''}</div>`).join('')}
          </div>`
        : '';
      html += `<div class="section">
        <div class="section-title">优化概览</div>
        ${stratBtn}
        ${verChips}
        ${att.hypothesis ? `<div class="overview-row"><span class="overview-label">优化思路:</span>${esc(att.hypothesis)}</div>` : ''}
        ${att.summary ? `<div class="overview-row"><span class="overview-label">实测结果:</span>${esc(att.summary)}</div>` : ''}
        ${promRow}
        ${blkRows}
        ${att.abandon_reason ? `<div class="overview-row" style="color:var(--fail)"><b>放弃原因:</b> ${esc(att.abandon_reason)}</div>` : ''}
        ${codeBtn}
      </div>`;
    }
    if (oh) {
      const candGrpRows = (oh.comparison_groups || [])
        .map(g => {
          const ce = (g.candidates || []).find(c => c.candidate_id === att.id);
          return ce ? { group: g, entry: ce } : null;
        })
        .filter(Boolean);
      if (candGrpRows.length) {
        const diffNote = candGrpRows.length > 1
          ? `<div class="oh-warn-box" style="margin-top:0;margin-bottom:8px">⚠ <b>为什么不能直接互比：</b>${esc(describeGroupDiffReason(candGrpRows.map(x => x.group)))}。</div>`
          : '';
        const grpCards = candGrpRows.map(({ group: g, entry: ce }) => {
          const valStr = ce.aggregate_metric != null
            ? formatGroupMetricValue(g, ce.aggregate_metric)
            : (ce.performance_status || '不完整');
          const caseIds = (g.cases || []).map(cs => cs.id).join(', ');
          return `<div class="item-card" style="border-left-color:#14b8a6">
            <div class="item-top">
              <span style="font-weight:700;color:var(--day-teal, #5eead4)">${esc(g.group_id)} · ${esc(formatGroupMetricName(g))}</span>
              <div style="display:flex;gap:6px;align-items:center">
                <span style="font-family:monospace;font-weight:700;color:var(--text-bright)">${esc(valStr)}</span>
                <button type="button" class="oh-chip-btn teal" data-open-matrix-group="${esc(g.group_id)}">查看对照表 →</button>
              </div>
            </div>
            <div class="item-meta">后端: <code>${esc(g.backend || '-')}</code> · 指标: <code>${esc(g.metric || '-')}</code> · 统计量: <code>${esc(g.statistic || '-')}</code> · 用例 (${(g.cases || []).length}): <code>${esc(caseIds || '-')}</code></div>
          </div>`;
        }).join('');
        html += `<div class="section">
          <div class="section-title"><span>评测组结果${candGrpRows.length > 1 ? '（不可跨组互比）' : ''}</span><span>${candGrpRows.length} 组</span></div>
          ${diffNote}${grpCards}
        </div>`;
      }
      const evHots = ((oh.knowledge || {}).hot || []).filter(h => (h.evidence_candidate_ids || []).includes(att.id));
      if (evHots.length) {
        html += `<div class="section">
          <div class="section-title"><span>以本候选产物为证据的 Hot 知识</span><span>${evHots.length} 条</span></div>
          ${evHots.map(h => renderHotCardHtml(h, parentStrat ? parentStrat.id : null)).join('')}
        </div>`;
      }
    }
    if (Array.isArray(att.measurements) && att.measurements.length) {
      const msrc = att.measurements_source || {};
      const msrcTxt = msrc.item_id ? ` · ${esc(msrc.item_id)}` : '';
      const candGroups = oh ? (oh.comparison_groups || []).filter(g => (g.candidates || []).some(c => c.candidate_id === att.id)) : [];
      const cmpBtns = candGroups.map(g =>
        `<button type="button" class="oh-chip-btn teal" data-open-matrix-group="${esc(g.group_id)}">同口径矩阵 (${esc(g.group_id)} · ${(g.candidates || []).length} 候选) →</button>`
      ).join(' ');
      html += `<div class="section">
        <div class="section-title"><span>多形状 / 细粒度测量</span><span>${att.measurements.length} 行${msrcTxt}</span></div>
        ${cmpBtns ? `<div style="margin-bottom:8px;display:flex;gap:6px;flex-wrap:wrap">${cmpBtns}</div>` : ''}
        ${renderMeasurementsTable(att.measurements, (DAG.meta || {}).primary_metric)}
      </div>`;
    }

    const blocks = att.blocks || [];
    const blockById = Object.fromEntries(blocks.map(b => [b.id, b]));
    const childrenByParent = {};
    for (const blk of blocks) {
      const pid = blk.parent_block_id;
      if (pid && blockById[pid]) {
        if (!childrenByParent[pid]) childrenByParent[pid] = [];
        childrenByParent[pid].push(blk);
      }
    }
    const topBlocks = blocks.filter(blk => !blk.parent_block_id || !blockById[blk.parent_block_id]);

    function topAncestor(blk) {
      let cur = blk;
      const seen = new Set();
      while (cur && cur.parent_block_id && blockById[cur.parent_block_id] && !seen.has(cur.id)) {
        seen.add(cur.id);
        cur = blockById[cur.parent_block_id];
      }
      return cur || blk;
    }

    const groupedIds = new Set();
    const topBlockByItem = {};
    for (const blk of blocks) {
      const topId = topAncestor(blk).id;
      const ids = new Set(blk.item_ids || []);
      for (const iter of (blk.iterations || [])) {
        for (const id of (iter.item_ids || [])) ids.add(id);
      }
      for (const br of (blk.branches || [])) {
        for (const id of (br.item_ids || [])) ids.add(id);
      }
      for (const id of ids) {
        groupedIds.add(id);
        topBlockByItem[id] = topId;
      }
    }

    function summarizeStepGroupLabel(groupItems) {
      const stages = [];
      for (const it of (groupItems || [])) {
        const lbl = String(it.primitive || 'custom');
        if (stages[stages.length - 1] !== lbl && !stages.includes(lbl)) {
          stages.push(lbl);
        }
      }
      if (!stages.length) return 'steps';
      if (stages.length <= 3) return stages.join(' → ');
      return stages.slice(0, 3).join(' → ') + ' …';
    }

    function renderStepGroupPill(groupKey, groupItems, label) {
      const isOpen = Boolean(state.activeSingleRun[groupKey]);
      const failCount = groupItems.filter(x => ['fail', 'failed', 'error'].includes(String(x.status || '').toLowerCase())).length;
      const lastResult = [...groupItems].reverse().find(x => x.kind === 'result' && x.status);
      const itemStatuses = groupItems.map(x => String(x.status || '').toLowerCase()).filter(Boolean);
      const groupStatus = lastResult
        ? lastResult.status
        : (failCount > 0 ? 'failed' : (itemStatuses.length ? itemStatuses[itemStatuses.length - 1] : 'ok'));
      const lastMetricItem = [...groupItems].reverse().find(x => x.metrics && Object.keys(x.metrics).length);
      let statusChip = '<span class="pill" style="background:rgba(16,185,129,0.12);color:var(--day-green, #6ee7b7);border-color:rgba(16,185,129,0.32)" title="该组命令与操作均执行成功（不代表整体性能结论）">success</span>';
      if (groupStatus === 'failed') {
        statusChip = '<span class="status-badge st-failed">failed</span>';
      } else if (failCount > 0) {
        statusChip = `<span class="pill" style="color:var(--day-amber, #fcd34d);border-color:rgba(245,158,11,0.4)">success (${failCount} retries)</span>`;
      }
      let hint = `${groupItems.length}步`;
      if (lastMetricItem) {
        const [mk, mv] = Object.entries(lastMetricItem.metrics)[0];
        hint = `${groupItems.length}步 · ${mk}=${fmtVal(mv)}`;
      }
      const panel = isOpen
        ? `<div class="iter-panel"><div class="iter-panel-head"><span>${esc(label)} · ${groupItems.length} 项操作</span><span>点击上方胶囊收起</span></div>${groupItems.map(renderItemCard).join('')}</div>`
        : '';
      return `<div style="margin-bottom:8px"><button type="button" class="single-run-pill ${isOpen ? 'active' : ''}" data-single-run="${esc(groupKey)}" title="点击展开/收起步骤详情">
        <span class="single-run-left"><span style="font-family:ui-monospace,SFMono-Regular,Menlo,monospace">${esc(label)}</span>${statusChip}</span>
        <span class="single-run-right"><span>${esc(hint)}</span><span class="expand-caret">▾</span></span>
      </button>${panel}</div>`;
    }

    function extractSpanCase(it) {
      if (it.case) return String(it.case);
      const t = String(it.title || '').trim();
      const prim = String(it.primitive || '').trim();
      if (prim) {
        const parts = t.split(/\s+/);
        const idx = parts.indexOf(prim);
        if (idx >= 0 && idx + 1 < parts.length) {
          const tail = parts.slice(idx + 1).filter(p => !/^\d{4}-\d{2}-\d{2}T/.test(p));
          if (tail.length) return tail.join(' ');
        }
      }
      return t || it.id || 'span';
    }

    function renderBatchSpanGroup(groupKey, groupItems) {
      const isOpen = Boolean(state.activeSingleRun[groupKey]);
      const prim = groupItems[0].primitive || 'eval_perf';
      const cs = catStyle(groupItems[0].category);
      const isRef = groupItems.every(x => x.role === 'reference' || x.role === 'control');
      const totalDur = groupItems.reduce((s, x) => s + (typeof x.duration_s === 'number' ? x.duration_s : 0), 0);
      const passCnt = groupItems.filter(x => ['pass', 'passed', 'improved', 'ok'].includes(String(x.status || '').toLowerCase())).length;
      const failCnt = groupItems.filter(x => ['fail', 'failed', 'error'].includes(String(x.status || '').toLowerCase())).length;
      const blkCnt = groupItems.filter(x => ['blocked', 'timeout'].includes(String(x.status || '').toLowerCase())).length;

      const byCase = new Map();
      for (const it of groupItems) {
        const ck = extractSpanCase(it);
        if (!byCase.has(ck)) {
          byCase.set(ck, { caseName: ck, count: 0, passed: 0, failed: 0, blocked: 0, durSum: 0, durCount: 0, lastStatus: '', lastMetrics: null, lastError: '' });
        }
        const row = byCase.get(ck);
        row.count += 1;
        const sl = String(it.status || 'ok').toLowerCase();
        row.lastStatus = it.status || 'ok';
        if (['pass', 'passed', 'improved', 'ok'].includes(sl)) row.passed += 1;
        else if (['fail', 'failed', 'error'].includes(sl)) row.failed += 1;
        else if (['blocked', 'timeout'].includes(sl)) row.blocked += 1;
        if (typeof it.duration_s === 'number' && Number.isFinite(it.duration_s)) {
          row.durSum += it.duration_s;
          row.durCount += 1;
        }
        if (it.metrics && Object.keys(it.metrics).length) row.lastMetrics = it.metrics;
        if (it.error) row.lastError = it.error;
      }
      const caseRows = Array.from(byCase.values());
      const refChip = isRef
        ? '<span class="pill" style="font-size:10px;padding:0 5px;color:var(--day-teal, #5eead4);border-color:rgba(20,184,166,0.4)">对照复测</span>'
        : '';
      let statusChip = `<span class="pill" style="background:rgba(16,185,129,0.12);color:var(--day-green, #6ee7b7);border-color:rgba(16,185,129,0.32)">${passCnt}/${groupItems.length} passed</span>`;
      if (failCnt > 0) {
        statusChip = `<span class="status-badge st-failed">${failCnt} failed · ${passCnt} passed</span>`;
      } else if (blkCnt > 0) {
        statusChip = `<span class="status-badge st-timeout">${blkCnt} blocked/timeout</span>`;
      }
      const hintParts = [`${caseRows.length} case`];
      if (totalDur > 0) hintParts.push(fmtDur(totalDur));
      const hint = hintParts.join(' · ');

      let panel = '';
      if (isOpen) {
        const tableRows = caseRows.map(r => {
          const avgTxt = r.durCount > 0 ? `${fmtDur(r.durSum)}${r.durCount > 1 ? ` (均值 ${fmtDur(r.durSum / r.durCount)})` : ''}` : '-';
          const metricTxt = r.lastMetrics
            ? Object.entries(r.lastMetrics).slice(0, 3).map(([k, v]) => `${esc(k)}=${esc(fmtVal(v))}`).join(', ')
            : (r.lastError ? `<span style="color:var(--day-red, #fca5a5)">${esc(r.lastError.slice(0, 80))}</span>` : '<span style="color:var(--muted)">-</span>');
          const stTxt = r.failed > 0 ? `${r.failed} failed` : (r.blocked > 0 ? `${r.blocked} blocked` : `${r.passed}/${r.count} passed`);
          const stCls = r.failed > 0 ? 'st-failed' : (r.blocked > 0 ? 'st-timeout' : 'st-passed');
          return `<tr>
            <td style="font-family:ui-monospace,SFMono-Regular,Menlo,monospace">${esc(r.caseName)}</td>
            <td style="text-align:right">${r.count}</td>
            <td><span class="status-badge ${stCls}" style="font-size:10px">${esc(stTxt)}</span></td>
            <td style="text-align:right">${esc(avgTxt)}</td>
            <td>${metricTxt}</td>
          </tr>`;
        }).join('');
        panel = `<div class="iter-panel">
          <div class="iter-panel-head"><span>${esc(prim)} 批量执行汇总 · ${groupItems.length} 条 span / ${caseRows.length} 个 case</span><span>点击上方胶囊收起</span></div>
          <div style="overflow-x:auto;margin-bottom:8px">
            <table class="meas-table">
              <thead><tr><th>Case</th><th style="text-align:right">次数</th><th>状态</th><th style="text-align:right">耗时</th><th>指标 / 异常</th></tr></thead>
              <tbody>${tableRows}</tbody>
            </table>
          </div>
          <details><summary style="cursor:pointer;font-size:11.5px;color:var(--muted)">展开全部 ${groupItems.length} 条原始 span 卡片</summary><div style="margin-top:6px">${groupItems.map(renderItemCard).join('')}</div></details>
        </div>`;
      }
      return `<div style="margin-bottom:8px"><button type="button" class="single-run-pill ${isOpen ? 'active' : ''}" data-single-run="${esc(groupKey)}" title="点击展开/收起按 case 折叠的批量 span 汇总">
        <span class="single-run-left">
          <span class="prim-badge" style="background:${cs.bg};color:${cs.color};border:1px solid ${cs.border}">${esc(prim)} ×${groupItems.length}</span>
          ${refChip}${statusChip}
        </span>
        <span class="single-run-right"><span>${esc(hint)}</span><span class="expand-caret">▾</span></span>
      </button>${panel}</div>`;
    }

    const renderedBlocks = new Set();
    let flowHtml = '';
    const allItems = (att.items || []).filter(it => !it.superseded);
    const supersededItems = (att.items || []).filter(it => it.superseded);
    let ungroupedRun = [];
    let groupIdx = 0;

    function isBatchSpanItem(it) {
      if (!it || it.kind !== 'result') return false;
      if (it.case) return true;
      const prim = String(it.primitive || '').trim();
      if (!['compile', 'eval_accuracy', 'eval_perf'].includes(prim)) return false;
      const parts = String(it.title || '').trim().split(/\s+/);
      const idx = parts.indexOf(prim);
      return idx >= 0 && idx + 1 < parts.length;
    }

    function flushUngrouped() {
      if (!ungroupedRun.length) return;
      // Split out consecutive runs of >=4 case-bearing result items with the same primitive & role
      // into folded per-case summary tables; ordinary actions/evidence stay in normal step groups.
      const segments = [];
      let curNonBatch = [];
      let i = 0;
      while (i < ungroupedRun.length) {
        if (!isBatchSpanItem(ungroupedRun[i])) {
          curNonBatch.push(ungroupedRun[i]);
          i += 1;
          continue;
        }
        const prim = ungroupedRun[i].primitive || 'custom';
        const isRef = ungroupedRun[i].role === 'reference' || ungroupedRun[i].role === 'control';
        let j = i + 1;
        while (
          j < ungroupedRun.length
          && isBatchSpanItem(ungroupedRun[j])
          && (ungroupedRun[j].primitive || 'custom') === prim
          && (ungroupedRun[j].role === 'reference' || ungroupedRun[j].role === 'control') === isRef
        ) {
          j += 1;
        }
        if (j - i >= 4) {
          if (curNonBatch.length) {
            segments.push({ batch: false, items: curNonBatch });
            curNonBatch = [];
          }
          segments.push({ batch: true, items: ungroupedRun.slice(i, j) });
        } else {
          for (let k = i; k < j; k += 1) curNonBatch.push(ungroupedRun[k]);
        }
        i = j;
      }
      if (curNonBatch.length) segments.push({ batch: false, items: curNonBatch });

      for (const seg of segments) {
        groupIdx += 1;
        const gKey = `${att.id}::grp::${groupIdx}`;
        if (seg.batch) {
          flowHtml += renderBatchSpanGroup(gKey, seg.items);
        } else {
          const label = summarizeStepGroupLabel(seg.items);
          flowHtml += seg.items.length === 1 ? renderItemCard(seg.items[0]) : renderStepGroupPill(gKey, seg.items, label);
        }
      }
      ungroupedRun = [];
    }

    for (const it of allItems) {
      if (groupedIds.has(it.id)) {
        flushUngrouped();
        const topId = topBlockByItem[it.id];
        const blk = blockById[topId];
        if (blk && !renderedBlocks.has(blk.id)) {
          renderedBlocks.add(blk.id);
          flowHtml += renderBlock(blk, itemLookup, childrenByParent);
        }
      } else {
        ungroupedRun.push(it);
      }
    }
    flushUngrouped();

    for (const blk of topBlocks) {
      if (renderedBlocks.has(blk.id)) continue;
      renderedBlocks.add(blk.id);
      flowHtml += renderBlock(blk, itemLookup, childrenByParent);
    }
    if (allItems.some(it => it.primitive === 'eval_perf') && !allItems.some(it => it.primitive === 'eval_accuracy')) {
      flowHtml += '<div class="item-meta">此尝试未关联独立的正确性检查记录。</div>';
    }
    const supSection = supersededItems.length
      ? `<details style="margin-top:10px"><summary style="cursor:pointer;font-size:11.5px;color:var(--muted)">历史修订记录（已覆盖 ${supersededItems.length} 项）</summary><div style="margin-top:6px">${supersededItems.map(renderItemCard).join('')}</div></details>`
      : '';
    html += `<div class="section"><div class="section-title"><span>执行步骤</span><span>${allItems.length} 项</span></div>${flowHtml || '<div style="color:var(--muted)">暂无内部记录</div>'}${supSection}</div>`;
    body.innerHTML = html;
  } else if (state.drawerTab === 'code') {
    const cc = att.code_changes || { files: [], notes: [], total_added: 0, total_removed: 0 };
    const notes = cc.notes || [];
    const files = cc.files || [];
    let noteHtml = '';
    if (att.hypothesis) {
      noteHtml += `<div class="code-note-item"><div class="code-note-title">整体优化思路</div><div class="code-note-body">${esc(att.hypothesis)}</div></div>`;
    }
    for (const n of notes) {
      const targetPart = n.target ? ` <code style="font-size:11px;color:var(--muted)">${esc(n.target)}</code>` : '';
      noteHtml += `<div class="code-note-item">
        <div class="code-note-title">${esc(n.title || n.item_id)}${targetPart}</div>
        ${n.detail ? `<div class="code-note-body">${esc(n.detail)}</div>` : '<div class="code-note-body" style="color:var(--muted)">（未填写详细改动解读，建议在 write_kernel 时通过 --detail 补充）</div>'}
      </div>`;
    }
    if (!noteHtml) {
      noteHtml = '<div style="color:var(--muted);font-size:12px">暂无改动解读。记录代码修改时使用 <code>harness-tracer action write_kernel "标题" --target 文件 --detail "对照代码说明改动点与硬件动机"</code> 即可自动呈现。</div>';
    }

    let filesHtml = '';
    if (!files.length) {
      filesHtml = '<div style="color:var(--muted);font-size:12px">该节点未捕获源码快照或 Git Diff。在 <code>write_kernel</code> 时传入源码文件路径（<code>--target</code> 或 <code>--file</code>），工具会自动快照并生成相对父节点的彩色 Diff。</div>';
    } else {
      filesHtml = files.map((f, idx) => {
        const fKey = `${att.id}::${f.path}::${idx}`;
        const hasDiff = Boolean(f.diff);
        const hasSrc = Boolean(f.content);
        const defaultMode = (f.status === 'modified' || f.status === 'git_diff' || (hasDiff && !hasSrc)) ? 'diff' : 'source';
        const curMode = state.codeFileMode[fKey] || defaultMode;
        const crossSuffix = (f.cross_path && f.base_path) ? ` (${esc(f.base_path)})` : '';
        const stBadge = f.status === 'modified' && (f.base_label || f.base_attempt_id)
          ? `<span class="pill">vs ${esc(f.base_label || f.base_attempt_id)}${crossSuffix}</span>`
          : (f.status === 'added'
            ? '<span class="pill" style="color:var(--day-green, #86efac);border-color:rgba(16,185,129,0.4)">新增 / 基线源码</span>'
            : (f.status === 'unchanged'
              ? `<span class="pill">与 ${esc(f.base_label || f.base_attempt_id || '父节点')}${crossSuffix} 一致</span>`
              : `<span class="pill">vs ${esc(f.base_label || 'git HEAD')}</span>`));
        const modeBtns = (hasDiff && hasSrc)
          ? `<button type="button" class="code-mode-btn ${curMode === 'diff' ? 'active' : ''}" data-code-mode="${esc(fKey)}" data-mode-val="diff">查看 Diff</button>
             <button type="button" class="code-mode-btn ${curMode === 'source' ? 'active' : ''}" data-code-mode="${esc(fKey)}" data-mode-val="source">完整源码</button>`
          : '';
        const snapLink = f.snapshot
          ? `<a class="artifact-link" href="${esc(artifactHref(f.snapshot))}" target="_blank" rel="noopener">原文件 ↗</a>`
          : '';
        const truncNote = (curMode === 'diff' && f.diff_truncated) || (curMode === 'source' && f.content_truncated)
          ? '<div style="padding:4px 10px;font-size:11px;color:var(--day-amber, #fbbf24);border-top:1px solid var(--border)">内容较长已内联截断，请点击右上角「原文件 ↗」查看完整内容。</div>'
          : '';
        const bodyView = (curMode === 'diff' && (hasDiff || f.status === 'unchanged'))
          ? renderDiffHtml(f.diff)
          : renderSourceHtml(f.content);
        return `<div class="diff-card">
          <div class="diff-head">
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
              <span class="diff-path">${esc(f.path)}</span>
              ${stBadge}
              <span class="diff-stat-add">+${f.added || 0}</span>
              <span class="diff-stat-del">-${f.removed || 0}</span>
            </div>
            <div style="display:flex;align-items:center;gap:6px">${modeBtns}${snapLink}</div>
          </div>
          ${bodyView}${truncNote}
        </div>`;
      }).join('');
    }
    body.innerHTML = `
      <div class="section"><div class="section-title"><span>优化思路与改动解读</span><span>对照下方代码</span></div>${noteHtml}</div>
      <div class="section"><div class="section-title"><span>源码与父子差异</span><span>${files.length} 个文件 · +${cc.total_added || 0} / -${cc.total_removed || 0}</span></div>${filesHtml}</div>`;
  } else if (state.drawerTab === 'timing') {
    const hasTl = (att.timeline || []).length > 0;
    const stats = att.stats || {};
    const measSrc = att.measured_phase_summary != null
      ? att.measured_phase_summary
      : Object.fromEntries(Object.entries(att.phase_summary || {}).filter(([k]) => k !== 'unattributed'));
    const psMeas = Object.entries(measSrc).sort((a, b) => b[1] - a[1]);
    const unattrVal = stats.unattributed_duration_s != null
      ? stats.unattributed_duration_s
      : ((att.phase_summary || {}).unattributed || 0);
    const wallVal = stats.wall_duration_s || 0;
    let phaseHtml = '';
    if (!hasTl) {
      const estNote = wallVal > 0
        ? `事件墙钟跨度约 <b>${esc(fmtDur(wallVal))}</b>（仅反映创建到记录结果的墙钟间隔，未采集真实阶段耗时，不计入实测分布）。`
        : '未采集显式阶段计时（运行时使用 <code>harness-tracer run</code> 或 <code>phase start/end</code> / <code>ingest-spans</code>）。';
      phaseHtml = `<div style="font-size:12px;color:var(--muted);line-height:1.5">该尝试未采集显式阶段计时（时间线为空）。${estNote}</div>`;
    } else {
      const measTot = psMeas.reduce((s, [, v]) => s + v, 0) || 1;
      phaseHtml = psMeas.map(([k, v]) => `
        <div class="bar-row" title="${esc(k)}">
          <span style="font-weight:600">${esc(phaseLabel(k))}</span>
          <div class="bar-track"><div class="bar-fill" style="width:${(v / measTot) * 100}%;background:${phaseColor(k)}"></div></div>
          <span style="text-align:right;font-family:monospace">${fmtDur(v)} (${((v / measTot) * 100).toFixed(0)}%)</span>
        </div>`).join('');
      if (unattrVal > 0) {
        phaseHtml += `<div style="margin-top:6px;font-size:11px;color:var(--muted)">另有阶段间未归类间隔: <b>${esc(fmtDur(unattrVal))}</b>（已与实测阶段分开统计）</div>`;
      }
    }
    const tl = (att.timeline || []).map(sp => `
      <div class="item-card" style="border-left-color:${sp.color}">
        <div class="item-top"><span style="font-weight:700" title="${esc(sp.phase)}">${esc(phaseLabel(sp.phase))}</span><div style="display:flex;gap:4px;align-items:center">${sp.open ? '<span class="pill">进行中</span>' : ''}<span class="pill">${fmtDur(sp.duration_s)}</span></div></div>
        <div class="item-meta">${esc(sp.label)} (${esc(sp.source)})</div>
      </div>`).join('');
    body.innerHTML = `
      <div class="section"><div class="section-title"><span>阶段耗时分布</span><span>${timingCoverage([att])}</span></div>${phaseHtml || '<div style="color:var(--muted)">暂无阶段计时数据</div>'}</div>
      <div class="section"><div class="section-title">计时时间线</div>${tl || '<div style="color:var(--muted)">暂无时间线事件</div>'}</div>`;
  } else if (state.drawerTab === 'links') {
    const allMerged = mergeParallelEdges(DAG.edges || []);
    const incoming = allMerged.filter(e => e.target === att.id);
    const outgoing = allMerged.filter(e => e.source === att.id);
    const fmtEdge = (e, dir) => {
      const other = dir === 'in' ? e.source : e.target;
      const otherAtt = (DAG.attempts || []).find(a => a.id === other);
      const inheritTag = e.inherited ? '代码已继承' : '仅思路参考';
      return `<div class="item-card" style="border-left-color:${e.color};cursor:pointer" data-attempt-id="${esc(other)}">
        <div class="item-top"><b>${esc(other)}: ${esc(otherAtt ? otherAtt.title : '')}</b><div style="display:flex;gap:4px"><span class="pill">${esc(inheritTag)}</span><span class="pill">${esc(e.label || e.type)}</span></div></div>
        ${e.reason ? `<div class="item-meta">${esc(e.reason)}</div>` : ''}
      </div>`;
    };
    body.innerHTML = `
      <div class="section"><div class="section-title">上游来源 (${incoming.length})</div>${incoming.map(e => fmtEdge(e, 'in')).join('') || '<div style="color:var(--muted)">独立尝试（无上游依赖）</div>'}</div>
      <div class="section"><div class="section-title">促成的后续尝试 (${outgoing.length})</div>${outgoing.map(e => fmtEdge(e, 'out')).join('') || '<div style="color:var(--muted)">暂无后续衍生</div>'}</div>`;
  }
}

function blockHasRecords(blk, childrenByParent, visited) {
  if (!blk) return false;
  const seen = visited || new Set();
  if (seen.has(blk.id)) return false;
  seen.add(blk.id);
  if ((blk.item_ids || []).length) return true;
  for (const iter of (blk.iterations || [])) {
    if ((iter.item_ids || []).length) return true;
  }
  for (const br of (blk.branches || [])) {
    if ((br.item_ids || []).length) return true;
  }
  const childMap = childrenByParent || {};
  return (childMap[blk.id] || []).some(child => blockHasRecords(child, childMap, seen));
}

function renderBlock(blk, itemLookup, childrenByParent, visited) {
  if (!blk) return '';
  const seen = visited || new Set();
  if (seen.has(blk.id)) return '';
  seen.add(blk.id);
  const childMap = childrenByParent || {};
  const childBlocks = (childMap[blk.id] || []).filter(c => !seen.has(c.id));
  const rawKind = String(blk.kind || 'loop').toLowerCase();
  const styleKind = rawKind === 'tree' ? 'tree' : (rawKind === 'loop' ? 'loop' : 'custom');
  const autoTag = blk.auto_grouped
    ? '<span class="pill" title="连续的修改/编译/验证步骤已自动按轮次折叠">自动折叠</span>'
    : '';
  let inner = '';
  if (rawKind === 'loop' && blk.iterations && blk.iterations.length) {
    const total = blk.iterations.length;
    const activeIter = state.activeLoopIter[blk.id] != null ? Number(state.activeLoopIter[blk.id]) : null;
    const strip = blk.iterations.map((it, idx) => {
      const itItems = (it.item_ids || []).map(id => itemLookup[id]).filter(Boolean);
      const failCount = itItems.filter(x => ['fail', 'failed', 'error'].includes(String(x.status || '').toLowerCase())).length;
      const lastMetricItem = [...itItems].reverse().find(x => x.metrics && Object.keys(x.metrics).length);
      let hint = `${itItems.length}步`;
      if (it.status === 'failed') {
        hint = `${itItems.length}步 · 点击查看失败`;
      } else if (failCount > 0) {
        hint = `${itItems.length}步 · 含${failCount}次失败重试`;
      } else if (lastMetricItem) {
        const [mk, mv] = Object.entries(lastMetricItem.metrics)[0];
        hint = `${itItems.length}步 · ${mk}=${fmtVal(mv)}`;
      }
      const isAct = activeIter === Number(it.iteration) ? 'active' : '';
      const iterBadge = it.status === 'failed'
        ? '<span class="status-badge st-failed">failed</span>'
        : (it.status === 'passed' || it.status === 'ok'
            ? '<span class="pill" style="background:rgba(16,185,129,0.12);color:var(--day-green, #6ee7b7);border-color:rgba(16,185,129,0.32)">success</span>'
            : `<span class="status-badge ${statusClass(it.status)}">${esc(it.status)}</span>`);
      return `<button type="button" class="iter-pill ${isAct}" data-loop-block="${esc(blk.id)}" data-loop-iter="${esc(it.iteration)}" title="点击展开/收起第 ${esc(it.iteration)} 轮详情">
        <span>R${esc(it.iteration)}</span>
        ${iterBadge}
        <span class="iter-hint">${esc(hint)}</span>
        <span class="expand-caret">▾</span>
      </button>` + (idx < total - 1 ? '<span class="iter-arrow">→</span>' : '');
    }).join('');
    let panel = '';
    if (activeIter != null) {
      const chosen = blk.iterations.find(it => Number(it.iteration) === activeIter);
      if (chosen) {
        const cards = (chosen.item_ids || []).map(id => itemLookup[id]).filter(Boolean).map(renderItemCard).join('');
        panel = `<div class="iter-panel">
          <div class="iter-panel-head"><span>第 ${esc(chosen.iteration)} 轮 · ${(chosen.item_ids || []).length} 项操作</span><span>再次点击 R${esc(chosen.iteration)} 收起</span></div>
          ${cards || '<div style="color:var(--muted)">该轮暂无记录</div>'}
        </div>`;
      }
    }
    inner = `<div class="iter-strip">${strip}</div>${panel}`;
  } else if (rawKind === 'tree' && blk.branches && blk.branches.length) {
    const branches = blk.branches;
    const activeName = state.activeTreeBranch[blk.id] || null;
    const tabBtns = branches.map(br => {
      const brItems = (br.item_ids || []).map(id => itemLookup[id]).filter(Boolean);
      const firstMetricEntry = brItems.flatMap(it => Object.entries(it.metrics || {}))[0];
      const metricTag = firstMetricEntry
        ? `<span class="br-metric">${esc(firstMetricEntry[0])}=${esc(fmtVal(firstMetricEntry[1]))}</span>`
        : '';
      const isAct = br.branch === activeName ? 'active' : '';
      return `<button type="button" class="branch-tab ${isAct}" data-tree-block="${esc(blk.id)}" data-tree-branch="${esc(br.branch)}" title="点击展开/收起分支详情">
        <span>${esc(br.branch)}</span>
        <span class="status-badge ${statusClass(br.status)}">${esc(br.status)}</span>
        ${metricTag}
        <span class="expand-caret">▾</span>
      </button>`;
    }).join('');
    let panel = '';
    if (activeName) {
      const activeBr = branches.find(b => b.branch === activeName);
      if (activeBr) {
        const activeCards = (activeBr.item_ids || []).map(id => itemLookup[id]).filter(Boolean).map(renderItemCard).join('');
        panel = `<div class="branch-panel">${activeCards || '<div style="color:var(--muted)">该分支暂无记录</div>'}</div>`;
      }
    }
    inner = `<div class="branch-tabs">${tabBtns}</div>${panel}`;
  } else {
    const flatItems = (blk.item_ids || []).map(id => itemLookup[id]).filter(Boolean);
    if (flatItems.length) {
      const fKey = `blk::${blk.id}`;
      const isOpen = Boolean(state.activeSingleRun[fKey]);
      const panel = isOpen
        ? `<div class="iter-panel"><div class="iter-panel-head"><span>${esc(blk.title)} · ${flatItems.length} 项操作</span><span>点击上方胶囊收起</span></div>${flatItems.map(renderItemCard).join('')}</div>`
        : '';
      inner = `<button type="button" class="single-run-pill ${isOpen ? 'active' : ''}" data-single-run="${esc(fKey)}" title="点击展开/收起详情">
        <span class="single-run-left"><span>${flatItems.length} 项操作</span></span>
        <span class="single-run-right"><span class="expand-caret">▾</span></span>
      </button>${panel}`;
    } else {
      inner = '';
    }
  }
  if (!blockHasRecords(blk, childMap, new Set())) {
    inner = '<div style="color:var(--muted);padding:4px 0">暂无记录</div>';
  }
  if (childBlocks.length) {
    inner += childBlocks.map(child => renderBlock(child, itemLookup, childMap, seen)).join('');
  }
  return `<div class="block-box ${styleKind}" data-block-id="${esc(blk.id)}">
    <div class="block-head">
      <div><span class="block-kind ${styleKind}">${esc(blk.kind)}</span> <b style="margin-left:4px;color:var(--text-bright)">${esc(blk.title)}</b></div>
      ${autoTag}
    </div>
    ${blk.summary ? `<div class="item-meta" style="margin-bottom:5px">${esc(blk.summary)}</div>` : ''}
    ${inner}
  </div>`;
}

