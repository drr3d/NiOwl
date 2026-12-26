// NiOwl local page: talks only to the NiOwl page server on this PC. The key comes from the address fragment (#k=...)
// and is sent as a header; a fragment never reaches the server or a query string. It stays in the address on purpose:
// the key is fixed per user (ui.json), so a reload or a bookmark of this address keeps working, also after the page
// server stopped and was started again.
import {initViews, loadTopics, loadGraph, resetViews, topicColor, focusNode} from './views.js';
import {initSettings, fillParams, paramValues, paramInput, UI, setUi} from './settings.js';
import {initOnto, loadOnto, stopOnto} from './onto.js';
import {createMermaidBlock, rerenderAllMermaid} from './mermaid_view.js';
const $ = id => document.getElementById(id);
const KEY = new URLSearchParams(location.hash.slice(1)).get('k') || '';
const OPEN = '\u0002', CLOSE = '\u0003';
const S = {kind: '', project: '', sort: '', q: '', hits: [], words: [], current: '', more: false, status: null, seq: 0,
  since: '', until: '', remote: [], remoteNote: '', view: 'search', focus: -1, rev: '', concepts: [], also: [],
  conceptsOpen: true, listScroll: null};
const isNarrow = () => typeof matchMedia === 'function' && matchMedia('(max-width: 860px)').matches;

