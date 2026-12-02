"""Background AI summary jobs and the /api/ai/... routes of the page.
"""
import threading
import time

from .client import http
from .ai_config import (AI_ENGINES, AI_JOBS_KEEP, AI_LABELS, AI_LIMITS, AI_MAX_RUNNING, AiError, ai_key_delete,
    ai_key_save, ai_key_set, ai_load_settings, ai_profile_delete, ai_profile_save, ai_profile_use, ai_profiles_view,
    ai_save_settings)
from .ai_engines import _ai_kill, ai_available, ai_find_claude, ai_profile_test, ai_summarize, ai_test

_AI_JOBS: dict = {}
_AI_LOCK = threading.Lock()


def ai_job_start(c: 'Client', store: 'LocalStore', question: str, engine: str = None, popen=None, http=None,
                 kind: str = None, project: str = None) -> str:
    import secrets
    jid = secrets.token_hex(8)
    job = {'id': jid, 'state': 'running', 'stage': 'Starting…', 'started': time.time(), 'result': None, 'error': '',
           'proc': None, 'cancelled': False}
    with _AI_LOCK:
        if sum(1 for j in _AI_JOBS.values() if j['state'] == 'running') >= AI_MAX_RUNNING:
            raise AiError(f'{AI_MAX_RUNNING} summaries are already running; wait for one or cancel it.')
        done = sorted((j for j in _AI_JOBS.values() if j['state'] != 'running'), key=lambda j: j['started'])
        for j in done[:max(0, len(done) - AI_JOBS_KEEP)]:
            _AI_JOBS.pop(j['id'], None)
        _AI_JOBS[jid] = job

    def kerja():
        try:
            res = ai_summarize(c, store, question, engine=engine, job=job, popen=popen, http=http, kind=kind,
                               project=project)
            if not job['cancelled']:
                job.update(state='done', result=res, stage='Done.')
        except AiError as e:
            job.update(state='cancelled' if job['cancelled'] else 'error', error=str(e))
        except Exception as e:                       # never leave a job "running"
            job.update(state='error', error=f'Unexpected error ({type(e).__name__}).')
    threading.Thread(target=kerja, daemon=True, name='niowl-ai').start()
    return jid


def ai_job_view(jid: str):
    with _AI_LOCK:
        job = _AI_JOBS.get(jid)
    if job is None:
        return None
    return {k: job[k] for k in ('id', 'state', 'stage', 'result', 'error')}


def ai_job_cancel(jid: str) -> bool:
    with _AI_LOCK:
        job = _AI_JOBS.get(jid)
    if job is None:
        return False
    job['cancelled'] = True
    if job['state'] == 'running':
        job.update(state='cancelled', error='Cancelled.')
    proc = job.get('proc')
    if proc is not None:
        _ai_kill(proc)
    return True


def ai_settings_view(c: 'Client', store: 'LocalStore') -> dict:
    s = ai_load_settings()
    avail = ai_available(c, store, s)
    return {'settings': s, 'key_set': ai_key_set(), **ai_profiles_view(), 'engines': [
        {'id': e, 'label': AI_LABELS[e], 'ready': avail[e][0], 'reason': avail[e][1]} for e in AI_ENGINES],
        'limits': {k: list(v) for k, v in AI_LIMITS.items()}, 'claude_found': ai_find_claude(s) or ''}


def ui_api_ai(c: 'Client', store: 'LocalStore', method: str, path: str, query: dict, body: dict):
    """(status, data) for /api/ai/* or None when the path is not an AI route."""
    try:
        if path == '/api/ai/settings' and method == 'GET':
            return 200, ai_settings_view(c, store)
        if path == '/api/ai/job' and method == 'GET':
            v = ai_job_view(str(query.get('id') or ''))
            return (200, v) if v else (404, {'error': 'Unknown summary job.'})
        if method != 'POST':
            return None
        if path == '/api/ai/start':
            eng = body.get('engine') or None
            if eng is not None and eng not in AI_ENGINES:
                return 400, {'error': 'Unknown engine.'}
            q = str(body.get('question') or '').strip()
            if not q:
                return 400, {'error': 'Type a question or search words first.'}
            return 200, {'id': ai_job_start(c, store, q, eng, kind=body.get('kind') or None,
                                            project=body.get('project') or None)}
        if path == '/api/ai/cancel':
            return (200, {'cancelled': True}) if ai_job_cancel(str(body.get('id') or '')) else (404, {'error': 'Unknown summary job.'})
        if path == '/api/ai/settings':
            ai_save_settings(body.get('settings') if isinstance(body.get('settings'), dict) else {})
            return 200, ai_settings_view(c, store)
        if path == '/api/ai/key':
            ai_key_save(body.get('key'))
            return 200, {'key_set': True}
        if path == '/api/ai/key/delete':
            ai_key_delete()
            return 200, {'key_set': False}
        if path == '/api/ai/test':
            return 200, ai_test(c, store, str(body.get('engine') or ''))
        if path == '/api/ai/profile':
            prof = body.get('profile') if isinstance(body.get('profile'), dict) else {}
            pid = ai_profile_save(prof, body.get('key') if isinstance(body.get('key'), str) else None)
            return 200, dict(ai_settings_view(c, store), saved=pid)
        if path == '/api/ai/profile/delete':
            if not ai_profile_delete(str(body.get('id') or '')):
                return 404, {'error': 'That profile no longer exists.'}
            return 200, ai_settings_view(c, store)
        if path == '/api/ai/profile/use':
            ai_profile_use(str(body.get('id') or ''))
            return 200, ai_settings_view(c, store)
        if path == '/api/ai/profile/test':
            r = ai_profile_test(str(body.get('id') or ''))
            return 200, dict(ai_settings_view(c, store), result=r)
    except AiError as e:
        return 400, dict({'error': str(e)}, **({'field': e.field} if e.field else {}))
    return None
