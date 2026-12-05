"""NiOwl plugin ontology: one "Propose" run (split from onto.py to keep each module small).

Like NIRINA (addons/niowl/ontologi_ekstraksi.py), several terms / pairs are judged in one engine call (params
onto_batch_terms / onto_batch_pairs, default 10): one JSON array, one object per item id; every item is checked exactly
like a single answer (onto.shape_concept / onto.shape_relation). Items missing or invalid are asked again in smaller
groups (a whole failed group is halved) and finally one by one with the single-item prompt; nothing is dropped. The
Claude Code CLI starts one process per call, so grouping makes a run several times faster. An answer object counts
only with a plain item id ("3", "item 3", "#3") that echoes its item ("term"; for pairs "a" and "b"). When part of a
group was answered, the rest is asked in pieces no bigger than what was answered. The engine call gets the group size
(`items=`), so onto_jobs scales its timeout and answer tokens. Standard library only.
"""
from __future__ import annotations

import json
import re
import time

from .onto import (APPROVED, Cancelled, NO_RELATION, OntoError, REJECTED, _classes_text, _evidence_text, _pair_values, norm,
                   _relations_text, add_concept, add_relation, candidates, docs_for_label, evidence_from_note, fill,
                   judge_concept, judge_relation, listing, prompts, schema, shape_concept, shape_relation, skip_term,
                   used_labels)
from .params import param


def _item_id(x):
    if isinstance(x, bool):
        return None
    if isinstance(x, int):
        return x
    if isinstance(x, float) and x.is_integer():
        return int(x)
    m = re.fullmatch(r'\s*(?:item\s*|#\s*)?(\d{1,4})\s*', x, re.I) if isinstance(x, str) else None
    return int(m.group(1)) if m else None


def same_name(a, b) -> bool:
    na = norm(str(a or ''))
    return bool(na) and na == norm(str(b or ''))


def _ask(llm, system: str, user: str, n: int) -> str:
    """One engine call; engines that know the group size (onto_jobs) scale their timeout / answer tokens with it."""
    if getattr(llm, 'takes_items', False):
        return llm(system, user, items=n)
    return llm(system, user)


def read_json_list(text: str):
    """Answer objects of a batch call: the first JSON array (``` fences or {"items": [...]} allowed); from a broken
    array every complete object with an "id" is kept. None when there is none (same as NIRINA's baca_json_daftar)."""
    t = str(text or '')
    dec = json.JSONDecoder()
    m = re.search(r'```(?:json)?\s*([\[{].*?)\s*```', t, re.S)
    for s in ([m.group(1)] if m else []) + [t]:
        tries = 0
        for i, ch in enumerate(s):
            if ch not in '[{':
                continue
            tries += 1
            if tries > 80:
                break
            try:
                v, _ = dec.raw_decode(s, i)
            except ValueError:
                continue
            if isinstance(v, list):
                dicts = [x for x in v if isinstance(x, dict)]
                if dicts:
                    return dicts
                continue
            if isinstance(v, dict):
                for k in ('items', 'results', 'answers', 'hasil'):
                    if isinstance(v.get(k), list):
                        dicts = [x for x in v[k] if isinstance(x, dict)]
                        if dicts:
                            return dicts
            continue
    found, i, tries = [], 0, 0
    while i < len(t) and tries < 320:
        j = t.find('{', i)
        if j < 0:
            break
        try:
            v, end = dec.raw_decode(t, j)
        except ValueError:
            tries += 1
            i = j + 1
            continue
        if isinstance(v, dict) and 'id' in v:
            found.append(v)
        i = end
    return found or None


def _batch_answers(text: str, n: int, ok) -> dict:
    out = {}
    for v in read_json_list(text) or []:
        i = _item_id(v.get('id'))
        if i is None or not 1 <= i <= n or i in out or not ok(i, v):
            continue
        out[i] = v
    return out


def _items_text(part: dict, values: list) -> str:
    return '\n\n'.join(fill(part['item'], {'id': str(i), **x}) for i, x in enumerate(values, 1))


