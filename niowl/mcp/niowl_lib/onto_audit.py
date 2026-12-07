"""Neuro-symbolic ontology consistency checker for the plugin's local store (O4, OOPS!-style).

Runs 100% locally and symbolically (no LLM, no network, standard library only) to detect structural defects in
concepts, relations, and evidence:
  - hierarchy cycles in `is_a` / `part_of` (including cross-hierarchy `skos:broader` cycles)
  - TBox domain / range violations on active relations
  - contradictions (`conflicts_with` alongside `same_as` / `is_a` / `part_of` / `fixes`)
  - stale local evidence references (`onto_evidence` pointing to deleted local notes)
  - near-duplicate concept labels (token permutations or non-digit 1-edit distance; skips `same_as` pairs)
  - approved concepts missing a definition
  - approved orphan concepts (0 active relations and 0 evidence)
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List, Set, Tuple

from . import onto as O
from .params import param

_HIERARCHY = ('is_a', 'part_of')
_COMPATIBLE = frozenset(('same_as', 'is_a', 'part_of', 'fixes'))

_STALE_WHERE = (
    "e.ref LIKE 'loc.%' AND NOT EXISTS ("
    "  SELECT 1 FROM notes n WHERE n.id = substr(e.ref, 5) AND n.deleted = 0"
    ")"
)


def _table_exists(db, name: str) -> bool:
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def _edit_dist_1_non_digit(a: str, b: str) -> bool:
    """True when two normalized strings differ by at most 1 character, ignoring pure digit differences
    (e.g. `http 401` vs `http 403`) and single-letter token differentiators (e.g. `module a` vs `module b`)."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diffs = [(i, x, y) for i, (x, y) in enumerate(zip(a, b)) if x != y]
        if len(diffs) != 1:
            return False
        idx, x, y = diffs[0]
        if x.isdigit() and y.isdigit():
            return False
        left_space = idx == 0 or a[idx - 1] == ' '
        right_space = idx == la - 1 or a[idx + 1] == ' '
        if left_space and right_space:
            return False
        return True
    short, long_ = (a, b) if la < lb else (b, a)
    i = j = 0
    diff_ch = ''
    while i < len(short) and j < len(long_):
        if short[i] == long_[j]:
            i += 1
            j += 1
        else:
            if diff_ch:
                return False
            diff_ch = long_[j]
            j += 1
    if not diff_ch:
        diff_ch = long_[-1]
    return not diff_ch.isdigit()


def _find_cycles(graph: Dict[str, List[str]]) -> List[List[str]]:
    """Find unique directed cycles (canonicalized) via an ITERATIVE 3-color DFS (explicit stack): a long is_a /
    part_of chain never hits Python's recursion limit."""
    color: Dict[str, int] = {}
    stack: List[str] = []
    pos: Dict[str, int] = {}
    seen: Set[Tuple[str, ...]] = set()
    cycles: List[List[str]] = []

    for root in sorted(graph):
        if color.get(root, 0) != 0:
            continue
        color[root] = 1
        pos[root] = 0
        stack.append(root)
        work = [(root, iter(graph.get(root, ())))]
        while work:
            u, kids = work[-1]
            pushed = False
            for v in kids:
                c = color.get(v, 0)
                if c == 1:
                    seg = stack[pos[v]:]
                    if seg:
                        m_idx = min(range(len(seg)), key=lambda i: seg[i])
                        canon = tuple(seg[m_idx:] + seg[:m_idx])
                        if canon not in seen:
                            seen.add(canon)
                            cycles.append(list(canon) + [canon[0]])
                elif c == 0:
                    color[v] = 1
                    pos[v] = len(stack)
                    stack.append(v)
                    work.append((v, iter(graph.get(v, ()))))
                    pushed = True
                    break
            if not pushed:
                work.pop()
                stack.pop()
                pos.pop(u, None)
                color[u] = 2
    return cycles


