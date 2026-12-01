// Cells describe optimizations retained by the selected candidate, including
// contributions absorbed across branches. Reachability alone is never evidence.
function caseMatrixColumns(oh, id) {
  const parents = new Map();
  for (const e of candidateLineageEdges(oh)) {
    if (!parents.has(e.target)) parents.set(e.target, []);
    parents.get(e.target).push(e.source);
  }
  const ordered = [], visited = new Set();
  function visit(cid) {
    if (visited.has(cid) || !Object.hasOwn(oh.candidates, cid)) return;
    visited.add(cid);
    for (const p of parents.get(cid) || []) visit(p);
    ordered.push(cid);
  }
  visit(id);
  // Registration order breaks ties between independent branches. A dependency
  // always precedes its consumer, even when imported attempts arrive out of order.
  const rank = new Map((DAG.attempts || []).map((a,i)=>[a.id,i]));
  const pending = ordered.sort((a,b)=>(rank.get(a) ?? Infinity)-(rank.get(b) ?? Infinity));
  const result = [], done = new Set();
  while (pending.length) {
    const index = pending.findIndex(cid=>(parents.get(cid) || []).every(p=>!visited.has(p) || done.has(p)));
    if (index < 0) return result.concat(pending);
    const [cid] = pending.splice(index,1);
    done.add(cid);
    result.push(cid);
  }
  return result;
}

function renderCaseStrategies(oh, id) {
  const snapshot = oh.candidates?.[id]?.assignments || {};
  const cases = Object.keys(snapshot.cases || {}).sort((a,b)=>a.localeCompare(b,undefined,{numeric:true}));
  if (!cases.length) return '<section class="section"><div class="section-title">Shape × 优化节点</div><small>未记录用例分配</small></section>';
  const columns = caseMatrixColumns(oh,id);
  const heads = columns.map(cid=>{
    const label = oh.strategy_labels?.nodes?.[cid] || oh.candidates[cid].mechanism_id || '';
    return '<th scope="col">'+esc(cid)+(label ? '<small>'+esc(label)+'</small>' : '')+'</th>';
  }).join('');
  const rows = cases.map(key=>{
    const origins = snapshot.cases[key]?.origins || snapshot.reviewed_origins?.[key];
    const cells = columns.map(cid=>{
      const status = !Array.isArray(origins) ? 'unknown' : origins.includes(cid) ? 'used' : 'unused';
      const label = {used:'采用',unused:'未采用',unknown:'未知'}[status];
      const hint = esc(key+' · '+cid+' · '+label);
      return '<td class="cm-'+status+'" aria-label="'+hint+'" title="'+hint+'"><i aria-hidden="true"></i></td>';
    }).join('');
    return '<tr><th scope="row">'+esc(key)+'</th>'+cells+'</tr>';
  }).join('');
  const ref = snapshot.review_source || snapshot.evidence;
  return '<section class="section case-matrix"><div class="section-title"><span>'+esc(id)+' 采用的优化</span></div>'+
    '<div class="cm-scroll"><table><thead><tr><th scope="col">Shape</th>'+heads+'</tr></thead><tbody>'+rows+'</tbody></table></div>'+
    '<div class="cm-key"><span class="cm-used"><i></i>采用</span><span class="cm-unused"><i></i>未采用</span><span class="cm-unknown"><i></i>未知</span></div>'+
    (ref ? '<details><summary>分配依据</summary><code>'+esc(ref.path)+'</code></details>' : '')+'</section>';
}
