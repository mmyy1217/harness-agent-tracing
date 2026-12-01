const materialGroups = {
  contract: '项目契约', tests: '测试代码', baseline: '对标基线', initial: '首版实现', tasks: '节点任务',
};
function materialLink(group, path) {
  return '#materials/' + group + (path ? '/' + encodeURIComponent(path) : '');
}

function materialDoc(body, item, files) {
  // Only make HTTP(S) and explicitly indexed project references navigable.
  function inline(line) {
    const tokens = /(`[^`]+`|\*\*[^*]+\*\*|\[[^\]]+\]\([^)]+\))/g;
    return line.split(tokens).map(part => {
      if (part.startsWith('`') && part.endsWith('`')) return '<code>' + esc(part.slice(1, -1)) + '</code>';
      if (part.startsWith('**') && part.endsWith('**')) return '<strong>' + esc(part.slice(2, -2)) + '</strong>';
      const link = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(part);
      if (!link) return esc(part);
      if (/^https?:\/\//i.test(link[2])) return `<a href="${esc(link[2])}" target="_blank" rel="noopener noreferrer">${esc(link[1])}</a>`;
      try {
        const relative = new URL(item.path, 'https://local.invalid/');
        const address = new URL(link[2], relative);
        const file = address.origin === relative.origin && files.find(f => f.path === decodeURIComponent(address.pathname.slice(1)));
        if (file) return `<a href="${esc(materialLink(file.group, file.path))}">${esc(link[1])}</a>`;
      } catch (_) { /* Display the original reference as text. */ }
      return esc(link[1]) + ' <code>' + esc(link[2]) + '</code>';
    }).join('');
  }
  const lines = body.split(/\r?\n/), html = [];
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i].trim();
    if (line === '<!-- harness-metadata -->') {
      const end = lines.indexOf('<!-- /harness-metadata -->', i + 1);
      if (end > i) {
        html.push('<details><summary>任务记录字段</summary><pre>' + esc(lines.slice(i + 1, end).join('\n')) + '</pre></details>');
        i = end;
        continue;
      }
    }
    if (!line || /^<!--.*-->$/.test(line)) continue;
    if (line.startsWith('```')) {
      const code = [];
      while (++i < lines.length && !lines[i].trim().startsWith('```')) code.push(lines[i]);
      html.push('<pre>' + esc(code.join('\n')) + '</pre>');
    } else if (/^\|/.test(line) && /^\s*\|?[\s:|-]+\|\s*$/.test(lines[i+1] || '')) {
      const cells = row => row.trim().replace(/^\||\|$/g, '').split('|').map(c => inline(c.trim()));
      const header = cells(line).map(c => '<th>' + c + '</th>').join('');
      const rows = [];
      i++;
      while (i+1 < lines.length && /^\s*\|/.test(lines[i+1])) {
        rows.push('<tr>' + cells(lines[++i]).map(c => '<td>' + c + '</td>').join('') + '</tr>');
      }
      html.push(`<div class="material-table"><table><thead><tr>${header}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`);
    } else if (/^#{1,6}\s/.test(line)) {
      html.push('<h3>' + inline(line.replace(/^#+\s+/, '')) + '</h3>');
    } else {
      html.push('<p>' + inline(line) + '</p>');
    }
  }
  return html.join('');
}

function renderMaterials() {
  const files = ohData()?.materials || [];
  const [, rawGroup, rawPath] = location.hash.slice(1).split('/');
  const group = Object.hasOwn(materialGroups, rawGroup) ? rawGroup : 'contract';
  let path;
  try { path = decodeURIComponent(rawPath || ''); } catch (_) { path = ''; }
  const entries = files.filter(f => f.group === group);
  const current = entries.find(f => f.path === path) || entries.find(f => f.evaluated) || entries[0];
  const view = document.getElementById('materials-view');
  const readerScroll = view.querySelector('article')?.scrollTop || 0;
  const listScroll = view.querySelector('aside')?.scrollTop || 0;
  const sameFile = current && view.dataset.path === current.path;
  const nav = Object.entries(materialGroups).map(([k,label]) =>
    `<a href="${materialLink(k)}" ${group === k ? 'aria-current="page"' : ''}>${esc(label)}</a>`).join('');
  const list = entries.map(f => `<a href="${esc(materialLink(group, f.path))}" ${f === current ? 'aria-current="page"' : ''}>
    <strong>${esc(f.title)}</strong><small>${esc(f.evaluated ? '正式评测起点' : (f.title === f.path.split('/').pop() ? f.path.split('/').slice(-2,-1)[0] : f.path.split('/').pop()))}</small></a>`).join('');
  let content = '<p class="material-empty">本次记录尚未收录' + esc(materialGroups[group]) + '。</p>';
  if (current) {
    const source = current.notice ? `<p>${esc(current.notice)}</p>` : /\.md$/i.test(current.path)
      ? '<div class="material-prose">' + materialDoc(current.body, current, files) + '</div>'
      : renderSourceHtml(current.body);
    const provenance = current.runs.length ? '<div>关联任务　' + esc(current.runs.join(' · ')) + '</div>' : '';
    const tests = group === 'tasks' ? files.filter(f => f.group === 'tests' && f.runs.includes(current.title)) : [];
    const related = tests.length ? '<div class="material-related">本任务测试　' + tests.map(f =>
      `<a href="${esc(materialLink(f.group, f.path))}">${esc(f.path.split('/').pop())}</a>`).join(' · ') + '</div>' : '';
    content = `<h2>${esc(current.title)}</h2><div class="material-origin"><div>${esc(current.path)}</div>${provenance}
      ${current.sha256 ? '<details><summary>SHA-256</summary>' + esc(current.sha256) + '</details>' : ''}</div>${related}${source}`;
  }
  view.innerHTML = `<nav class="material-groups" aria-label="材料分类">${nav}</nav><div class="material-layout">
    <aside aria-label="文件列表">${list}</aside><article>${content}</article></div>`;
  view.dataset.path = current?.path || '';
  if (sameFile) view.querySelector('article').scrollTop = readerScroll;
  if (view.dataset.group === group) view.querySelector('aside').scrollTop = listScroll;
  view.dataset.group = group;
}

function routeMaterials() {
  if (/^#materials(?:\/|$)/.test(location.hash) && ohData()) switchView('materials');
  else if (state.view === 'materials') switchView('dag');
}
window.addEventListener('hashchange', routeMaterials);
