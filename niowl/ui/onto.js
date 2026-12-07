// NiOwl local page: Ontology tab (port of NIRINA konsol/web/niowl_ontologi.js). An AI engine (Claude Code CLI or the
// own API key) proposes concepts and typed relations from the notes on this PC, each with evidence; the user approves,
// rejects or edits them one by one or in bulk, adds concepts by hand, and starts / cancels a "Propose" run.
// DOM only (textContent), no innerHTML.
import {UI} from './settings.js';

const $ = id => document.getElementById(id);
const O = {ctx: null, data: null, status: 'proposed', sel: new Set(), wired: false, poll: 0, edit: null, engine: null, seq: 0, saving: false,
  busy: false, auditBusy: false, auditSeq: 0, detailSeq: 0, sig: '', alignPoll: 0};
const STATUS_NAME = {proposed: 'proposed', approved: 'approved', rejected: 'rejected'};
const ORIGIN = {topic: 'topic keyword', keyword: 'word cloud', entity: 'technical name', manual: 'added by hand'};
const ACT_DONE = {approve: 'approved', reject: 'rejected', reopen: 'back to proposed', delete: 'deleted', edit: 'saved'};
const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;

export function initOnto(ctx) { O.ctx = ctx; }

function el(...a) { return O.ctx.el(...a); }
function btn(text, onclick, cls = 'quiet small-btn', attrs = {}) { return el('button', {type: 'button', class: cls, text, onclick, ...attrs}); }
const active = d => d?.run && (d.run.state === 'running' || d.run.stopping) ? d.run : null;

function wire() {
  if (O.wired) return;
  O.wired = true;
  document.querySelectorAll('#onto-status [data-status]').forEach(b => b.addEventListener('click', () => {
    O.status = b.dataset.status;
    document.querySelectorAll('#onto-status [data-status]').forEach(x => x.setAttribute('aria-checked', String(x === b)));
    O.sel.clear();
    draw();
  }));
  $('onto-propose').addEventListener('click', propose);
  $('onto-add').addEventListener('click', () => openForm(null));
  $('onto-audit')?.addEventListener('click', checkHealth);
  $('onto-align')?.addEventListener('click', checkAlign);
  $('onto-history')?.addEventListener('click', openChangelog);
  $('onto-export')?.addEventListener('click', () => exportOnto('jsonld'));
  $('onto-clear').addEventListener('click', () => { O.sel.clear(); draw(); });
  document.querySelectorAll('#onto-bulk [data-act]').forEach(b => b.addEventListener('click', () => act(b.dataset.act, [...O.sel])));
  $('onto-f-cancel').addEventListener('click', () => $('dlg-onto').close());
  $('onto-form').addEventListener('submit', ev => { ev.preventDefault(); saveForm(); });
}

export async function loadOnto(force = false, keepPanel = false) {
  wire();
  if (O.data && !force) { draw(); watch(); return; }
  if (!O.data) $('onto-body').replaceChildren(el('div', {class: 'loading', text: 'Loading the ontology…'}));
  const seq = ++O.seq;
  try {
    const d = await O.ctx.api('/api/onto');
    if (seq !== O.seq) return;
    const wasRunning = !!active(O.data);
    const sig = JSON.stringify([
      d.concepts.map(x => [x.id, x.label, x.class, x.definition, x.synonyms, x.status, x.updated, (x.evidence || []).map(e => e.ref)]),
      d.relations.map(x => [x.id, x.status, x.updated, (x.evidence || []).map(e => e.ref)]),
      d.counts, d.last?.finished]);
    const same = !!O.data && sig === O.sig;
    O.data = d;
    O.sig = sig;
    if ((wasRunning || active(d)) && !same) { O.ctx.graphChanged(); if (!keepPanel) hideAudit(); }        // the Graph draws proposals too
    if (same) { drawRun(); drawBulk(); watch(); return; }            // nothing new: keep the list (open details, focus)
  } catch (e) {
    if (seq !== O.seq) return;
    if (!O.data) $('onto-body').replaceChildren(el('p', {class: 'ai-err', text: e.message}));
    else watch();                                     // one failed poll does not stop watching a run
    return;
  }
  const have = new Set([...O.data.concepts, ...O.data.relations].map(x => x.id));
  for (const id of [...O.sel]) if (!have.has(id)) O.sel.delete(id);
  draw();
  watch();
}

export function stopOnto() { clearTimeout(O.poll); O.poll = 0; clearTimeout(O.alignPoll); O.alignPoll = 0; }

function watch() {
  clearTimeout(O.poll);
  O.poll = 0;
  if (!active(O.data)) return;
  O.poll = setTimeout(() => {
    if (document.hidden || $('v-onto').hidden) { watch(); return; }
    loadOnto(true);
  }, UI.ui_onto_poll_ms);
}

