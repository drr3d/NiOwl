"""Ontology proposal runs and AI checks of uncertain alignment pairs in the background (one of each per store, both
with progress and Cancel) and the /api/onto/... routes of the local page.

The engine is Claude Code CLI or the own API key (the NIRINA engine only answers questions, it cannot judge a term).
Run sizes and the stop-after-failures limit are params.json values (group "ontology").
"""
import json
import os
import secrets
import threading
import time
from pathlib import Path

from . import onto as O, onto_align, onto_audit, onto_export, onto_populate, onto_view
from .ai_config import AI_LABELS, AiError, ai_limits, ai_load_settings
from .ai_engines import _ai_kill, ai_available, ai_find_claude, ai_run_api, ai_run_claude
from .params import param, view_load
from .topics import tx_model_for

ONTO_ENGINES = ('claude_cli', 'api_key')
_RUNS: dict = {}                             # store path -> the last run of that store
_LOCK = threading.Lock()


class _Stop(Exception):
    """The engine failed too often in a row: stop the whole run."""


def _ready(c, store, settings: dict) -> dict:
    """Readiness of the two engines this tab can use. Never asks NIRINA (the NIRINA engine is not offered here, and
    the page polls this while a run goes)."""
    out = {'claude_cli': (True, '') if ai_find_claude(settings) else (False, 'Claude Code CLI not found.')}
    out['api_key'] = ai_available(None, None, settings, only=('api_key',))['api_key']
    return out


def engines(c, store, settings: dict) -> list:
    avail = _ready(c, store, settings)
    return [{'id': e, 'label': AI_LABELS[e], 'ok': avail[e][0], 'why': avail[e][1]} for e in ONTO_ENGINES]


def pick(c, store, settings: dict, wanted: str = None) -> str:
    if wanted in ONTO_ENGINES:
        return wanted
    if settings['engine'] in ONTO_ENGINES:
        return settings['engine']
    avail = _ready(c, store, settings)
    for e in settings['order']:
        if e in ONTO_ENGINES and avail[e][0]:
            return e
    raise AiError('Proposing needs Claude Code CLI or your own API key (Settings). The NIRINA engine cannot be used here.')


def _last_path(store) -> Path:
    return Path(store.path).with_name('onto_last.json')


def last(store):
    try:
        v = json.loads(_last_path(store).read_text(encoding='utf-8'))
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


def run_view(store):
    with _LOCK:
        run = _RUNS.get(str(store.path))
    if run is None:
        return None
    out = {k: run[k] for k in ('id', 'state', 'stage', 'engine', 'label', 'started', 'result', 'error')}
    out['stopping'] = run['alive'] and run['state'] != 'running'     # cancelled, worker still finishing a call
    return out


