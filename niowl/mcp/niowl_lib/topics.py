"""Topic model ("word of mouth" keywords, k-means topics, entities, related notes) and the knowledge graph.
"""
import threading
import time
import math as _math
import operator as _operator
import random as _random
import re as _re
from collections import Counter as _Counter, defaultdict as _defaultdict

from .config import ENTRY, key
from .params import param, view_load

# Every tunable number (vocabulary, rounds, seed, graph sizes, ...) is in params.json; read with view_load().


def _tx_stopwords() -> frozenset:
    try:
        lines = ENTRY.with_name('niowl_stopwords.txt').read_text(encoding='utf-8').splitlines()
    except OSError:
        return frozenset()
    return frozenset(w for ln in lines if not ln.lstrip().startswith('#') for w in ln.split())
_TX_STOP = _tx_stopwords()
# Month names (short / full, Indonesian + English) are not topic words; they stay searchable. Same as teks.STOP_TOPIK.
_TX_STOP_TOPIC = frozenset("jan feb mar apr mei jun jul agu agt ags sep okt nov des may aug oct dec januari februari maret april juni juli agustus september oktober november desember january february march june july august october december".split())
# Raw ids (UUID, long hex hashes) are not useful entity chips. Same as teks._ID_MENTAH.
_TX_RAW_ID = _re.compile(r'^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{16,})$')
_TX_TOKEN = _re.compile(r"[^\W\d_][\w\-]*[^\W_]|[^\W\d_]{2,}")
_TX_INLINE = _re.compile(r"`([^`\n]{2,80})`")
_TX_FENCE = _re.compile(r"```.*?```", _re.S)
_TX_IDENT = _re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-/]*[A-Za-z0-9_]$")
_TX_PLAIN_ENTITY = _re.compile(
    r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b|\b[\w\-]+\.(?:py|md|js|ts|json|sql|sh|ps1|yml|yaml|csv|toml)\b")


def tx_no_code(text: str) -> str:
    """Text without fenced code (code is not keyword material; names inside are taken as entities)."""
    return _TX_FENCE.sub(' ', str(text or ''))


def tx_tokens(text: str) -> list:
    """Lower-case tokens without stop words (Indonesian + English), pure numbers and 1-2 letter tokens; snake_case
    stays one token. Same as teks.token in NIRINA."""
    out = []
    for t in _TX_TOKEN.findall(str(text or '')):
        t = t.lower().strip('-_')
        if len(t) < 3 or t in _TX_STOP or t.isdigit():
            continue
        out.append(t)
    return out


def tx_bigrams(tok) -> list:
    return [f'{a} {b}' for a, b in zip(tok, tok[1:]) if a != b and '_' not in a and '_' not in b]


def tx_entities(text: str) -> list:
    """Technical names: inline code that looks like an identifier (`fact_zone_visit`, `runner.py`) plus snake_case and
    file names in plain text. Lower case, unique, in order of appearance. Same as teks.entitas in NIRINA."""
    text = str(text or '')
    out = []
    for m in _TX_INLINE.finditer(text):
        s = m.group(1).strip()
        if _TX_IDENT.match(s) and len(s) <= 60 and not s.isdigit():
            out.append(s.lower())
    for m in _TX_PLAIN_ENTITY.finditer(tx_no_code(text)):
        out.append(m.group(0).lower())
    return list(dict.fromkeys(h for h in out if len(h) >= 3 and not _TX_RAW_ID.match(h)))


def _tx_dot(idx: tuple, val: tuple, dense: list) -> float:
    """Dot product of a sparse vector (indexes, values) with a dense list, with C-level loops."""
    if not idx:
        return 0.0
    return sum(map(_operator.mul, val, map(dense.__getitem__, idx)))


def _tx_kmeans(vecs: list, k: int, dim: int, deadline: float = None, seed: int = 7, rounds: int = 40) -> list:
    """Cosine k-means on unit sparse vectors [(indexes, values)...] with a seeded k-means++ start (stable results).
    Refinement stops at `deadline` (the labels so far are kept)."""
    n = len(vecs)
    rng = _random.Random(seed)

    def dense(v):
        d = [0.0] * dim
        for i, x in zip(*v):
            d[i] = x
        return d
    centres = [dense(vecs[rng.randrange(n)])]
    best = [1.0 - _tx_dot(i, x, centres[0]) for i, x in vecs]
    for _ in range(1, k):
        dist = [max(0.0, b) for b in best]
        tot = sum(dist)
        if tot > 0:
            r, acc, pick = rng.random() * tot, 0.0, n - 1
            for i, d in enumerate(dist):
                acc += d
                if acc >= r:
                    pick = i
                    break
        else:
            pick = rng.randrange(n)
        c = dense(vecs[pick])
        centres.append(c)
        best = [min(b, 1.0 - _tx_dot(i, x, c)) for b, (i, x) in zip(best, vecs)]
    label = [0] * n
    ks = range(k)
    for it in range(rounds):
        new = []
        for i, x in vecs:
            dots = [_tx_dot(i, x, c) for c in centres]
            new.append(max(ks, key=dots.__getitem__))
        if it > 0 and new == label:
            break
        label = new
        if deadline is not None and time.time() > deadline:
            break
        accs = [[0.0] * dim for _ in ks]
        counts = [0] * k
        for (i, x), lab in zip(vecs, label):
            counts[lab] += 1
            acc = accs[lab]
            for j, v in zip(i, x):
                acc[j] += v
        for j in ks:
            if counts[j]:
                norm = _math.sqrt(sum(map(_operator.mul, accs[j], accs[j]))) or 1.0
                centres[j] = [x / norm for x in accs[j]]
    return label


def tx_topic_count(n: int, max_topics: int) -> int:
    if n < 4:
        return 1
    return int(max(2, min(max_topics, round(_math.sqrt(n / 1.5)))))


def _tx_empty() -> dict:
    return {'basis': 'empty', 'topics': [], 'cloud': [], 'docs': {}, 'ids': [], 'vecs': [], 'post': {}}


def tx_model(notes: list, max_topics: int = None, deadline: float = None, p: dict = None) -> dict:
    """Topic model of the notes (newest first): keywords per note, k-means topics with c-TF-IDF labels, the global
    cloud, and the note vectors + inverted index used by tx_related (related notes are computed per request, not for
    every pair). Note dicts need id, title, body; created/kind/project are carried along."""
    p = p or view_load()
    max_topics = p['max_topics'] if max_topics is None else max_topics
    n = len(notes)
    ids = [x['id'] for x in notes]
    if not n:
        return _tx_empty()
    tok_doc, ent_doc = [], []
    for d in notes:
        t = [x for x in tx_tokens(tx_no_code(f"{d.get('title') or ''}\n{d.get('body') or ''}")) if x not in _TX_STOP_TOPIC]
        tok_doc.append(t + tx_bigrams(t))
        ent_doc.append(tx_entities(d.get('body') or ''))
    df = _Counter()
    for t in tok_doc:
        df.update(set(t))
    vocab = [w for w, c in df.items() if (' ' not in w or c >= 2)]
    idf = {w: _math.log((n + 1) / (df[w] + 1)) + 1.0 for w in vocab}
    weights = []
    for t in tok_doc:
        tf = _Counter(w for w in t if w in idf)
        weights.append({w: (1 + _math.log(c)) * idf[w] for w, c in tf.items()})
    keywords = []
    for b in weights:
        ranked = sorted(b.items(), key=lambda kv: -kv[1] * (1.25 if ' ' in kv[0] else 1.0))
        pick = []
        for w, _ in ranked:
            if any(w in p.split(' ') for p in pick if ' ' in p):
                continue
            pick.append(w)
            if len(pick) >= p['topic_words_per_note']:
                break
        keywords.append(pick)
    features = [w for w, _ in sorted(((w, df[w]) for w in vocab), key=lambda kv: -kv[1])[:p['topic_vocabulary']]]
    index = {w: i for i, w in enumerate(features)}
    vecs = []
    for b in weights:
        v = [(index[w], x) for w, x in b.items() if w in index]
        norm = _math.sqrt(sum(x * x for _, x in v)) or 1.0
        vecs.append((tuple(i for i, _ in v), tuple(x / norm for _, x in v)))
    k = min(tx_topic_count(n, max_topics), n)
    label = _tx_kmeans(vecs, k, max(1, len(features)), deadline, seed=p['kmeans_seed'],
                       rounds=p['kmeans_rounds']) if k > 1 else [0] * n
    tf_topic = _defaultdict(_Counter)
    for i, b in enumerate(weights):
        tf_topic[label[i]].update(b)
    present = _Counter()
    for c in tf_topic.values():
        present.update(set(w for w, v in c.items() if v > 0))
    jt = max(1, len(tf_topic))
    order = sorted(tf_topic, key=lambda j: -sum(1 for x in label if x == j))
    new_id = {j: i for i, j in enumerate(order)}
    topics = []
    for j in order:
        c = tf_topic[j]
        score = {w: v * _math.log(1 + jt / present[w]) for w, v in c.items()}
        words = sorted(score.items(), key=lambda kv: -kv[1])[:p['topic_words']]
        title_words = []
        for w, _ in words:
            if any(w in p.split(' ') or p in w.split(' ') for p in title_words):
                continue
            title_words.append(w)
            if len(title_words) >= 3:
                break
        members = [ids[i] for i in range(n) if label[i] == j]
        ent = _Counter(e for i in range(n) if label[i] == j for e in ent_doc[i])
        top = words[0][1] if words else 1.0
        topics.append({'id': new_id[j], 'label': ' · '.join(title_words) or 'Other', 'count': len(members),
                       'words': [{'t': w, 'w': round(v / top, 4)} for w, v in words],
                       'entities': [e for e, _ in ent.most_common(12)], 'members': members,
                       'last': max((notes[i].get('created') or 0) for i in range(n) if label[i] == j)})
    total = _Counter()
    for b in weights:
        total.update(b)
    cloud_ = total.most_common(p['topic_cloud_words'])
    top = cloud_[0][1] if cloud_ else 1.0
    cloud = [{'t': w, 'w': round(v / top, 4)} for w, v in cloud_]
    post = _defaultdict(list)                      # inverted index: feature -> [(note index, value)]
    for di, (idx, val) in enumerate(vecs):
        for i, x in zip(idx, val):
            post[i].append((di, x))
    docs = {ids[i]: {'topic': new_id[label[i]], 'keywords': keywords[i], 'entities': ent_doc[i][:12],
                     'title': notes[i].get('title') or '', 'created': notes[i].get('created'),
                     'kind': notes[i].get('kind') or 'note', 'project': notes[i].get('project') or ''}
            for i in range(n)}
    return {'basis': 'words', 'topics': topics, 'cloud': cloud, 'docs': docs, 'ids': ids, 'vecs': vecs,
            'post': dict(post)}


def _tx_scores(model: dict, di: int) -> dict:
    """Cosine of note `di` with every note sharing a feature: {note index: score} (cost = sum of the postings of its
    features, never all pairs)."""
    acc = _defaultdict(float)
    post = model['post']
    idx, val = model['vecs'][di]
    for i, x in zip(idx, val):
        for dj, y in post.get(i, ()):
            acc[dj] += x * y
    acc.pop(di, None)
    return acc


def tx_related(model: dict, note_id: str, limit: int = None, minimum: float = None) -> list:
    """Most similar notes to one note (cosine of TF-IDF vectors, as NIRINA's terkait): [{'id', 'score'}]."""
    limit = param('related_notes') if limit is None else limit
    minimum = param('related_min') if minimum is None else minimum
    ids = model.get('ids') or []
    try:
        di = ids.index(note_id)
    except ValueError:
        return []
    acc = _tx_scores(model, di)
    best = sorted(((s, dj) for dj, s in acc.items() if s > minimum), key=lambda p: (-p[0], p[1]))[:limit]
    return [{'id': ids[dj], 'score': round(s, 3)} for s, dj in best]


def _tx_similar_edges(model: dict, chosen: list, threshold: float = None, per_note: int = None) -> list:
    """"Very similar" edges among the drawn notes: cosine >= threshold, each note keeping its `per_note` strongest
    (NIRINA ranks against every note; here against the drawn ones, so an edge can appear where NIRINA has five
    stronger matches among older notes that are not drawn). Candidates come from an exact prefix filter: a pair can
    only reach `threshold` when it shares one of the rarer features of the first note, because the common-feature
    tail of a unit vector is kept below `threshold`."""
    threshold = param('graph_similar') if threshold is None else threshold
    per_note = param('related_notes') if per_note is None else per_note
    ids, vecs = model.get('ids') or [], model.get('vecs') or []
    pos = {k: i for i, k in enumerate(ids)}
    want = sorted({pos[k] for k in chosen if k in pos})
    post = _defaultdict(list)
    for di in want:
        for f in vecs[di][0]:
            post[f].append(di)
    dim = max(post, default=0) + 1
    best = _defaultdict(list)
    for di in want:
        idx, val = vecs[di]
        feats = sorted(zip(idx, val), key=lambda fv: len(post[fv[0]]))
        sq, cut = 0.0, len(feats)
        for j in range(len(feats) - 1, -1, -1):
            if sq + feats[j][1] ** 2 >= threshold ** 2:
                break
            sq += feats[j][1] ** 2
            cut = j
        cand = {dj for f, _ in feats[:cut] for dj in post[f] if dj > di}    # each pair once (scores are symmetric)
        if not cand:
            continue
        q = [0.0] * dim
        for i, x in zip(idx, val):
            q[i] = x
        for dj in cand:
            sc = _tx_dot(*vecs[dj], q)
            if sc >= threshold:
                best[di].append((sc, dj))
                best[dj].append((sc, di))
    keep = {di: {dj for _, dj in sorted(lst, key=lambda p: (-p[0], p[1]))[:per_note]} for di, lst in best.items()}
    edges = []
    for di, lst in best.items():
        for sc, dj in lst:
            if dj in keep[di] and ids[di] < ids[dj]:
                edges.append({'a': f'n:{ids[di]}', 'b': f'n:{ids[dj]}', 'kind': 'similar', 'score': round(sc, 3)})
    return edges


def tx_topics_view(model: dict) -> dict:
    """Shape for the Topics view: topics with their notes (newest first) and the global cloud."""
    docs = model.get('docs') or {}
    out = []
    for t in model.get('topics') or []:
        ordered = sorted((m for m in t['members'] if m in docs), key=lambda m: -(docs[m].get('created') or 0))
        notes = [{'id': m, 'title': docs[m]['title'], 'created': docs[m]['created'], 'kind': docs[m]['kind']}
                 for m in ordered]
        out.append({**{k: v for k, v in t.items() if k != 'members'}, 'notes': notes})
    return {'basis': model.get('basis'), 'topics': out, 'cloud': model.get('cloud') or [], 'count': len(docs)}


def tx_graph(model: dict) -> dict:
    """Knowledge graph from the topic model: topic, keyword, entity and note nodes; topic_keyword, member, keyword,
    entity and similar edges. Trimmed to stay readable; what was left out is reported in `trimmed`."""
    docs = model.get('docs') or {}
    nodes, edges, seen = [], [], set()
    p = view_load()

    def add(nid, **kv):
        if nid not in seen:
            seen.add(nid)
            nodes.append({'id': nid, **kv})
    newest = sorted(docs, key=lambda k: -(docs[k].get('created') or 0))[:p['graph_max_notes']]
    chosen = set(newest)
    for t in model.get('topics') or []:
        tid = f"t:{t['id']}"
        add(tid, kind='topic', label=t['label'], weight=t['count'], topic=t['id'])
        for kw in t['words'][:p['graph_words_per_topic']]:
            kid = f"k:{kw['t']}"
            add(kid, kind='keyword', label=kw['t'], weight=round(1 + kw['w'] * 4, 2), topic=t['id'])
            edges.append({'a': tid, 'b': kid, 'kind': 'topic_keyword'})
    hits = _Counter(e for k in chosen for e in docs[k].get('entities') or [])
    entities = {e for e, _ in hits.most_common(p['graph_max_entities'])}
    kw_nodes = {x['label'] for x in nodes if x['kind'] == 'keyword'}
    for k in newest:
        d = docs[k]
        nid = f'n:{k}'
        add(nid, kind='note', label=d['title'], weight=1, topic=d['topic'], note=k, created=d.get('created'),
            note_kind=d.get('kind') or 'note')
        edges.append({'a': nid, 'b': f"t:{d['topic']}", 'kind': 'member'})
        for w in d.get('keywords') or []:
            if w in kw_nodes:
                edges.append({'a': nid, 'b': f'k:{w}', 'kind': 'keyword'})
        for e in d.get('entities') or []:
            if e in entities:
                add(f'e:{e}', kind='entity', label=e, weight=hits[e], topic=None)
                edges.append({'a': nid, 'b': f'e:{e}', 'kind': 'entity'})
    edges.extend(_tx_similar_edges(model, newest, p['graph_similar'], p['related_notes']))
    count = _Counter(x['kind'] for x in nodes)
    return {'nodes': nodes, 'edges': edges, 'count': dict(count), 'basis': model.get('basis'),
            'trimmed': {'notes': max(0, len(docs) - len(newest)), 'entities': max(0, len(hits) - len(entities))}}
_TX_CACHE = {}                   # store path -> (key, model): the last model built (may be stale)
_TX_RUNNING = set()
_TX_DIRTY = set()
_TX_EVENTS = {}
_TX_BUILDING = {}                # store path -> key of the build in progress
_TX_LOCK = threading.Lock()


def _tx_key(store: 'LocalStore') -> tuple:
    v = view_load()
    model_params = tuple(sorted((k, x) for k, x in v.items() if k.startswith(('topic_', 'kmeans_', 'max_'))))
    return (store.revision(), model_params), v


def _tx_worker(store: 'LocalStore', path: str) -> None:
    while True:
        try:
            key, v = _tx_key(store)
            with _TX_LOCK:
                _TX_DIRTY.discard(path)
                _TX_BUILDING[path] = key
            model = tx_model(store.all_notes(v['max_notes']), v['max_topics'], deadline=time.time() + v['topics_time_cap'],
                             p=v)
        except Exception as e:                       # never leave readers waiting: an empty model with the reason
            key, model = None, dict(_tx_empty(), error=f'Topics could not be computed ({type(e).__name__}).')
        with _TX_LOCK:
            _TX_CACHE[path] = (key, model)
            if path in _TX_DIRTY:
                continue
            _TX_RUNNING.discard(path)
            _TX_BUILDING.pop(path, None)
            ev = _TX_EVENTS.pop(path, None)
        if ev:
            ev.set()
        return


def tx_model_for(store: 'LocalStore', wait: float = 0.0) -> tuple:
    """(model or None, updating). The model of the current store revision when cached; otherwise one background
    build per store starts (single flight; a change during the build queues one more) and the last model is returned
    at once, or after up to `wait` seconds when a fresh one arrives. Readers are never blocked by a rebuild."""
    path = str(store.path)
    key, _ = _tx_key(store)
    with _TX_LOCK:
        hit = _TX_CACHE.get(path)
        if hit and hit[0] == key:
            return hit[1], False
        if path in _TX_RUNNING:
            if _TX_BUILDING.get(path) != key:       # the build in progress is older: queue one more
                _TX_DIRTY.add(path)
        else:
            _TX_RUNNING.add(path)
            _TX_EVENTS[path] = threading.Event()
            threading.Thread(target=_tx_worker, args=(store, path), daemon=True, name='niowl-topics').start()
        ev = _TX_EVENTS.get(path)
    if wait > 0 and ev is not None and ev.wait(wait):
        with _TX_LOCK:
            hit = _TX_CACHE.get(path)
        if hit and hit[0] == key:
            return hit[1], False
    with _TX_LOCK:
        hit = _TX_CACHE.get(path)
    return (hit[1] if hit else None), True