// ---------------------------------------------------------------------------------------------- drawing
function draw() {
  const d = O.data;
  if (!d) return;
  const kc = d.counts.concepts, kr = d.counts.relations;
  $('onto-info').textContent = `${plural(kc.approved, 'approved concept')} · ${plural(kc.proposed, 'proposed concept')} · `
    + `${plural(kr.approved, 'approved relation')} · ${plural(kr.proposed, 'proposed relation')}`;
  for (const b of document.querySelectorAll('#onto-status [data-status]')) {
    const s = b.dataset.status;
    const n = s ? kc[s] + kr[s] : Object.values(kc).reduce((a, x) => a + x, 0) + Object.values(kr).reduce((a, x) => a + x, 0);
    b.textContent = `${{proposed: 'Proposed', approved: 'Approved', rejected: 'Rejected', '': 'All'}[s]} (${n})`;
  }
  drawRun();
  const keep = x => !O.status || x.status === O.status;
  const concepts = d.concepts.filter(keep), relations = d.relations.filter(keep);
  const byId = new Map(d.concepts.map(k => [k.id, k]));
  const shown = new Set([...concepts, ...relations].map(x => x.id));
  for (const id of [...O.sel]) if (!shown.has(id)) O.sel.delete(id);     // never act on an item that is not on screen
  const body = $('onto-body');
  const opened = new Set([...body.querySelectorAll('details[open][data-for]')].map(x => x.dataset.for));
  const focused = body.contains(document.activeElement) ? document.activeElement.dataset?.key : null;
  const out = [];
  if (!concepts.length && !relations.length) {
    out.push(el('div', {class: 'onto-empty'},
      el('p', {text: O.status === 'proposed' ? 'Nothing waiting for review.' : `No ${STATUS_NAME[O.status] || ''} items yet.`}),
      el('p', {class: 'muted small', text: kc.proposed + kc.approved === 0
        ? 'Press "Propose": the AI reads your most talked-about terms, checks them against your notes, and suggests concepts with evidence. You decide what stays.'
        : 'Switch the filter above to see the other items.'})));
  }
  if (concepts.length) out.push(el('h3', {class: 'onto-head', text: `Concepts (${concepts.length})`}), el('div', {class: 'onto-list'}, ...concepts.map(conceptCard)));
  if (relations.length) out.push(el('h3', {class: 'onto-head', text: `Relations (${relations.length})`}), el('div', {class: 'onto-list'}, ...relations.map(r => relationCard(r, byId))));
  body.replaceChildren(...out);
  for (const id of opened) body.querySelector(`details[data-for="${id}"]`)?.setAttribute('open', '');
  if (focused) body.querySelector(`[data-key="${focused}"]`)?.focus();
  drawBulk();
}

function drawRun() {
  const d = O.data, run = active(d);
  // the run of this page server (newer than onto_last.json until its worker ends) wins over the saved summary
  const last = d.run && !run ? {...d.run, finished: d.last?.state === d.run.state ? d.last.finished : d.run.started} : d.last;
  const bar = [];
  const sel = el('select', {id: 'onto-engine', 'aria-label': 'AI engine used to propose', disabled: !!run},
    el('option', {value: 'auto', text: 'Engine: automatic'}),
    ...(d.engines || []).map(e => el('option', {value: e.id, disabled: !e.ok, text: e.label + (e.ok ? '' : ` — ${e.why}`)})));
  sel.value = O.engine || 'auto';
  sel.addEventListener('change', () => { O.engine = sel.value; });
  bar.push(sel);
  if (d.counts.skipped) bar.push(btn(`Reconsider ${plural(d.counts.skipped, 'skipped term')}`, forget, 'quiet small-btn',
    {title: 'Terms the AI judged "not a concept" are skipped in later runs. Press to let the next run judge them again.', disabled: !!run}));
  bar.push(el('span', {class: 'muted small', text: 'Terms and pairs are judged in groups (one AI call per group); run and group sizes are in Settings → Ontology.'}));
  const rows = [el('div', {class: 'row wrap'}, ...bar)];
  if (run && run.stopping) {
    rows.push(el('p', {class: 'onto-running'}, el('span', {class: 'spinner', 'aria-hidden': 'true'}),
      ' Stopping the cancelled run (waiting for the engine\'s current answer, which is dropped)…'));
  } else if (run) {
    rows.push(el('p', {class: 'onto-running'}, el('span', {class: 'spinner', 'aria-hidden': 'true'}),
      ` Proposing with ${run.label}… ${run.stage || ''} `,
      btn('Cancel', cancel, 'quiet small-btn danger'),
      el('span', {class: 'muted small', text: ' Proposals made so far are kept.'})));
  } else if (last) {
    const r = last.result || {};
    const when = O.ctx.date(last.finished);
    const text = last.state === 'done'
      ? `Last run ${when} (${last.label}): ${plural(r.concepts || 0, 'concept')} and ${plural(r.relations || 0, 'relation')} proposed from ${plural(r.candidates || 0, 'candidate')}`
        + (r.not_concept ? `, ${r.not_concept} not a concept` : '') + (r.no_evidence ? `, ${r.no_evidence} without evidence` : '')
        + (r.clash ? `, ${r.clash} same name as an existing concept` : '')
        + (r.schema_rejected ? `, ${plural(r.schema_rejected, 'relation')} auto-rejected by the schema check` : '')
        + (r.errors ? `, ${plural(r.errors, 'call')} failed` : '') + '.'
      : last.state === 'cancelled' ? `Last run ${when} was cancelled; proposals made before that are kept.`
        : `Last run ${when} failed: ${last.error || 'unknown error'}.`;
    rows.push(el('p', {class: 'muted small' + (last.state === 'error' ? ' onto-error' : ''), text}));
  }
  $('onto-run').replaceChildren(...rows);
  $('onto-propose').disabled = !!run;
  $('onto-propose').textContent = run ? (run.stopping ? 'Stopping…' : 'Proposing…') : 'Propose';
}

function drawBulk() {
  $('onto-bulk').hidden = !O.sel.size;
  $('onto-selected').textContent = `${O.sel.size} selected`;
}

function check(x, name) {
  const c = el('input', {type: 'checkbox', 'aria-label': `Select ${name}`, 'data-key': x.id + ':select'});
  c.checked = O.sel.has(x.id);
  c.addEventListener('change', () => {
    if (c.checked) O.sel.add(x.id); else O.sel.delete(x.id);
    c.closest('article')?.classList.toggle('picked', c.checked);
    drawBulk();
  });
  return c;
}

