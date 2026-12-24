"""JSON API of the local page (/api/...).
"""

from .config import VERSION
from .client import ApiError, NotPaired, Unreachable
from .store import LOCAL_PREFIX, sync_notes
from . import onto, onto_search
from .onto_jobs import ui_api_onto
from .params import param, view_payload, view_save
from .topics import tx_entities, tx_graph, tx_model_for, tx_related, tx_topics_view
from .page import _ui_concept, _ui_date, _ui_hit, _ui_nirina_state, _ui_remote_hit, _ui_remote_item
from .ai_jobs import ui_api_ai

# Page timings and sizes (params.json group "page"/"ontology") sent with /api/status, read by the page scripts.
UI_PARAMS = ('ui_results_page', 'ui_poll_ms', 'ui_ai_poll_ms', 'ui_onto_poll_ms', 'ui_status_refresh',
             'onto_changelog_rows')

def ui_api(c: 'Client', store: 'LocalStore', method: str, path: str, query: dict, body: dict):
    """(status, data) of one page API call."""
    import re
    if path.startswith('/api/ai/'):
        r = ui_api_ai(c, store, method, path, query, body)
        return r if r is not None else (404, {'error': 'Not found.'})
    if path == '/api/onto' or path.startswith('/api/onto/'):
        return ui_api_onto(c, store, method, path, query, body)
    if path == '/api/health':
        return 200, {'niowl': True, 'version': VERSION}
    if path == '/api/status' and method == 'GET':
        state = _ui_nirina_state(c, store)
        cn = store.counts()
        return 200, {**cn, 'store': str(store.path), 'version': VERSION, 'projects': store.projects(),
                     'nirina': {'paired': state != 'unpaired', 'state': state, 'url': c.url},
                     'ui': {k: param(k) for k in UI_PARAMS}}
    if path == '/api/search' and method == 'GET':
        q = str(query.get('q') or '')[:param('query_max_chars')]
        kind = query.get('kind') if query.get('kind') in ('note', 'artifact') else None
        project = str(query.get('project') or '')[:param('note_max_project')] or None
        newest = query.get('sort') == 'newest'
        bawaan = param('page_search_default')
        limit = max(1, min(int(query.get('limit') or bawaan) if str(query.get('limit') or '').isdigit() else bawaan,
                           param('page_search_max')))
        since, until = _ui_date(query.get('since')), _ui_date(query.get('until'), end=True)
        remote, note, answer = None, '', {}
        want_remote = bool(q) and query.get('remote') != '0' and kind is None and not project
        if want_remote and c.token() and (since is not None or until is not None):
            want_remote = False             # NIRINA search has no date filter: local notes only, all of them
            note = 'Date filter: notes on this PC only (NIRINA results cannot be filtered by date).'
        if want_remote and c.token():
            if _ui_nirina_state(c, store) == 'online':
                try:
                    r = c.call('GET', 'search', params={'q': q, 'source': 'all', 'limit': min(limit, param('search_max_hits'))})
                    remote = [_ui_remote_hit(h) for h in r.get('hits') or [] if isinstance(h, dict)]
                    answer = {'concepts': [_ui_concept(x, 'nirina') for x in r.get('concepts') or [] if isinstance(x, dict)],
                              'also_searched': [str(x) for x in r.get('also_searched') or [] if isinstance(x, str)]}
                except (Unreachable, ApiError, NotPaired) as e:
                    note = f'NIRINA results are not available right now ({getattr(e, "message", "") or "not reachable"}).'
            else:
                note = 'NIRINA is not running: notes on this PC only.'
        oc = onto_search.context(store, q)            # approved local concepts named in q (switch: onto_in_search)
        notes = store.search(q, limit, kind=kind, project=project, newest=newest, since=since, until=until,
                             skip_synced=remote is not None, alternatives=oc['alternatives'],
                             boost=list(oc['evidence']),
                             neighbor_boost=list(oc.get('neighbor_evidence') or ()))
        words = re.findall(r'\w+', q, re.UNICODE)[:12]
        answer = onto_search.merge(answer, [_ui_concept(x, 'local') for x in onto_search.concepts_out(oc['concepts'])],
                                   oc['also'])
        extra = [' '.join(re.findall(r'\w+', n, re.UNICODE)) for n in oc['also']]     # other names highlighted too,
        marks = words + [w for w in dict.fromkeys(extra) if w and w not in words]      # each as one phrase
        return 200, {'query': q, 'words': marks, 'hits': [_ui_hit(n, words, oc['also']) for n in notes],
                     'remote': remote, 'remote_note': note, 'concepts': answer.get('concepts') or [],
                     'also_searched': answer.get('also_searched') or []}
    if path in ('/api/topics', '/api/graph') and method == 'GET':
        model, updating = tx_model_for(store, wait=param('topics_wait'))
        if model is None:
            return 200, {'updating': True, 'topics': [], 'cloud': [], 'count': 0, 'nodes': [], 'edges': []}
        out = tx_topics_view(model) if path == '/api/topics' else tx_graph(model)
        if path == '/api/graph':
            onto.graph_layer(out, onto.listing(store))
        return 200, dict(out, updating=updating, error=model.get('error') or '')
    if path == '/api/view' and method == 'GET':
        return 200, view_payload()
    if path == '/api/item' and method == 'GET':
        iid = str(query.get('id') or '')
        if not iid.startswith(LOCAL_PREFIX):
            return _ui_remote_item(c, store, iid)
        n = store.get(iid)
        if n is None:
            return 404, {'error': 'Not found.'}
        out = {k: n.get(k) for k in ('id', 'title', 'body', 'sources', 'tags', 'project', 'client', 'kind', 'url',
                                     'created', 'sync_state', 'remote_id', 'sync_error')}
        out['keywords'], out['entities'], out['related'] = [], tx_entities(n.get('body') or '')[:12], []
        model, out['updating'] = tx_model_for(store)            # never waits: the last model, even if stale
        d = ((model or {}).get('docs') or {}).get(iid)
        if d:
            docs = model['docs']
            out['keywords'], out['entities'] = d['keywords'], d['entities'] or out['entities']
            out['related'] = [{'id': r['id'], 'title': docs[r['id']]['title'], 'score': r['score']}
                              for r in tx_related(model, iid) if r['id'] in docs and store.get(r['id']) is not None]
        return 200, out
    if method != 'POST':
        return 404, {'error': 'Not found.'}
    if path == '/api/save':
        try:
            r = store.save(title=str(body.get('title') or ''), body=str(body.get('body') or ''),
                           tags=[str(t) for t in body.get('tags') or [] if isinstance(t, str)],
                           sources=[str(s) for s in body.get('sources') or [] if isinstance(s, str)],
                           project=str(body.get('project') or ''), client='niowl-page')
        except ValueError as e:
            return 400, {'error': str(e)}
        sync = sync_notes(c, store) if c.token() else None
        return 200, {**r, 'synced': bool(sync and sync.get('pushed'))}
    if path == '/api/delete':
        st = store.delete(str(body.get('id') or ''))
        if st == 'missing':
            return 404, {'error': 'Not found.'}
        if st == 'queued' and c.token():
            sync_notes(c, store)
        return 200, {'deleted': True, 'nirina': st == 'queued'}
    if path == '/api/view':
        try:
            view_save(body.get('settings') if isinstance(body.get('settings'), dict) else {})
            return 200, view_payload()
        except ValueError as e:
            return 400, dict({'error': str(e)}, **({'field': e.field} if getattr(e, 'field', '') else {}))
    if path == '/api/sync':
        if not c.token():
            return 409, {'error': 'Not connected to NIRINA. Ask your agent to run niowl_status to pair (NIRINA must run).'}
        if _ui_nirina_state(c, store, fresh=True) == 'offline':
            return 503, {'error': 'NIRINA is not running right now. Waiting notes are copied when it runs again.'}
        return 200, sync_notes(c, store)
    return 404, {'error': 'Not found.'}
