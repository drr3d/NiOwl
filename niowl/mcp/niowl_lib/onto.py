"""NiOwl ontology for the plugin's local notes (port of NIRINA addons/niowl/ontologi.py + ontologi_ekstraksi.py).

An LLM proposes concepts and typed relations from the notes on this PC, each with evidence; the user approves,
rejects or edits them on the local page (Ontology tab). Nothing counts until it is approved. Standard library only.

Tables live in the plugin store (niowl.db) next to the notes:
    onto_concept   id, label, label_norm (unique), class (TBox), definition, synonyms JSON, status, score, origin, prov
                   JSON (engine, prompt version, job, time, confidence), schema_version, edited, created, updated, approved_at
    onto_relation  id, source, target, type (TBox), status, score, reason, prov JSON, created, updated, approved_at;
                   unique per (source, target, type); symmetric relations stored with source < target
    onto_evidence  object (concept / relation id), ref (note id "loc.<hex>"), title, snippet
    onto_skipped   terms the LLM judged "not a concept": not asked again until "Reconsider skipped terms"
    onto_oracle / onto_merge   AI verdict per alignment pair (a < b) / full copy of a merged concept for "Undo merge"

Status: proposed -> approved / rejected; reopen sends back to proposed. A relation is approved only when both
concepts are approved and the TBox domain/range allows it (symbolic check, not the LLM). Rejecting a concept also
rejects its relations; reopening an approved concept sends its approved relations back to proposed. Every change is
appended to a hash-chained audit log (onto_audit.jsonl next to the plugin config). The TBox (ontologi_skema.json) and
prompts (prompt_ontologi.json) are byte-identical copies of NIRINA's (kept so by a test): both propose alike.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
import unicodedata
import uuid
from pathlib import Path

from .config import PLUGIN_ROOT
from .params import param

PROPOSED, APPROVED, REJECTED = 'proposed', 'approved', 'rejected'
STATUS = (PROPOSED, APPROVED, REJECTED)
ORIGINS = ('topic', 'keyword', 'entity', 'manual')

# Every size limit is an onto_* number in params.json (group "ontology"; same defaults as NIRINA's ontologi.py).

SCHEMA_PATH = PLUGIN_ROOT / 'ontologi_skema.json'
PROMPT_PATH = PLUGIN_ROOT / 'prompt_ontologi.json'

_SQL = """
CREATE TABLE IF NOT EXISTS onto_concept (
    id TEXT PRIMARY KEY, label TEXT NOT NULL, label_norm TEXT NOT NULL UNIQUE, class TEXT NOT NULL,
    definition TEXT NOT NULL DEFAULT '', synonyms TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL,
    score REAL NOT NULL DEFAULT 0, origin TEXT NOT NULL DEFAULT 'manual', prov TEXT NOT NULL DEFAULT '{}',
    schema_version INTEGER NOT NULL DEFAULT 1, edited INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL,
    updated REAL NOT NULL, approved_at REAL);
CREATE INDEX IF NOT EXISTS onto_concept_status ON onto_concept(status);
CREATE TABLE IF NOT EXISTS onto_relation (
    id TEXT PRIMARY KEY, source TEXT NOT NULL, target TEXT NOT NULL, type TEXT NOT NULL, status TEXT NOT NULL,
    score REAL NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '', prov TEXT NOT NULL DEFAULT '{}',
    created REAL NOT NULL, updated REAL NOT NULL, approved_at REAL, UNIQUE (source, target, type));