def judge_concepts(group: list, llm, p: dict, *, feedback: str = '') -> dict:
    """Several (term, evidence) in ONE call -> {item id (1-based): (proposal | None, reason)}; items missing, without
    "is_concept" or whose echoed "term" is not their own are absent (asked again)."""
    s = schema()
    part = p['konsep_batch']
    items = _items_text(part, [{'term': term, 'evidence': _evidence_text(ev)} for term, ev in group])
    user_txt = fill(part['pengguna'], {'classes': _classes_text(s), 'items': items, 'count': str(len(group))})
    if feedback:
        user_txt += '\n\n' + feedback
    got = _batch_answers(_ask(llm, part['sistem'], user_txt, len(group)), len(group),
                         lambda i, v: 'is_concept' in v and same_name(v.get('term'), group[i - 1][0]))
    return {i: shape_concept(group[i - 1][0], group[i - 1][1], v, s) for i, v in got.items()}


def judge_relations(group: list, llm, p: dict, *, feedback: str = '') -> dict:
    """Several (a, b, evidence) in ONE call -> {item id: relation}; missing / unknown relations are absent."""
    s = schema()
    part = p['relasi_batch']
    items = _items_text(part, [_pair_values(a, b, ev) for a, b, ev in group])
    user_txt = fill(part['pengguna'], {'relations': _relations_text(s), 'items': items, 'count': str(len(group))})
    if feedback:
        user_txt += '\n\n' + feedback
    def ok(i, v):
        a, b = group[i - 1][0]['label'], group[i - 1][1]['label']
        return 'relation' in v and ((same_name(v.get('a'), a) and same_name(v.get('b'), b))
                                    or (same_name(v.get('a'), b) and same_name(v.get('b'), a)))
    out = {}
    for i, v in _batch_answers(_ask(llm, part['sistem'], user_txt, len(group)), len(group), ok).items():
        a, b = group[i - 1][0], group[i - 1][1]
        if same_name(v.get('a'), b['label']) and not same_name(a['label'], b['label']):   # echoed swapped
            v = dict(v, direction='B_to_A' if not str(v.get('direction') or '').upper().startswith('B') else 'A_to_B')
        r = shape_relation(a, b, v, s)
        if r is not None:
            out[i] = r
    return out


def staged(items: list, size: int, *, one, many, store_one, failed, check, stopping, progress=lambda *a: None) -> None:
    """Judge `items` in groups of `size` (sequential). ``many(group) -> {item id: result}`` is one call; ``one(item)``
    the one-item prompt. An answer that arrives after Cancel is dropped (check() before storing). Missing / invalid items
    are asked again in a smaller group (whole group failed -> halves), down to one by one; never dropped."""
    size = max(1, int(size or 1))
    groups = [items[i:i + size] for i in range(0, len(items), size)]
    done = [0]

    def work(group):
        check()
        if len(group) == 1:
            try:
                r = one(group[0])
            except Exception as e:
                if stopping(e):
                    raise
                failed(group[0], e)
                done[0] += 1
                return
            check()
            store_one(group[0], r, 1)
            done[0] += 1
            return
        try:
            got = many(group)
        except Exception as e:
            if stopping(e):
                raise
            got = {}
        check()
        for i, r in sorted(got.items()):
            store_one(group[i - 1], r, len(group))
            done[0] += 1
        rest = [x for i, x in enumerate(group, 1) if i not in got]
        if not rest:
            return
        if len(rest) == len(group):
            half = (len(rest) + 1) // 2
            work(rest[:half])
            work(rest[half:])
        else:                                   # never ask more at once than the model just managed
            step = max(1, len(group) - len(rest))
            for j in range(0, len(rest), step):
                work(rest[j:j + step])

    for n, g in enumerate(groups, 1):
        progress(n, len(groups), done[0], len(items))
        work(g)
    if groups:
        progress(len(groups), len(groups), done[0], len(items))