const badge = s => el('span', {class: 'onto-badge ' + s, text: STATUS_NAME[s]});

function actions(x) {
  const b = [];
  const key = a => ({'data-key': `${x.id}:${a}`});
  if (x.status !== 'approved') b.push(btn('Approve', () => act('approve', [x.id]), 'primary small-btn', key('approve')));
  if (x.status !== 'rejected') b.push(btn('Reject', () => act('reject', [x.id]), 'quiet small-btn', key('reject')));
  if (x.status !== 'proposed') b.push(btn('Back to proposed', () => act('reopen', [x.id]), 'quiet small-btn', key('reopen')));
  return b;
}

function provText(x, extra = []) {
  const p = x.prov || {}, out = [...extra];
  if (p.engine && p.engine !== 'manual') out.push(`by ${{claude_cli: 'Claude Code CLI', api_key: 'own API key'}[p.engine] || p.engine}`);
  if (typeof p.confidence === 'number') out.push(`confidence ${Math.round(p.confidence * 100)}%`);
  return out;
}

function conceptCard(k) {
  const cls = O.data.schema.classes.find(c => c.id === k.class);
  const extra = [ORIGIN[k.origin] || k.origin];
  const meta = provText(k, extra);
  if (k.edited) meta.push('edited');
  if (k.status === 'approved' && k.approved_at) meta.push(`approved ${O.ctx.date(k.approved_at)}`);
  return el('article', {class: 'onto-card' + (O.sel.has(k.id) ? ' picked' : '')},
    el('div', {class: 'onto-top'}, check(k, k.label), el('h4', {}, btn(k.label, () => openDetail(k.id), 'link')),
      el('span', {class: 'tag', title: cls?.definition || '', text: cls?.label || k.class}), badge(k.status),
      k.score ? el('span', {class: 'muted small', title: 'Word-of-mouth score: how much your notes talk about it', text: `score ${Number(k.score).toFixed(1)}`}) : null),
    k.definition ? el('p', {class: 'onto-def', text: k.definition}) : el('p', {class: 'muted small', text: 'No definition yet.'}),
    k.synonyms?.length ? el('p', {class: 'muted small', text: 'Also called: ' + k.synonyms.join(', ')}) : null,
    evidence(k.evidence, k.id),
    el('div', {class: 'onto-foot'}, el('span', {class: 'muted small', text: meta.join(' · ')}),
      el('div', {class: 'row wrap'}, ...actions(k),
        btn('Details', () => openDetail(k.id), 'quiet small-btn', {'data-key': k.id + ':detail'}),
        btn('Edit', () => openForm(k), 'quiet small-btn', {'data-key': k.id + ':edit'}),
        k.status !== 'rejected' ? btn('Show in graph', () => O.ctx.showInGraph(k.id), 'quiet small-btn', {'data-key': k.id + ':graph'}) : null)));
}

function relationCard(r, byId) {
  const a = byId.get(r.source), b = byId.get(r.target);
  const def = O.data.schema.relations.find(x => x.id === r.type);
  const name = k => k ? el('strong', {class: k.status === 'approved' ? '' : 'onto-pending', title: k.status === 'approved' ? '' : 'This concept is not approved yet', text: k.label})
    : el('em', {text: '(deleted)'});
  return el('article', {class: 'onto-card relation' + (O.sel.has(r.id) ? ' picked' : '')},
    el('div', {class: 'onto-top'}, check(r, `${a?.label || '?'} ${def?.label || r.type} ${b?.label || '?'}`),
      el('h4', {}, name(a), el('span', {class: 'onto-arrow', title: def?.definition || '', text: ` —${def?.label || r.type}→ `}), name(b)), badge(r.status)),
    r.reason ? el('p', {class: 'onto-def', text: r.reason}) : null,
    evidence(r.evidence, r.id),
    el('div', {class: 'onto-foot'}, el('span', {class: 'muted small', text: provText(r).join(' · ')}), el('div', {class: 'row wrap'}, ...actions(r))));
}

function evidence(list, id) {
  if (!list?.length) return null;
  return el('details', {class: 'onto-evidence', 'data-for': id}, el('summary', {text: plural(list.length, 'piece') + ' of evidence'}),
    el('ul', {}, ...list.map(b => el('li', {},
      btn(b.title || 'Note', () => O.ctx.openNote(b.ref), 'link'),
      el('div', {class: 'small', text: b.snippet})))));
}

// ---------------------------------------------------------------------------------------------- actions
function ask(title, text, yes) {
  return new Promise(resolve => {
    const d = $('dlg-confirm');
    $('c-title').textContent = title; $('c-text').textContent = text; $('c-yes').textContent = yes;
    const done = v => { d.onclose = null; d.close(); $('c-title').textContent = 'Delete this note?'; $('c-yes').textContent = 'Delete'; resolve(v); };
    $('c-no').onclick = () => done(false);
    $('c-yes').onclick = () => done(true);
    d.onclose = () => done(false);                    // Esc
    d.showModal();
  });
}

