// NiOwl local page: the tunable numbers (params.json) in the Settings dialog. The form is built from the definitions
// the server sends (GET /api/view: groups + params with label, type, default, min, max, unit, help), so a new number
// needs no change here. DOM only (textContent), no innerHTML.
let C = null;                         // {el, api}
// Page timings and sizes from params.json, filled from every GET /api/status (app.js). The numbers below are used
// only until the first status answer arrives (they equal the params.json defaults).
export const UI = {ui_results_page: 30, ui_poll_ms: 1500, ui_ai_poll_ms: 800, ui_onto_poll_ms: 2500, ui_status_refresh: 30,
  onto_changelog_rows: 80};
export function setUi(v) { for (const [k, x] of Object.entries(v || {})) if (k in UI && Number(x) > 0) UI[k] = Number(x); }
const P = {defs: [], groups: [], values: {}, open: new Set(['topics'])};

export function initSettings(ctx) { C = ctx; }

const fmt = v => (typeof v === 'number' ? String(Math.round(v * 1000) / 1000) : String(v ?? ''));   // labels only
const raw = v => String(v ?? '');                                  // field values: never rounded
const inputOf = id => document.getElementById('p-' + id);

const isText = d => d.type === 'text';
const differs = (d, v) => isText(d) ? String(v ?? '') !== String(d.default) : Number(v) !== Number(d.default);
const generic = d => !d.form;                          // "form": "ai" = shown in the AI part of the dialog

function changedIn(group) {
  return P.defs.filter(d => generic(d) && d.group === group && differs(d, P.values[d.id])).length;
}

function badge(group) {
  const n = changedIn(group);
  const b = document.querySelector(`[data-pgroup="${group}"] .pg-badge`);
  if (b) { b.textContent = n ? `${n} changed` : ''; b.hidden = !n; }
}

function field(d) {
  const inp = isText(d)
    ? C.el('input', {id: 'p-' + d.id, type: 'text', maxlength: d.maxlen, placeholder: d.default, spellcheck: 'false',
      autocomplete: 'off', 'aria-describedby': `p-help-${d.id} err-${d.id}`})
    : C.el('input', {id: 'p-' + d.id, type: 'number', inputmode: d.type === 'int' ? 'numeric' : 'decimal',
      step: d.type === 'int' ? '1' : 'any', min: d.min, max: d.max, placeholder: fmt(d.default),
      'aria-describedby': `p-help-${d.id} err-${d.id}`});
  inp.value = raw(P.values[d.id]);
  inp.addEventListener('input', () => {
    const v = inp.value.trim();
    if (inp.validity.badInput) return;                   // "2e", "1-": not a number yet, never "empty = default"
    P.values[d.id] = v === '' ? d.default : isText(d) ? v : Number(v);
    row.classList.toggle('changed', v !== '' && differs(d, P.values[d.id]));
    badge(d.group);
  });
  const reset = C.el('button', {type: 'button', class: 'quiet tiny', title: `Back to the default (${fmt(d.default)})`,
    'aria-label': `Reset ${d.label} to its default`, text: '↺', onclick: () => {
      inp.value = raw(d.default); inp.dispatchEvent(new Event('input')); inp.focus();
    }});
  const row = C.el('label', {class: 'pfield' + (differs(d, P.values[d.id]) ? ' changed' : '') + (isText(d) ? ' wide' : '')},
    C.el('span', {class: 'pf-label'}, d.label, d.unit ? C.el('span', {class: 'hint', text: ` (${d.unit})`}) : null),
    C.el('span', {class: 'pf-input'}, inp, reset),
    C.el('span', {class: 'hint', id: `p-help-${d.id}`,
      text: isText(d) ? `${d.help || ''} Default ${d.default}.`.trim()
        : `${d.help || ''} Default ${fmt(d.default)}; ${fmt(d.min)}–${fmt(d.max)}.`.trim()}),
    C.el('span', {class: 'field-err', id: 'err-' + d.id}));
  return row;
}

function render() {
  const box = document.getElementById('params-form');
  box.replaceChildren(...P.groups.map(g => {
    const defs = P.defs.filter(d => d.group === g.id && generic(d));
    if (!defs.length) return null;
    const det = C.el('details', {class: 'pgroup', 'data-pgroup': g.id, open: P.open.has(g.id)},
      C.el('summary', {}, C.el('span', {class: 'pg-title', text: g.label}),
        C.el('span', {class: 'pg-badge', hidden: true})),
      g.help ? C.el('p', {class: 'hint', text: g.help}) : null,
      C.el('div', {class: 'grid2'}, ...defs.map(field)),
      C.el('div', {class: 'row end'}, C.el('button', {type: 'button', class: 'quiet', text: `Reset ${g.label} to defaults`,
        onclick: () => { defs.forEach(d => { const i = inputOf(d.id); i.value = raw(d.default); i.dispatchEvent(new Event('input')); }); }})));
    det.addEventListener('toggle', () => { if (det.open) P.open.add(g.id); else P.open.delete(g.id); });
    return det;
  }).filter(Boolean));
  P.groups.forEach(g => badge(g.id));
}

export function fillParams(v) {
  P.defs = v.params || []; P.groups = v.groups || []; P.values = {...(v.settings || {})};
  render();
}

// Values to send: numbers as typed; an empty field means "the default" (sent as null). A field the browser cannot
// read as a number throws an Error with .field, so the caller marks it and saves nothing.
export function paramValues() {
  const out = {};
  for (const d of P.defs) {
    const i = inputOf(d.id);
    if (!i) continue;
    if (isText(d)) { const t = i.value.trim(); out[d.id] = t === '' ? null : t; continue; }
    if (i.validity.badInput) {
      const e = new Error(`${d.label}: type a number (${fmt(d.min)}–${fmt(d.max)}) or leave it empty for the default.`);
      e.field = d.id;
      throw e;
    }
    const v = i.value.trim();
    out[d.id] = v === '' ? null : Number(v);
  }
  return out;
}

// The input of a parameter id (for error marking); opens its group so the field is visible.
export function paramInput(id) {
  const i = inputOf(id);
  const det = i && i.closest('details');
  if (det && !det.open) det.open = true;
  return i;
}
