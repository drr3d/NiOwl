// NiOwl local page: Topics ("word of mouth" keyword clouds + topic cards) and the knowledge Graph, ported from NiOwl in
// NIRINA (konsol/web/niowl_topik.js, niowl_graf.js). DOM only (textContent, CSSOM styles), no innerHTML, no libraries.
import {UI} from './settings.js';

const NS = 'http://www.w3.org/2000/svg';
const KINDS = [['topic', 'Topic'], ['keyword', 'Keyword'], ['entity', 'Technical name'], ['note', 'Note'], ['concept', 'Concept']];
const LENGTH = {topic_keyword: 95, member: 135, keyword: 150, entity: 165, similar: 80, relation: 150, evidence: 120};
const ZOOM_NOTE_LABELS = 1.9, ZOOM_KEYWORD_LABELS = 0.6;
const WORDS_ZOOM = {1: 8, 2: 16, 3: 32};
const CLOUD_ZOOM = {1: 25, 2: 50, 3: 80};
const ZOOM_LABEL = {1: 'Overview', 2: 'Medium', 3: 'Detailed'};
const PALETTE = ['#6366f1', '#0ea5e9', '#10b981', '#f59e0b', '#ef4444', '#a855f7', '#14b8a6', '#f97316', '#84cc16',
  '#ec4899', '#3b82f6', '#eab308', '#22c55e', '#8b5cf6', '#06b6d4', '#d946ef', '#f43f5e', '#65a30d', '#0891b2', '#c026d3'];
const ENTITY_COLOR = '#8b95a7';
const CONCEPT_COLOR = '#8b5cf6';
const relName = id => String(id || '').replace(/_/g, ' ');

let C = null;                                                  // context from app.js
export const topicColor = id => (id === null || id === undefined) ? ENTITY_COLOR : PALETTE[Math.abs(Number(id)) % PALETTE.length];
const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
const hash = s => { let h = 0; for (const ch of s) h = (h * 31 + ch.charCodeAt(0)) | 0; return Math.abs(h); };

export function initViews(ctx) { C = ctx; }

// ---------------------------------------------------------------------------------------------- Topics
const T = {data: null, mode: 'map', zoom: 2, detail: null, wired: false, seq: 0, poll: 0};
const visible = id => !document.getElementById(id).hidden;
function updatingNote(d, infoId) {
  const info = document.getElementById(infoId);
  const base = info.textContent.replace(/( · )?updating…$/, '');
  if (d.error) info.textContent = d.error;
  else info.textContent = d.updating ? (base ? base + ' · ' : '') + 'updating…' : base;
}

function cloud(words, color, big = false) {
  const box = C.el('div', {class: 'cloud' + (big ? ' big' : '')});
  const ordered = [...words].sort((a, b) => (hash(a.t) % 7) - (hash(b.t) % 7) || b.w - a.w);
  for (const k of ordered) {
    const b = C.el('button', {class: 'word', type: 'button', title: `Search "${k.t}"`, text: k.t, onclick: () => C.search(k.t)});
    const w = Math.max(0, Math.min(1, Number(k.w) || 0));
    b.style.fontSize = `${(big ? 13 + Math.sqrt(w) * 26 : 11.5 + Math.sqrt(w) * 11).toFixed(1)}px`;
    b.style.opacity = String(0.55 + w * 0.45);
    if (color && w > 0.35) b.style.color = color;
    box.append(b);
  }
  return box;
}

function noteList(notes, max) {
  return C.el('ul', {class: 'topic-notes'}, ...(notes || []).slice(0, max).map(n => C.el('li', {},
    C.el('button', {class: 'link', type: 'button', title: C.date(n.created), text: (n.kind === 'artifact' ? '◆ ' : '') + n.title,
      onclick: () => C.openNote(n.id)}))));
}