async function act(kind, ids, edit = null, done = null) {
  if (!ids.length || O.busy) return null;             // one request at a time (a double click is one action)
  if (kind === 'delete' && !await ask('Delete from the ontology?',
    `${plural(ids.length, 'item')} will be deleted, together with the relations of deleted concepts. The audit log keeps a record; a deleted term can be proposed again later.`, 'Delete')) return null;
  O.busy = true;
  try {
    const r = await O.ctx.api('/api/onto/action', {action: kind, ids, ...(edit ? {edit} : {})});
    if (done) done();                                  // e.g. close the edit dialog first, so the toast shows
    const msg = [];
    if (r.changed) msg.push(`${plural(r.changed, 'item')} ${ACT_DONE[kind]}`);
    if (r.followed) msg.push(`${plural(r.followed, 'relation')} ${kind === 'edit' ? 'back to proposed (schema check)' : 'followed'}`);
    if (r.skipped?.length) msg.push(`${r.skipped.length} skipped: ${[...new Set(r.skipped.map(x => x.reason))].join('; ')}`);
    O.ctx.toast(msg.join(' · ') || 'Nothing changed.', !r.changed && !!r.skipped?.length);
    for (const id of ids) O.sel.delete(id);
    hideAudit();
    await loadOnto(true);
    O.ctx.graphChanged();
    return r;
  } catch (e) {
    O.ctx.toast(e.message || 'The action failed.', true);
    return null;
  } finally { O.busy = false; }
}

async function forget() {
  try {
    const r = await O.ctx.api('/api/onto/forget', {});
    O.ctx.toast(`${plural(r.forgotten, 'skipped term')} will be judged again in the next run.`);
  } catch (e) { O.ctx.toast(e.message || 'The action failed.', true); }
  await loadOnto(true);
}

async function propose() {
  $('onto-propose').disabled = true;
  try {
    await O.ctx.api('/api/onto/propose', {engine: O.engine || 'auto'});
    O.ctx.toast('Proposing in the background. New proposals appear here as they come.');
  } catch (e) { O.ctx.toast(e.message || 'The run could not start.', true); }
  await loadOnto(true);
}

async function cancel() {
  try { await O.ctx.api('/api/onto/cancel', {}); O.ctx.toast('Cancelled. Proposals made so far are kept.'); }
  catch (e) { O.ctx.toast(e.message || 'Could not cancel.', true); }
  await loadOnto(true);
}

// The concept page shows a redacted copy (secret-looking text masked); the form must edit the stored concept, or saving
// would write the mask over the original. The list (O.data) holds the stored concepts.
async function openStoredForm(cid) {
  let k = O.data?.concepts?.find(x => x.id === cid);
  if (!k) { await loadOnto(true, true); k = O.data?.concepts?.find(x => x.id === cid); }
  if (k) openForm(k);
  else O.ctx.toast('This concept is no longer in the list; it may have been deleted or merged.', true);
}

function openForm(k) {
  if (!O.data) { O.ctx.toast('The ontology is still loading; try again in a moment.', true); return; }
  O.edit = k;
  $('onto-f-title').textContent = k ? 'Edit concept' : 'Add concept';
  $('onto-f-class').replaceChildren(...O.data.schema.classes.map(c => el('option', {value: c.id, title: c.definition, text: c.label})));
  const lim = O.data.limits || {};
  if (lim.label) $('onto-f-label').maxLength = lim.label;
  if (lim.definition) $('onto-f-def').maxLength = lim.definition;
  if (lim.synonyms && lim.label) $('onto-f-syn').maxLength = lim.synonyms * (lim.label + 2);
  $('onto-f-label').value = k?.label || '';
  $('onto-f-class').value = k?.class || 'concept';
  $('onto-f-def').value = k?.definition || '';
  $('onto-f-syn').value = (k?.synonyms || []).join(', ');
  $('onto-f-status').textContent = '';
  $('dlg-onto').showModal();
  $('onto-f-label').focus();
}

async function saveForm() {
  if (O.saving) return;                                // double Enter = one request
  O.saving = true;
  try {
    const body = {label: $('onto-f-label').value.trim(), class: $('onto-f-class').value, definition: $('onto-f-def').value.trim(),
      synonyms: $('onto-f-syn').value.split(',').map(x => x.trim()).filter(Boolean).slice(0, O.data?.limits?.synonyms)};   // server limit from params.json
    if (!body.label) { $('onto-f-label').focus(); return; }
    if (O.edit) {
      await act('edit', [O.edit.id], body, () => $('dlg-onto').close());
      return;
    }
    try {
      await O.ctx.api('/api/onto/concept', body);
      $('dlg-onto').close();
      hideAudit();
      O.ctx.toast(`"${body.label}" added as an approved concept.`);
      await loadOnto(true);
      O.ctx.graphChanged();
    } catch (e) { $('onto-f-status').textContent = e.message || 'The concept could not be added.'; }
  } finally { O.saving = false; }
}

// ---------------------------------------------------------------------------------------------- health, populate, export (O4 / O6 / O8)
function hideAudit() {
  ++O.auditSeq;
  clearTimeout(O.alignPoll);
  O.alignPoll = 0;
  const box = $('onto-audit-box');
  if (box) { box.hidden = true; box.replaceChildren(); }
}