def start(c, store, engine: str = None, popen=None, http=None) -> dict:
    """Start one proposal run for this store in the background (one at a time per store)."""
    settings = ai_load_settings()
    eng = pick(c, store, settings, engine)
    if popen is None and http is None:
        ok, why = _ready(c, store, settings)[eng]
        if not ok:
            raise AiError(f'{AI_LABELS[eng]} is not ready: {why}')
    p = view_load()
    path = str(store.path)
    run = {'id': secrets.token_hex(8), 'state': 'running', 'stage': 'Reading the topics…', 'engine': eng,
           'label': AI_LABELS[eng], 'started': time.time(), 'result': None, 'error': '', 'proc': None,
           'cancelled': False, 'alive': True}
    with _LOCK:
        old = _RUNS.get(path)
        if old is not None and old['alive']:          # busy until the worker exits, also after a cancel
            raise AiError('A proposal run is already going. Wait for it or cancel it.' if old['state'] == 'running'
                          else 'The cancelled run is still stopping; try again in a moment.')
        _RUNS[path] = run
    fails = [0]

    def llm(system, user, items=1):
        if run['cancelled']:
            raise O.Cancelled()
        n = max(1, int(items or 1))
        call = dict(settings)
        if n > 1:                                 # a group: more time and a longer answer, within the form limits
            call['timeout'] = min(ai_limits()['timeout'][1], settings['timeout'] + p['onto_seconds_per_item'] * (n - 1))
            call['max_tokens'] = min(ai_limits()['max_tokens'][1],
                                     max(settings['max_tokens'], p['onto_tokens_per_item'] * n + 200))
        try:
            text = ai_run_claude(system, user, call, job=run, popen=popen) if eng == 'claude_cli' \
                else ai_run_api(system, user, call, http=http)
        except AiError as e:
            if run['cancelled']:
                raise O.Cancelled()
            if n == 1:                            # a failed group is split, not an engine failure in a row
                fails[0] += 1
                if fails[0] >= p['onto_stop_after']:
                    raise _Stop(str(e))
            raise
        if run['cancelled']:                          # an answer that arrives after Cancel is dropped
            raise O.Cancelled()
        fails[0] = 0
        return text
    llm.takes_items = True

    def work():
        try:
            model, _ = tx_model_for(store, wait=max(30.0, p['topics_time_cap'] + 5))
            if model is None:
                raise AiError('The topics could not be built yet; try again in a moment.')
            if model.get('error'):
                raise AiError(f"The topics could not be built ({model['error']}), so there are no terms to judge.")
            res = O.run(store, model, search=lambda term: store.search(term, p['onto_evidence'] + 2), llm=llm,
                        engine=eng, job_id=run['id'], cancelled=lambda: run['cancelled'],
                        progress=lambda t: run.update(stage=t), stop_errors=(_Stop,),
                        max_candidates=p['onto_candidates'], max_pairs=p['onto_pairs'], evidence=p['onto_evidence'],
                        batch_terms=p['onto_batch_terms'], batch_pairs=p['onto_batch_pairs'])
            run.update(state='done', result=res, stage='Done.')
        except O.Cancelled:
            run.update(state='cancelled', error='Cancelled.')
        except _Stop as e:
            run.update(state='error', error=f'Stopped: {AI_LABELS[eng]} failed {p["onto_stop_after"]} times in a row ({e}).')
        except AiError as e:
            run.update(state='cancelled' if run['cancelled'] else 'error', error=str(e))
        except Exception as e:                       # never leave a run "running"
            run.update(state='error', error=f'Unexpected error ({type(e).__name__}).')
        done = {k: run[k] for k in ('state', 'engine', 'label', 'started', 'result', 'error')}
        done['finished'] = time.time()
        try:
            with _LOCK:
                if _RUNS.get(path) is run:            # a newer run owns the summary file
                    tmp = _last_path(store).with_name(f"onto_last.{run['id']}.tmp")
                    tmp.write_text(json.dumps(done), encoding='utf-8')
                    os.replace(tmp, _last_path(store))
        except OSError:
            pass

    def worker():
        try:
            work()
        finally:
            run['alive'] = False
    threading.Thread(target=worker, daemon=True, name='niowl-onto').start()
    return run_view(store)


def cancel(store) -> bool:
    with _LOCK:
        run = _RUNS.get(str(store.path))
    return _cancel_job(run)


def _cancel_job(run) -> bool:
    if run is None or run['state'] != 'running':
        return False
    run['cancelled'] = True
    run.update(state='cancelled', error='Cancelled.')
    proc = run.get('proc')
    if proc is not None:
        _ai_kill(proc)
    return True


# ------------------------------------------------------------------------------------------------------- AI check
# "Ask AI on uncertain pairs": one background job per store (like Propose: progress, Cancel, summary file). Every
# verdict is stored at once (onto_align.save_verdict), so a failure or Cancel keeps the verdicts already collected.
_ORACLE: dict = {}                           # store path -> the last AI check of that store


def _oracle_last_path(store) -> Path:
    return Path(store.path).with_name('onto_oracle_last.json')


def oracle_last(store):
    try:
        v = json.loads(_oracle_last_path(store).read_text(encoding='utf-8'))
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


def oracle_view(store):
    with _LOCK:
        run = _ORACLE.get(str(store.path))
    if run is None:
        return None
    out = {k: run[k] for k in ('id', 'state', 'stage', 'engine', 'label', 'started', 'result', 'error')}
    out['stopping'] = run['alive'] and run['state'] != 'running'
    return out