function topicCard(t) {
  const color = topicColor(t.id);
  const ent = (t.entities || []).length && T.zoom > 1 ? C.el('div', {class: 'ents'},
    ...t.entities.slice(0, T.zoom === 3 ? 12 : 6).map(e => C.el('button', {class: 'ent', type: 'button', title: `Search "${e}"`,
      text: e, onclick: () => C.search(e)}))) : null;
  const card = C.el('article', {class: 'topic-card'},
    C.el('header', {}, C.el('h3', {text: t.label}), C.el('span', {class: 'tag plain', text: plural(t.count, 'note')})),
    cloud(t.words.slice(0, WORDS_ZOOM[T.zoom]), color), ent,
    noteList(t.notes, T.zoom === 1 ? 3 : T.zoom === 2 ? 4 : 6),
    C.el('footer', {}, C.el('button', {class: 'quiet', type: 'button', text: `See all (${t.count})`, onclick: () => { T.detail = t.id; drawTopics(); }}),
      C.el('button', {class: 'quiet', type: 'button', text: 'View in graph', onclick: () => C.show('graph')})));
  card.style.setProperty('--topic', color);
  return card;
}

function topicDetail(t) {
  const color = topicColor(t.id);
  const card = C.el('div', {class: 'topic-card wide'},
    C.el('header', {}, C.el('h3', {text: t.label}), C.el('span', {class: 'tag plain', text: plural(t.count, 'note')})),
    cloud(t.words.slice(0, WORDS_ZOOM[3] + 8), color, true), noteList(t.notes, 500));
  card.style.setProperty('--topic', color);
  return C.el('div', {}, C.el('button', {class: 'quiet', type: 'button', text: '← All topics', onclick: () => { T.detail = null; drawTopics(); }}), card);
}

function wireTopics() {
  if (T.wired) return;
  T.wired = true;
  document.querySelectorAll('#topics-mode button').forEach(b => b.addEventListener('click', () => {
    T.mode = b.dataset.mode; T.detail = null;
    document.querySelectorAll('#topics-mode button').forEach(x => x.setAttribute('aria-checked', String(x === b)));
    drawTopics();
  }));
  const z = document.getElementById('topics-zoom');
  z.addEventListener('input', () => { T.zoom = Number(z.value) || 2; document.getElementById('topics-zoom-label').textContent = ZOOM_LABEL[T.zoom]; drawTopics(); });
}

export async function loadTopics(force = false) {
  wireTopics();
  const box = document.getElementById('topics-body');
  if (T.data && !force) { drawTopics(); return; }
  if (!T.data) box.replaceChildren(C.el('div', {class: 'loading', text: 'Computing topics from your notes…'}));
  const seq = ++T.seq;
  try {
    const d = await C.api('/api/topics');
    if (seq !== T.seq) return;
    T.data = d;
  } catch (e) { if (seq === T.seq && !T.data) box.replaceChildren(C.el('p', {class: 'ai-err', text: e.message})); return; }
  if (!(T.data.topics || []).some(t => t.id === T.detail)) T.detail = null;
  drawTopics();
  updatingNote(T.data, 'topics-info');
  clearTimeout(T.poll);
  if (T.data.updating) T.poll = setTimeout(() => { if (visible('v-topics')) loadTopics(true); }, UI.ui_poll_ms);
}

function drawTopics() {
  const d = T.data, box = document.getElementById('topics-body');
  if (!d) return;
  document.getElementById('topics-info').textContent = d.count
    ? `${plural((d.topics || []).length, 'topic')} from ${plural(d.count, 'note')} · grouped by word similarity (TF-IDF)` : '';
  if (!d.count && d.updating) {
    box.className = 'topics-body one';
    box.replaceChildren(C.el('div', {class: 'loading', text: 'Computing topics from your notes…'}));
    return;
  }
  if (!d.count) {
    box.className = 'topics-body one';
    box.replaceChildren(C.el('div', {class: 'empty'}, C.el('img', {class: 'glyph', src: 'niowl_logo.png', alt: ''}), C.el('h2', {text: 'No topics yet'}),
      C.el('p', {text: 'Topics form automatically from the notes saved on this PC.'})));
    return;
  }
  if (T.detail !== null) {
    const t = (d.topics || []).find(x => x.id === T.detail);
    if (t) { box.className = 'topics-body one'; box.replaceChildren(topicDetail(t)); return; }
  }
  if (T.mode === 'cloud') {
    box.className = 'topics-body one';
    box.replaceChildren(cloud((d.cloud || []).slice(0, CLOUD_ZOOM[T.zoom]), null, true),
      C.el('p', {class: 'muted small', text: 'Word size = how important the word is across all notes (TF-IDF). Zoom out for general words, zoom in for specific ones. Click a word to search.'}));
    return;
  }
  box.className = 'topics-body';
  box.replaceChildren(...(d.topics || []).map(topicCard));
}