function drawAudit(r) {
  const box = $('onto-audit-box');
  if (!box) return;
  const s = r.summary || {};
  const list = r.issues || [];
  const head = el('div', {class: 'onto-audit-head'},
    el('span', {class: 'onto-badge ' + (r.ok ? 'approved' : 'rejected'), text: r.ok ? 'Healthy' : 'Issues found'}),
    el('span', {class: 'muted small',
      text: `${plural(s.error || 0, 'error')} · ${plural(s.warning || 0, 'warning')} · ${s.info || 0} info`
        + (s.stale_evidence ? ` · ${plural(s.stale_evidence, 'stale reference')}` : '')}),
    el('div', {class: 'row wrap onto-audit-act'},
      btn('Link notes offline', () => runPopulate(false), 'quiet small-btn',
        {disabled: O.auditBusy, title: 'Link local notes to approved concepts without calling AI'}),
      s.stale_evidence ? btn(`Clean stale references (${s.stale_evidence})`, () => runPopulate(true), 'quiet small-btn',
        {disabled: O.auditBusy}) : null,
      btn('Export JSON-LD', () => exportOnto('jsonld'), 'quiet small-btn', {disabled: O.auditBusy}),
      btn('Export Turtle (.ttl)', () => exportOnto('turtle'), 'quiet small-btn', {disabled: O.auditBusy}),
      btn('✕', hideAudit, 'quiet small-btn', {'aria-label': 'Close health check'})));
  const items = list.length
    ? el('ul', {class: 'onto-audit-list'}, ...list.map(m => el('li', {class: 'onto-audit-item ' + m.level},
        el('span', {class: 'onto-badge ' + (m.level === 'error' ? 'rejected' : m.level === 'warning' ? 'proposed' : 'approved'), text: m.level}),
        el('div', {class: 'onto-audit-text'},
          el('strong', {text: m.title}),
          m.hint ? el('div', {class: 'muted small', text: m.hint}) : null))))
    : el('p', {class: 'muted small onto-audit-ok', text: 'No structural issues found (cycles, schema violations, contradictions, duplicates, or stale references).'});
  const trunc = s.truncated ? el('p', {class: 'muted small onto-audit-ok', text: `Showing the first ${s.max_issues} issues.`}) : null;
  box.replaceChildren(head, items, ...(trunc ? [trunc] : []));
  box.hidden = false;
}

async function checkHealth() {
  if (O.auditBusy) return;
  O.auditBusy = true;
  const seq = ++O.auditSeq;
  const b = $('onto-audit');
  if (b) b.disabled = true;
  let r = null;
  try {
    r = await O.ctx.api('/api/onto/audit');
  } catch (e) {
    if (seq === O.auditSeq) O.ctx.toast(e.message || 'Health check failed.', true);
  } finally {
    O.auditBusy = false;
    if (b) b.disabled = false;
  }
  if (r && seq === O.auditSeq) drawAudit(r);
}

async function runPopulate(cleanStale) {
  if (O.auditBusy) return;
  O.auditBusy = true;
  const seq = ++O.auditSeq;
  let r = null;
  try {
    r = await O.ctx.api('/api/onto/populate', {clean_stale: !!cleanStale});
    if (cleanStale) {
      O.ctx.toast(r.cleaned ? `Removed ${plural(r.cleaned, 'stale reference')}.` : 'No stale references to clean.');
    } else {
      O.ctx.toast(r.linked
        ? `Linked ${plural(r.linked, 'note')} across ${plural(r.concepts_touched || 0, 'concept')} (${plural(r.scanned || 0, 'note')} scanned).`
        : `No new links found (${plural(r.scanned || 0, 'note')} scanned).`);
    }
    await loadOnto(true, true);
    O.ctx.graphChanged();
  } catch (e) {
    O.ctx.toast(e.message || 'Offline linking failed.', true);
  } finally {
    O.auditBusy = false;
  }
  if (r?.audit && seq === O.auditSeq) drawAudit(r.audit);
}

async function exportOnto(fmt) {
  if (O.auditBusy) return;
  if (O.data && !O.data.counts?.concepts?.approved) {
    O.ctx.toast('No approved concepts to export yet. Approve at least one concept first.', true);
    return;
  }
  O.auditBusy = true;
  try {
    const r = await O.ctx.api('/api/onto/export?format=' + encodeURIComponent(fmt));
    const blob = new Blob([r.content || ''], {type: r.type || 'text/plain; charset=utf-8'});
    const url = URL.createObjectURL(blob);
    const a = el('a', {href: url, download: r.filename || ('niowl-ontology.' + (fmt === 'turtle' ? 'ttl' : 'jsonld'))});
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    O.ctx.toast(`Exported ${r.filename || fmt}.`);
  } catch (e) {
    O.ctx.toast(e.message || 'Export failed.', true);
  } finally {
    O.auditBusy = false;
  }
}

// ---------------------------------------------------------------------------------------------- O5 alignment & merge
// The AI check of uncertain pairs runs in the background (progress, Cancel); its verdicts are stored per pair, so they
// stay after the panel is loaded again. Every merge keeps a full copy of the merged concept, so "Undo merge" restores
// it while the target has not changed since.
function mergeBlocked(p) {
  return p.source.status === 'approved' && p.target.status !== 'approved'
    ? `"${p.source.label}" is approved and "${p.target.label}" is not: approve "${p.target.label}" first, or swap.` : '';
}