CREATE INDEX IF NOT EXISTS onto_relation_source ON onto_relation(source);
CREATE INDEX IF NOT EXISTS onto_relation_target ON onto_relation(target);
CREATE TABLE IF NOT EXISTS onto_evidence (
    object TEXT NOT NULL, ref TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', snippet TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (object, ref));
CREATE TABLE IF NOT EXISTS onto_skipped (
    label_norm TEXT PRIMARY KEY, term TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS onto_oracle (a TEXT NOT NULL, b TEXT NOT NULL, verdict TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '', engine TEXT NOT NULL DEFAULT '', at REAL NOT NULL, PRIMARY KEY (a, b));
CREATE TABLE IF NOT EXISTS onto_merge (id TEXT PRIMARY KEY, at REAL NOT NULL, source TEXT NOT NULL, target TEXT NOT NULL,
    source_label TEXT NOT NULL DEFAULT '', target_label TEXT NOT NULL DEFAULT '', copy TEXT NOT NULL, undone REAL);
"""


class OntoError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


class Cancelled(Exception):
    pass


# ------------------------------------------------------------------------------------------------------- TBox
_cache: dict = {}
_cache_lock = threading.Lock()


def _json_file(p: Path) -> dict:
    try:
        mtime = p.stat().st_mtime
    except OSError:
        mtime = 0.0
    with _cache_lock:
        hit = _cache.get(str(p))
        if hit and hit[0] == mtime:
            return hit[1]
        data = json.loads(p.read_text(encoding='utf-8'))
        _cache[str(p)] = (mtime, data)
        return data


def schema() -> dict:
    s = _json_file(SCHEMA_PATH)
    return {'version': s.get('versi', 1),
            'classes': [{'id': k['id'], 'label': k['label'], 'definition': k['definisi']} for k in s.get('kelas') or []],
            'relations': [{'id': r['id'], 'label': r['label'], 'definition': r['definisi'],
                           'domain': r.get('domain') or ['*'], 'range': r.get('range') or ['*'],
                           'symmetric': bool(r.get('simetris'))} for r in s.get('relasi') or []]}


def prompts() -> dict:
    return _json_file(PROMPT_PATH)


def class_ids() -> list:
    return [c['id'] for c in schema()['classes']]


def relation_def(rtype: str):
    return next((r for r in schema()['relations'] if r['id'] == rtype), None)


def check_domain(rtype: str, class_a: str, class_b: str):
    """None = allowed; text = why the TBox domain/range forbids it."""
    r = relation_def(rtype)
    if r is None:
        return f'unknown relation "{rtype}"'
    if '*' not in r['domain'] and class_a not in r['domain']:
        return f'"{r["label"]}" cannot start from a {class_a} (allowed: {", ".join(r["domain"])})'
    if '*' not in r['range'] and class_b not in r['range']:
        return f'"{r["label"]}" cannot point to a {class_b} (allowed: {", ".join(r["range"])})'
    return None


# ------------------------------------------------------------------------------------------------------- helpers
def norm(label) -> str:
    t = unicodedata.normalize('NFKC', str(label or '')).casefold()
    t = re.sub(r'[\s_\-./]+', ' ', t)
    return re.sub(r'[^\w ]+', '', t).strip()


def _clean(text, limit: int) -> str:
    return re.sub(r'\s+', ' ', str(text or '')).strip()[:limit]


def _synonyms(xs, label_norm: str) -> list:
    out, seen = [], {label_norm}
    for x in xs if isinstance(xs, (list, tuple)) else []:
        s = _clean(x, param('onto_max_label'))
        n = norm(s)
        if s and n and n not in seen:
            seen.add(n)
            out.append(s)
        if len(out) >= param('onto_max_synonyms'):
            break
    return out


def _tx(store):
    tx = store._tx()

    class _T:
        def __enter__(self):
            self.db = tx.__enter__()
            if not getattr(store, '_onto_ready', False):
                self.db.executescript(_SQL)
                store._onto_ready = True
            return self.db

        def __exit__(self, *a):
            return tx.__exit__(*a)
    return _T()


def audit_path(store) -> Path:
    return Path(store.path).with_name('onto_audit.jsonl')


_audit_lock = threading.Lock()


def audit(store, kind: str, data: dict) -> None:
    """Append one hash-chained entry (sha256 over the entry with the previous hash)."""
    p = audit_path(store)
    try:
        with _audit_lock:
            prev, no = '0' * 64, 0
            if p.is_file():
                lines = [x for x in p.read_text(encoding='utf-8').split('\n') if x.strip()]
                if lines:
                    try:
                        last = json.loads(lines[-1])
                        prev, no = last.get('hash') or prev, int(last.get('no') or len(lines))
                    except ValueError:
                        prev, no = hashlib.sha256(lines[-1].encode('utf-8')).hexdigest(), len(lines)
            e = {'no': no + 1, 'at': time.time(), 'kind': kind, 'data': data, 'prev': prev}
            e['hash'] = hashlib.sha256(json.dumps(e, sort_keys=True, ensure_ascii=False, default=str).encode('utf-8')).hexdigest()
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, 'a', encoding='utf-8', newline='\n') as f:
                f.write(json.dumps(e, sort_keys=True, ensure_ascii=False, default=str) + '\n')
    except OSError:
        pass                                     # the audit trail never blocks a change already stored


def audit_verify(store) -> dict:
    p = audit_path(store)
    if not p.is_file():
        return {'ok': True, 'count': 0}
    prev = '0' * 64
    lines = [x for x in p.read_text(encoding='utf-8').split('\n') if x.strip()]
    for i, line in enumerate(lines, 1):
        try:
            e = json.loads(line)
        except ValueError:
            return {'ok': False, 'count': len(lines), 'broken_at': i}
        h = e.pop('hash', '')
        if e.get('prev') != prev or hashlib.sha256(json.dumps(e, sort_keys=True, ensure_ascii=False, default=str)
                                                   .encode('utf-8')).hexdigest() != h:
            return {'ok': False, 'count': len(lines), 'broken_at': i}
        prev = h
    return {'ok': True, 'count': len(lines)}


def _concept(r) -> dict:
    return {'id': r['id'], 'label': r['label'], 'class': r['class'], 'definition': r['definition'],
            'synonyms': json.loads(r['synonyms'] or '[]'), 'status': r['status'], 'score': r['score'],
            'origin': r['origin'], 'prov': json.loads(r['prov'] or '{}'), 'schema_version': r['schema_version'],
            'edited': bool(r['edited']), 'created': r['created'], 'updated': r['updated'], 'approved_at': r['approved_at']}


def _relation(r) -> dict:
    return {'id': r['id'], 'source': r['source'], 'target': r['target'], 'type': r['type'], 'status': r['status'],
            'score': r['score'], 'reason': r['reason'], 'prov': json.loads(r['prov'] or '{}'), 'created': r['created'],
            'updated': r['updated'], 'approved_at': r['approved_at']}


def _write_evidence(db, obj: str, evidence) -> None:
    n = db.execute('SELECT COUNT(*) FROM onto_evidence WHERE object=?', (obj,)).fetchone()[0]
    for b in evidence or ():
        if n >= param('onto_evidence_stored'):
            break
        ref = str(b.get('ref') or '').strip()[:200]
        if not ref:
            continue
        cur = db.execute('INSERT OR IGNORE INTO onto_evidence(object, ref, title, snippet) VALUES (?,?,?,?)',
                         (obj, ref, _clean(b.get('title'), 200), _clean(b.get('snippet'), param('onto_max_snippet'))))
        n += cur.rowcount


def _used(db) -> set:
    out = set()
    for r in db.execute('SELECT label_norm, synonyms FROM onto_concept'):
        out.add(r['label_norm'])
        out.update(norm(s) for s in json.loads(r['synonyms'] or '[]'))
    return out


# ------------------------------------------------------------------------------------------------------- write
def used_labels(store) -> set:
    """Labels + synonyms of every concept (any status) and skipped terms: candidates already decided."""
    with _tx(store) as db:
        out = _used(db)
        out.update(r[0] for r in db.execute('SELECT label_norm FROM onto_skipped'))
        return out


def add_concept(store, *, label, cls, definition='', synonyms=(), status=PROPOSED, score=0.0, origin='manual',
                prov=None, evidence=()):
    """New concept; None when its name (or a synonym) is already used."""
    label = _clean(label, param('onto_max_label'))
    n = norm(label)
    if not n:
        raise OntoError(400, 'A concept needs a name.')
    if cls not in class_ids():
        raise OntoError(400, f'Unknown class "{cls}".')
    if status not in STATUS or origin not in ORIGINS:
        raise OntoError(400, 'Invalid status or origin.')
    now = store.clock()
    cid = 'c' + uuid.uuid4().hex[:14]
    with _tx(store) as db:
        used = _used(db)
        if n in used:
            return None
        syn = [s for s in _synonyms(synonyms, n) if norm(s) not in used]
        try:
            db.execute('INSERT INTO onto_concept(id, label, label_norm, class, definition, synonyms, status, score, '
                       'origin, prov, schema_version, created, updated, approved_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (cid, label, n, cls, _clean(definition, param('onto_max_definition')), json.dumps(syn, ensure_ascii=False),
                        status, float(score or 0), origin, json.dumps(prov or {}, ensure_ascii=False, default=str),
                        int(schema()['version'] or 1), now, now, now if status == APPROVED else None))
        except sqlite3.IntegrityError:
            return None
        _write_evidence(db, cid, evidence)
        item = _concept(db.execute('SELECT * FROM onto_concept WHERE id=?', (cid,)).fetchone())
    audit(store, 'concept.' + ('add' if origin == 'manual' else 'propose'),
          {'id': cid, 'label': label, 'class': cls, 'status': status, 'engine': (prov or {}).get('engine', '')})
    return item


def add_relation(store, *, source, target, rtype, status=PROPOSED, score=0.0, reason='', prov=None, evidence=()):
    """New relation; None when it exists. A TBox domain/range violation is stored as rejected with the reason."""
    rd = relation_def(rtype)
    if rd is None:
        raise OntoError(400, f'Unknown relation "{rtype}".')
    if source == target:
        return None
    if rd['symmetric'] and target < source:
        source, target = target, source
    now = store.clock()
    rid = 'r' + hashlib.sha1(f'{source}\x1f{target}\x1f{rtype}'.encode('utf-8')).hexdigest()[:14]
    with _tx(store) as db:
        k = {r['id']: r for r in db.execute('SELECT id, class, status FROM onto_concept WHERE id IN (?,?)', (source, target))}
        if len(k) != 2:
            raise OntoError(404, 'Both concepts must exist.')
        if db.execute('SELECT 1 FROM onto_relation WHERE id=?', (rid,)).fetchone():
            return None
        bad = check_domain(rtype, k[source]['class'], k[target]['class'])
        if bad:
            status, reason = REJECTED, 'Schema check: ' + bad
        elif status == APPROVED and any(x['status'] != APPROVED for x in k.values()):
            status = PROPOSED
        db.execute('INSERT OR IGNORE INTO onto_relation(id, source, target, type, status, score, reason, prov, created, '
                   'updated, approved_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                   (rid, source, target, rtype, status, float(score or 0), _clean(reason, param('onto_max_reason')),
                    json.dumps(prov or {}, ensure_ascii=False, default=str), now, now, now if status == APPROVED else None))
        _write_evidence(db, rid, evidence)
        item = _relation(db.execute('SELECT * FROM onto_relation WHERE id=?', (rid,)).fetchone())
    audit(store, 'relation.propose', {'id': rid, 'source': source, 'target': target, 'type': rtype,
                                      'status': item['status'], 'engine': (prov or {}).get('engine', '')})
    return item


def skip_term(store, term: str, reason: str = '') -> None:
    n = norm(term)
    if not n:
        return
    with _tx(store) as db:
        db.execute('INSERT OR REPLACE INTO onto_skipped(label_norm, term, reason, at) VALUES (?,?,?,?)',
                   (n, _clean(term, param('onto_max_label')), _clean(reason, 120), store.clock()))


def forget_skipped(store) -> int:
    with _tx(store) as db:
        n = db.execute('DELETE FROM onto_skipped').rowcount
    if n:
        audit(store, 'ontology.forget_skipped', {'count': n})
    return n


# ------------------------------------------------------------------------------------------------------- read
def listing(store, status: str = None) -> dict:
    """Concepts + relations (with evidence), counts per status, and the TBox."""
    order = 'CASE status WHEN ? THEN 0 WHEN ? THEN 1 ELSE 2 END, score DESC'
    with _tx(store) as db:
        concepts = [_concept(r) for r in db.execute(f'SELECT * FROM onto_concept ORDER BY {order}, label_norm',
                                                    (PROPOSED, APPROVED))]
        relations = [_relation(r) for r in db.execute(f'SELECT * FROM onto_relation ORDER BY {order}',
                                                      (PROPOSED, APPROVED))]
        ev: dict = {}
        for r in db.execute('SELECT object, ref, title, snippet FROM onto_evidence'):
            ev.setdefault(r['object'], []).append({'ref': r['ref'], 'title': r['title'], 'snippet': r['snippet']})
        skipped = db.execute('SELECT COUNT(*) FROM onto_skipped').fetchone()[0]
    counts = {'concepts': {s: 0 for s in STATUS}, 'relations': {s: 0 for s in STATUS}, 'skipped': skipped}
    for x in concepts:
        counts['concepts'][x['status']] += 1
    for x in relations:
        counts['relations'][x['status']] += 1
    for x in concepts + relations:
        x['evidence'] = ev.get(x['id'], [])
    if status in STATUS:
        concepts = [x for x in concepts if x['status'] == status]
        relations = [x for x in relations if x['status'] == status]
    return {'concepts': concepts, 'relations': relations, 'counts': counts, 'schema': schema()}


# ------------------------------------------------------------------------------------------------------- actions
def action(store, act: str, ids, edit: dict = None) -> dict:
    """approve / reject / reopen / delete many ids (concepts 'c…', relations 'r…'), or edit one concept."""
    if act not in ('approve', 'reject', 'reopen', 'delete', 'edit'):
        raise OntoError(400, 'Unknown action.')
    ids = [i for i in ids or () if isinstance(i, str) and re.fullmatch(r'[cr][0-9a-f]{14}', i)][:param('onto_max_bulk')]
    if not ids:
        raise OntoError(400, 'Select at least one item.')
    if act == 'edit':
        if len(ids) != 1 or not ids[0].startswith('c'):
            raise OntoError(400, 'Edit one concept at a time.')
        return _edit(store, ids[0], edit if isinstance(edit, dict) else {})
    if act == 'approve':
        ids = sorted(ids, key=lambda i: i[0] != 'c')         # concepts first: their relations can follow
    now = store.clock()
    changed, skipped, followed = [], [], []
    with _tx(store) as db:
        for i in ids:
            table = 'onto_concept' if i[0] == 'c' else 'onto_relation'
            r = db.execute(f'SELECT * FROM {table} WHERE id=?', (i,)).fetchone()
            if r is None:
                skipped.append({'id': i, 'reason': 'not found'})
                continue
            if act == 'delete':
                db.execute(f'DELETE FROM {table} WHERE id=?', (i,))
                db.execute('DELETE FROM onto_evidence WHERE object=?', (i,))
                if table == 'onto_concept':
                    db.execute('DELETE FROM onto_oracle WHERE a=? OR b=?', (i, i))
                    rel = [x[0] for x in db.execute('SELECT id FROM onto_relation WHERE source=? OR target=?', (i, i))]
                    for rid in rel:
                        db.execute('DELETE FROM onto_relation WHERE id=?', (rid,))
                        db.execute('DELETE FROM onto_evidence WHERE object=?', (rid,))
                    followed.extend(rel)
                changed.append(i)
                continue
            new = {'approve': APPROVED, 'reject': REJECTED, 'reopen': PROPOSED}[act]
            if r['status'] == new:
                skipped.append({'id': i, 'reason': 'already ' + new})
                continue
            if table == 'onto_relation' and new == APPROVED:
                k = {x['id']: x for x in db.execute('SELECT id, class, status, label FROM onto_concept WHERE id IN (?,?)',
                                                    (r['source'], r['target']))}
                pending = [x['label'] for x in k.values() if x['status'] != APPROVED]
                if len(k) != 2 or pending:
                    skipped.append({'id': i, 'reason': 'approve both concepts first' + (
                        f' ({", ".join(pending)})' if pending else '')})
                    continue
                bad = check_domain(r['type'], k[r['source']]['class'], k[r['target']]['class'])
                if bad:
                    skipped.append({'id': i, 'reason': 'schema check: ' + bad})
                    continue
            db.execute(f'UPDATE {table} SET status=?, updated=?, approved_at=? WHERE id=?',
                       (new, now, now if new == APPROVED else None, i))
            changed.append(i)
            if table == 'onto_concept' and (new == REJECTED or (new == PROPOSED and r['status'] == APPROVED)):
                to = REJECTED if new == REJECTED else PROPOSED
                cond = 'status != ?' if new == REJECTED else 'status = ?'
                why = ('Concept rejected: ' if new == REJECTED else 'Concept back to proposed: ') + r['label']
                rel = [x[0] for x in db.execute(f'SELECT id FROM onto_relation WHERE (source=? OR target=?) AND {cond}',
                                                (i, i, REJECTED if new == REJECTED else APPROVED))]
                for rid in rel:
                    db.execute('UPDATE onto_relation SET status=?, updated=?, reason=?, approved_at=NULL WHERE id=?',
                               (to, now, why, rid))
                followed.extend(rel)
    if changed:
        audit(store, 'ontology.' + act, {'ids': changed, 'followed': followed})
    return {'changed': len(changed), 'followed': len(followed), 'skipped': skipped}


def _edit(store, cid: str, edit: dict) -> dict:
    now = store.clock()
    with _tx(store) as db:
        r = db.execute('SELECT * FROM onto_concept WHERE id=?', (cid,)).fetchone()
        if r is None:
            raise OntoError(404, 'Concept not found.')
        old = _concept(r)
        label = _clean(edit.get('label', old['label']), param('onto_max_label'))
        n = norm(label)
        if not n:
            raise OntoError(400, 'A concept needs a name.')
        cls = str(edit.get('class', old['class']))
        if cls not in class_ids():
            raise OntoError(400, f'Unknown class "{cls}".')
        used = set()
        for x in db.execute('SELECT label_norm, synonyms FROM onto_concept WHERE id != ?', (cid,)):
            used.add(x['label_norm'])
            used.update(norm(s) for s in json.loads(x['synonyms'] or '[]'))
        if n in used:
            raise OntoError(409, f'Another concept already uses the name "{label}".')
        syn = [s for s in _synonyms(edit.get('synonyms', old['synonyms']), n) if norm(s) not in used]
        definition = _clean(edit.get('definition', old['definition']), param('onto_max_definition'))
        db.execute('UPDATE onto_concept SET label=?, label_norm=?, class=?, definition=?, synonyms=?, edited=1, updated=? '
                   'WHERE id=?', (label, n, cls, definition, json.dumps(syn, ensure_ascii=False), now, cid))
        down = []
        if cls != old['class']:
            for x in db.execute('SELECT r.id, r.type, a.class ca, b.class cb FROM onto_relation r '
                                'JOIN onto_concept a ON a.id=r.source JOIN onto_concept b ON b.id=r.target '
                                'WHERE (r.source=? OR r.target=?) AND r.status=?', (cid, cid, APPROVED)).fetchall():
                bad = check_domain(x['type'], x['ca'], x['cb'])
                if bad:
                    db.execute('UPDATE onto_relation SET status=?, reason=?, updated=?, approved_at=NULL WHERE id=?',
                               (PROPOSED, 'Schema check after class change: ' + bad, now, x['id']))
                    down.append(x['id'])
        new = _concept(db.execute('SELECT * FROM onto_concept WHERE id=?', (cid,)).fetchone())
    diff = {k: {'old': old[k], 'new': new[k]} for k in ('label', 'class', 'definition', 'synonyms') if old[k] != new[k]}
    if diff:
        audit(store, 'concept.edit', {'id': cid, 'diff': diff, 'relations_back_to_proposed': down})
    return {'changed': 1 if diff else 0, 'followed': len(down), 'skipped': [], 'concept': new}


# ------------------------------------------------------------------------------------------------------- graph
def graph_layer(graph: dict, data: dict) -> dict:
    """Concept nodes (not rejected), relation edges (status kept: proposed is drawn dashed), evidence edges to notes."""
    nodes, edges = graph.setdefault('nodes', []), graph.setdefault('edges', [])
    present = {x['id'] for x in nodes}
    shown = {}
    for k in data.get('concepts') or []:
        if k['status'] == REJECTED:
            continue
        nid = 'o:' + k['id']
        shown[k['id']] = nid
        nodes.append({'id': nid, 'kind': 'concept', 'label': k['label'], 'class': k['class'], 'status': k['status'],
                      'weight': round(1 + min(float(k['score'] or 0), 10) / 2, 2), 'topic': None,
                      'definition': k['definition'], 'concept': k['id']})
        for b in k.get('evidence') or []:
            if 'n:' + b['ref'] in present:
                edges.append({'a': nid, 'b': 'n:' + b['ref'], 'kind': 'evidence'})
    for r in data.get('relations') or []:
        if r['status'] == REJECTED or r['source'] not in shown or r['target'] not in shown:
            continue
        edges.append({'a': shown[r['source']], 'b': shown[r['target']], 'kind': 'relation', 'relation': r['type'],
                      'status': r['status'], 'id': r['id']})
    graph.setdefault('count', {})['concept'] = len(shown)
    return graph


# ------------------------------------------------------------------------------------------------------- extraction
def candidates(model: dict, used: set, limit: int) -> list:
    """Candidate terms from the topic model, most talked about first: [{term, origin, score, docs}]."""
    docs = model.get('docs') or {}
    pool: dict = {}
    min_term, max_pool = param('onto_min_term'), param('onto_candidate_pool')

    def add(term, origin, score, keys):
        n = norm(term)
        if len(n) < min_term or n in used or n.isdigit():
            return
        x = pool.get(n)
        if x is None:
            if len(pool) >= max_pool:
                return
            pool[n] = {'term': term, 'origin': origin, 'score': float(score), 'docs': list(dict.fromkeys(keys))}
        else:
            x['score'] = max(x['score'], float(score))
            x['docs'] = list(dict.fromkeys(x['docs'] + list(keys)))

    kw_docs, ent_docs = {}, {}
    for k, d in docs.items():
        for w in d.get('keywords') or []:
            kw_docs.setdefault(w, []).append(k)
        for e in d.get('entities') or []:
            ent_docs.setdefault(e, []).append(k)
    for a in model.get('cloud') or []:
        ks = kw_docs.get(a['t'], [])
        add(a['t'], 'keyword', round(float(a['w']) * 5 + len(ks), 3), ks)
    for t in model.get('topics') or []:
        for kw in (t.get('words') or [])[:2]:
            ks = [k for k in t.get('members') or [] if kw['t'] in (docs.get(k, {}).get('keywords') or [])]
            add(kw['t'], 'topic', round(float(kw['w']) * 3 + len(ks), 3), ks)
    for e, ks in ent_docs.items():
        if len(ks) >= 2:
            add(e, 'entity', float(len(ks)) + 1.0, ks)
    return sorted(pool.values(), key=lambda x: (-x['score'], x['term']))[:max(0, int(limit))]


def docs_for_label(model: dict, label: str, synonyms=()) -> set:
    names = {norm(x) for x in [label, *synonyms] if norm(x)}
    return {k for k, d in (model.get('docs') or {}).items()
            if any(norm(w) in names for w in (d.get('keywords') or []) + (d.get('entities') or []))}


def evidence_from_note(note: dict):
    """A search hit (plugin LocalStore.search row) -> {ref, title, snippet}."""
    ref = str(note.get('id') or '')
    if not ref:
        return None
    n = param('onto_evidence_chars')
    text = str(note.get('snip') or '') or str(note.get('body') or '')[:n]
    text = re.sub(r'\s+', ' ', text.replace('\u0002', '').replace('\u0003', '')).strip()
    return {'ref': ref, 'title': _clean(note.get('title'), 200), 'snippet': text[:n]}


def read_json(text: str):
    """First JSON object in a model answer (``` fences allowed); None when unreadable."""
    t = str(text or '')
    m = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', t, re.S)
    found = [m.group(1)] if m else []
    start = t.find('{')
    while start >= 0 and len(found) < 4:
        depth = 0
        for i in range(start, len(t)):
            if t[i] == '{':
                depth += 1
            elif t[i] == '}':
                depth -= 1
                if depth == 0:
                    found.append(t[start:i + 1])
                    break
        start = t.find('{', start + 1)
    for c in found:
        try:
            v = json.loads(c)
            if isinstance(v, dict):
                return v
        except ValueError:
            continue
    return None


def fill(template: str, values: dict) -> str:
    """Placeholders filled in one pass: filled-in text (notes) is never searched again."""
    return re.sub(r'\{(\w+)\}', lambda m: values[m.group(1)] if m.group(1) in values else m.group(0), template)


def has_word(word: str, text: str) -> bool:
    w = str(word or '').strip()
    return bool(w) and re.search(r'(?<![\w])' + re.escape(w) + r'(?![\w])', text, re.I) is not None


def _list(x) -> list:
    if isinstance(x, list):
        return x
    return [x] if isinstance(x, (str, int, float)) and not isinstance(x, bool) else []


def _number(x):
    if isinstance(x, bool):
        return None
    if isinstance(x, float) and x.is_integer():
        return int(x)
    if isinstance(x, int):
        return x
    m = re.fullmatch(r'\s*\[?\s*(\d{1,3})\s*\]?\s*', x) if isinstance(x, str) else None
    return int(m.group(1)) if m else None


def _true(x) -> bool:
    return x is True or (isinstance(x, str) and x.strip().lower() in ('true', 'yes'))


def _confidence(v):
    try:
        return max(0.0, min(1.0, float(v)))
    except (TypeError, ValueError):
        return None


def _evidence_text(ev) -> str:
    return '\n'.join(f"[{i}] {b['title']}: {b['snippet']}" for i, b in enumerate(ev, 1)) or '(none)'


def judge_concept(term: str, ev: list, llm, p: dict, *, feedback: str = ''):
    """(proposal | None, reason when None)."""
    s = schema()
    classes = '\n'.join(f"- {c['id']}: {c['definition']}" for c in s['classes'])
    part = p['konsep']
    user_txt = fill(part['pengguna'], {'term': term, 'classes': classes, 'evidence': _evidence_text(ev)})
    if feedback:
        user_txt += '\n\n' + feedback
    v = read_json(llm(part['sistem'], user_txt))
    if v is None:
        return None, 'unreadable answer'
    if not _true(v.get('is_concept')):
        return None, str(v.get('reason') or 'not a concept')[:120]
    label = _clean(v.get('label') if isinstance(v.get('label'), str) else term, param('onto_max_label')) or term
    cls = str(v.get('class') or '').strip().lower()
    if cls not in [c['id'] for c in s['classes']]:
        cls = 'concept'
    text = ' '.join(b['snippet'] + ' ' + b['title'] for b in ev)
    syn = [str(x).strip() for x in _list(v.get('synonyms')) if isinstance(x, (str, int))]
    syn = [x for x in syn if x and has_word(x, text)]
    if norm(term) != norm(label) and has_word(term, text):
        syn.insert(0, term)
    nums = [n for n in (_number(x) for x in _list(v.get('evidence'))) if n is not None]
    used = [ev[n - 1] for n in nums if 1 <= n <= len(ev)] or list(ev)
    definition = v.get('definition') if isinstance(v.get('definition'), str) else ''
    return {'label': label, 'class': cls, 'definition': definition.strip(), 'synonyms': syn, 'evidence': used,
            'confidence': _confidence(v.get('confidence'))}, ''


def judge_relation(a: dict, b: dict, ev: list, llm, p: dict, *, feedback: str = ''):
    s = schema()
    rels = '\n'.join(f"- {r['id']}: {r['definition']}" for r in s['relations'])
    part = p['relasi']
    user_txt = fill(part['pengguna'], {
        'a_label': a['label'], 'a_class': a['class'], 'a_def': a.get('definition') or '(no definition)',
        'b_label': b['label'], 'b_class': b['class'], 'b_def': b.get('definition') or '(no definition)',
        'evidence': _evidence_text(ev), 'relations': rels})
    if feedback:
        user_txt += '\n\n' + feedback
    v = read_json(llm(part['sistem'], user_txt))
    if v is None:
        return None
    rtype = str(v.get('relation') or '').strip().lower()
    if rtype not in [r['id'] for r in s['relations']]:
        return None
    back = str(v.get('direction') or '').upper().startswith('B')
    src, dst = (b, a) if back else (a, b)
    return {'source': src['id'], 'target': dst['id'], 'type': rtype, 'reason': str(v.get('reason') or '')[:param('onto_max_reason')],
            'confidence': _confidence(v.get('confidence'))}


def run(store, model: dict, *, search, llm, engine: str = '', job_id: str = '', cancelled=lambda: False,
        progress=lambda t: None, stop_errors=(), max_candidates: int = 12, max_pairs: int = 20, evidence: int = 3) -> dict:
    """One proposal run. `search(term)` -> note dicts, `llm(system, user)` -> text. Errors listed in `stop_errors`
    (cancel, engine missing) stop the run; any other error only skips one item."""
    from . import onto_audit
    fb_txt, n_fb = onto_audit.feedback_for_llm(store)
    p = prompts()
    out = {'candidates': 0, 'concepts': 0, 'not_concept': 0, 'clash': 0, 'no_evidence': 0, 'relations': 0,
           'schema_rejected': 0, 'pairs': 0, 'errors': 0, 'feedback_issues': n_fb, 'started': time.time()}

    def check():
        if cancelled():
            raise Cancelled()

    def prov(**more):
        return {'engine': engine, 'prompt_version': p.get('versi'), 'job': job_id, 'at': time.time(), **more}

    def stopping(e):
        return isinstance(e, Cancelled) or (stop_errors and isinstance(e, stop_errors))

    cands = candidates(model, used_labels(store), max_candidates)
    out['candidates'] = len(cands)
    new = []
    for i, c in enumerate(cands, 1):
        check()
        progress(f'concept {i}/{len(cands)}: {c["term"]}')
        try:
            ev = [b for b in (evidence_from_note(n) for n in search(c['term'])) if b][:evidence]
        except Exception:
            ev = []
        if not ev:
            out['no_evidence'] += 1
            continue
        check()
        try:
            u, why = judge_concept(c['term'], ev, llm, p, feedback=fb_txt)
        except Exception as e:
            if stopping(e):
                raise
            out['errors'] += 1
            continue
        check()                                        # cancelled while the engine answered: store nothing
        if u is None:
            out['not_concept'] += 1
            if why != 'unreadable answer':
                skip_term(store, c['term'], why)
            continue
        try:
            item = add_concept(store, label=u['label'], cls=u['class'], definition=u['definition'],
                               synonyms=u['synonyms'], score=c['score'], origin=c['origin'], evidence=u['evidence'],
                               prov=prov(candidate=c['term'], confidence=u['confidence']))
        except OntoError as e:
            out['not_concept'] += 1
            skip_term(store, c['term'], e.message)
            continue
        if item is None:
            out['clash'] += 1
            skip_term(store, c['term'], 'same name as an existing concept: ' + u['label'])
            continue
        item['_docs'] = set(c['docs']) | {b['ref'] for b in u['evidence']} | docs_for_label(model, item['label'], item['synonyms'])
        new.append(item)
        out['concepts'] += 1
    if max_pairs > 0 and new:
        data = listing(store)
        ev_of = {x['id']: x.get('evidence') or [] for x in data['concepts']}
        new_ids = {x['id'] for x in new}
        old = [{**k, '_docs': {b['ref'] for b in k['evidence']} | docs_for_label(model, k['label'], k['synonyms'])}
               for k in data['concepts'] if k['status'] == APPROVED and k['id'] not in new_ids]
        old.sort(key=lambda k: -float(k['score'] or 0))
        for k in old[:param('onto_old_concepts_searched')]:
            check()
            try:
                k['_docs'] |= {b['ref'] for b in (evidence_from_note(n) for n in search(k['label'])) if b}
            except Exception:
                pass
        pairs = []
        for i, a in enumerate(new):
            for b in new[i + 1:] + old:
                shared = len(a['_docs'] & b['_docs'])
                if shared:
                    pairs.append((shared, a, b))
        pairs.sort(key=lambda x: -x[0])
        pairs = pairs[:max_pairs]
        out['pairs'] = len(pairs)
        for j, (shared, a, b) in enumerate(pairs, 1):
            check()
            progress(f'relation {j}/{len(pairs)}: {a["label"]} / {b["label"]}')
            refs_b = {x['ref'] for x in ev_of.get(b['id'], [])}
            together = [x for x in ev_of.get(a['id'], []) if x['ref'] in refs_b] or \
                (ev_of.get(a['id'], [])[:1] + ev_of.get(b['id'], [])[:1])
            try:
                r = judge_relation(a, b, together[:evidence], llm, p, feedback=fb_txt)
            except Exception as e:
                if stopping(e):
                    raise
                out['errors'] += 1
                continue
            check()
            if r is None:
                continue
            try:
                item = add_relation(store, source=r['source'], target=r['target'], rtype=r['type'], score=float(shared),
                                    reason=r['reason'], evidence=together, prov=prov(confidence=r['confidence']))
            except OntoError:
                out['errors'] += 1
                continue
            if item is None:
                continue
            if item['status'] == REJECTED:
                out['schema_rejected'] += 1
            else:
                out['relations'] += 1
    out['finished'] = time.time()
    return out