// ---------------------------------------------------------------------------------------------- Graph
const G = {data: null, nodes: [], edges: [], map: new Map(), nb: new Map(), shown: new Set(KINDS.map(k => k[0])),
  k: 1, tx: 0, ty: 0, svg: null, world: null, alpha: 0, raf: 0, sel: null, wired: false, drag: null, fitted: false, seq: 0,
  poll: 0, sig: ''};
const svg = (tag, attrs = {}) => {
  const n = document.createElementNS(NS, tag);
  for (const [a, v] of Object.entries(attrs)) if (v !== null && v !== undefined) n.setAttribute(a, String(v));
  return n;
};

function wireGraph() {
  if (G.wired) return;
  G.wired = true;
  document.getElementById('graph-kinds').replaceChildren(...KINDS.map(([k, label]) => {
    const b = C.el('button', {class: 'chip', type: 'button', 'aria-pressed': 'true', 'data-kind': k}, C.el('span', {class: 'dot-k'}), label);
    b.firstChild.style.background = k === 'entity' ? ENTITY_COLOR : k === 'concept' ? CONCEPT_COLOR : k === 'note' ? 'var(--muted)' : 'var(--accent)';
    b.addEventListener('click', () => {
      if (G.shown.has(k)) G.shown.delete(k); else G.shown.add(k);
      b.setAttribute('aria-pressed', String(G.shown.has(k)));
      applyShown();
    });
    return b;
  }));
  document.getElementById('graph-out').addEventListener('click', () => zoomAt(1 / 1.3));
  document.getElementById('graph-in').addEventListener('click', () => zoomAt(1.3));
  document.getElementById('graph-fit').addEventListener('click', fit);
  let t = null;
  document.getElementById('graph-find').addEventListener('input', () => { clearTimeout(t); t = setTimeout(findHighlight, 200); });
}

export async function loadGraph(force = false) {
  wireGraph();
  const canvas = document.getElementById('graph-canvas');
  if (G.data && !force) { if (G.sel) select(G.sel); else summaryPanel(); if (!G.fitted) requestAnimationFrame(() => { G.fitted = fit(); }); return; }
  const keep = !!G.data && G.nodes.length > 0;
  if (!keep) canvas.replaceChildren(C.el('div', {class: 'loading', text: 'Building the graph…'}));
  const seq = ++G.seq;
  try {
    const d = await C.api('/api/graph');
    if (seq !== G.seq) return;
    const sig = JSON.stringify([(d.nodes || []).length, (d.edges || []).length, d.count,
      (d.nodes || []).filter(x => x.kind === 'concept').map(x => [x.id, x.status, x.label, x.class]),
      (d.edges || []).filter(x => x.kind === 'relation').map(x => [x.id, x.status])]);
    const same = keep && sig === G.sig && !!G.data;
    G.data = d; G.sig = sig;
    clearTimeout(G.poll);
    if (d.updating) G.poll = setTimeout(() => { if (visible('v-graph')) loadGraph(true); }, UI.ui_poll_ms);
    if (same) { updatingNote(d, 'graph-info'); return; }
  } catch (e) { if (seq === G.seq && !G.data) canvas.replaceChildren(C.el('p', {class: 'ai-err', text: e.message})); return; }
  if (!(G.data.nodes || []).length && G.data.updating) { canvas.replaceChildren(C.el('div', {class: 'loading', text: 'Building the graph…'})); return; }
  build(keep);
  updatingNote(G.data, 'graph-info');
}

