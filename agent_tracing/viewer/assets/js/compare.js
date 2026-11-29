// Candidate comparison uses only recorded parent links, snapshots and attested case configs.
const pairPanel = document.getElementById('pair-panel');
const pairInputs = ['pair-a', 'pair-b'].map(id => document.getElementById(id));
const pairResult = document.getElementById('pair-result');
let pairIds = ['', ''];

function closePair(focus = true) {
  if (pairPanel.hidden) return;
  if (location.hash.startsWith('#compare/')) history.replaceState(null, '', location.pathname + location.search);
  pairPanel.hidden = true;
  pairIds = ['', ''];
  if (focus) document.getElementById('btn-pair').focus();
}

function openPair() {
  if (hasActiveSelection()) closeDrawer();
  pairPanel.hidden = false;
  refreshPair();
  pairInputs[pairIds[0] ? 1 : 0].focus();
}

function pickPair(id) {
  if (pairPanel.hidden || pairIds[1]) pairIds = [id, ''];
  else if (id !== pairIds[0]) pairIds[pairIds[0] ? 1 : 0] = id;
  openPair();
}

function routePair() {
  const parts = location.hash.split('/');
  if (parts.length !== 3 || parts[0] !== '#compare') return;
  let ids;
  try { ids = parts.slice(1).map(decodeURIComponent); } catch { return; }
  if (ids[0] === ids[1] || !ids.every(id => Object.hasOwn(ohData()?.candidates || {}, id))) return;
  switchView('dag');
  pairIds = ids;
  openPair();
}
window.addEventListener('hashchange', routePair);

function pairAncestors(id, records) {
  const chain = [];
  while (id && Object.hasOwn(records, id) && !chain.includes(id)) {
    chain.push(id);
    id = records[id].parent_candidate;
  }
  return chain;
}

function pairValue(config, key) {
  if (!config || !Object.hasOwn(config, key)) return undefined;
  return JSON.stringify(config[key], function(_, v) {
    return v && typeof v === 'object' && !Array.isArray(v)
      ? Object.fromEntries(Object.keys(v).sort().map(k => [k, v[k]])) : v;
  });
}

function pairCases(records, chains) {
  const groups = ohData().comparison_groups || [];
  const cases = new Set();
  for (const g of groups) {
    for (const c of g.candidates || []) {
      if (pairIds.includes(c.candidate_id)) Object.keys(c.cases || {}).forEach(k => cases.add(k));
    }
  }
  pairIds.forEach(id => Object.keys(records[id].case_configs || {}).forEach(k => cases.add(k)));
  const rows = Array.from(cases).sort((a,b) => a.localeCompare(b, undefined, {numeric:true})).map(cs => {
    const configs = pairIds.map(id => records[id].case_configs?.[cs]);
    const keys = [...new Set(configs.flatMap(c => Object.keys(c || {})))];
    const changed = keys.filter(k => pairValue(configs[0], k) !== pairValue(configs[1], k));
    const format = (side, k) => {
      const value = pairValue(configs[side], k);
      if (value === undefined) return '未记录';
      const chain = chains[side];
      let i = 0;
      while (i + 1 < chain.length && pairValue(records[chain[i+1]].case_configs?.[cs], k) === value) i++;
      return esc(value) + ' <small>· ' + esc(chain[i]) + '</small>';
    };
    const status = configs.some(c => c == null) ? '配置记录不全' : changed.length ? changed.length+' 项差异' : '记录配置相同';
    const details = keys.map(k => '<dt>'+esc(k)+'</dt><dd>'+format(0,k)+' → '+format(1,k)+'</dd>').join('');
    const perf = groups.filter(g => g.comparable_contract).map(g => {
      const values = pairIds.map(id => g.candidates.find(c => c.candidate_id === id)?.cases?.[cs]?.stat_value);
      if (!values.every(Number.isFinite)) return '';
      return '<p>'+esc(g.group_id)+' · '+esc(g.statistic)+'　'+values.map(v=>esc(fmtVal(v))).join(' → ')+' ms</p>';
    }).join('');
    return '<details><summary>'+esc(cs)+'　<small>'+status+'</small></summary><dl>'+details+'</dl>'+(perf || '<small>缺少同口径配对测量</small>')+'</details>';
  });
  return '<h3>逐用例变化</h3><small>字段后的候选是该值在连续祖先记录中最早可查的位置。</small>'+ (rows.join('') || '<p>未记录用例。</p>');
}

