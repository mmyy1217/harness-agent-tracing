function computeTreeX(attempts, allEdges, cardWidth) {
  const cardW = cardWidth || NODE_W;
  // Build a clean primary tree skeleton:
  // 1) Prefer code_from as the structural parent (so returning to an earlier code base
  //    like A2 -> A6 forms a clean sibling branch beside A3 -> A4 -> A5).
  // 2) Otherwise fall back to causal parent (preferring deepest / non-cycle parent).
  const idSet = new Set(attempts.map(a => a.id));
  const attOrder = Object.fromEntries(attempts.map((a, i) => [a.id, i]));
  const inEdges = {};
  for (const a of attempts) inEdges[a.id] = [];
  for (const e of allEdges) {
    if (idSet.has(e.source) && idSet.has(e.target) && e.source !== e.target) {
      inEdges[e.target].push(e);
    }
  }

  const treeParent = {};
  const treeChildren = {};
  for (const a of attempts) treeChildren[a.id] = [];

  function createsCycle(parentId, childId) {
    let cur = parentId;
    const seen = new Set();
    while (cur && !seen.has(cur)) {
      if (cur === childId) return true;
      seen.add(cur);
      cur = treeParent[cur];
    }
    return false;
  }

  for (const a of attempts) {
    const incoming = inEdges[a.id] || [];
    if (!incoming.length) continue;
    // Prefer code_from first, then motivated_by/derived_from/absorbed, then pivoted_from.
    const score = e => {
      if (e.kind === 'code') return 0;
      if (e.type === 'motivated_by' || e.type === 'derived_from') return 1;
      if (e.type === 'absorbed') return 2;
      return 3;
    };
    const sorted = [...incoming].sort((x, y) => {
      const sd = score(x) - score(y);
      if (sd !== 0) return sd;
      // For absorbed/multi-parent, prefer the later/deeper parent so merge sits below branches.
      return (attOrder[y.source] || 0) - (attOrder[x.source] || 0);
    });
    for (const cand of sorted) {
      if (!createsCycle(cand.source, a.id)) {
        treeParent[a.id] = cand.source;
        treeChildren[cand.source].push(a.id);
        break;
      }
    }
  }

  // Sort children deterministically by attempt order.
  for (const id of Object.keys(treeChildren)) {
    treeChildren[id].sort((x, y) => (attOrder[x] || 0) - (attOrder[y] || 0));
  }

  const roots = attempts.filter(a => !treeParent[a.id]).map(a => a.id);
  const depth = {};
  const subW = {};

  function measure(id, d) {
    depth[id] = d;
    const kids = treeChildren[id] || [];
    if (!kids.length) {
      subW[id] = cardW;
      return cardW;
    }
    let total = 0;
    for (let i = 0; i < kids.length; i++) {
      if (i > 0) total += TREE_H_GAP;
      total += measure(kids[i], d + 1);
    }
    subW[id] = Math.max(cardW, total);
    return subW[id];
  }

  for (const r of roots) measure(r, 0);
  // Ensure any disconnected/cycle nodes still have depth & width.
  for (const a of attempts) {
    if (depth[a.id] == null) {
      depth[a.id] = (a.layout && a.layout.layer) || 0;
      subW[a.id] = cardW;
      roots.push(a.id);
    }
  }

  // Push multi-parent merge nodes (e.g. absorbed) below all their causal parents,
  // and propagate the depth increase down their tree descendants so a child is never placed above its parent.
  function pushSubtreeDepth(nodeId, minDepth, seen) {
    if (seen.has(nodeId)) return;
    seen.add(nodeId);
    if ((depth[nodeId] || 0) < minDepth) {
      depth[nodeId] = minDepth;
    }
    for (const cid of (treeChildren[nodeId] || [])) {
      pushSubtreeDepth(cid, depth[nodeId] + 1, seen);
    }
  }
  for (let pass = 0; pass < 4; pass++) {
    let changed = false;
    for (const e of allEdges) {
      if (e.kind === 'code' || e.type === 'pivoted_from') continue;
      if (depth[e.source] != null && depth[e.target] != null && treeParent[e.target] !== e.source) {
        if (depth[e.target] <= depth[e.source]) {
          pushSubtreeDepth(e.target, depth[e.source] + 1, new Set());
          changed = true;
        }
      }
    }
    if (!changed) break;
  }

  // Top-down symmetric placement: each parent centered cleanly over its subtree.
  const xLeft = {};
  function place(id, left) {
    const w = subW[id] || cardW;
    xLeft[id] = Math.round(left + (w - cardW) / 2);
    const kids = treeChildren[id] || [];
    if (!kids.length) return;
    let kidsTotal = 0;
    for (let i = 0; i < kids.length; i++) {
      if (i > 0) kidsTotal += TREE_H_GAP;
      kidsTotal += subW[kids[i]] || cardW;
    }
    let cursor = left + (w - kidsTotal) / 2;
    for (const cid of kids) {
      place(cid, cursor);
      cursor += (subW[cid] || cardW) + TREE_H_GAP;
    }
  }

  let rootCursor = 0;
  for (let i = 0; i < roots.length; i++) {
    if (i > 0) rootCursor += Math.round(TREE_H_GAP * 1.35);
    place(roots[i], rootCursor);
    rootCursor += subW[roots[i]] || cardW;
  }

  return { xLeft, depth, treeParent, treeChildren };
}