def _stale_evidence(store) -> List[Dict[str, str]]:
    """Rows in `onto_evidence` pointing to deleted/missing local notes (uses `notes` PK index)."""
    with store._tx() as db:
        if not _table_exists(db, 'onto_evidence'):
            return []
        rows = db.execute(f'SELECT e.object, e.ref, e.title FROM onto_evidence e WHERE {_STALE_WHERE}').fetchall()
    return [{'object': r['object'], 'ref': r['ref'], 'title': r['title']} for r in rows]


def clean_stale_evidence(store) -> int:
    """Remove `onto_evidence` rows pointing to deleted local notes; returns number of rows deleted."""
    where_del = _STALE_WHERE.replace('e.', 'onto_evidence.')
    with store._tx() as db:
        if not _table_exists(db, 'onto_evidence'):
            return 0
        n = db.execute(f'DELETE FROM onto_evidence WHERE {where_del}').rowcount
    if n:
        O.audit(store, 'ontology.clean_stale_evidence', {'count': int(n)})
    return int(n)


def audit(store) -> Dict[str, Any]:
    """Symbolic consistency audit of the local ontology (offline, read-only, no LLM).
    Returns {'ok': bool, 'issues': [...], 'summary': {'error', 'warning', 'info', 'stale_evidence', 'truncated'}}."""
    with store._tx() as db:
        if not _table_exists(db, 'onto_concept'):
            return {
                'ok': True,
                'issues': [],
                'summary': {'error': 0, 'warning': 0, 'info': 0, 'stale_evidence': 0, 'truncated': False},
            }
    data = O.listing(store)
    active_concepts = [k for k in data['concepts'] if k['status'] != O.REJECTED]
    active_relations = [r for r in data['relations'] if r['status'] != O.REJECTED]
    by_id = {k['id']: k for k in active_concepts}
    issues: List[Dict[str, Any]] = []
    counts = {'error': 0, 'warning': 0, 'info': 0}
    truncated = False
    max_issues = int(param('onto_audit_max_issues'))

    def record(code: str, level: str, title: str, objects: List[str], hint: str) -> None:
        nonlocal truncated
        counts[level] = counts.get(level, 0) + 1
        if len(issues) < max_issues:
            issues.append({'code': code, 'level': level, 'title': title, 'objects': objects, 'hint': hint})
        else:
            truncated = True

    # 1. TBox domain/range violations + build hierarchy graphs & pair map.
    h_graphs: Dict[str, Dict[str, List[str]]] = {t: defaultdict(list) for t in _HIERARCHY}
    combined_h: Dict[str, List[str]] = defaultdict(list)
    by_pair: Dict[frozenset, List[Dict[str, Any]]] = defaultdict(list)
    degree: Dict[str, int] = defaultdict(int)
    for r in active_relations:
        a, b = by_id.get(r['source']), by_id.get(r['target'])
        if a is None or b is None:
            continue
        degree[a['id']] += 1
        degree[b['id']] += 1
        by_pair[frozenset((a['id'], b['id']))].append(r)
        bad = O.check_domain(r['type'], a['class'], b['class'])
        if bad:
            record('schema_violation', 'error',
                   f"Schema violation: {a['label']} -{r['type']}-> {b['label']} ({bad})",
                   [r['id'], a['id'], b['id']],
                   'Reject the relation or update the concept class.')
        if r['type'] in h_graphs:
            h_graphs[r['type']][a['id']].append(b['id'])
            combined_h[a['id']].append(b['id'])

    # 2. Hierarchy cycles (per-type and cross-hierarchy for skos:broader acyclicity).
    recorded_cycles: Set[Tuple[str, ...]] = set()
    for rtype, graph in h_graphs.items():
        for path in _find_cycles(graph):
            recorded_cycles.add(tuple(path[:-1]))
            names = ' → '.join(by_id[i]['label'] for i in path if i in by_id)
            record('hierarchy_cycle', 'error', f'Hierarchy cycle ({rtype}): {names}',
                   list(dict.fromkeys(path)),
                   f'Remove or reverse one "{rtype}" relation to break the cycle.')
    for path in _find_cycles(combined_h):
        if tuple(path[:-1]) in recorded_cycles:
            continue
        names = ' → '.join(by_id[i]['label'] for i in path if i in by_id)
        record('hierarchy_cycle', 'error', f'Cross-hierarchy cycle (is_a / part_of): {names}',
               list(dict.fromkeys(path)),
               'Remove or reverse one is_a / part_of relation so skos:broader stays acyclic.')

    # 3. Contradictory relations on the same concept pair.
    for pair_ids, rels in by_pair.items():
        types = {r['type'] for r in rels}
        if 'conflicts_with' in types and (types & _COMPATIBLE):
            ordered = sorted(pair_ids)
            if len(ordered) < 2:
                continue
            la, lb = by_id[ordered[0]]['label'], by_id[ordered[1]]['label']
            clashing = ', '.join(sorted(types & _COMPATIBLE))
            record('contradiction', 'error',
                   f'Contradictory relations between "{la}" and "{lb}": conflicts_with + {clashing}',
                   [r['id'] for r in rels],
                   'Reject either conflicts_with or the opposing relation.')

    # 4. Stale evidence references (checked before O(N^2) near-duplicate scan so never truncated).
    stale = _stale_evidence(store)
    if stale:
        record('stale_evidence', 'warning',
               f'{len(stale)} stale evidence reference(s) point to deleted notes',
               sorted({s['object'] for s in stale})[:20],
               'Run "Clean stale references" to remove dead pointers.')

    # 5. Near-duplicate labels (skip pairs already linked with `same_as`, digit diffs, and 1-char differentiators).
    normed = [(k, O.norm(k['label'])) for k in active_concepts]
    for i in range(len(normed)):
        ka, na = normed[i]
        ta = sorted(na.split())
        for j in range(i + 1, len(normed)):
            kb, nb = normed[j]
            tb = sorted(nb.split())
            if not na or not nb:
                continue
            pair_types = {r['type'] for r in by_pair.get(frozenset((ka['id'], kb['id'])), ())}
            if 'same_as' in pair_types:
                continue
            same_tokens = len(ta) >= 2 and ta == tb and na != nb
            close_spell = len(na) >= 6 and len(nb) >= 6 and _edit_dist_1_non_digit(na, nb)
            if same_tokens or close_spell:
                record('near_duplicate', 'warning',
                       f'Possible duplicate concepts: "{ka["label"]}" and "{kb["label"]}"',
                       [ka['id'], kb['id']],
                       'Merge them into one concept and keep the other name as a synonym, or add same_as.')

    # 6. Approved concepts missing definition or completely isolated (orphans).
    for k in active_concepts:
        if k['status'] != O.APPROVED:
            continue
        if not str(k.get('definition') or '').strip():
            record('missing_definition', 'warning',
                   f'Approved concept "{k["label"]}" has no definition',
                   [k['id']],
                   'Edit the concept to add a short one-sentence definition.')
        if degree.get(k['id'], 0) == 0 and not (k.get('evidence') or ()):
            record('orphan', 'info',
                   f'Approved concept "{k["label"]}" has no relations and no evidence',
                   [k['id']],
                   'Run "Link notes offline" or run Propose to connect it to notes and concepts.')

    summary = {
        'error': counts['error'],
        'warning': counts['warning'],
        'info': counts['info'],
        'stale_evidence': len(stale),
        'truncated': truncated,
        'max_issues': max_issues,
    }
    return {'ok': counts['error'] == 0, 'issues': issues, 'summary': summary}


_FEEDBACK_CODES = frozenset(('schema_violation', 'hierarchy_cycle', 'contradiction', 'near_duplicate', 'missing_definition'))


def feedback_for_llm(store, *, max_items: int = 8) -> Tuple[str, int]:
    """Compact digest of active O4 audit issues to feed back into Propose LLM prompts.
    Returns ('', 0) when the ontology has no actionable pitfalls so healthy runs send zero extra tokens."""
    from .store import redact_local

    res = audit(store)
    picked = [m for m in res.get('issues') or () if m.get('code') in _FEEDBACK_CODES][:max(1, int(max_items))]
    if not picked:
        return '', 0
    lines = ['Known ontology issues from previous checks (avoid repeating these pitfalls):']
    for m in picked:
        lines.append(f"- [{m['level']}] {redact_local(m['title'])[0]}")
    return '\n'.join(lines), len(picked)
