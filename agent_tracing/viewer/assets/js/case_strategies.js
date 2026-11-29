// Expand one case in place; ancestry follows candidate parents, including unknown revisions.
let selectedStrategyCase = null;

function strategyLabel(oh, group, key) {
  const names = oh.strategy_labels?.[group];
  return names && Object.hasOwn(names, key)
    ? '<span title="'+esc(key)+'">'+esc(names[key])+'</span>' : esc(key);
}

function strategyParams(oh, row) {
  return Object.entries(row?.params || {}).map(([key, value]) =>
    strategyLabel(oh, 'params', key) + ' ' + esc(typeof value === 'string' ? value : JSON.stringify(value))).join(' · ');
}

function caseHistory(oh, id, key) {
  const entries = [];
  const seen = new Set();
  while (id && Object.hasOwn(oh.candidates, id) && !seen.has(id)) {
    seen.add(id);
    const candidate = oh.candidates[id];
    const snapshot = candidate.assignments || {};
    const row = snapshot.cases?.[key];
    const title = row ? row.strategies.map(s=>strategyLabel(oh,'strategies',s)).join(' + ')
      : Object.hasOwn(snapshot.cases || {}, key) ? '策略未记录' : '无此用例记录';
    const params = strategyParams(oh, row);
    entries.push('<li><b>'+esc(id)+'</b><div>'+title+(params ? '<small>'+params+'</small>' : '')+'</div></li>');
    id = candidate.parent_candidate;
  }
  return '<ol class="case-history" aria-label="策略历史">'+entries.reverse().join('')+'</ol>';
}

function renderCaseStrategies(oh, id) {
  const snapshot = oh.candidates?.[id]?.assignments || {};
  const rows = Object.entries(snapshot.cases || {});
  if (!rows.length) return '<section class="section"><div class="section-title">Shape 策略</div><small>未记录用例分配</small></section>';
  const first = rows[0][1];
  const shared = first && rows.every(([,row])=>row)
    ? first.strategies.filter(s=>rows.every(([,row])=>row.strategies.includes(s))) : [];
  const groups = new Map();
  for (const [key,row] of rows) {
    const names = row ? row.strategies.filter(s=>!shared.includes(s)).sort() : null;
    const code = JSON.stringify(names);
    if (!groups.has(code)) groups.set(code, {names, keys:[]});
    groups.get(code).keys.push(key);
  }
  const sharedLine = shared.length && groups.size > 1
    ? '<p class="case-shared">全部用例共用　'+shared.map(s=>strategyLabel(oh,'strategies',s)).join(' + ')+'</p>' : '';
  const content = [...groups.values()].map(({names, keys})=>{
    const title = names === null ? '策略未记录' : names.length ? names.map(s=>strategyLabel(oh,'strategies',s)).join(' + ')
      : groups.size === 1 ? shared.map(s=>strategyLabel(oh,'strategies',s)).join(' + ') : '仅共用策略';
    const active = selectedStrategyCase?.id === id && keys.includes(selectedStrategyCase.key)
      ? selectedStrategyCase.key : null;
    const buttons = keys.map(k=>'<button type="button" data-case-history="'+esc(k)+'" aria-expanded="'+(active===k)+'" title="查看参数与策略历史">'+esc(k)+'</button>').join('');
    return '<div class="case-group"><strong>'+title+'</strong><div class="case-keys">'+buttons+'</div>'+
      (active ? caseHistory(oh,id,active) : '')+'</div>';
  }).join('');
  const evidence = snapshot.evidence;
  const source = evidence ? '<details class="case-origin"><summary>分配依据</summary><code>'+esc(evidence.path)+'</code><small>SHA-256　'+esc(evidence.sha256)+'</small></details>' : '';
  return '<section class="section case-strategies"><div class="section-title"><span>Shape 策略</span><span>'+rows.length+' 个用例 · 点选看历史</span></div>'+sharedLine+content+source+'</section>';
}

document.getElementById('drawer-body').addEventListener('click', event=>{
  const button = event.target.closest('[data-case-history]');
  if (!button) return;
  const id = state.selection.id;
  const key = button.dataset.caseHistory;
  selectedStrategyCase = selectedStrategyCase?.id===id && selectedStrategyCase.key===key ? null : {id,key};
  const section = button.closest('.case-strategies');
  const holder = document.createElement('div');
  holder.innerHTML = renderCaseStrategies(ohData(),id);
  const next = holder.firstElementChild;
  section.replaceWith(next);
  [...next.querySelectorAll('button')].find(b=>b.dataset.caseHistory===key)?.focus({preventScroll:true});
});