function drawAlign(r) {
  const box = $('onto-audit-box');
  if (!box) return;
  const s = r.summary || {};
  const pairs = r.pairs || [];
  const run = r.oracle_run && (r.oracle_run.state === 'running' || r.oracle_run.stopping) ? r.oracle_run : null;
  const last = run ? null : (r.oracle_run || r.oracle_last);
  const head = el('div', {class: 'onto-audit-head'},
    el('strong', {text: 'Concept alignment (O5)'}),
    el('span', {class: 'muted small',
      text: pairs.length
        ? `${plural(s.total || pairs.length, 'candidate pair')} (${s.high || 0} strong · ${s.uncertain || 0} uncertain)`
          + (s.oracle ? ` · AI verdicts: ${s.oracle}` : '')
        : 'No duplicate or synonymous concept pairs found.'}),
    el('div', {class: 'row wrap onto-audit-act'},
      run ? btn(run.stopping ? 'Stopping…' : 'Cancel AI check', cancelOracle, 'quiet small-btn',
        {disabled: !!run.stopping, title: 'Stop the AI check; verdicts made so far are kept'})
        : s.unjudged ? btn(`Ask AI on ${plural(s.unjudged, 'uncertain pair')}`, runOracle, 'quiet small-btn',
          {disabled: O.auditBusy, title: 'Judge the uncertain pairs without a verdict in the background (strong pairs need no AI)'}) : null,
      btn('✕', hideAudit, 'quiet small-btn', {'aria-label': 'Close alignment'})));
  const status = [];
  if (run) {
    status.push(el('p', {class: 'onto-running'}, el('span', {class: 'spinner', 'aria-hidden': 'true'}), run.stopping
      ? ' Stopping the cancelled AI check (waiting for the engine\'s current answer, which is dropped)…'
      : ` AI (${run.label}) checking uncertain pairs… ${run.stage || ''} Verdicts appear as they come.`));
  } else if (last) {
    const res = last.result || {};
    const when = O.ctx.date(last.finished || last.started);
    status.push(el('p', {class: 'muted small' + (last.state === 'error' ? ' ai-err' : ''), text: last.state === 'done'
      ? `Last AI check ${when} (${last.label}): ${res.checked || 0} of ${plural(res.asked || 0, 'pair')} judged`
        + (res.failed ? `, ${res.failed} failed (asked again next time)` : '') + '.'
      : last.state === 'cancelled' ? `Last AI check ${when} was cancelled; verdicts made before that are kept.`
        : `Last AI check ${when} failed: ${last.error || 'unknown error'}.`}));
  }
  const items = pairs.length
    ? el('ul', {class: 'onto-align-list'}, ...pairs.map(p => {
        const blocked = mergeBlocked(p);
        return el('li', {class: 'onto-align-item'},
          el('div', {class: 'onto-align-info'},
            el('span', {class: 'onto-badge ' + (p.band === 'high' ? 'approved' : 'proposed'), text: p.band === 'high' ? 'strong' : 'uncertain'}),
            el('span', {class: 'muted small', text: `${Math.round((p.score || 0) * 100)}%`}),
            btn(p.source.label, () => openDetail(p.source.id), 'link'),
            el('span', {class: 'onto-arrow', text: ' → '}),
            btn(p.target.label, () => openDetail(p.target.id), 'link'),
            el('span', {class: 'muted small', text: `(${p.reason})`}),
            p.oracle ? el('span', {class: 'onto-badge ' + (p.oracle.verdict === 'distinct' ? 'rejected' : 'approved'),
              text: `AI: ${p.oracle.verdict}${p.oracle.reason ? ` — ${p.oracle.reason}` : ''}`}) : null),
          el('div', {class: 'row wrap onto-align-act'},
            btn(`Merge into "${p.target.label}"`, () => doMerge(p), 'primary small-btn',
              {disabled: O.auditBusy || !!blocked, ...(blocked ? {title: blocked} : {})}),
            btn('Swap', () => { if (O.auditBusy) return; [p.source, p.target] = [p.target, p.source]; drawAlign(r); }, 'quiet small-btn',
              {disabled: O.auditBusy}),
            btn('Link same_as', () => linkSameAs(p), 'quiet small-btn', {disabled: O.auditBusy})));
      }))
    : el('p', {class: 'muted small onto-audit-ok', text: 'No duplicate or synonymous concept pairs found.'});
  const merges = (r.merges || []).length ? el('div', {class: 'onto-detail-sec'},
    el('h3', {text: 'Recent merges'}),
    el('ul', {class: 'onto-audit-list'}, ...r.merges.map(m => el('li', {class: 'onto-audit-item'},
      el('span', {class: 'muted small', text: O.ctx.date(m.at)}),
      el('div', {class: 'onto-audit-text', text: `"${m.source_label}" merged into "${m.target_label}"`}),
      btn('Undo merge', () => undoMerge(m), 'quiet small-btn', {disabled: O.auditBusy || !m.can_undo,
        title: m.can_undo ? `Bring "${m.source_label}" back with its evidence and relations` : `Cannot be undone: ${m.why}`}))))) : null;
  box.replaceChildren(head, ...status, items, ...(merges ? [merges] : []));
  box.hidden = false;
  watchAlign(r, !!run);
}

// While the AI check runs: load the panel again every 2.5 s (verdicts and progress appear as they come).
function watchAlign(r, running) {
  clearTimeout(O.alignPoll);
  O.alignPoll = 0;
  if (!running) return;
  const seq = O.auditSeq;
  O.alignPoll = setTimeout(async () => {
    if (seq !== O.auditSeq) return;                          // panel closed or replaced
    if (document.hidden || $('v-onto').hidden) { watchAlign(r, running); return; }
    let fresh = null;
    try { fresh = await O.ctx.api('/api/onto/align'); } catch (e) { /* next poll */ }
    if (seq !== O.auditSeq) return;
    if (fresh) drawAlign(fresh); else watchAlign(r, running);
  }, UI.ui_onto_poll_ms);
}

async function reloadAlign(seq) {
  const fresh = await O.ctx.api('/api/onto/align');
  if (seq === O.auditSeq) drawAlign(fresh);
}

async function checkAlign() {
  if (O.auditBusy) return;
  O.auditBusy = true;
  const seq = ++O.auditSeq;
  const b = $('onto-align');
  if (b) b.disabled = true;
  let r = null;
  try {
    r = await O.ctx.api('/api/onto/align');
  } catch (e) {
    if (seq === O.auditSeq) O.ctx.toast(e.message || 'Alignment check failed.', true);
  } finally {
    O.auditBusy = false;
    if (b) b.disabled = false;
  }
  if (r && seq === O.auditSeq) drawAlign(r);
}