// Bounded line LCS, evaluated on demand for the selected file.
function pairDiff(left, right) {
  const a = left.split('\n'), b = right.split('\n');
  let start = 0, n = a.length, m = b.length;
  while (start < n && start < m && a[start] === b[start]) start++;
  while (n > start && m > start && a[n-1] === b[m-1]) { n--; m--; }
  const width = m-start+1;
  if ((n-start+1)*width > 2000000) return '差异范围较大，请打开两份原始快照比较。';
  const dp = new Uint32Array((n-start+1)*width);
  const idx = (i,j) => (i-start)*width+j-start;
  for (let i=n-1;i>=start;i--) for(let j=m-1;j>=start;j--)
    dp[idx(i,j)] = a[i]===b[j] ? 1+dp[idx(i+1,j+1)] : Math.max(dp[idx(i+1,j)],dp[idx(i,j+1)]);
  const lines = ['@@ -'+(start+1)+','+(n-start)+' +'+(start+1)+','+(m-start)+' @@'];
  let i=start, j=start;
  while(i<n || j<m) {
    if(i<n && j<m && a[i]===b[j]) { lines.push(' '+a[i++]); j++; }
    else if(i<n && (j===m || dp[idx(i+1,j)]>=dp[idx(i,j+1)])) lines.push('-'+a[i++]);
    else lines.push('+'+b[j++]);
  }
  return renderDiffHtml(lines.join('\n'));
}

function pairFiles(id) {
  const files = DAG.attempts.find(a=>a.id===id)?.code_changes?.files || [];
  return new Map(files.filter(f=>typeof f.content==='string').map(f=>[
    f.path.replace(/^.*?\/snapshots\/[0-9a-f]{64}\//, ''), f
  ]));
}

function refreshPair() {
  const records = ohData()?.candidates || {};
  const ids = Object.keys(records);
  document.getElementById('btn-pair').hidden = ids.length < 2;
  if (pairPanel.hidden) return;
  pairInputs.forEach((select,i) => {
    select.innerHTML = '<option value="">选择候选</option>'+ids.map(id=>'<option '+(id===pairIds[1-i]?'disabled ':'')+'value="'+esc(id)+'">'+esc(id)+'</option>').join('');
    select.value = pairIds[i];
  });
  if (!pairIds.every(id=>id && Object.hasOwn(records,id))) {
    pairResult.textContent = '选择两个候选，或按住 Shift 依次点击图中的候选。';
    return;
  }
  const hash = '#compare/' + pairIds.map(encodeURIComponent).join('/');
  if (location.hash !== hash) history.replaceState(null, '', hash);
  const chains = pairIds.map(id => pairAncestors(id, records));
  const common = chains[0].find(id => chains[1].includes(id));
  const branches = chains.map(chain=>chain.slice(0, common ? chain.indexOf(common)+1 : chain.length).reverse());
  const lineage = branches.map(branch=>branch.map(esc).join(' → ')).join('　/　');
  const origin = [...new Set(branches.flat())].map(id=>{
    const rec = records[id];
    const task = (ohData().materials || []).find(m => m.group === 'tasks' && m.title === rec.producer_run);
    const link = task ? ' · <a href="'+esc(materialLink('tasks',task.path))+'">阅读任务契约</a>' : '';
    const note = DAG.attempts.find(a=>a.id===id)?.code_changes?.notes?.[0];
    return '<details><summary>'+esc(id)+' · '+esc(rec.mechanism_id || rec.producer_run || '来源记录')+'</summary><p>'+esc(note?.detail || rec.description || '未记录修改说明')+'</p><small>'+esc(rec.manifest_path || '')+link+'</small></details>';
  }).join('');
  const [left,right] = pairIds.map(pairFiles);
  const paths = [...new Set([...left.keys(),...right.keys()])];
  pairResult.innerHTML = '<p>'+ (common ? '共同祖先 <b>'+esc(common)+'</b>' : '未记录共同祖先')+'<br>'+lineage+'</p>'+pairCases(records,chains)+'<h3>源码差异</h3>'+ (paths.map((p,i)=>{
    const a=left.get(p), b=right.get(p);
    const label = !a || !b ? '单侧快照' : a.content_truncated || b.content_truncated ? '快照截断' : a.content===b.content ? '相同' : '已修改';
    return '<details data-file="'+i+'"><summary>'+esc(p)+'　<small>'+label+'</small></summary><div></div></details>';
  }).join('') || '<p>没有可读的源码快照。</p>')+'<h3>变更来源</h3>'+origin;
  pairResult.querySelectorAll('[data-file]').forEach(el=>el.ontoggle=()=>{
    const body=el.lastElementChild;
    if (!el.open || body.childNodes.length) return;
    const p=paths[Number(el.dataset.file)], a=left.get(p), b=right.get(p);
    body.innerHTML='<p><small>'+[a,b].map(f=>esc(f?.path || '无快照')).join('<br>')+'</small></p>';
    if (!a || !b || a.content_truncated || b.content_truncated) body.insertAdjacentHTML('beforeend','<p>缺少完整配对快照。</p>');
    else if(a.content!==b.content) body.insertAdjacentHTML('beforeend',pairDiff(a.content,b.content));
  });
}

pairInputs.forEach((select,i)=>select.onchange=()=>{ pairIds[i]=select.value; refreshPair(); });
window.addEventListener('keydown',e=>{
  if(e.key==='Escape' && !pairPanel.hidden) { e.stopImmediatePropagation(); closePair(); }
},true);