def start_oracle(c, store, engine: str = None, popen=None, http=None) -> dict:
    """Start the AI check of uncertain alignment pairs in the background (one at a time per store)."""
    settings = ai_load_settings()
    eng = pick(c, store, settings, engine)
    if popen is None and http is None:
        ok, why = _ready(c, store, settings)[eng]
        if not ok:
            raise AiError(f'{AI_LABELS[eng]} is not ready: {why}')
    path = str(store.path)
    run = {'id': secrets.token_hex(8), 'state': 'running', 'stage': 'Starting…', 'engine': eng,
           'label': AI_LABELS[eng], 'started': time.time(), 'result': None, 'error': '', 'proc': None,
           'cancelled': False, 'alive': True}
    with _LOCK:
        old = _ORACLE.get(path)
        if old is not None and old['alive']:
            raise AiError('The AI is already checking uncertain pairs. Wait for it or cancel it.' if old['state'] == 'running'
                          else 'The cancelled AI check is still stopping; try again in a moment.')
        _ORACLE[path] = run

    def llm(system, user):
        if run['cancelled']:
            raise O.Cancelled()
        try:
            text = ai_run_claude(system, user, settings, job=run, popen=popen) if eng == 'claude_cli' \
                else ai_run_api(system, user, settings, http=http)
        except AiError:
            if run['cancelled']:
                raise O.Cancelled()
            raise
        if run['cancelled']:                          # an answer that arrives after Cancel is dropped
            raise O.Cancelled()
        return text

    def work():
        try:
            res = onto_align.ask_oracle(store, llm, cancelled=lambda: run['cancelled'],
                                        progress=lambda t: run.update(stage=t), engine=AI_LABELS[eng])
            run.update(state='done', stage='Done.', result={'checked': res['oracle_checked'],
                                                             'failed': res['oracle_failed'],
                                                             'asked': res['oracle_asked']})
        except O.Cancelled:
            run.update(state='cancelled', error='Cancelled.')
        except AiError as e:
            run.update(state='cancelled' if run['cancelled'] else 'error', error=str(e))
        except O.OntoError as e:
            run.update(state='error', error=e.message)
        except Exception as e:                       # never leave a job "running"
            run.update(state='error', error=f'Unexpected error ({type(e).__name__}).')
        done = {k: run[k] for k in ('state', 'engine', 'label', 'started', 'result', 'error')}
        done['finished'] = time.time()
        try:
            with _LOCK:
                if _ORACLE.get(path) is run:
                    tmp = _oracle_last_path(store).with_name(f"onto_oracle_last.{run['id']}.tmp")
                    tmp.write_text(json.dumps(done), encoding='utf-8')
                    os.replace(tmp, _oracle_last_path(store))
        except OSError:
            pass

    def worker():
        try:
            work()
        finally:
            run['alive'] = False
    threading.Thread(target=worker, daemon=True, name='niowl-onto-oracle').start()
    return oracle_view(store)


def cancel_oracle(store) -> bool:
    with _LOCK:
        run = _ORACLE.get(str(store.path))
    return _cancel_job(run)