async function runOracle() {
  if (O.auditBusy) return;
  O.auditBusy = true;
  const seq = O.auditSeq;
  try {
    await O.ctx.api('/api/onto/align/oracle', {engine: O.engine || 'auto'});
    O.ctx.toast('The AI checks the uncertain pairs in the background. Verdicts appear here as they come.');
  } catch (e) {
    O.ctx.toast(e.message || 'The AI check could not start.', true);
  } finally {
    O.auditBusy = false;
  }
  try { await reloadAlign(seq); } catch (e) { /* the panel keeps its last state */ }
}

async function cancelOracle() {
  const seq = O.auditSeq;
  try {
    const r = await O.ctx.api('/api/onto/align/oracle/cancel', {});
    O.ctx.toast(r.cancelled ? 'Cancelled. Verdicts made so far are kept.' : 'The AI check had already finished.');
  } catch (e) { O.ctx.toast(e.message || 'Could not cancel.', true); }
  try { await reloadAlign(seq); } catch (e) { /* next poll */ }
}

function notKeptText(r) {
  const parts = [];
  const ev = r.evidence_not_kept || [], syn = r.synonyms_not_kept || [];
  if (ev.length) parts.push(`${plural(ev.length, 'piece')} of evidence will not fit (the limit per concept or relation is reached): `
    + ev.slice(0, 5).map(b => `"${b.title || b.ref}"`).join(', ') + (ev.length > 5 ? ', …' : ''));
  if (syn.length) parts.push(`${plural(syn.length, 'name')} will not be kept as synonym: `
    + syn.slice(0, 6).map(x => `"${x.name}" (${x.reason})`).join(', ') + (syn.length > 6 ? ', …' : ''));
  return parts;
}

async function doMerge(p) {
  if (O.auditBusy) return;
  const blocked = mergeBlocked(p);
  if (blocked) { O.ctx.toast(blocked, true); return; }
  let pre;
  try {
    pre = await O.ctx.api('/api/onto/merge', {source: p.source.id, target: p.target.id, preview: true});
  } catch (e) { O.ctx.toast(e.message || 'Merge failed.', true); return; }
  const extra = notKeptText(pre);
  if (!await ask('Merge concepts?',
    `Merge "${p.source.label}" into "${p.target.label}"? "${p.source.label}" will become a synonym and its evidence and relations will move to "${p.target.label}".`
      + (extra.length ? ' ' + extra.join('. ') + '.' : '')
      + ' A full copy is kept: "Undo merge" in this panel brings it back while the target is unchanged.',
    'Merge')) return;
  if (O.auditBusy) return;
  O.auditBusy = true;
  const seq = ++O.auditSeq;
  let fresh = null;
  try {
    const r = await O.ctx.api('/api/onto/merge', {source: p.source.id, target: p.target.id});
    const lost = notKeptText(r);
    O.ctx.toast(`Merged "${r.removed_label}" into "${r.target.label}" (${plural(r.moved_evidence || 0, 'evidence link')}, ${plural(r.moved_relations || 0, 'relation')} moved)`
      + (lost.length ? `. Not kept on the target: ${lost.join('; ')} (the copy for Undo keeps them).` : '.'));
    await loadOnto(true, true);
    O.ctx.graphChanged();
    fresh = await O.ctx.api('/api/onto/align');
  } catch (e) {
    O.ctx.toast(e.message || 'Merge failed.', true);
  } finally {
    O.auditBusy = false;
  }
  if (fresh && seq === O.auditSeq) drawAlign(fresh);
}

async function undoMerge(m) {
  if (O.auditBusy) return;
  if (!await ask('Undo merge?',
    `Bring "${m.source_label}" back as its own concept, with its evidence and relations, and restore "${m.target_label}" as it was before the merge?`,
    'Undo merge')) return;
  if (O.auditBusy) return;
  O.auditBusy = true;
  const seq = ++O.auditSeq;
  let fresh = null;
  try {
    const r = await O.ctx.api('/api/onto/merge/undo', {id: m.id});
    O.ctx.toast(`"${r.restored.label}" is back; "${r.target.label}" is as it was before the merge.`);
    await loadOnto(true, true);
    O.ctx.graphChanged();
    fresh = await O.ctx.api('/api/onto/align');
  } catch (e) {
    O.ctx.toast(e.message || 'Undo failed.', true);
  } finally {
    O.auditBusy = false;
  }
  if (fresh && seq === O.auditSeq) drawAlign(fresh);
}

async function linkSameAs(p) {
  if (O.auditBusy) return;
  O.auditBusy = true;
  const seq = ++O.auditSeq;
  let fresh = null;
  try {
    const res = await O.ctx.api('/api/onto/relation', {source: p.source.id, target: p.target.id, type: 'same_as'});
    const st = res?.relation?.status;
    O.ctx.toast(`Linked "${p.source.label}" —same as→ "${p.target.label}"` + (st && st !== 'approved' ? ' (proposed until both concepts are approved).' : '.'));
    await loadOnto(true, true);
    O.ctx.graphChanged();
    fresh = await O.ctx.api('/api/onto/align');
  } catch (e) {
    O.ctx.toast(e.message || 'Could not add relation.', true);
  } finally {
    O.auditBusy = false;
  }
  if (fresh && seq === O.auditSeq) drawAlign(fresh);
}

