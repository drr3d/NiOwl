"""Concept Page detail view and versioned Change Log for the plugin's local ontology (O8, stdlib only).

Reads concept profile (definition, synonyms, outgoing/incoming relations, evidence, history) from `niowl.db` and
the hash-chained audit log (`onto_audit.jsonl`), verifying chain integrity and redacting all text fields.
"""
from __future__ import annotations

import json
import time
from typing import Any, Dict, List

from . import onto as O
from .params import limit as param_limit, param
from .store import redact_local


def _redact(text: Any) -> str:
    return redact_local(str(text or ''))[0]


def _redact_data(obj: Any) -> Any:
    if isinstance(obj, str):
        return _redact(obj)
    if isinstance(obj, list):
        return [_redact_data(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k): _redact_data(v) for k, v in obj.items()}
    return obj


def _iso_utc(ts: Any) -> str:
    try:
        return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(float(ts)))
    except (TypeError, ValueError, OverflowError):
        return ''


def _summarize(kind: str, data: Dict[str, Any]) -> str:
    d = data or {}
    if kind == 'concept.add':
        return f'Added concept "{_redact(d.get("label") or d.get("id"))}" ({d.get("class", "")})'
    if kind == 'concept.propose':
        return f'Proposed concept "{_redact(d.get("label") or d.get("id"))}" ({d.get("class", "")})'
    if kind == 'concept.edit':
        fields = ', '.join(sorted((d.get('diff') or {}).keys())) or 'fields'
        return f'Edited concept {d.get("id", "")} ({fields})'
    if kind == 'concept.merge':
        return f'Merged "{_redact(d.get("source_label") or d.get("source_id"))}" into "{_redact(d.get("target_label") or d.get("target_id"))}"'
    if kind == 'concept.merge_undo':
        return f'Undid merge: "{_redact(d.get("source_label") or d.get("source_id"))}" back from "{_redact(d.get("target_label") or d.get("target_id"))}"'
    if kind == 'relation.propose':
        return f'Proposed relation {d.get("type", "")} ({d.get("status", "")})'
    if kind.startswith('ontology.'):
        act = kind.split('.', 1)[1]
        if act in ('approve', 'reject', 'reopen', 'delete'):
            n = len(d.get('ids') or ())
            return f'{act.title()} {n} item{"s" if n != 1 else ""}'
        if act == 'populate':
            return f'Linked {d.get("linked", 0)} note(s) offline across {d.get("concepts", 0)} concept(s)'
        if act == 'clean_stale_evidence':
            return f'Cleaned {d.get("count", 0)} stale evidence reference(s)'
        if act == 'forget_skipped':
            return f'Reconsidered {d.get("count", 0)} skipped term(s)'
    return kind


def _read_audit_entries(store) -> List[Dict[str, Any]]:
    p = O.audit_path(store)
    if not p.is_file():
        return []
    out: List[Dict[str, Any]] = []
    try:
        lines = [x for x in p.read_text(encoding='utf-8').split('\n') if x.strip()]
    except OSError:
        return []
    for line in reversed(lines):
        try:
            e = json.loads(line)
            if isinstance(e, dict):
                out.append(e)
        except ValueError:
            continue
    return out


def _touches_concept(entry: Dict[str, Any], cid: str) -> bool:
    d = entry.get('data') or {}
    if any(d.get(k) == cid for k in ('id', 'source', 'target', 'source_id', 'target_id')):
        return True
    if cid in (d.get('ids') or ()) or cid in (d.get('followed') or ()):
        return True
    return False


def _redact_concept(k: Dict[str, Any], class_label: str) -> Dict[str, Any]:
    ev_red = [
        {**b, 'title': _redact(b.get('title')), 'snippet': _redact(b.get('snippet'))}
        for b in k.get('evidence') or ()
    ]
    return {
        **k,
        'label': _redact(k.get('label')),
        'definition': _redact(k.get('definition')),
        'synonyms': [_redact(s) for s in k.get('synonyms') or ()],
        'evidence': ev_red,
        'class_label': class_label,
    }


def concept_detail(store, cid: str) -> Dict[str, Any]:
    """Full concept profile (O8 Concept Page): metadata, outgoing/incoming relations, evidence, and history (redacted)."""
    with store._tx() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='onto_concept'").fetchone():
            raise O.OntoError(404, 'Concept not found.')
    data = O.listing(store)
    by_id = {k['id']: k for k in data['concepts']}
    concept = by_id.get(cid)
    if concept is None:
        raise O.OntoError(404, 'Concept not found.')
    s = data['schema']
    class_label = {c['id']: c.get('label') or c['id'] for c in s.get('classes') or ()}
    rel_label = {r['id']: r.get('label') or r['id'] for r in s.get('relations') or ()}
    symmetric = {r['id'] for r in s.get('relations') or () if r.get('symmetric')}
    outgoing: List[Dict[str, Any]] = []
    incoming: List[Dict[str, Any]] = []
    for r in data['relations']:
        if r['source'] == cid:
            other = by_id.get(r['target'])
            item = {
                'id': r['id'], 'type': r['type'], 'label': rel_label.get(r['type'], r['type']),
                'status': r['status'], 'reason': _redact(r.get('reason') or ''), 'symmetric': r['type'] in symmetric,
                'other': {'id': other['id'], 'label': _redact(other['label']), 'class': other['class'],
                          'status': other['status']} if other else {'id': '', 'label': '(deleted)', 'class': '', 'status': ''},
            }
            outgoing.append(item)
        elif r['target'] == cid:
            other = by_id.get(r['source'])
            item = {
                'id': r['id'], 'type': r['type'], 'label': rel_label.get(r['type'], r['type']),
                'status': r['status'], 'reason': _redact(r.get('reason') or ''), 'symmetric': r['type'] in symmetric,
                'other': {'id': other['id'], 'label': _redact(other['label']), 'class': other['class'],
                          'status': other['status']} if other else {'id': '', 'label': '(deleted)', 'class': '', 'status': ''},
            }
            (outgoing if r['type'] in symmetric else incoming).append(item)

    history: List[Dict[str, Any]] = []
    for e in _read_audit_entries(store):
        if _touches_concept(e, cid):
            kind = str(e.get('kind') or '')
            history.append({
                'no': e.get('no'),
                'at': _iso_utc(e.get('at')),
                'kind': kind,
                'summary': _summarize(kind, _redact_data(e.get('data') or {})),
            })
            if len(history) >= 25:
                break
    return {
        'concept': _redact_concept(concept, class_label.get(concept['class'], concept['class'])),
        'outgoing': outgoing,
        'incoming': incoming,
        'history': history,
    }


def changelog(store, *, limit: int = None) -> Dict[str, Any]:
    """Versioned ontology change log (O8) from hash-chained `onto_audit.jsonl`."""
    limit = int(param('onto_changelog_rows')) if limit is None else limit
    limit = max(1, min(int(limit), int(param_limit('onto_changelog_rows')[1])))
    verify = O.audit_verify(store)
    entries: List[Dict[str, Any]] = []
    for e in _read_audit_entries(store)[:limit]:
        kind = str(e.get('kind') or '')
        d_red = _redact_data(e.get('data') or {})
        entries.append({
            'no': e.get('no'),
            'at': _iso_utc(e.get('at')),
            'kind': kind,
            'summary': _summarize(kind, d_red),
            'data': d_red,
        })
    return {
        'chain_ok': bool(verify.get('ok')),
        'broken_at': verify.get('broken_at'),
        'total': int(verify.get('count') or len(entries)),
        'entries': entries,
    }
