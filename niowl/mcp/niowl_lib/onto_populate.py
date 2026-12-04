"""Deterministic offline ontology population for the plugin's local store (O6, no LLM, stdlib only).

Links local notes in `niowl.db` to APPROVED ontology concepts when a concept's label or synonym appears as whole
words in the note title or body. All text normalization and matching run OUTSIDE the SQLite transaction lock so
concurrent searches/saves are not blocked; repeated runs are idempotent against both the per-note concept cap
(`onto_link_concepts_per_note`) and `onto_evidence_stored`. "Link notes offline" scans `onto_link_notes` notes.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from . import onto as O
from .params import param



def _load_index(store) -> Tuple[List[Tuple[str, str, List[str]]], Dict[str, int], Set[Tuple[str, str]]]:
    """Read approved concepts (deterministic order by score, length, label_norm), current evidence counts,
    and existing (object, ref) links in a single short read transaction (read-only on empty DBs)."""
    with store._tx() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='onto_concept'").fetchone():
            return [], {}, set()
        rows = db.execute(
            'SELECT id, label, label_norm, synonyms FROM onto_concept WHERE status=? '
            'ORDER BY score DESC, length(label_norm) DESC, label_norm',
            (O.APPROVED,),
        ).fetchall()
        index: List[Tuple[str, str, List[str]]] = []
        for r in rows:
            names = [r['label_norm']] + [O.norm(s) for s in json.loads(r['synonyms'] or '[]')]
            valid = [n for n in dict.fromkeys(names) if len(n) >= 3]
            if valid:
                index.append((r['id'], r['label'], valid))
        if not index:
            return [], {}, set()
        counts: Dict[str, int] = {}
        existing: Set[Tuple[str, str]] = set()
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='onto_evidence'").fetchone():
            for e in db.execute('SELECT object, ref FROM onto_evidence'):
                counts[e['object']] = counts.get(e['object'], 0) + 1
                existing.add((e['object'], e['ref']))
    return index, counts, existing


def _match_snippet(text: str, norm_term: str, max_len: int) -> str:
    plain = re.sub(r'\s+', ' ', str(text or '')).strip()
    if len(plain) <= max_len:
        return plain
    parts = [re.escape(w) for w in norm_term.split() if w]
    pattern = r'[\s_\-./]+'.join(parts) if parts else re.escape(norm_term)
    m = re.search(pattern, plain, re.I)
    if not m:
        return plain[:max_len].rstrip()
    start = max(0, m.start() - 100)
    cut = plain[start:start + max_len].strip()
    return ('… ' if start > 0 else '') + cut


def _plan_links(notes: Sequence[Dict[str, Any]], index: Sequence[Tuple[str, str, List[str]]],
                counts: Dict[str, int], existing: Set[Tuple[str, str]],
                max_concepts: Optional[int] = None) -> List[Tuple[str, str, str, str]]:
    """Match notes against approved concepts outside any DB lock; returns [(cid, ref, title, snippet)]."""
    if not index:
        return []
    max_concepts = param('onto_link_concepts_per_note') if max_concepts is None else max(1, int(max_concepts))
    max_ev = param('onto_evidence_stored')
    max_snip = param('onto_max_snippet')
    planned: List[Tuple[str, str, str, str]] = []
    for n in notes:
        ref = str(n.get('id') or '').strip()
        body = str(n.get('body') or '')
        if not ref or not body.strip():
            continue
        title_raw = str(n.get('title') or '').strip()
        normed = O.norm(f'{title_raw} {body}')
        if not normed:
            continue
        padded = ' ' + normed + ' '
        title_clean = re.sub(r'\s+', ' ', title_raw).strip()[:200]
        quota = 0
        for cid, _label, names in index:
            hit = next((nm for nm in names if f' {nm} ' in padded), '')
            if not hit:
                continue
            # Idempotent: already-linked concepts still count against this note's cap.
            if (cid, ref) in existing:
                quota += 1
                if quota >= max_concepts:
                    break
                continue
            if counts.get(cid, 0) >= max_ev:
                continue
            snippet = _match_snippet(body, hit, max_snip)[:max_snip]
            planned.append((cid, ref, title_clean, snippet))
            existing.add((cid, ref))
            counts[cid] = counts.get(cid, 0) + 1
            quota += 1
            if quota >= max_concepts:
                break
    return planned


def _write_links(store, rows: Sequence[Tuple[str, str, str, str]]) -> Tuple[int, Set[str]]:
    if not rows:
        return 0, set()
    max_ev = param('onto_evidence_stored')
    linked = 0
    touched: Set[str] = set()
    with O._tx(store) as db:
        for cid, ref, title, snippet in rows:
            if db.execute('SELECT COUNT(*) FROM onto_evidence WHERE object=?', (cid,)).fetchone()[0] >= max_ev:
                continue
            cur = db.execute(
                'INSERT OR IGNORE INTO onto_evidence(object, ref, title, snippet) VALUES (?,?,?,?)',
                (cid, ref, title, snippet),
            )
            if cur.rowcount:
                linked += 1
                touched.add(cid)
    return linked, touched


def link_note(store, note_id: str, title: str, body: str, *, max_concepts: Optional[int] = None) -> int:
    """Link one local note to approved concepts (offline, no LLM)."""
    if not note_id or not str(body or '').strip():
        return 0
    index, counts, existing = _load_index(store)
    if not index:
        return 0
    planned = _plan_links([{'id': note_id, 'title': title, 'body': body}],
                          index, counts, existing, max_concepts=max_concepts)
    linked, _ = _write_links(store, planned)
    return linked


def link_all(store, *, limit: Optional[int] = None) -> Dict[str, int]:
    """Scan recent local notes and link them to approved concepts (offline, no LLM)."""
    limit = param('onto_link_notes') if limit is None else int(limit)
    notes = store.all_notes(max(1, min(limit, 2000)))
    index, counts, existing = _load_index(store)
    planned = _plan_links(notes, index, counts, existing) if index else []
    linked, touched = _write_links(store, planned)
    if linked:
        O.audit(store, 'ontology.populate',
                {'scanned': len(notes), 'linked': linked, 'concepts': len(touched)})
    return {'scanned': len(notes), 'linked': linked, 'concepts_touched': len(touched)}