// ---------------------------------------------------------------------------------------------- O8 changelog & concept page
function drawChangelog(r) {
  const box = $('onto-audit-box');
  if (!box) return;
  const entries = r.entries || [];
  const head = el('div', {class: 'onto-audit-head'},
    el('strong', {text: 'Versioned change log (O8)'}),
    el('span', {class: 'onto-badge ' + (r.chain_ok ? 'approved' : 'rejected'),
      text: r.chain_ok ? 'Audit chain verified' : `Chain broken${r.broken_at ? ` at #${r.broken_at}` : ''}`}),
    el('span', {class: 'muted small', text: `${entries.length} ${entries.length === 1 ? 'entry' : 'entries'}`}),
    el('div', {class: 'row wrap onto-audit-act'},
      btn('✕', hideAudit, 'quiet small-btn', {'aria-label': 'Close changelog'})));
  const body = entries.length
    ? el('ul', {class: 'onto-audit-list'}, ...entries.map(e => el('li', {class: 'onto-audit-item'},
        el('span', {class: 'muted small', text: `#${e.no ?? '?'}`}),
        el('span', {class: 'muted small', text: String(e.at || '').slice(0, 19).replace('T', ' ')}),
        el('div', {class: 'onto-audit-text', text: e.summary || e.kind}))))
    : el('p', {class: 'muted small onto-audit-ok', text: 'No ontology changes recorded yet.'});
  box.replaceChildren(head, body);
  box.hidden = false;
}

async function openChangelog() {
  if (O.auditBusy) return;
  O.auditBusy = true;
  const seq = ++O.auditSeq;
  const b = $('onto-history');
  if (b) b.disabled = true;
  let r = null;
  try {
    r = await O.ctx.api('/api/onto/changelog?limit=' + UI.onto_changelog_rows);
  } catch (e) {
    if (seq === O.auditSeq) O.ctx.toast(e.message || 'Could not load changelog.', true);
  } finally {
    O.auditBusy = false;
    if (b) b.disabled = false;
  }
  if (r && seq === O.auditSeq) drawChangelog(r);
}

async function openDetail(cid) {
  const dlg = $('dlg-onto-detail');
  if (!dlg) return;
  const seq = ++O.detailSeq;
  const close = () => { ++O.detailSeq; dlg.close(); };
  dlg.onclose = () => { ++O.detailSeq; };
  try {
    const d = await O.ctx.api('/api/onto/concept?id=' + encodeURIComponent(cid));
    if (seq !== O.detailSeq) return;
    const k = d.concept;
    const meta = provText(k, [ORIGIN[k.origin] || k.origin]);
    if (k.created) meta.push(`created ${O.ctx.date(k.created)}`);
    if (k.approved_at) meta.push(`approved ${O.ctx.date(k.approved_at)}`);
    const relSec = (title, arr, dir) => arr.length ? el('div', {class: 'onto-detail-sec'},
      el('h3', {text: title}),
      el('ul', {class: 'onto-audit-list'}, ...arr.map(r => el('li', {class: 'onto-audit-item'},
        el('span', {class: 'onto-arrow', text: dir === 'out' ? `—${r.label}→` : `←${r.label}—`}),
        r.other?.id ? btn(r.other.label, () => openDetail(r.other.id), 'link') : el('em', {text: r.other?.label || '(deleted)'}),
        badge(r.status),
        r.reason ? el('span', {class: 'muted small', text: `· ${r.reason}`}) : null)))) : null;
    const evSec = (k.evidence || []).length ? el('div', {class: 'onto-detail-sec'},
      el('h3', {text: `Evidence (${k.evidence.length})`}),
      el('ul', {class: 'onto-audit-list'}, ...k.evidence.map(b => el('li', {class: 'onto-audit-item'},
        btn(b.title || 'Note', () => { close(); O.ctx.openNote(b.ref); }, 'link'),
        el('div', {class: 'muted small onto-audit-text', text: b.snippet || ''}))))) : null;
    const histSec = (d.history || []).length ? el('div', {class: 'onto-detail-sec'},
      el('h3', {text: 'Recent history'}),
      el('ul', {class: 'onto-audit-list'}, ...d.history.map(h => el('li', {class: 'onto-audit-item'},
        el('span', {class: 'muted small', text: `#${h.no ?? '?'} · ${String(h.at || '').slice(0, 19).replace('T', ' ')}`}),
        el('div', {class: 'onto-audit-text', text: h.summary || h.kind}))))) : null;
    dlg.replaceChildren(
      el('div', {class: 'onto-detail-head'},
        el('h2', {id: 'onto-d-title', text: k.label}),
        el('span', {class: 'tag', text: k.class_label || k.class}),
        badge(k.status),
        btn('✕', close, 'quiet small-btn onto-detail-x', {'aria-label': 'Close'})),
      el('p', {class: 'onto-def', text: k.definition || 'No definition yet.'}),
      k.synonyms?.length ? el('p', {class: 'muted small', text: 'Also called: ' + k.synonyms.join(', ')}) : null,
      el('p', {class: 'muted small', text: meta.join(' · ')}),
      relSec('Outgoing & symmetric relations', d.outgoing || [], 'out'),
      relSec('Incoming relations', d.incoming || [], 'in'),
      evSec,
      histSec,
      el('div', {class: 'row end wrap'},
        btn('Edit', () => { close(); openStoredForm(k.id); }, 'quiet'),
        k.status !== 'rejected' ? btn('Show in graph', () => { close(); O.ctx.showInGraph(k.id); }, 'quiet') : null,
        btn('Close', close, 'primary')));
    if (!dlg.open) dlg.showModal();
  } catch (e) {
    if (seq === O.detailSeq) O.ctx.toast(e.message || 'Could not open concept page.', true);
  }
}
