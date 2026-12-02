"""The local ontology in search (port of NIRINA ontologi.untuk_cari / perluasan_cari + mesin.konsep_kueri and
plugin_api.concepts).

When a query names an APPROVED concept of this PC's ontology (its label or a synonym, as whole words normalised like
labels), the local search also looks for the concept's other names (as phrases, never as loose words), ranks the local
notes that are its evidence first, and the answer shows the concept (definition, other names, approved relations).
Proposed and rejected concepts never change search. Switch and sizes: params.json (group "ontology": onto_in_search,
onto_search_concepts, onto_search_expansion, onto_search_relations).
"""
import json
import logging
import re

from .onto import APPROVED, norm, schema
from .params import param

EMPTY = {'concepts': [], 'also': [], 'alternatives': {}, 'evidence': {}}


def for_search(store, q: str, max_concepts: int, max_relations: int) -> list:
    """Approved concepts named in a search query: label or a synonym appears in the query as whole words (normalised
    like labels). Longest match first, then score. Each: id, label, class (+ class_label), definition, synonyms,
    matched (the name found, normalised), relations (approved, to other approved concepts: type, label, direction
    out / in, other, other_id), evidence (ref, title). [] when nothing matches."""
    qn = ' ' + norm(q) + ' '
    if not qn.strip() or max_concepts <= 0:
        return []
    with store._tx() as db:                      # read only: a search never creates the ontology tables
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='onto_evidence'").fetchone():
            return []
        rows = db.execute('SELECT * FROM onto_concept WHERE status=?', (APPROVED,)).fetchall()
        hit = []
        for r in rows:
            names = [r['label_norm']] + [norm(x) for x in json.loads(r['synonyms'] or '[]')]
            found = [n for n in names if n and f' {n} ' in qn]
            if found:
                hit.append((max(len(n) for n in found), float(r['score'] or 0), r, max(found, key=len)))
        if not hit:
            return []
        hit.sort(key=lambda x: (-x[0], -x[1], x[2]['label_norm']))
        chosen = hit[:max_concepts]
        ids = [x[2]['id'] for x in chosen]
        label = {r['id']: r['label'] for r in rows}
        marks = ','.join('?' * len(ids))
        rels = db.execute(f'SELECT * FROM onto_relation WHERE status=? AND (source IN ({marks}) OR target IN ({marks})) '
                          'ORDER BY score DESC, id', (APPROVED, *ids, *ids)).fetchall()
        evidence: dict = {}
        for r in db.execute(f'SELECT object, ref, title FROM onto_evidence WHERE object IN ({marks}) ORDER BY rowid', ids):
            evidence.setdefault(r['object'], []).append({'ref': r['ref'], 'title': r['title']})
    s = schema()
    class_label = {c['id']: c.get('label') or c['id'] for c in s.get('classes') or []}
    rel_label = {c['id']: c.get('label') or c['id'] for c in s.get('relations') or []}
    out = []
    for _, _, r, matched in chosen:
        relations = []
        for x in rels:
            if len(relations) >= max_relations:
                break
            if r['id'] not in (x['source'], x['target']):
                continue
            outgoing = x['source'] == r['id']
            other = x['target'] if outgoing else x['source']
            if other not in label:                      # the other concept is not approved (any more)
                continue
            relations.append({'type': x['type'], 'label': rel_label.get(x['type'], x['type']),
                              'direction': 'out' if outgoing else 'in', 'other': label[other], 'other_id': other})
        out.append({'id': r['id'], 'label': r['label'], 'class': r['class'],
                    'class_label': class_label.get(r['class'], r['class']), 'definition': r['definition'],
                    'synonyms': json.loads(r['synonyms'] or '[]'), 'matched': matched, 'relations': relations,
                    'evidence': evidence.get(r['id'], [])})
    return out