def run(store, model: dict, *, search, llm, engine: str = '', job_id: str = '', cancelled=lambda: False,
        progress=lambda t: None, stop_errors=(), max_candidates: int = 12, max_pairs: int = 20, evidence: int = 3,
        batch_terms: int = None, batch_pairs: int = None) -> dict:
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

    batch_terms = param('onto_batch_terms') if batch_terms is None else batch_terms
    batch_pairs = param('onto_batch_pairs') if batch_pairs is None else batch_pairs
    out['batch'] = {'terms': batch_terms, 'pairs': batch_pairs}

    def stopping(e):
        return isinstance(e, Cancelled) or (stop_errors and isinstance(e, stop_errors))

    cands = candidates(model, used_labels(store), max_candidates)
    out['candidates'] = len(cands)
    new = []
    ready = []
    for i, c in enumerate(cands, 1):
        check()
        progress(f'evidence {i}/{len(cands)}: {c["term"]}')
        try:
            ev = [b for b in (evidence_from_note(n) for n in search(c['term'])) if b][:evidence]
        except Exception:
            ev = []
        if not ev:
            out['no_evidence'] += 1
            continue
        ready.append((c, ev))

    def store_concept(x, r, size):
        c, _ = x
        u, why = r
        if u is None:
            if why == 'unreadable answer':          # a model problem, not a judgement: an error, asked again later
                out['errors'] += 1
                out['unreadable'] = out.get('unreadable', 0) + 1
                return
            out['not_concept'] += 1
            skip_term(store, c['term'], why)
            return
        try:
            item = add_concept(store, label=u['label'], cls=u['class'], definition=u['definition'],
                               synonyms=u['synonyms'], score=c['score'], origin=c['origin'], evidence=u['evidence'],
                               prov=prov(candidate=c['term'], confidence=u['confidence'],
                                         prompt='konsep_batch' if size > 1 else 'konsep', group=size))
        except OntoError as e:
            out['not_concept'] += 1
            skip_term(store, c['term'], e.message)
            return
        if item is None:
            out['clash'] += 1
            skip_term(store, c['term'], 'same name as an existing concept: ' + u['label'])
            return
        item['_docs'] = set(c['docs']) | {b['ref'] for b in u['evidence']} | docs_for_label(model, item['label'], item['synonyms'])
        new.append(item)
        out['concepts'] += 1

    def count_error(x, e):
        out['errors'] += 1

    staged(ready, batch_terms, one=lambda x: judge_concept(x[0]['term'], x[1], llm, p, feedback=fb_txt),
           many=lambda g: judge_concepts([(c['term'], ev) for c, ev in g], llm, p, feedback=fb_txt),
           store_one=store_concept, failed=count_error, check=check, stopping=stopping,
           progress=lambda n, m, d, t: progress(f'concepts: group {n}/{m} · {d}/{t} terms judged'))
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
        ready_pairs = []
        for shared, a, b in pairs:
            refs_b = {x['ref'] for x in ev_of.get(b['id'], [])}
            together = [x for x in ev_of.get(a['id'], []) if x['ref'] in refs_b] or \
                (ev_of.get(a['id'], [])[:1] + ev_of.get(b['id'], [])[:1])
            ready_pairs.append((shared, a, b, together))

        def store_relation(x, r, size):
            shared, a, b, together = x
            if r is None:
                out['errors'] += 1
                return
            if r.get('type') == NO_RELATION:
                return
            try:
                item = add_relation(store, source=r['source'], target=r['target'], rtype=r['type'], score=float(shared),
                                    reason=r['reason'], evidence=together,
                                    prov=prov(confidence=r['confidence'], prompt='relasi_batch' if size > 1 else 'relasi',
                                              group=size))
            except OntoError:
                out['errors'] += 1
                return
            if item is None:
                return
            if item['status'] == REJECTED:
                out['schema_rejected'] += 1
            else:
                out['relations'] += 1

        staged(ready_pairs, batch_pairs, one=lambda x: judge_relation(x[1], x[2], x[3][:evidence], llm, p, feedback=fb_txt),
               many=lambda g: judge_relations([(a, b, tog[:evidence]) for _, a, b, tog in g], llm, p, feedback=fb_txt),
               store_one=store_relation, failed=count_error, check=check, stopping=stopping,
               progress=lambda n, m, d, t: progress(f'relations: group {n}/{m} · {d}/{t} pairs judged'))
    out['finished'] = time.time()
    return out