function radius(s) {
  if (s.kind === 'topic') return 14 + Math.sqrt(s.weight || 1) * 4;
  if (s.kind === 'keyword') return 4 + (s.weight || 1) * 1.2;
  if (s.kind === 'entity') return 5 + Math.min(6, Math.sqrt(s.weight || 1) * 1.5);
  if (s.kind === 'concept') return 8 + Math.min(8, (s.weight || 1) * 1.5);
  return 5.5;
}

function build(keep) {
  const prev = G.sel?.id;
  const d = G.data, c = d.count || {}, tr = d.trimmed || {};
  document.getElementById('graph-info').textContent = (d.nodes || []).length
    ? `${plural(c.topic || 0, 'topic')} · ${plural(c.keyword || 0, 'keyword')} · ${plural(c.entity || 0, 'technical name')} · ${plural(c.note || 0, 'note')}`
      + (c.concept ? ` · ${plural(c.concept, 'concept')}` : '')
      + (tr.notes ? ` · ${plural(tr.notes, 'older note')} not drawn` : '') : 'No notes yet.';
  const topics = (d.nodes || []).filter(s => s.kind === 'topic');
  const nT = Math.max(1, topics.length), centre = new Map();
  topics.forEach((t, i) => {
    const a = (i / nT) * Math.PI * 2;
    centre.set(t.topic, {x: Math.cos(a) * 360 * Math.sqrt(nT / 4 + .5), y: Math.sin(a) * 280 * Math.sqrt(nT / 4 + .5)});
  });
  let seed = 1;
  const rnd = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647 - 0.5; };
  G.nodes = (d.nodes || []).map(s => {
    const p = centre.get(s.topic) || {x: 0, y: 0};
    const r = s.kind === 'topic' ? 0 : s.kind === 'keyword' ? 70 : 130;
    const old = keep && G.map.get(s.id);
    if (old) return {...s, x: old.x, y: old.y, vx: 0, vy: 0, r: radius(s)};
    return {...s, x: p.x + rnd() * r * 2, y: p.y + rnd() * r * 2, vx: 0, vy: 0, r: radius(s)};
  });
  G.map = new Map(G.nodes.map(s => [s.id, s]));
  G.edges = (d.edges || []).filter(e => G.map.has(e.a) && G.map.has(e.b)).map(e => ({...e, A: G.map.get(e.a), B: G.map.get(e.b)}));
  G.nb = new Map(G.nodes.map(s => [s.id, new Set()]));
  for (const e of G.edges) { G.nb.get(e.a).add(e.b); G.nb.get(e.b).add(e.a); }
  draw();
  G.fitted = keep;
  if (!keep) requestAnimationFrame(() => { G.fitted = fit(); });
  G.alpha = 1;
  cancelAnimationFrame(G.raf);
  G.raf = requestAnimationFrame(step);
  const wanted = G.want && G.map.get(G.want);
  G.want = null;                                         // one attempt: never steals a later selection
  G.sel = wanted || G.map.get(prev) || null;
  if (wanted) showKind(wanted.kind);
  if (G.sel) select(G.sel); else summaryPanel();
}