function measureCanvasLocalRect(el, stageEl) {
  if (!el || !stageEl) return null;
  let x = 0;
  let y = 0;
  let cur = el;
  while (cur && cur !== stageEl) {
    x += cur.offsetLeft || 0;
    y += cur.offsetTop || 0;
    cur = cur.offsetParent;
  }
  return { x, y, w: el.offsetWidth || 0, h: el.offsetHeight || 0 };
}

function roundedOrthogonalPath(pts, radius) {
  // Remove consecutive duplicates & collinear intermediate points.
  const clean = [];
  for (const pt of pts) {
    if (!clean.length || Math.hypot(pt[0] - clean[clean.length - 1][0], pt[1] - clean[clean.length - 1][1]) > 0.5) {
      clean.push(pt);
    }
  }
  const simp = [];
  for (let i = 0; i < clean.length; i++) {
    if (i > 0 && i < clean.length - 1) {
      const a = simp[simp.length - 1], b = clean[i], c = clean[i + 1];
      if ((Math.abs(a[0] - b[0]) < 0.5 && Math.abs(b[0] - c[0]) < 0.5) ||
          (Math.abs(a[1] - b[1]) < 0.5 && Math.abs(b[1] - c[1]) < 0.5)) {
        continue;
      }
    }
    simp.push(clean[i]);
  }
  if (simp.length < 2) return '';
  let d = `M ${simp[0][0]} ${simp[0][1]}`;
  for (let i = 1; i < simp.length - 1; i++) {
    const prev = simp[i - 1], cur = simp[i], next = simp[i + 1];
    const v1x = cur[0] - prev[0], v1y = cur[1] - prev[1];
    const v2x = next[0] - cur[0], v2y = next[1] - cur[1];
    const len1 = Math.hypot(v1x, v1y), len2 = Math.hypot(v2x, v2y);
    const r = Math.min(radius, len1 / 2, len2 / 2);
    const sx = cur[0] - (v1x / len1) * r, sy = cur[1] - (v1y / len1) * r;
    const ex = cur[0] + (v2x / len2) * r, ey = cur[1] + (v2y / len2) * r;
    d += ` L ${sx.toFixed(1)} ${sy.toFixed(1)} Q ${cur[0].toFixed(1)} ${cur[1].toFixed(1)} ${ex.toFixed(1)} ${ey.toFixed(1)}`;
  }
  const last = simp[simp.length - 1];
  d += ` L ${last[0].toFixed(1)} ${last[1].toFixed(1)}`;
  return d;
}

function mergeParallelEdges(edges) {
  // Visual rule:
  //   SOLID line  = code/optimization actually inherited or merged (code_from / absorbed,
  //                 or primary motivated_by/derived_from when target has no explicit code parent)
  //   DASHED line = non-inherited cross-branch reference or pivot away from an abandoned branch
  const targetsWithExplicitInherit = new Set();
  for (const e of edges) {
    if (e.kind === 'code' || e.type === 'absorbed') {
      targetsWithExplicitInherit.add(e.target);
    }
  }
  const byPair = new Map();
  for (const e of edges) {
    const k = e.source + '->' + e.target;
    if (!byPair.has(k)) byPair.set(k, []);
    byPair.get(k).push(e);
  }
  const implicitInheritedTarget = new Set();
  const merged = [];
  for (const list of byPair.values()) {
    const targetId = list[0].target;
    const causal = list.filter(e => e.kind !== 'code');
    const code = list.filter(e => e.kind === 'code');
    const hasAbsorb = causal.some(e => e.type === 'absorbed');
    const hasCode = code.length > 0;
    const isImplicitBase = !hasCode && !hasAbsorb
      && !targetsWithExplicitInherit.has(targetId)
      && !implicitInheritedTarget.has(targetId)
      && causal.some(e => e.type === 'motivated_by' || e.type === 'derived_from');
    if (isImplicitBase) implicitInheritedTarget.add(targetId);
    const inherited = hasCode || hasAbsorb || isImplicitBase;

    if (inherited) {
      const base = Object.assign({}, causal[0] || code[0]);
      base.inherited = true;
      base.style = 'solid';
      if (hasAbsorb) {
        base.color = '#10b981';
        base.label = hasCode ? 'code_from + absorbed' : 'absorbed';
      } else {
        base.color = '#3b82f6';
        const hasPivot = causal.some(e => e.type === 'pivoted_from');
        base.label = hasPivot ? 'code_from + pivoted_from' : 'code_from';
      }
      const reasons = [...causal.map(c => c.reason), ...code.map(c => c.reason)].filter(Boolean);
      base.reason = [...new Set(reasons)].join(' | ');
      merged.push(base);
    } else {
      for (const e of causal) {
        const ref = Object.assign({}, e);
        ref.inherited = false;
        ref.style = 'dashed';
        if (ref.type === 'pivoted_from') {
          ref.color = '#ef4444';
          ref.label = 'pivoted_from';
        } else if (ref.type === 'motivated_by' || ref.type === 'derived_from') {
          ref.color = '#60a5fa';
          ref.label = 'motivated_by';
        } else {
          ref.color = '#a78bfa';
          ref.label = ref.type || ref.label;
        }
        merged.push(ref);
      }
    }
  }
  return merged;
}

