// NiOwl local page: Ontology tab (port of NIRINA konsol/web/niowl_ontologi.js). An AI engine (Claude Code CLI or the
// own API key) proposes concepts and typed relations from the notes on this PC, each with evidence; the user approves,
// rejects or edits them one by one or in bulk, adds concepts by hand, and starts / cancels a "Propose" run.
// DOM only (textContent), no innerHTML.
const $ = id => document.getElementById(id);
const O = {ctx: null, data: null, status: 'proposed', sel: new Set(), wired: false, poll: 0, edit: null, engine: null, seq: 0, saving: false,
  busy: false, sig: ''};
const STATUS_NAME = {proposed: 'proposed', approved: 'approved', rejected: 'rejected'};
const ORIGIN = {topic: 'topic keyword', keyword: 'word cloud', entity: 'technical name', manual: 'added by hand'};
const ACT_DONE = {approve: 'approved', reject: 'rejected', reopen: 'back to proposed', delete: 'deleted', edit: 'saved'};
const POLL_MS = 2500;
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
  $('onto-clear').addEventListener('click', () => { O.sel.clear(); draw(); });
  document.querySelectorAll('#onto-bulk [data-act]').forEach(b => b.addEventListener('click', () => act(b.dataset.act, [...O.sel])));
  $('onto-f-cancel').addEventListener('click', () => $('dlg-onto').close());
  $('onto-form').addEventListener('submit', ev => { ev.preventDefault(); saveForm(); });
}

export async function loadOnto(force = false) {
  wire();
  if (O.data && !force) { draw(); watch(); return; }
  if (!O.data) $('onto-body').replaceChildren(el('div', {class: 'loading', text: 'Loading the ontology…'}));
  const seq = ++O.seq;
  try {
    const d = await O.ctx.api('/api/onto');
    if (seq !== O.seq) return;
    const wasRunning = !!active(O.data);
    const sig = JSON.stringify([d.concepts.map(x => [x.id, x.status, x.updated]), d.relations.map(x => [x.id, x.status, x.updated]),
      d.counts, d.last?.finished]);
    const same = !!O.data && sig === O.sig;
    O.data = d;
    O.sig = sig;
    if ((wasRunning || active(d)) && !same) O.ctx.graphChanged();        // the Graph draws proposals too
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

export function stopOnto() { clearTimeout(O.poll); O.poll = 0; }

function watch() {
  clearTimeout(O.poll);
  O.poll = 0;
  if (!active(O.data)) return;
  O.poll = setTimeout(() => {
    if (document.hidden || $('v-onto').hidden) { watch(); return; }
    loadOnto(true);
  }, POLL_MS);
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
  bar.push(el('span', {class: 'muted small', text: 'Each judged term or pair is one AI call; run sizes are in Settings → Ontology.'}));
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
    el('div', {class: 'onto-top'}, check(k, k.label), el('h4', {text: k.label}),
      el('span', {class: 'tag', title: cls?.definition || '', text: cls?.label || k.class}), badge(k.status),
      k.score ? el('span', {class: 'muted small', title: 'Word-of-mouth score: how much your notes talk about it', text: `score ${Number(k.score).toFixed(1)}`}) : null),
    k.definition ? el('p', {class: 'onto-def', text: k.definition}) : el('p', {class: 'muted small', text: 'No definition yet.'}),
    k.synonyms?.length ? el('p', {class: 'muted small', text: 'Also called: ' + k.synonyms.join(', ')}) : null,
    evidence(k.evidence, k.id),
    el('div', {class: 'onto-foot'}, el('span', {class: 'muted small', text: meta.join(' · ')}),
      el('div', {class: 'row wrap'}, ...actions(k), btn('Edit', () => openForm(k), 'quiet small-btn', {'data-key': k.id + ':edit'}),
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
      O.ctx.toast(`"${body.label}" added as an approved concept.`);
      await loadOnto(true);
      O.ctx.graphChanged();
    } catch (e) { $('onto-f-status').textContent = e.message || 'The concept could not be added.'; }
  } finally { O.saving = false; }
}