function step() {
  const n = G.nodes.length;
  for (let it = 0; it < 3 && G.alpha > 0.02; it++) {
    const a = G.alpha;
    for (let i = 0; i < n; i++) {
      const p = G.nodes[i];
      for (let j = i + 1; j < n; j++) {
        const q = G.nodes[j];
        let dx = p.x - q.x, dy = p.y - q.y, d2 = dx * dx + dy * dy;
        if (d2 > 360000) continue;
        if (d2 < 1) { dx = (i % 3) - 1 || 0.5; dy = (j % 3) - 1 || 0.5; d2 = 1; }
        const f = (p.kind === 'topic' && q.kind === 'topic' ? 9000 : p.kind === 'topic' || q.kind === 'topic' ? 3200 : 1300) * a / d2;
        const d = Math.sqrt(d2), fx = dx / d * f, fy = dy / d * f;
        p.vx += fx; p.vy += fy; q.vx -= fx; q.vy -= fy;
      }
    }
    for (const e of G.edges) {
      const dx = e.B.x - e.A.x, dy = e.B.y - e.A.y, d = Math.sqrt(dx * dx + dy * dy) || 1;
      const f = (d - (LENGTH[e.kind] || 100)) * 0.02 * a * (e.kind === 'similar' ? 0.5 : 1);
      const fx = dx / d * f, fy = dy / d * f;
      e.A.vx += fx; e.A.vy += fy; e.B.vx -= fx; e.B.vy -= fy;
    }
    for (const p of G.nodes) {
      if (p === G.drag?.node) { p.vx = p.vy = 0; continue; }
      p.vx -= p.x * 0.003 * a; p.vy -= p.y * 0.003 * a;
      p.vx *= 0.82; p.vy *= 0.82;
      p.x += Math.max(-30, Math.min(30, p.vx)); p.y += Math.max(-30, Math.min(30, p.vy));
    }
    G.alpha *= 0.985;
  }
  place();
  if (G.alpha > 0.02) G.raf = requestAnimationFrame(step);
  else if (!G.fitted) G.fitted = fit();
}

function heat(a = 0.3) {
  const still = G.alpha <= 0.02;
  G.alpha = Math.max(G.alpha, a);
  if (still) { cancelAnimationFrame(G.raf); G.raf = requestAnimationFrame(step); }
}

function draw() {
  const canvas = document.getElementById('graph-canvas');
  G.svg = svg('svg', {role: 'application', 'aria-label': 'NiOwl knowledge graph. Tab moves between topics, notes and concepts; Enter or Space shows details.'});
  G.world = svg('g');
  const gE = svg('g'), gN = svg('g');
  for (const e of G.edges) {
    e.el = svg('line', {class: 'edge ' + e.kind + (e.status === 'proposed' ? ' proposed' : '')});
    if (e.kind === 'relation') { const t = svg('title'); t.textContent = `${e.A.label} —${relName(e.relation)}→ ${e.B.label}`
      + (e.status === 'proposed' ? ' (proposed)' : ''); e.el.append(t); }
    gE.append(e.el);
  }
  for (const s of G.nodes) {
    const focus = s.kind === 'note' || s.kind === 'topic' || s.kind === 'concept';
    const g = svg('g', {class: 'node ' + s.kind + (s.status === 'proposed' ? ' proposed' : ''), tabindex: focus ? '0' : null,
      role: focus ? 'button' : null,
      'aria-label': focus ? `${{topic: 'Topic', note: 'Note', concept: 'Concept'}[s.kind]}: ${s.label}` : null});
    const shape = s.kind === 'entity'
      ? svg('rect', {x: -s.r, y: -s.r, width: s.r * 2, height: s.r * 2, rx: 2, transform: 'rotate(45)'})
      : s.kind === 'concept' ? svg('rect', {x: -s.r * 1.3, y: -s.r * 0.8, width: s.r * 2.6, height: s.r * 1.6, rx: 4})
      : svg('circle', {r: s.r});
    shape.style.fill = s.kind === 'entity' ? ENTITY_COLOR : s.kind === 'concept' ? CONCEPT_COLOR : topicColor(s.topic);
    if (s.kind === 'keyword') shape.style.fillOpacity = '0.75';
    if (s.kind === 'note') shape.style.fillOpacity = '0.9';
    const label = svg('text', {x: s.r + 4, y: 4});
    label.textContent = s.kind === 'note' && s.label.length > 48 ? s.label.slice(0, 46) + '…' : s.label;
    if (s.kind === 'topic') { label.setAttribute('x', '0'); label.setAttribute('y', String(s.r + 16)); label.setAttribute('text-anchor', 'middle'); }
    const title = svg('title');
    title.textContent = s.label;
    g.append(shape, label, title);
    g.addEventListener('pointerenter', () => highlight(s));
    g.addEventListener('pointerleave', () => highlight(G.sel));
    g.addEventListener('pointerdown', ev => startDrag(ev, s));
    g.addEventListener('click', ev => { ev.stopPropagation(); if (!G.drag?.moved) select(s); });
    g.addEventListener('keydown', ev => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); select(s); } });
    s.el = g;
    gN.append(g);
  }
  G.world.append(gE, gN);
  G.svg.append(G.world);
  canvas.replaceChildren(G.svg, C.el('div', {class: 'graph-hint', text: 'Drag to pan · wheel to zoom (zoom in for note titles) · click a node for details'}));
  wirePan(canvas);
  applyShown();
  transform();
}