function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'text') n.textContent = v;
    else if (k === 'class') n.className = v;
    else if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? '' : String(v));
  }
  for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false) n.append(c instanceof Node ? c : String(c));
  return n;
}
let toastTimer;
function toast(msg, err = false) {
  const t = $('toast'); t.textContent = msg; t.className = 'show' + (err ? ' err' : '');
  const top = [...document.querySelectorAll('dialog[open]')].pop();     // a modal is in the top layer: show it there
  if (t.parentElement !== (top || document.body)) (top || document.body).append(t);
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.className = ''; }, err ? 7000 : 3000);
}
async function api(path, body) {
  const opts = {headers: {'X-NiOwl-Key': KEY}, cache: 'no-store'};
  if (body !== undefined) { opts.method = 'POST'; opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
  const r = await fetch(path, opts);
  let data = {};
  try { data = await r.json(); } catch { /* not JSON */ }
  if (!r.ok) { const e = new Error(data.error || `Request failed (HTTP ${r.status}).`); e.field = data.field || ''; throw e; }
  return data;
}
const date = t => t ? new Date(t * 1000).toLocaleDateString(undefined, {year: 'numeric', month: 'short', day: 'numeric'}) : '';
const kindTag = k => el('span', {class: 'tag', text: k === 'artifact' ? 'artifact' : 'note'});

// ---- text with highlights (DOM only, never innerHTML)
function marked(text, words) {
  const frag = document.createDocumentFragment();
  const s = String(text || '');
  if (s.includes(OPEN)) {
    let rest = s;
    while (rest) {
      const i = rest.indexOf(OPEN);
      if (i < 0) { frag.append(rest); break; }
      frag.append(rest.slice(0, i));
      const j = rest.indexOf(CLOSE, i + 1);
      frag.append(el('mark', {text: rest.slice(i + 1, j < 0 ? undefined : j)}));
      rest = j < 0 ? '' : rest.slice(j + 1);
    }
    return frag;
  }
  const ws = (words || []).filter(w => w.length > 1).map(w => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  if (!ws.length) { frag.append(s); return frag; }
  const re = new RegExp(`(${ws.join('|')})`, 'gi');
  s.split(re).forEach((part, k) => frag.append(k % 2 ? el('mark', {text: part}) : part));
  return frag;
}

// ---- small markdown (headings, lists, blockquotes, fenced code, bold, italic, inline code); DOM only
function findInlineClose(s, from, delim) {
  let i = from;
  while (i < s.length) {
    if (s[i] === '`') {
      let n = 1;
      while (s[i + n] === '`') n++;
      const tick = '`'.repeat(n);
      let k = s.indexOf(tick, i + n);
      while (k >= 0 && (s[k - 1] === '`' || s[k + n] === '`')) k = s.indexOf(tick, k + 1);
      if (k >= 0) { i = k + n; continue; }
      i += n; continue;
    }
    if (delim === '*' && s[i] === '*' && s[i + 1] === '*' && i + 2 < s.length && !/\s/.test(s[i + 2])) {
      const end = findInlineClose(s, i + 2, '**');
      if (end >= 0) { i = end + 2; continue; }
    }
    if (s.startsWith(delim, i) && i > from && !/\s/.test(s[i - 1])) {
      if (delim === '**' && s[i + 2] === '*') { i++; continue; }
      if (delim === '*' && s[i + 1] === '*') { i += 2; continue; }
      return i;
    }
    i++;
  }
  return -1;
}
function renderInline(text, leaf) {
  const frag = document.createDocumentFragment();
  const s = String(text || '');
  let i = 0, buf = '';
  const flush = () => { if (buf) { frag.append(leaf(buf)); buf = ''; } };
  while (i < s.length) {
    if (s[i] === '`') {
      let n = 1;
      while (s[i + n] === '`') n++;
      const tick = '`'.repeat(n);
      let k = s.indexOf(tick, i + n);
      while (k >= 0 && (s[k - 1] === '`' || s[k + n] === '`')) k = s.indexOf(tick, k + 1);
      if (k > i + n) {
        flush();
        let raw = s.slice(i + n, k);
        if (n > 1 && raw.length >= 2 && raw.startsWith(' ') && raw.endsWith(' ') && raw.trim()) raw = raw.slice(1, -1);
        frag.append(el('code', {text: raw}));
        i = k + n; continue;
      }
      buf += tick; i += n; continue;
    }
    if (s[i] === '*' && s[i + 1] === '*' && i + 2 < s.length && !/\s/.test(s[i + 2])) {
      const k = findInlineClose(s, i + 2, '**');
      if (k > i + 2) {
        flush();
        frag.append(el('b', {}, renderInline(s.slice(i + 2, k), leaf)));
        i = k + 2; continue;
      }
    }
    if (s[i] === '*' && s[i + 1] !== '*' && i + 1 < s.length && !/\s/.test(s[i + 1])) {
      const k = findInlineClose(s, i + 1, '*');
      if (k > i + 1) {
        flush();
        frag.append(el('em', {}, renderInline(s.slice(i + 1, k), leaf)));
        i = k + 1; continue;
      }
    }
    buf += s[i++];
  }
  flush();
  return frag;
}
function stripCodeIndent(lines, indent) {
  if (!indent) return lines.join('\n');
  const re = new RegExp(`^[ \\t]{1,${indent.length}}`);
  return lines.map(l => (l.startsWith(indent) ? l.slice(indent.length) : l.replace(re, ''))).join('\n');
}
function renderBlocks(text, inlineFn, hShift, hMax) {
  const root = document.createDocumentFragment();
  const lines = String(text || '').replace(/\r/g, '').split('\n');
  let lists = [], code = null, para = [], paraTarget = root, quote = [];
  const flushPara = () => {
    if (para.length) { paraTarget.append(el('p', {}, inlineFn(para.join(' ')))); para = []; }
    paraTarget = root;
  };
  const flushQuote = () => {
    if (quote.length) {
      root.append(el('blockquote', {}, renderBlocks(quote.join('\n'), inlineFn, hShift, hMax)));
      quote = [];
    }
  };
  const flushCode = () => {
    if (code !== null) {
      const raw = stripCodeIndent(code.lines, code.indent);
      if (code.lang === 'mermaid' && raw.trim()) {
        code.target.append(createMermaidBlock(raw, {el, copy}));
      } else {
        code.target.append(el('pre', {}, el('code', {text: raw})));
      }
      code = null;
    }
  };
  const popTo = indentLen => {
    while (lists.length && lists[lists.length - 1].indent >= indentLen) lists.pop();
  };
  for (const line of lines) {
    if (code !== null) {
      const close = line.match(/^[ \t]*(`{3,})[ \t]*$/);
      if (close && close[1].length >= code.ticks) flushCode();
      else code.lines.push(line);
      continue;
    }
    const fence = line.match(/^([ \t]*)(`{3,})([^`]*)$/);
    if (fence) {
      flushPara(); flushQuote();
      let target = root;
      if (fence[1].length && lists.length) {
        popTo(fence[1].length);
        if (lists.length && lists[lists.length - 1].el.lastElementChild) target = lists[lists.length - 1].el.lastElementChild;
      } else {
        lists = [];
      }
      const lang = String(fence[3] || '').trim().split(/\s+/)[0].toLowerCase();
      code = {lines: [], indent: fence[1], ticks: fence[2].length, lang, target};
      continue;
    }
    const bq = line.match(/^\s*>\s?(.*)$/);
    if (bq) { flushPara(); lists = []; quote.push(bq[1]); continue; }
    flushQuote();
    const h = line.match(/^(#{1,4})\s+(.*)$/);
    if (h) { flushPara(); lists = []; root.append(el('h' + Math.min(hMax, h[1].length + hShift), {}, inlineFn(h[2]))); continue; }
    const ul = line.match(/^([ \t]*)[-*]\s+(.*)$/);
    const ol = ul ? null : line.match(/^([ \t]*)(\d+)[.)]\s+(.*)$/);
    if (ul || ol) {
      flushPara();
      const tag = ul ? 'ul' : 'ol';
      const indentLen = (ul ? ul[1] : ol[1]).length;
      const body = ul ? ul[2] : ol[3];
      const startNum = ol ? Number(ol[2]) : 1;
      while (lists.length && lists[lists.length - 1].indent > indentLen) lists.pop();
      if (lists.length && lists[lists.length - 1].indent === indentLen && lists[lists.length - 1].tag !== tag) lists.pop();
      if (!lists.length || lists[lists.length - 1].indent < indentLen) {
        const nl = el(tag, tag === 'ol' && startNum > 1 ? {start: startNum} : {});
        const parent = (lists.length && lists[lists.length - 1].el.lastElementChild) || root;
        parent.append(nl);
        lists.push({el: nl, tag, indent: indentLen});
      }
      lists[lists.length - 1].el.append(el('li', {}, inlineFn(body)));
      continue;
    }
    if (!line.trim()) { flushPara(); lists = []; continue; }
    const lead = line.match(/^([ \t]+)/);
    if (lead && lists.length) {
      popTo(lead[1].length);
      const li = lists.length && lists[lists.length - 1].el.lastElementChild;
      if (li) {
        if (para.length && paraTarget !== li) flushPara();
        paraTarget = li; para.push(line.trim());
        continue;
      }
    }
    if (para.length && paraTarget !== root) flushPara();
    lists = []; paraTarget = root; para.push(line.trim());
  }
  flushCode();
  flushQuote();
  flushPara();
  return root;
}
function inline(text, words) { return renderInline(text, s => marked(s, words)); }
function markdown(text, words) { return renderBlocks(text, s => inline(s, words), 1, 4); }

// ---- views
const main = () => $('main');
function goHome() {
  S.q = ''; $('q').value = ''; S.listScroll = null; closeReader(false); aiClose(); $('ai-run').hidden = true;
  main().classList.add('home'); loadRecent();
}
function goResults() { main().classList.remove('home'); }

async function loadStatus() {
  try {
    const s = await api('/api/status');
    S.status = s;
    setUi(s.ui);
    const p = $('nirina'), st = s.nirina.state || (s.nirina.paired ? 'online' : 'unpaired');
    const wait = s.waiting ? ` · ${s.waiting} waiting` : '';
    p.textContent = st === 'online' ? 'NIRINA: online' : st === 'offline' ? `NIRINA: offline${wait}` : 'NIRINA: not connected';
    p.className = 'pill' + (st === 'online' ? ' on' : st === 'offline' ? ' off' : '');
    p.title = st === 'online' ? 'NIRINA is running; new notes are copied to it.'
      : st === 'offline' ? 'Paired with NIRINA, but NIRINA is not running. Notes stay on this PC and are copied when it runs again.'
        : 'Notes stay on this PC. With NIRINA on this PC, ask your agent to run niowl_status to connect.';
    $('sync').hidden = st === 'unpaired';
    $('sync').disabled = st !== 'online';
    $('sync').title = st === 'online' ? 'Copy waiting notes to NIRINA now' : 'NIRINA is not running';
    $('summary').textContent = `${s.total} note${s.total === 1 ? '' : 's'} on this PC` +
      (s.artifacts ? ` · ${s.artifacts} artifact${s.artifacts === 1 ? '' : 's'}` : '') +
      (st === 'online' ? ' · copied to NIRINA' : st === 'offline' && s.waiting ? ` · ${s.waiting} waiting for NIRINA` : '');
    const sel = $('project'), cur = sel.value;
    sel.replaceChildren(el('option', {value: '', text: 'All projects'}), ...s.projects.map(x => el('option', {value: x, text: x})));
    sel.value = s.projects.includes(cur) ? cur : '';
  } catch (e) { fail(e); }
}
async function loadRecent() {
  try {
    const r = await api('/api/search?q=&sort=newest&limit=6');
    $('recent').replaceChildren(...r.hits.map(h => el('button', {class: 'chip quiet', type: 'button', title: h.title,
      text: (h.kind === 'artifact' ? '◆ ' : '') + h.title, onclick: () => { goResults(); search().then(() => openItem(h.id)); }})));
  } catch (e) { fail(e); }
}
function fail(e) {
  if (/key/i.test(e.message)) {
    goResults();
    $('results').replaceChildren(el('div', {class: 'empty'}, el('img', {class: 'glyph', src: 'niowl_logo.png', alt: ''}),
      el('h2', {text: 'This address has no NiOwl key'}),
      el('p', {text: 'Your notes are safe on this PC. Open the full link (it ends with #k=...): ask your agent to open the NiOwl page, '
        + 'or run the NiOwl "ui" command. Bookmark that link to come back any time.'})));
  } else toast(e.message, true);
}

// ---- search
async function search(append = false, keepReader = false) {
  if (!append && !keepReader && isNarrow() && !$('reader').hidden) closeReader(false);
  const seq = ++S.seq;
  const PAGE = UI.ui_results_page;
  const params = new URLSearchParams({q: S.q, limit: String(append ? S.hits.length + PAGE : PAGE)});
  if (S.kind) params.set('kind', S.kind);
  if (S.project) params.set('project', S.project);
  if (S.sort) params.set('sort', S.sort);
  if (S.since) params.set('since', S.since);
  if (S.until) params.set('until', S.until);
  const t0 = performance.now();
  try {
    const r = await api('/api/search?' + params);
    if (seq !== S.seq) return;
    S.hits = r.hits; S.words = r.words; S.more = r.hits.length >= Number(params.get('limit'));
    S.remote = r.remote || []; S.remoteNote = r.remote_note || ''; S.focus = -1;
    S.concepts = r.concepts || []; S.also = r.also_searched || [];
    const total = r.hits.length + S.remote.length;
    $('count').textContent = `${total}${S.more ? '+' : ''} result${total === 1 ? '' : 's'} · ${Math.round(performance.now() - t0)} ms`;
    drawResults();
    $('ai-run').hidden = !S.q;
  } catch (e) { fail(e); }
}
const REMOTE_KIND = {saved: 'saved in NIRINA', kb: 'Knowledge Base', memory: 'bot memory'};
const CONCEPT_WHY = /^(evidence of an (approved|related) concept|other name: )/;
function why(list) {
  return (list || []).length ? el('div', {class: 'why'}, ...list.map(w => el('span',
    {class: 'badge' + (CONCEPT_WHY.test(w) ? ' concept' : ''), text: w}))) : null;
}
// "A -uses-> B" (the text agents read) drawn like the Ontology tab: A —uses→ B
function relationItem(r) {
  const m = /^(.+?) -(.+?)-> (.+)$/.exec(String(r));
  return m ? el('li', {}, el('span', {text: m[1]}), el('span', {class: 'onto-arrow', text: ` —${m[2]}→ `}), el('span', {text: m[3]}))
    : el('li', {text: String(r)});
}
// Approved ontology concepts named in the query (from NIRINA and / or this PC): what they are, their other names
// (searched too) and approved relations, above the hits. Collapsible; the choice is kept while the page is open.
function conceptPanel() {
  if (!S.concepts.length) return null;
  const n = S.concepts.length;
  const det = el('details', {class: 'concepts', open: S.conceptsOpen},
    el('summary', {}, el('span', {class: 'c-title', text: n === 1 ? 'Concept in this search' : `${n} concepts in this search`}),
      el('span', {class: 'muted small', text: 'approved in the ontology'})),
    ...S.concepts.map(c => el('article', {class: 'c-item'},
      el('div', {class: 'c-head'}, el('strong', {text: c.name}), el('span', {class: 'tag', text: c.class || 'concept'}),
        c.source === 'nirina' ? el('span', {class: 'tag ok', text: 'NIRINA'}) : el('span', {class: 'tag plain', text: 'this PC'}),
        c.id ? el('button', {class: 'link small', type: 'button', text: 'Show in graph',
          onclick: () => { focusNode('o:' + c.id); show('graph'); }}) : null),
      c.definition ? el('p', {class: 'c-def', text: c.definition}) : el('p', {class: 'muted small', text: 'No definition yet.'}),
      (c.also_called || []).length ? el('p', {class: 'muted small', text: 'Also called: ' + c.also_called.join(', ')}) : null,
      (c.data_map || []).length ? el('p', {class: 'muted small c-data-map', text: 'Data map (approved): ' + c.data_map.join('; ')}) : null,
      (c.relations || []).length ? el('ul', {class: 'c-rel', 'aria-label': `Relations of ${c.name}`},
        ...c.relations.map(relationItem)) : null)),
    S.also.length ? el('p', {class: 'muted small c-also', text: 'Also searched: ' + S.also.join(', ')}) : null);
  det.addEventListener('toggle', () => { S.conceptsOpen = det.open; });
  return det;
}
function drawResults() {
  const box = $('results');
  if (!S.hits.length && !S.remote.length) {
    box.replaceChildren(conceptPanel() || '', el('div', {class: 'empty'}, el('img', {class: 'glyph', src: 'niowl_logo.png', alt: ''}),
      el('h2', {text: S.q ? `No notes match "${S.q}"` : 'No notes yet'}),
      el('p', {text: S.q ? 'Try other words, fewer words, or another filter.' :
        'Save findings from your agent with "save this to NiOwl", or add one with New note.'})));
    return;
  }
  const paired = S.status && S.status.nirina.paired;
  box.replaceChildren(conceptPanel() || '', ...S.hits.map(h => el('button', {class: 'hit', type: 'button', 'aria-current': String(h.id === S.current),
      onclick: () => openItem(h.id)},
    el('h3', {}, marked(h.title, S.words)),
    el('div', {class: 'meta'}, kindTag(h.kind),
      h.project ? el('span', {class: 'tag plain', text: h.project}) : null, el('span', {text: date(h.created)}),
      h.sync === 'synced' ? el('span', {class: 'tag ok', text: 'in NIRINA'}) : null,
      (h.sync === 'pending' || h.sync === 'failed') && paired ? el('span', {class: 'tag wait', text: 'waiting to sync'}) : null),
    el('p', {class: 'snip'}, marked(h.snippet, S.words)), why(h.why))),
    S.more ? el('button', {class: 'quiet more', type: 'button', text: 'More results', onclick: () => search(true)}) : '',
    S.remote.length ? el('h4', {class: 'section', text: 'From NIRINA'}) : '',
    ...S.remote.map(h => el('button', {class: 'hit remote', type: 'button', 'aria-current': String(h.id === S.current),
        onclick: () => openItem(h.id)},
      el('h3', {}, marked(h.title, S.words)),
      el('div', {class: 'meta'}, el('span', {class: 'tag ok', text: REMOTE_KIND[h.kind] || 'NIRINA'}),
        h.date ? el('span', {text: h.date}) : null, h.origin === 'plugin' ? el('span', {class: 'tag plain', text: 'from a coding agent'}) : null),
      el('p', {class: 'snip'}, marked(h.snippet, S.words)), why(h.why))),
    S.remoteNote ? el('p', {class: 'muted small remote-note', text: S.remoteNote}) : '');   // never null: it would show as text
  focusHit(S.focus, false);
}
function hitButtons() { return [...$('results').querySelectorAll('button.hit')]; }
function focusHit(i, move = true) {
  const list = hitButtons();
  list.forEach((b, k) => b.classList.toggle('focus', k === i));
  if (move && list[i]) { list[i].focus(); list[i].scrollIntoView({block: 'nearest'}); }
}

// ---- reader
async function openItem(id, refresh = false) {
  const r = $('reader'), wasOpen = !r.hidden;
  if (!refresh && !wasOpen && isNarrow()) S.listScroll = window.scrollY;
  S.current = id;
  if (!refresh) drawResults();
  try {
    const n = await api('/api/item?id=' + encodeURIComponent(id));
    if (S.current !== id) return;
    const keep = refresh ? r.scrollTop : 0;
    r.hidden = false; document.querySelector('.layout').classList.add('reading');
    const links = (n.sources || []).map(s => /^https?:\/\//i.test(s) ? el('a', {href: s, target: '_blank', rel: 'noreferrer noopener', text: s}) : s);
    const chip = (t, cls) => el('button', {class: 'chip ' + cls, type: 'button', title: `Search "${t}"`, text: t, onclick: () => runSearch(t)});
    const chips = (n.keywords || []).length || (n.entities || []).length ? el('div', {class: 'chips reader-chips'},
      ...(n.keywords || []).filter(t => !(n.entities || []).includes(t)).map(t => chip(t, 'kw')),
      ...(n.entities || []).map(t => chip(t, 'ent'))) : null;
    const related = (n.related || []).length ? el('div', {class: 'related'}, el('h4', {text: 'Related notes'}),
      el('ul', {}, ...n.related.map(x => el('li', {}, el('button', {class: 'link', type: 'button', text: x.title, onclick: () => openItem(x.id)}),
        el('span', {class: 'muted small', text: ` ${Math.round(x.score * 100)}%`}))))) : null;
    r.replaceChildren(
      el('div', {class: 'reader-bar'},
        el('button', {class: 'quiet reader-back', type: 'button', text: '← Back to results', onclick: () => closeReader()})),
      el('button', {class: 'quiet close', type: 'button', 'aria-label': 'Close', text: '✕', onclick: () => closeReader()}),
      el('h1', {}, marked(n.title, S.words)),
      n.remote ? el('div', {class: 'meta'}, el('span', {class: 'tag ok', text: REMOTE_KIND[n.kind] || 'NIRINA'}),
        n.date ? el('span', {text: n.date}) : null, ...(n.meta || []).map(m => el('span', {text: m})))
        : el('div', {class: 'meta'}, kindTag(n.kind),
          n.project ? el('span', {class: 'tag plain', text: n.project}) : null, el('span', {text: date(n.created)}),
          n.client ? el('span', {text: 'from ' + n.client}) : null,
          el('span', {class: 'tag ' + (n.sync_state === 'synced' ? 'ok' : 'plain'), text: n.sync_state === 'synced' ? 'also in NIRINA' : 'on this PC'})),
      n.question ? el('p', {class: 'muted small', text: 'Question at the time: ' + n.question}) : null,
      n.updating && !n.remote ? el('p', {class: 'muted small updating', text: 'Keywords and related notes are updating…'}) : null,
      chips,
      (n.tags || []).length ? el('div', {class: 'meta'}, ...n.tags.map(t => el('span', {class: 'tag plain', text: '#' + t}))) : null,
      links.length ? el('p', {class: 'src'}, 'Sources: ', ...links.flatMap((x, i) => i ? ['; ', x] : [x])) : null,
      el('div', {class: 'actions'},
        n.url ? el('a', {class: 'primary', href: n.url, target: '_blank', rel: 'noreferrer noopener', text: 'Open artifact ↗'}) : null,
        el('button', {class: 'quiet', type: 'button', text: 'Copy text', onclick: () => copy(n.body)}),
        el('button', {class: 'quiet', type: 'button', text: 'Download .md', onclick: () => downloadMd(n)}),
        n.remote ? null : el('button', {class: 'quiet danger', type: 'button', text: 'Delete', onclick: () => askDelete(n)})),
      el('div', {class: 'doc'}, markdown(n.body, S.words)), related);
    r.scrollTop = keep;
    if (!refresh && isNarrow()) {
      const topH = (document.querySelector('.top') || {}).offsetHeight || 60;
      const y = r.getBoundingClientRect().top + window.scrollY - topH - 10;
      window.scrollTo({top: Math.max(0, y), behavior: 'auto'});
    }
    clearTimeout(S.itemPoll);              // topics are being recomputed: fill keywords + related when ready
    if (n.updating && !n.remote) S.itemPoll = setTimeout(() => { if (S.current === id && !r.hidden) openItem(id, true); }, UI.ui_poll_ms);
  } catch (e) { if (!refresh) fail(e); }
}
function mdFileName(title) {
  const base = String(title || 'note').normalize('NFKD').replace(/[^\w\s-]/g, '').trim().replace(/\s+/g, '-').slice(0, 60);
  return (base || 'note') + '.md';
}
function noteMarkdown(n) {
  const meta = [n.remote ? (REMOTE_KIND[n.kind] || 'NIRINA') : (n.kind === 'artifact' ? 'artifact' : 'note'),
    n.created ? 'saved ' + new Date(n.created * 1000).toISOString().slice(0, 10) : n.date || '', n.project || ''].filter(Boolean);
  const out = [`# ${n.title}`, '', `_${meta.join(' · ')}_`, ''];
  if ((n.tags || []).length) out.push('Tags: ' + n.tags.map(t => '#' + t).join(' '), '');
  if (n.url) out.push(`Artifact: ${n.url}`, '');
  out.push(String(n.body || '').trim(), '');
  if ((n.sources || []).length) out.push('## Sources', '', ...n.sources.map(s => '- ' + s), '');
  return out.join('\n');
}
function downloadMd(n) {
  const url = URL.createObjectURL(new Blob([noteMarkdown(n)], {type: 'text/markdown;charset=utf-8'}));
  const a = el('a', {href: url, download: mdFileName(n.title)});
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function closeReader(redraw = true) {
  const wasOpen = !$('reader').hidden;
  S.current = ''; $('reader').hidden = true; document.querySelector('.layout').classList.remove('reading');
  if (redraw) drawResults();
  if (wasOpen && redraw && isNarrow() && typeof S.listScroll === 'number') {
    const y = S.listScroll; S.listScroll = null;
    window.scrollTo({top: y, behavior: 'auto'});
  }
}
async function copy(text) {
  try { await navigator.clipboard.writeText(text); toast('Copied.'); } catch { toast('Copy is not available in this browser.', true); }
}
function askDelete(n) {
  const d = $('dlg-confirm');
  $('c-text').textContent = `"${n.title}" will be removed from NiOwl on this PC` + (n.sync_state === 'synced' ? ' and from NIRINA.' : '.');
  $('c-no').onclick = () => d.close();
  $('c-yes').onclick = async () => {
    d.close();
    try { await api('/api/delete', {id: n.id}); toast('Deleted.'); closeReader(); resetViews(); await loadStatus(); await search(); } catch (e) { fail(e); }
  };
  d.showModal();
}

// ---- new note
$('new').onclick = () => { $('new-form').reset(); $('n-project').value = S.project; $('dlg-new').showModal(); $('n-title').focus(); };
$('n-cancel').onclick = () => $('dlg-new').close();
$('new-form').addEventListener('submit', async ev => {
  ev.preventDefault();
  const body = {title: $('n-title').value, body: $('n-body').value, project: $('n-project').value,
    tags: $('n-tags').value.split(',').map(t => t.trim()).filter(Boolean)};
  $('n-save').disabled = true;
  try {
    const r = await api('/api/save', body);
    $('dlg-new').close();
    toast(r.redacted ? 'Saved (secret-looking values replaced).' : r.synced ? 'Saved and copied to NIRINA.' : 'Saved.');
    resetViews(); await loadStatus(); goResults(); await search(); openItem(r.id);
  } catch (e) { fail(e); } finally { $('n-save').disabled = false; }
});

// ---- controls
$('form').addEventListener('submit', ev => { ev.preventDefault(); S.q = $('q').value.trim(); goResults(); search(); });
let typing;
$('q').addEventListener('input', () => {
  clearTimeout(typing);
  typing = setTimeout(() => {
    S.q = $('q').value.trim();
    if (!S.q && main().classList.contains('home')) return;
    goResults(); search();
  }, 220);
});
document.querySelectorAll('.filters .seg button').forEach(b => b.addEventListener('click', () => {
  document.querySelectorAll('.filters .seg button').forEach(x => x.setAttribute('aria-checked', String(x === b)));
  S.kind = b.dataset.kind; search();
}));
$('project').onchange = e => { S.project = e.target.value; search(); };
$('since').onchange = e => { S.since = e.target.value; search(); };
$('until').onchange = e => { S.until = e.target.value; search(); };
$('results').addEventListener('keydown', e => {
  const list = hitButtons();
  if (!list.length) return;
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault();
    const cur = list.indexOf(document.activeElement);
    S.focus = Math.max(0, Math.min(list.length - 1, (cur < 0 ? S.focus : cur) + (e.key === 'ArrowDown' ? 1 : -1)));
    focusHit(S.focus);
  }
});
$('q').addEventListener('keydown', e => {
  if (e.key === 'ArrowDown' && hitButtons().length) { e.preventDefault(); S.focus = 0; focusHit(0); }
});
function runSearch(q) { show('search'); S.q = q; $('q').value = q; goResults(); search(); }
function show(view) {
  S.view = view;
  document.querySelectorAll('.views [role=tab]').forEach(b => b.setAttribute('aria-selected', String(b.dataset.view === view)));
  main().hidden = view !== 'search';
  $('v-topics').hidden = view !== 'topics';
  $('v-graph').hidden = view !== 'graph';
  $('v-onto').hidden = view !== 'onto';
  if (view !== 'onto') stopOnto();
  if (view === 'topics') loadTopics();
  if (view === 'graph') loadGraph();
  if (view === 'onto') loadOnto();
}
document.querySelectorAll('.views [role=tab]').forEach(b => b.addEventListener('click', () => show(b.dataset.view)));
initViews({el, api, toast, date, search: runSearch, show,
  openNote: id => { show('search'); goResults(); if (!S.hits.length) search().then(() => openItem(id)); else openItem(id); }});
void topicColor;
initSettings({el, api});
initOnto({el, api, toast, date, openNote: id => { show('search'); goResults(); if (!S.hits.length) search().then(() => openItem(id)); else openItem(id); },
  graphChanged: () => resetViews(), showInGraph: id => { focusNode('o:' + id); show('graph'); }});
$('sort').onchange = e => { S.sort = e.target.value; search(); };
$('home').onclick = () => { show('search'); goHome(); };
$('sync').onclick = async () => {
  try {
    const r = await api('/api/sync', {});
    toast(`Synced: ${r.pushed} copied, ${r.deleted} deletions${r.error ? ' · ' + r.error : ''}.`, !!r.error);
    await loadStatus(); if (!main().classList.contains('home')) await search(false, true);
  } catch (e) { fail(e); }
};
$('theme').onclick = () => {
  const d = document.documentElement;
  d.dataset.theme = d.dataset.theme === 'dark' ? 'light' : 'dark';
  rerenderAllMermaid();
};
document.addEventListener('keydown', e => {
  const typing = e.target.closest && e.target.closest('input, textarea, select, [contenteditable]');
  if (e.key === '/' && !typing && !e.ctrlKey && !e.metaKey && !e.altKey && !document.querySelector('dialog[open]')) { e.preventDefault(); $('q').focus(); }
  if (e.key === 'Escape' && !document.querySelector('dialog[open]')) { if (!$('reader').hidden) closeReader(); else if (!S.q) goHome(); }
});
// ---- AI summary (engines and settings live in the page server; keys never come back to this page)
const AI = {job: '', timer: 0, result: null, settings: null, profiles: [], active: '', presets: [], editing: '', formSnap: ''};
const ENGINE_LABEL = {claude_cli: 'Claude Code CLI', nirina: 'NIRINA assistant', api_key: 'Own API key'};

function citeText(text, sources) {
  const frag = document.createDocumentFragment();
  String(text).split(/(\[\d{1,2}\])/g).forEach(part => {
    const m = part.match(/^\[(\d{1,2})\]$/);
    const s = m && sources.find(x => x.n === Number(m[1]));
    if (!s) { frag.append(part); return; }
    frag.append(el('button', {class: 'cite', type: 'button', title: s.title || ('Source ' + s.n), text: `[${s.n}]`,
      onclick: () => openSource(s)}));
  });
  return frag;
}
function answerInline(text, sources) { return renderInline(text, s => citeText(s, sources)); }
function answerView(text, sources) { return renderBlocks(text, s => answerInline(s, sources), 2, 5); }
function openSource(s) {
  if (!s.id) return;
  goResults();
  openItem(s.id);                       // NIRINA sources open read-only in the reader too
}
function aiPanel(...kids) { const p = $('ai'); p.hidden = false; p.replaceChildren(...kids); }
function aiClose() {
  const id = AI.job; stopPoll(); AI.job = ''; AI.result = null; AI.busy = false; aiButton();
  if (id) api('/api/ai/cancel', {id}).catch(() => {});        // never leave a run going in the background
  $('ai').hidden = true; $('ai').replaceChildren();
}
function aiButton() { const b = $('ai-run'); b.disabled = !!AI.busy; b.setAttribute('aria-busy', String(!!AI.busy)); }
function stopPoll() { clearTimeout(AI.timer); AI.timer = 0; }

async function aiRun() {
  const q = S.q.trim();
  if (!q) { toast('Type a question or search words first.', true); return; }
  if (AI.busy) return;                                        // one run at a time from this page
  AI.busy = true; aiButton();
  aiPanel(el('div', {class: 'ai-head'}, el('strong', {text: '✦ AI summary'}), el('span', {class: 'muted', id: 'ai-stage', text: 'Starting…'}),
    el('button', {class: 'quiet', type: 'button', text: 'Cancel', onclick: () => aiCancel()})),
    el('div', {class: 'ai-wait', 'aria-hidden': 'true'}, el('span'), el('span'), el('span')));
  try {
    const r = await api('/api/ai/start', {question: q, kind: S.kind, project: S.project});
    AI.job = r.id; poll();
  } catch (e) { AI.busy = false; aiButton(); aiError(e.message); }
}
async function poll() {
  if (!AI.job) return;
  try {
    const j = await api('/api/ai/job?id=' + encodeURIComponent(AI.job));
    if (j.state === 'running') { const st = $('ai-stage'); if (st) st.textContent = j.stage || 'Working…'; AI.timer = setTimeout(poll, UI.ui_ai_poll_ms); return; }
    AI.job = ''; AI.busy = false; aiButton();
    if (j.state === 'done') aiShow(j.result);
    else if (j.state === 'cancelled') aiClose();
    else aiError(j.error || 'The summary failed.');
  } catch (e) { AI.job = ''; AI.busy = false; aiButton(); aiError(e.message); }
}
async function aiCancel() {
  const id = AI.job; stopPoll(); AI.job = ''; AI.busy = false; aiButton();
  if (id) { try { await api('/api/ai/cancel', {id}); } catch { /* finished already */ } }
  aiClose(); toast('Summary cancelled.');
}
function aiError(msg) {
  aiPanel(el('div', {class: 'ai-head'}, el('strong', {text: '✦ AI summary'}),
    el('button', {class: 'quiet', type: 'button', text: 'Settings', onclick: openAiSettings}),
    el('button', {class: 'quiet', type: 'button', text: 'Close', onclick: aiClose})),
    el('p', {class: 'ai-err', text: msg}));
}
function aiShow(r) {
  AI.result = r;
  const src = r.sources || [];
  const cited = new Set(r.cited || []);
  aiPanel(
    el('div', {class: 'ai-head'}, el('strong', {text: '✦ AI summary'}),
      el('span', {class: 'tag plain', text: r.label || ENGINE_LABEL[r.engine] || r.engine}),
      r.model ? el('span', {class: 'muted small', text: r.model}) : null,
      el('span', {class: 'grow'}),
      el('button', {class: 'quiet', type: 'button', text: 'Copy', onclick: () => copy(aiNoteBody(r))}),
      src.length ? el('button', {class: 'quiet', type: 'button', text: 'Save to NiOwl', onclick: aiSave}) : null,
      el('button', {class: 'quiet', type: 'button', 'aria-label': 'Close summary', text: '✕', onclick: aiClose})),
    el('div', {class: 'doc ai-answer'}, answerView(r.answer, src)),
    src.length ? el('ol', {class: 'ai-src'}, ...src.map(s => el('li', {value: s.n, class: cited.has(s.n) ? 'used' : ''},
      el('button', {class: 'link', type: 'button', text: s.title || s.id, onclick: () => openSource(s)}),
      s.remote ? el('span', {class: 'tag plain', text: 'NIRINA'}) : null))) : null,
    el('p', {class: 'hint', text: 'Check important facts in the sources: AI summaries can be wrong.'}));
}
function aiNoteBody(r) {
  const src = (r.sources || []).map(s => `${s.n}. ${s.title || s.id} (${s.id})`).join('\n');
  return `${r.answer}\n\nSources:\n${src}\n\n(AI summary by ${r.label || r.engine})`;
}
async function aiSave() {
  const r = AI.result; if (!r) return;
  try {
    const out = await api('/api/save', {title: ('AI summary: ' + r.question).slice(0, 200), body: aiNoteBody(r),
      tags: ['ai-summary'], sources: (r.sources || []).map(s => s.id), project: S.project});
    toast(out.synced ? 'Summary saved and copied to NIRINA.' : 'Summary saved.');
    await loadStatus();
  } catch (e) { fail(e); }
}

// ---- AI settings dialog (general settings + API key profiles). Every result is shown inside the dialog.
const FIELD_INPUT = {timeout: 'ai-timeout', max_sources: 'ai-sources', max_chars: 'ai-chars', max_tokens: 'ai-tokens',
  claude_path: 'ai-claude', engine: 'ai-engine',
  label: 'ai-p-label', provider: 'ai-p-provider', base_url: 'ai-p-base', model: 'ai-p-model', key: 'ai-p-key'};
const PROVIDER_LABEL = {anthropic: 'Anthropic', openai: 'OpenAI-compatible'};
function num(id, v, lim) { const i = $(id); i.value = v; i.min = lim[0]; i.max = lim[1]; }
function setStatus(node, msg, kind = '') { node.textContent = msg; node.className = node.className.replace(/\s*\b(ok|err|busy)\b/g, '') + (kind ? ' ' + kind : ''); }
function clearErrors(scope) {
  scope.querySelectorAll('.field-err').forEach(n => { n.textContent = ''; });
  scope.querySelectorAll('[aria-invalid]').forEach(n => n.removeAttribute('aria-invalid'));
}
function showError(e, status) {
  const input = !e.field ? null : FIELD_INPUT[e.field] ? $(FIELD_INPUT[e.field]) : paramInput(e.field);
  const box = e.field ? $('err-' + e.field) : null;
  if (input && box) { box.textContent = e.message; input.setAttribute('aria-invalid', 'true'); input.focus(); }
  setStatus(status, input && box ? 'Not saved: check the highlighted field.' : e.message, 'err');
}
function ago(t) {
  const s = Math.max(0, Date.now() / 1000 - t);
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return date(t);
}
function drawOrder(order) {
  $('ai-order').replaceChildren(...order.map((e, i) => el('li', {'data-e': e},
    el('span', {text: ENGINE_LABEL[e]}),
    el('button', {class: 'quiet icon', type: 'button', 'aria-label': 'Move up', text: '↑', disabled: i === 0, onclick: () => moveOrder(i, -1)}),
    el('button', {class: 'quiet icon', type: 'button', 'aria-label': 'Move down', text: '↓', disabled: i === order.length - 1, onclick: () => moveOrder(i, 1)}))));
}
function currentOrder() { return [...$('ai-order').children].map(li => li.dataset.e); }
function moveOrder(i, d) { const o = currentOrder(); [o[i], o[i + d]] = [o[i + d], o[i]]; drawOrder(o); }
function drawEngines(list) {
  $('ai-engines').replaceChildren(...list.map(e => el('div', {class: 'engine', 'data-engine': e.id},
    el('span', {class: 'dot ' + (e.ready ? 'on' : 'off'), 'aria-hidden': 'true'}),
    el('span', {class: 'grow'}, el('strong', {text: e.label}), ' ', el('span', {class: 'muted small reason', text: e.ready ? 'ready' : e.reason})),
    el('button', {class: 'quiet', type: 'button', text: 'Test', disabled: e.id === 'api_key' && !e.ready, onclick: ev => aiTest(e.id, ev.currentTarget)}))));
}
// General settings only: never called after a profile action, so unsaved fields in the dialog are kept.
function fillAi(v) {
  AI.settings = v.settings;
  const s = v.settings;
  $('ai-engine').value = s.engine; drawOrder(s.order);
  $('ai-claude').value = s.claude_path; $('ai-claude').placeholder = v.claude_found ? 'found: ' + v.claude_found : 'not found on PATH';
  num('ai-timeout', s.timeout, v.limits.timeout); num('ai-sources', s.max_sources, v.limits.max_sources);
  num('ai-chars', s.max_chars, v.limits.max_chars); num('ai-tokens', s.max_tokens, v.limits.max_tokens);
  $('ai-incl').checked = !!s.include_summaries;
  drawKeys(v);
}
function drawKeys(v) {
  AI.profiles = v.profiles || []; AI.active = v.active || ''; AI.presets = v.presets || [];
  drawEngines(v.engines);
  const box = $('ai-profiles');
  if (!AI.profiles.length) {
    box.replaceChildren(el('div', {class: 'prof-empty'}, el('strong', {text: 'No API keys yet.'}),
      el('span', {class: 'muted', text: ' Add one to use the "Own API key" engine, for example an OpenRouter or Anthropic key.'})));
  } else box.replaceChildren(...AI.profiles.map(profileCard));
  $('ai-prof-add').hidden = !$('ai-prof-form').hidden || AI.profiles.length >= (v.max || 20);
}
function profileCard(p) {
  const on = p.id === AI.active;
  const radio = el('input', {type: 'radio', name: 'ai-active', value: p.id, 'aria-label': `Use ${p.label}`});
  radio.checked = on;
  radio.addEventListener('change', () => useProfile(p.id));
  const test = p.tested ? (p.test_ok ? `✓ test passed ${ago(p.tested)}` : `✗ test failed ${ago(p.tested)}: ${p.test_msg}`) : 'not tested yet';
  const del = el('button', {class: 'quiet danger', type: 'button', text: 'Delete'});
  del.addEventListener('click', () => {
    if (del.dataset.armed) { deleteProfile(p.id); return; }
    del.dataset.armed = '1'; del.textContent = 'Confirm delete';
    setTimeout(() => { delete del.dataset.armed; del.textContent = 'Delete'; }, 4000);
  });
  return el('div', {class: 'profile' + (on ? ' on' : ''), 'data-id': p.id},
    el('label', {class: 'use'}, radio, el('span', {text: on ? 'In use' : 'Use this'})),
    el('div', {class: 'prof-main'},
      el('div', {class: 'prof-head'}, el('strong', {text: p.label}), el('span', {class: 'tag plain', text: PROVIDER_LABEL[p.provider] || p.provider})),
      el('div', {class: 'prof-detail'}, el('span', {class: 'mono', text: p.model || 'no model'}),
        el('span', {class: 'mono muted', text: p.base_url || (p.provider === 'anthropic' ? 'https://api.anthropic.com' : 'no base URL')})),
      el('div', {class: 'prof-state'}, el('span', {class: 'tag ' + (p.key_set ? 'ok' : 'wait'), text: p.key_set ? 'key saved' : 'no key'}),
        p.added ? el('span', {class: 'muted', text: 'added ' + date(p.added)}) : null,
        el('span', {class: 'test ' + (p.tested ? (p.test_ok ? 'good' : 'bad') : 'muted'), text: test}))),
    el('div', {class: 'prof-actions'},
      el('button', {class: 'quiet', type: 'button', text: 'Test', onclick: ev => testProfile(p.id, ev.currentTarget)}),
      el('button', {class: 'quiet', type: 'button', text: 'Edit', onclick: () => openProfileForm(p)}), del));
}
function profileValues() {
  return {label: $('ai-p-label').value.trim(), provider: $('ai-p-provider').value, base_url: $('ai-p-base').value.trim(),
    model: $('ai-p-model').value.trim(), key: $('ai-p-key').value.trim()};
}
function profileDirty() { return !$('ai-prof-form').hidden && JSON.stringify(profileValues()) !== AI.formSnap; }
function profileHints() {
  const anth = $('ai-p-provider').value === 'anthropic';
  $('ai-p-base-hint').textContent = anth ? 'empty = https://api.anthropic.com' : 'required, e.g. https://openrouter.ai/api/v1';
}
function openProfileForm(p) {
  const f = $('ai-prof-form');
  clearErrors(f); setStatus($('ai-prof-status'), '');
  AI.editing = p ? p.id : '';
  $('ai-prof-title').textContent = p ? `Edit "${p.label}"` : 'Add API key';
  $('ai-p-label').value = p ? p.label : ''; $('ai-p-provider').value = p ? p.provider : 'openai';
  $('ai-p-base').value = p ? p.base_url : ''; $('ai-p-model').value = p ? p.model : ''; $('ai-p-key').value = '';
  $('ai-p-key-hint').textContent = p ? (p.key_set ? 'leave empty to keep the saved key' : 'no key saved yet') : 'required';
  $('ai-presets').replaceChildren(...AI.presets.map(x => el('button', {class: 'chip', type: 'button', text: x.label, onclick: () => {
    $('ai-p-provider').value = x.provider; $('ai-p-base').value = x.base_url;
    if (!$('ai-p-label').value.trim() || AI.presets.some(y => y.label === $('ai-p-label').value.trim())) $('ai-p-label').value = x.label;
    profileHints(); $('ai-p-model').focus();
  }})));
  profileHints();
  f.hidden = false; $('ai-prof-add').hidden = true;
  AI.formSnap = JSON.stringify(profileValues());
  $('ai-p-label').focus();
  f.scrollIntoView({block: 'nearest'});
}
function closeProfileForm() {
  $('ai-prof-form').hidden = true; $('ai-p-key').value = '';
  $('ai-prof-add').hidden = AI.profiles.length >= 20;
}
async function saveProfile() {
  const f = $('ai-prof-form'), st = $('ai-prof-status'), v = profileValues();
  clearErrors(f); setStatus(st, 'Saving…', 'busy');
  $('ai-prof-save').disabled = true;
  try {
    const r = await api('/api/ai/profile', {profile: {id: AI.editing, label: v.label, provider: v.provider, base_url: v.base_url, model: v.model}, key: v.key});
    closeProfileForm(); drawKeys(r);
    setStatus($('ai-keys-status'), AI.editing ? 'Profile saved.' : 'API key saved. Press Test to check it.', 'ok');
    return true;
  } catch (e) { showError(e, st); return false; }
  finally { $('ai-prof-save').disabled = false; }
}
async function keysAction(path, body, okMsg) {
  const st = $('ai-keys-status');
  setStatus(st, 'Working…', 'busy');
  try { const r = await api(path, body); drawKeys(r); setStatus(st, okMsg(r), r.result && !r.result.ok ? 'err' : 'ok'); return r; }
  catch (e) { setStatus(st, e.message, 'err'); return null; }
}
function useProfile(id) {
  const p = AI.profiles.find(x => x.id === id);
  keysAction('/api/ai/profile/use', {id}, () => `"${p ? p.label : 'Profile'}" is now used by the Own API key engine.`);
}
function deleteProfile(id) {
  const p = AI.profiles.find(x => x.id === id);
  AI.wasActive = AI.active;
  if (AI.editing === id) closeProfileForm();
  keysAction('/api/ai/profile/delete', {id}, r => {
    const now = (r.profiles || []).find(x => x.id === r.active);
    const msg = `"${p ? p.label : 'Profile'}" and its key were deleted.`;
    if (id !== AI.wasActive) return msg;
    return msg + (now ? ` "${now.label}" is now in use.` : ' No API key is in use now.');
  });
}
async function testProfile(id, btn) {
  btn.disabled = true; btn.textContent = 'Testing…';
  const r = await keysAction('/api/ai/profile/test', {id}, x => (x.result.ok ? 'Test passed. ' : 'Test failed: ') + x.result.message);
  if (!r) { btn.disabled = false; btn.textContent = 'Test'; }
}
function fillView(v) { fillParams(v); }
async function openAiSettings() {
  try {
    clearErrors($('dlg-ai')); setStatus($('ai-status'), ''); setStatus($('ai-keys-status'), '');
    $('ai-prof-form').hidden = true;
    fillAi(await api('/api/ai/settings')); fillView(await api('/api/view')); $('dlg-ai').showModal();
  } catch (e) { fail(e); }
}
async function aiTest(engine, btn) {
  btn.disabled = true; const old = btn.textContent; btn.textContent = 'Testing…';
  const row = btn.closest('.engine'), reason = row && row.querySelector('.reason');
  try {
    const r = await api('/api/ai/test', {engine});
    if (reason) reason.textContent = r.message;
    setStatus($('ai-status'), r.message, 'ok');
  } catch (e) { if (reason) reason.textContent = e.message; setStatus($('ai-status'), e.message, 'err'); }
  finally { btn.disabled = false; btn.textContent = old; }
}
$('ai-settings').onclick = openAiSettings;
$('ai-close').onclick = () => $('dlg-ai').close();
$('ai-prof-add').onclick = () => openProfileForm(null);
$('ai-prof-cancel').onclick = () => { closeProfileForm(); setStatus($('ai-keys-status'), ''); };
$('ai-prof-save').onclick = saveProfile;
$('ai-p-provider').onchange = profileHints;
$('ai-prof-form').addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.tagName === 'INPUT') { e.preventDefault(); saveProfile(); } });
$('ai-form').addEventListener('submit', async ev => {
  ev.preventDefault();
  const st = $('ai-status');
  clearErrors($('dlg-ai'));
  if (profileDirty()) {                 // a profile being typed is saved with the settings, never silently dropped
    setStatus(st, 'Saving the API key profile first…', 'busy');
    if (!await saveProfile()) { setStatus(st, 'Not saved: fix the API key profile first.', 'err'); return; }
  } else if (!$('ai-prof-form').hidden) closeProfileForm();
  let numbers;
  try { numbers = paramValues(); } catch (e) { showError(e, st); return; }   // a mistyped number saves nothing
  const settings = {engine: $('ai-engine').value, order: currentOrder(), claude_path: $('ai-claude').value.trim(),
    timeout: Number($('ai-timeout').value), max_sources: Number($('ai-sources').value), max_chars: Number($('ai-chars').value),
    max_tokens: Number($('ai-tokens').value), include_summaries: $('ai-incl').checked};
  $('ai-save').disabled = true;
  setStatus(st, 'Saving…', 'busy');
  try {
    fillAi(await api('/api/ai/settings', {settings}));
  } catch (e) { showError(e, st); $('ai-save').disabled = false; return; }
  try {
    fillView(await api('/api/view', {settings: numbers}));
    resetViews(); setStatus(st, 'Saved ✓', 'ok'); toast('Settings saved.');
  } catch (e) {
    showError(e, st);
    setStatus(st, 'AI settings saved; the other numbers not saved: ' + e.message, 'err');
  } finally { $('ai-save').disabled = false; }
});
$('ai-run').onclick = aiRun;
const topBar = document.querySelector('.top');
if (topBar) {
  const syncTopH = () => document.documentElement.style.setProperty('--top-h', `${topBar.offsetHeight}px`);
  if (typeof ResizeObserver !== 'undefined') new ResizeObserver(syncTopH).observe(topBar);
  syncTopH();
}
if (matchMedia('(prefers-color-scheme: light)').matches) document.documentElement.dataset.theme = 'light';
// live NIRINA state; also keeps the page server alive while this tab is open (interval: params.json ui_status_refresh)
function statusLoop() { setTimeout(() => loadStatus().finally(statusLoop), UI.ui_status_refresh * 1000); }
loadStatus().then(loadRecent).finally(statusLoop);