def expansion(concepts, q: str, limit: int) -> list:
    """Other names of the matched concepts (label first, then synonyms) not already in the query, at most `limit`."""
    qn = ' ' + norm(q) + ' '
    out, seen = [], set()
    for k in concepts:
        for n in [k['label']] + list(k.get('synonyms') or []):
            nn = norm(n)
            if len(out) >= limit:
                return out
            if nn and nn not in seen and f' {nn} ' not in qn:
                seen.add(nn)
                out.append(str(n))
    return out


def context(store, q: str) -> dict:
    """What the local search uses from the ontology for one query: concepts (for_search shape), also (the other names
    searched, for display), alternatives ({name in the query: [other names]} for LocalStore.search) and evidence
    ({note id: [concept labels]}). Switch off, nothing named or any failure = EMPTY: search works as before."""
    if not str(q or '').strip() or not param('onto_in_search'):
        return EMPTY
    try:
        ks = for_search(store, q, param('onto_search_concepts'), param('onto_search_relations'))
        also = expansion(ks, q, param('onto_search_expansion'))
    except Exception as e:                       # search never fails because of the ontology
        logging.getLogger(__name__).info('[niowl] ontology in search skipped (%s)', type(e).__name__)
        return EMPTY
    wanted = {norm(n): n for n in also}
    alternatives, evidence = {}, {}
    for k in ks:
        mine = [wanted.pop(norm(n)) for n in [k['label']] + list(k['synonyms']) if norm(n) in wanted]
        if mine:
            alternatives[k['matched']] = mine
        for b in k['evidence']:
            evidence.setdefault(b['ref'], []).append(k['label'])
    # only names the keyword search really uses (a name inside a longer one is not): "Also searched" stays true
    from .store import LocalStore
    _, used = LocalStore._terms(re.findall(r'\w+', str(q), re.UNICODE)[:12], alternatives)
    alternatives = {n: alternatives[n] for n in alternatives if n in used}
    kept = {norm(x) for v in alternatives.values() for x in v}
    return {'concepts': ks, 'also': [n for n in also if norm(n) in kept], 'alternatives': alternatives,
            'evidence': evidence}


def concepts_out(concepts) -> list:
    """Outgoing shape shared with NIRINA's plugin API ('concepts' of a search answer): name, class, definition,
    also_called, matched, relations as short lines ("A -uses-> B"); plus id and source 'local' for the page."""
    out = []
    for k in concepts or ():
        rel = [(f"{k['label']} -{x['label']}-> {x['other']}" if x['direction'] == 'out'
                else f"{x['other']} -{x['label']}-> {k['label']}") for x in k.get('relations') or ()]
        out.append({'name': k['label'], 'class': k.get('class_label') or k.get('class') or '',
                    'definition': k.get('definition') or '', 'also_called': list(k.get('synonyms') or ()),
                    'matched': k.get('matched') or '', 'relations': rel, 'id': k['id'], 'source': 'local'})
    return out


def _names(c: dict) -> set:
    return {norm(n) for n in [c.get('name')] + list(c.get('also_called') or []) if norm(n)}


def merge(answer: dict, local: list, also: list) -> dict:
    """A copy of a search answer (NIRINA's, or {} without NIRINA) with the local concepts it does not already carry:
    a local concept whose name or any synonym is a name or synonym of one of the answer's concepts is the same
    concept (either direction) and is not added; the answer's concept then keeps the local id (page: "Show in
    graph"). One concept block, never the same concept twice. 'also_searched' gets the local extra names it does not
    have yet."""
    out = dict(answer or {})
    have = [dict(c) for c in out.get('concepts') or [] if isinstance(c, dict)]
    added = []
    for c in local or ():
        same = next((h for h in have if _names(h) & _names(c)), None)
        if same is None:
            added.append(c)
        elif c.get('id') and not same.get('id'):
            same['id'] = c['id']
    if have or added:
        out['concepts'] = have + added
    if out.get('concepts'):
        searched = [str(x) for x in out.get('also_searched') or []]
        seen = {norm(x) for x in searched}
        for n in also or ():
            if norm(n) not in seen:
                seen.add(norm(n))
                searched.append(n)
        if searched:
            out['also_searched'] = searched
    return out