function place() {
  for (const s of G.nodes) s.el.setAttribute('transform', `translate(${s.x.toFixed(1)},${s.y.toFixed(1)})`);
  for (const e of G.edges) {
    e.el.setAttribute('x1', e.A.x.toFixed(1)); e.el.setAttribute('y1', e.A.y.toFixed(1));
    e.el.setAttribute('x2', e.B.x.toFixed(1)); e.el.setAttribute('y2', e.B.y.toFixed(1));
  }
}

function transform() {
  if (!G.world) return;
  G.world.setAttribute('transform', `translate(${G.tx.toFixed(1)},${G.ty.toFixed(1)}) scale(${G.k.toFixed(3)})`);
  const canvas = document.getElementById('graph-canvas');
  canvas.classList.toggle('far', G.k < ZOOM_NOTE_LABELS);
  canvas.classList.toggle('very-far', G.k < ZOOM_KEYWORD_LABELS);
}

function fit() {
  const vis = G.nodes.filter(s => G.shown.has(s.kind));
  if (!vis.length || !G.svg) return false;
  const xs = vis.map(s => s.x), ys = vis.map(s => s.y);
  const [x0, x1, y0, y1] = [Math.min(...xs) - 60, Math.max(...xs) + 60, Math.min(...ys) - 50, Math.max(...ys) + 50];
  const box = G.svg.getBoundingClientRect();
  if (!box.width) return false;
  G.k = Math.max(0.15, Math.min(2.2, Math.min(box.width / (x1 - x0), box.height / (y1 - y0))));
  G.tx = box.width / 2 - (x0 + x1) / 2 * G.k;
  G.ty = box.height / 2 - (y0 + y1) / 2 * G.k;
  transform();
  return true;
}

function zoomAt(f, cx, cy) {
  const box = G.svg?.getBoundingClientRect();
  if (!box) return;
  cx = cx ?? box.width / 2; cy = cy ?? box.height / 2;
  const k2 = Math.max(0.12, Math.min(5, G.k * f));
  G.tx = cx - (cx - G.tx) * (k2 / G.k);
  G.ty = cy - (cy - G.ty) * (k2 / G.k);
  G.k = k2;
  transform();
}

function wirePan(canvas) {
  canvas.onwheel = ev => {
    ev.preventDefault();
    const box = G.svg.getBoundingClientRect();
    zoomAt(Math.exp(-ev.deltaY * 0.0015), ev.clientX - box.left, ev.clientY - box.top);
  };
  canvas.onpointerdown = ev => {
    if (ev.target.closest('.node') || ev.button !== 0) return;
    const st = {x: ev.clientX, y: ev.clientY, tx: G.tx, ty: G.ty, moved: false};
    canvas.setPointerCapture(ev.pointerId);
    canvas.classList.add('panning');
    canvas.onpointermove = e => {
      if (Math.abs(e.clientX - st.x) + Math.abs(e.clientY - st.y) > 3) st.moved = true;
      G.tx = st.tx + e.clientX - st.x; G.ty = st.ty + e.clientY - st.y;
      transform();
    };
    canvas.onpointerup = () => {
      canvas.onpointermove = canvas.onpointerup = canvas.onpointercancel = null;
      canvas.classList.remove('panning');
      if (!st.moved) { G.sel = null; highlight(null); summaryPanel(); }
    };
    canvas.onpointercancel = () => { canvas.onpointermove = canvas.onpointerup = canvas.onpointercancel = null; canvas.classList.remove('panning'); };
  };
}