def ui_api_onto(c, store, method: str, path: str, query: dict, body: dict):
    try:
        if path == '/api/onto' and method == 'GET':
            st = query.get('status') if query.get('status') in O.STATUS else None
            return 200, dict(O.listing(store, st), run=run_view(store), last=last(store),
                             engines=engines(c, store, ai_load_settings()),
                             limits={'label': param('onto_max_label'), 'definition': param('onto_max_definition'),
                                     'synonyms': param('onto_max_synonyms')})
        if path == '/api/onto/audit' and method == 'GET':
            return 200, onto_audit.audit(store)
        if path == '/api/onto/align' and method == 'GET':
            return 200, dict(onto_align.alignment_candidates(store), merges=onto_align.recent_merges(store),
                             oracle_run=oracle_view(store), oracle_last=oracle_last(store))
        if path == '/api/onto/concept' and method == 'GET':
            cid = str(query.get('id') or '').strip()
            if not cid:
                return 400, {'error': 'Concept id is required.'}
            return 200, onto_view.concept_detail(store, cid)
        if path == '/api/onto/changelog' and method == 'GET':
            lim = int(query['limit']) if str(query.get('limit') or '').isdigit() else None
            return 200, onto_view.changelog(store, limit=lim)
        if path == '/api/onto/export' and method == 'GET':
            fmt = str(query.get('format') or 'jsonld')
            approved_only = str(query.get('all') or '0').strip().lower() not in ('1', 'true', 'yes')
            content, media_type, ext = onto_export.export_text(store, fmt, approved_only=approved_only)
            return 200, {'content': content, 'type': media_type, 'filename': f'niowl-ontology.{ext}'}
        if method != 'POST':
            return 404, {'error': 'Not found.'}
        if path == '/api/onto/align/oracle':
            eng_in = body.get('engine')
            if eng_in not in (None, '', 'auto') + ONTO_ENGINES:
                return 400, {'error': 'Unknown engine.', 'field': 'engine'}
            return 200, {'oracle_run': start_oracle(c, store, None if eng_in in (None, '', 'auto') else eng_in)}
        if path == '/api/onto/align/oracle/cancel':
            return 200, {'cancelled': cancel_oracle(store)}
        if path == '/api/onto/merge':
            src = str(body.get('source') or '').strip()
            dst = str(body.get('target') or '').strip()
            return 200, onto_align.merge_concepts(store, src, dst, preview=body.get('preview') is True)
        if path == '/api/onto/merge/undo':
            return 200, onto_align.undo_merge(store, str(body.get('id') or '').strip())
        if path == '/api/onto/relation':
            src = str(body.get('source') or '').strip()
            dst = str(body.get('target') or '').strip()
            rtype = str(body.get('type') or 'same_as').strip()
            item = O.add_relation(store, source=src, target=dst, rtype=rtype, status=O.APPROVED,
                                  reason='Aligned via O5', prov={'engine': 'manual', 'at': time.time()})
            if item is None:
                return 409, {'error': 'This relation already exists.'}
            return 200, {'relation': item}
        if path == '/api/onto/populate':
            if body.get('clean_stale'):
                cleaned = onto_audit.clean_stale_evidence(store)
                return 200, {'cleaned': cleaned, 'audit': onto_audit.audit(store)}
            res = onto_populate.link_all(store)
            return 200, {**res, 'audit': onto_audit.audit(store)}
        if path == '/api/onto/propose':
            eng = body.get('engine')
            if eng not in (None, '', 'auto') + ONTO_ENGINES:
                return 400, {'error': 'Unknown engine.', 'field': 'engine'}
            return 200, {'run': start(c, store, None if eng in (None, '', 'auto') else eng)}
        if path == '/api/onto/cancel':
            return 200, {'cancelled': cancel(store)}
        if path == '/api/onto/action':
            ids = body.get('ids')
            if not isinstance(ids, list):
                return 400, {'error': 'ids must be a list.', 'field': 'ids'}
            edit = body.get('edit')
            if edit is not None and not isinstance(edit, dict):
                return 400, {'error': 'edit must be an object.', 'field': 'edit'}
            return 200, O.action(store, str(body.get('action') or ''), ids, edit)
        if path == '/api/onto/concept':
            syn = body.get('synonyms') or []
            if not isinstance(syn, list):
                return 400, {'error': 'synonyms must be a list.', 'field': 'synonyms'}
            item = O.add_concept(store, label=body.get('label'), cls=str(body.get('class') or ''),
                                 definition=body.get('definition') or '', synonyms=syn, status=O.APPROVED,
                                 origin='manual', prov={'engine': 'manual', 'at': time.time()})
            if item is None:
                return 409, {'error': 'Another concept already uses this name or synonym.', 'field': 'label'}
            return 200, {'concept': item}
        if path == '/api/onto/forget':
            return 200, {'forgotten': O.forget_skipped(store)}
    except O.OntoError as e:
        return e.status, {'error': e.message}
    except AiError as e:
        return 409, dict({'error': str(e)}, **({'field': e.field} if getattr(e, 'field', '') else {}))
    return 404, {'error': 'Not found.'}