function startDrag(ev, s) {
  ev.stopPropagation();
  if (ev.button !== 0) return;
  const canvas = document.getElementById('graph-canvas');
  const st = {x: ev.clientX, y: ev.clientY, sx: s.x, sy: s.y};
  G.drag = {node: s, moved: false};
  canvas.setPointerCapture(ev.pointerId);
  canvas.onpointermove = e => {
    const px = e.clientX - st.x, py = e.clientY - st.y;
    if (!G.drag.moved && Math.abs(px) + Math.abs(py) <= 4) return;
    G.drag.moved = true;
    s.x = st.sx + px / G.k; s.y = st.sy + py / G.k;
    place(); heat(0.15);
  };
  const done = cancel => {
    canvas.onpointermove = canvas.onpointerup = canvas.onpointercancel = null;
    const moved = G.drag?.moved;
    setTimeout(() => { G.drag = null; }, 0);
    if (!moved && !cancel) select(s);
  };
  canvas.onpointerup = () => done(false);
  canvas.onpointercancel = () => done(true);
}

function applyShown() {
  for (const s of G.nodes) s.el.style.display = G.shown.has(s.kind) ? '' : 'none';
  for (const e of G.edges) e.el.style.display = G.shown.has(e.A.kind) && G.shown.has(e.B.kind) ? '' : 'none';
}

function highlight(s) {
  const nb = s ? G.nb.get(s.id) || new Set() : null;
  for (const x of G.nodes) {
    x.el.classList.toggle('dim', !!s && x !== s && !nb.has(x.id));
    x.el.classList.toggle('near', !!s && nb.has(x.id));
    x.el.classList.toggle('sel', x === G.sel);
  }
  for (const e of G.edges) e.el.classList.toggle('active', !!s && (e.A === s || e.B === s));
}

function findHighlight() {
  const q = document.getElementById('graph-find').value.trim().toLowerCase();
  if (!q) { highlight(G.sel); return; }
  const hit = G.nodes.filter(s => s.label.toLowerCase().includes(q));
  for (const x of G.nodes) { x.el.classList.toggle('dim', !hit.includes(x)); x.el.classList.toggle('near', hit.includes(x)); }
  if (hit.length === 1) select(hit[0]);
}

const noteItem = s => C.el('li', {}, C.el('button', {class: 'link', type: 'button', title: C.date(s.created), text: s.label, onclick: () => C.openNote(s.note)}));

function summaryPanel() {
  document.getElementById('graph-panel').replaceChildren(C.el('div', {class: 'kicker', text: 'Summary'}), C.el('h3', {text: 'Your knowledge map'}),
    C.el('p', {class: 'muted small', text: 'Large topics sit in the middle of their cluster; color = topic. Keywords connect notes about the same thing, technical names (tables, files, functions) connect across topics, dashed lines = very similar notes. Purple boxes are ontology concepts (dashed = still proposed), linked by their relations and to the notes that are their evidence.'}),
    C.el('ul', {class: 'legend'}, ...KINDS.map(([k, label]) => C.el('li', {class: 'lg-' + k}, C.el('span', {class: 'lg-mark'}), label))));
}

function select(s) {
  G.sel = s;
  highlight(s);
  const nb = [...(G.nb.get(s.id) || [])].map(id => G.map.get(id)).filter(Boolean);
  const notes = nb.filter(x => x.kind === 'note').sort((a, b) => (b.created || 0) - (a.created || 0));
  const kindLabel = {topic: 'Topic', keyword: 'Keyword', entity: 'Technical name', note: 'Note', concept: 'Concept'}[s.kind];
  const out = [C.el('div', {class: 'kicker', text: kindLabel}), C.el('h3', {text: s.label})];
  if (s.kind === 'concept') {
    out.push(C.el('p', {class: 'muted small', text: `${relName(s.class)} · ${s.status}`}));
    if (s.definition) out.push(C.el('p', {class: 'small', text: s.definition}));
    const rels = G.edges.filter(e => e.kind === 'relation' && (e.A === s || e.B === s));
    if (rels.length) out.push(C.el('p', {class: 'muted small', text: 'Relations:'}), C.el('ul', {class: 'topic-notes'}, ...rels.map(e => {
      const other = e.A === s ? e.B : e.A;
      return C.el('li', {class: 'graph-rel'}, e.A === s ? '' : '← ', C.el('span', {class: 'muted', text: relName(e.relation) + (e.status === 'proposed' ? ' (proposed) ' : ' ')}),
        e.A === s ? '→ ' : '', C.el('button', {class: 'link', type: 'button', text: other.label, onclick: () => select(other)}));
    })));
    if (notes.length) out.push(C.el('p', {class: 'muted small', text: `Evidence (${plural(notes.length, 'note')}):`}), C.el('ul', {class: 'topic-notes'}, ...notes.map(noteItem)));
    out.push(C.el('div', {class: 'row'}, C.el('button', {class: 'quiet', type: 'button', text: 'Open in the Ontology tab', onclick: () => C.show('onto')}),
      C.el('button', {class: 'quiet', type: 'button', text: `Search "${s.label}"`, onclick: () => C.search(s.label)})));
  } else if (s.kind === 'note') {
    out.push(C.el('p', {class: 'muted small', text: C.date(s.created)}),
      C.el('div', {class: 'row'}, C.el('button', {class: 'primary', type: 'button', text: 'Read note', onclick: () => C.openNote(s.note)})));
    const linked = nb.filter(x => x.kind !== 'note');
    if (linked.length) out.push(C.el('p', {class: 'muted small', text: 'Connected to:'}),
      C.el('div', {class: 'chips'}, ...linked.map(x => C.el('button', {class: 'chip', type: 'button', text: x.label, onclick: () => select(x)}))));
    if (notes.length) out.push(C.el('p', {class: 'muted small', text: 'Very similar notes:'}), C.el('ul', {class: 'topic-notes'}, ...notes.map(noteItem)));
  } else {
    if (s.kind === 'topic') {
      out.push(C.el('p', {class: 'muted small', text: plural(s.weight, 'note')}),
        C.el('div', {class: 'chips'}, ...nb.filter(x => x.kind === 'keyword').map(x => C.el('button', {class: 'chip', type: 'button', text: x.label, onclick: () => C.search(x.label)}))));
    } else {
      out.push(C.el('div', {class: 'row'}, C.el('button', {class: 'quiet', type: 'button', text: `Search "${s.label}"`, onclick: () => C.search(s.label)})));
    }
    out.push(C.el('p', {class: 'muted small', text: `${plural(notes.length, 'related note')}:`}), C.el('ul', {class: 'topic-notes'}, ...notes.slice(0, 40).map(noteItem)));
  }
  document.getElementById('graph-panel').replaceChildren(...out);
}

export function resetViews() { T.data = null; G.data = null; }

// Show the Graph with one node selected (e.g. a concept from the Ontology tab): selected once the graph is built.
export function focusNode(id) {
  if (G.data && G.map.has(id)) { G.want = null; showKind(G.map.get(id).kind); select(G.map.get(id)); return; }
  G.want = id;
  G.data = null;                                         // cached graph without this node: load a fresh one
}

// Show one node kind (chip state included).
function showKind(k) {
  G.shown.add(k);
  document.querySelector(`#graph-kinds [data-kind="${k}"]`)?.setAttribute('aria-pressed', 'true');
  applyShown();
}
