"""AI engines (Claude Code CLI, own API key, NIRINA assistant): prompt, sources, runs, summary.
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from .config import key
from .params import param
from .client import ApiError, NotPaired, Unreachable, http
from .store import redact_local
from .ai_config import (AI_NUM, AI_ENGINES, AI_LABELS, AI_SUMMARY_TAG, AiError, _AI_CFG_LOCK, _ai_exe_problem, _ai_key, _ai_keys, _ai_write, ai_key_set, ai_load_settings, ai_prompt_path, ai_settings_path, ai_limits, ai_providers)

def ai_profile_test(pid: str, http=None) -> dict:
    """One small request with this profile's key; the result (never the key) is remembered on the profile."""
    s = ai_load_settings()
    p = next((x for x in s['profiles'] if x['id'] == pid), None)
    if p is None:
        raise AiError('That profile no longer exists.')
    key = _ai_keys().get(pid, '')
    small = dict(s, api={k: p[k] for k in ('provider', 'base_url', 'model')}, timeout=min(s['timeout'], param('ai_test_timeout')),
                 max_tokens=ai_limits()['max_tokens'][0])
    try:
        if not key:
            raise AiError('No key saved for this profile (Edit → paste the key).')
        text = ai_run_api('', ai_prompt()['test'], small, http=http, key=key)
        ok, msg = True, f'Answered: {" ".join(text.split())[:80]}'
    except AiError as e:
        ok, msg = False, str(e)
    with _AI_CFG_LOCK:
        s = ai_load_settings()
        for x in s['profiles']:
            if x['id'] == pid:
                x.update(tested=time.time(), test_ok=ok, test_msg=msg[:200])
        _ai_write(ai_settings_path(), {k: v for k, v in s.items() if k not in AI_NUM})
    return {'ok': ok, 'message': msg}


def ai_prompt() -> dict:
    """system / user / source_item / test texts from prompt.json (lists are joined). AiError when broken."""
    try:
        d = json.loads(ai_prompt_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise AiError('prompt.json is missing or broken; reinstall the NiOwl plugin.')
    out = {}
    for k in ('system', 'user', 'source_item', 'test'):
        v = d.get(k) if isinstance(d, dict) else None
        v = ''.join(v) if isinstance(v, list) and all(isinstance(x, str) for x in v) else v
        if not isinstance(v, str) or not v.strip():
            raise AiError(f'prompt.json: "{k}" is missing.')
        out[k] = v
    if '{question}' not in out['user'] or '{sources}' not in out['user']:
        raise AiError('prompt.json: "user" must contain {question} and {sources}.')
    return out


def _ai_fill(template: str, **values) -> str:
    """Replace {name} placeholders without str.format (source text may contain braces)."""
    out = template
    for k, v in values.items():
        out = out.replace('{' + k + '}', str(v))
    return out


def ai_sources(store: 'LocalStore', question: str, settings: dict, kind: str = None, project: str = None) -> list:
    """Top local hits for the question with the page's filters (kind, project), full text redacted; source text
    plus titles stay within max_chars. Notes saved from a summary are left out unless the setting includes them."""
    n = settings['max_sources']
    budget = min(settings['max_chars'], ai_limits()['max_chars'][1])
    kind = kind if kind in ('note', 'artifact') else None
    project = str(project or '')[:param('note_max_project')] or None
    notes = store.search(question, n * 3, kind=kind, project=project)
    if not settings.get('include_summaries'):
        notes = [x for x in notes if AI_SUMMARY_TAG not in (x.get('tags') or [])]
    notes = notes[:n]
    if not notes:
        return []
    per = max(400, budget // len(notes))
    out, used = [], 0
    for i, note in enumerate(notes, 1):
        full = store.get(note['id']) or note
        text, _ = redact_local(str(full.get('body') or ''))
        title, _ = redact_local(str(full.get('title') or ''))
        title = title[:200]
        room = min(per, budget - used - len(title))
        if room <= 0:
            break
        if len(text) > room:
            text = text[:room].rstrip() + ' …[cut]'
        used += len(text) + len(title)
        out.append({'n': i, 'id': full.get('id') or note['id'], 'title': title, 'text': text,
                    'project': full.get('project') or '', 'created': full.get('created'), 'kind': full.get('kind')})
    return out


def ai_build(question: str, sources: list, prompt: dict) -> tuple:
    def day(t):
        try:
            return time.strftime('%Y-%m-%d', time.localtime(float(t)))
        except (TypeError, ValueError):
            return 'no date'
    blocks = [_ai_fill(prompt['source_item'], n=s['n'], title=s['title'] or '(untitled)', date=day(s.get('created')),
                       project=(', project ' + s['project']) if s.get('project') else '', text=s['text'])
              for s in sources]
    return prompt['system'], _ai_fill(prompt['user'], question=question, sources='\n'.join(blocks))


def ai_cited(answer: str, count: int) -> list:
    import re
    return sorted({int(x) for x in re.findall(r'\[(\d{1,2})\]', answer or '') if 1 <= int(x) <= count})


def ai_find_claude(settings: dict):
    """Path of the Claude Code CLI, or None. Launcher scripts and shims are refused (they would need a shell)."""
    import shutil
    p = settings.get('claude_path') or ''
    exe = p if p else shutil.which('claude')
    if not exe or _ai_exe_problem(exe):
        return None
    return exe


def _ai_kill(proc) -> None:
    """Kill the process and its children (Windows: taskkill /T /F; POSIX: its own process group)."""
    import subprocess
    try:
        if os.name == 'nt':
            subprocess.run(['taskkill', '/T', '/F', '/PID', str(proc.pid)], capture_output=True,
                           timeout=int(param('os_command_timeout')),
                           check=False, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        else:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ValueError, subprocess.SubprocessError, AttributeError):
        pass
    try:
        proc.kill()
    except (OSError, AttributeError):
        pass


def _ai_claude_error(code, err: str) -> str:
    low = (err or '').lower()
    if any(w in low for w in ('not logged in', 'please run /login', 'login', 'authenticat', 'oauth', 'credential',
                              'invalid api key')):
        return 'Claude Code is not logged in: run `claude` once in a terminal and log in, then try again.'
    if any(w in low for w in ('usage limit', 'rate limit', 'limit reached', 'quota')):
        return 'Claude Code reached its usage limit; try later or choose another engine in Settings.'
    tail, _ = redact_local(' '.join((err or '').split())[-200:])
    return f'Claude Code failed (exit {code}).' + (f' {tail}' if tail else '')


def ai_run_claude(system: str, user: str, settings: dict, job: dict = None, popen=None) -> str:
    import subprocess
    import tempfile
    exe = ai_find_claude(settings)
    if not exe:
        raise AiError('Claude Code CLI not found. Install it, or set its full path in Settings (a .cmd launcher '
                      'cannot be used; use the native claude executable).')
    args = [exe, '-p', '--output-format', 'text', '--tools', '', '--strict-mcp-config', '--no-session-persistence']
    if system:
        args += ['--system-prompt', system]
    popen = popen or subprocess.Popen
    env = dict(os.environ)
    env['NIOWL_IN_SUMMARY'] = '1'           # the NiOwl hooks stay quiet inside this run
    if job is not None and job.get('cancelled'):
        raise AiError('Cancelled.')
    group = ({'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)}
             if os.name == 'nt' else {'start_new_session': True})
    cwd = tempfile.mkdtemp(prefix='niowl-ai-')
    try:
        try:
            proc = popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd,
                         env=env, **group)
        except FileNotFoundError:
            raise AiError('Claude Code CLI not found at the configured path.')
        except OSError as e:
            raise AiError(f'Claude Code could not start ({type(e).__name__}).')
        if job is not None:
            job['proc'] = proc
            if job.get('cancelled'):                 # cancelled between the check above and the start
                _ai_kill(proc)
        try:
            out, err = proc.communicate(user.encode('utf-8'), timeout=settings['timeout'])
        except subprocess.TimeoutExpired:
            _ai_kill(proc)
            try:
                proc.communicate(timeout=int(param('engine_stop_wait')))
            except (subprocess.TimeoutExpired, OSError, ValueError):
                pass
            if job is not None and job.get('cancelled'):
                raise AiError('Cancelled.')
            raise AiError(f'Claude Code did not answer within {settings["timeout"]} s (Settings → timeout).')
        finally:
            if job is not None:
                job['proc'] = None
        if job is not None and job.get('cancelled'):
            raise AiError('Cancelled.')
        text = out.decode('utf-8', 'replace').strip()
        if proc.returncode != 0 or not text:
            detail = (err or b'').decode('utf-8', 'replace').strip() or text   # `claude -p` prints some errors to stdout
            raise AiError(_ai_claude_error(proc.returncode, detail))
        return text
    finally:
        import shutil
        shutil.rmtree(cwd, ignore_errors=True)        # a still-exiting child may hold the folder for a moment


class _AiNoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the key header would go to wherever the server points."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise AiError(f'The API answered with a redirect (HTTP {code}); check the base URL. Redirects are not followed.')


def _ai_scrub(text: str, secrets_: list) -> str:
    out, _ = redact_local(str(text or ''))
    for v in secrets_:
        if v and len(v) >= 16:
            out = out.replace(v, '[redacted]')
    return out


def _ai_http(url: str, headers: dict, body: dict, timeout: float) -> dict:
    data = json.dumps(body).encode('utf-8')
    req = urllib.request.Request(url, data=data, method='POST', headers={'Content-Type': 'application/json', **headers})
    opener = urllib.request.build_opener(_AiNoRedirect)     # system proxy allowed for outside APIs; no redirects
    rahasia = [str(v).split(' ', 1)[-1] for v in headers.values()]
    try:
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read(4 * 1024 * 1024).decode('utf-8') or '{}')
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read(65536).decode('utf-8', 'replace') or '{}')
            msg = (msg.get('error') or {}).get('message') if isinstance(msg.get('error'), dict) else msg.get('error')
        except Exception:
            msg = ''
        raise AiError(f'API error HTTP {e.code}' + (f': {_ai_scrub(str(msg)[:600], rahasia)}' if msg else '.'))
    except (urllib.error.URLError, OSError) as e:
        raise AiError(f'API not reachable ({type(getattr(e, "reason", e)).__name__}).')
    except ValueError:
        raise AiError('API answered with something that is not JSON.')


def _ai_fewer_tokens(message: str, asked: int):
    """The output-token limit a provider names when it refuses `asked`, else None. Understands an output cap
    ("max_tokens: 100000 > 64000") and a context window ("maximum context length is 32768 tokens ... 523 in the
    messages"), where the room left after the input is used."""
    import re
    m = str(message or '')
    if 'HTTP 400' not in m or 'token' not in m.lower():
        return None
    ctx = re.search(r'context (?:length|window)[^0-9]{0,20}(\d{3,8})', m, re.I)
    inp = (re.search(r'(\d{1,8}) in the messages', m, re.I)
           or re.search(r'(\d{1,8}) (?:input|prompt) tokens', m, re.I)
           or re.search(r'(?:input|prompt)[^0-9]{0,20}(\d{1,8}) tokens', m, re.I))
    if ctx and inp:
        room = int(ctx.group(1)) - int(inp.group(1)) - 64
        return room if 0 < room < int(asked) else None
    numbers = [int(x) for x in re.findall(r'\d{3,7}', m) if 0 < int(x) < int(asked)]
    return max(numbers) if numbers else None


def _ai_http_tokens(send, max_tokens: int):
    """send(max_tokens); when the provider refuses that many output tokens for the model, ask again with the limit it
    names (up to 3 tries, each smaller; the "Answer length" default is generous and models differ)."""
    asked = int(max_tokens)
    for _ in range(3):
        try:
            return send(asked)
        except AiError as e:
            fewer = _ai_fewer_tokens(str(e), asked)
            if fewer is None:
                raise
            asked = fewer
    return send(asked)


def ai_run_api(system: str, user: str, settings: dict, http=None, key: str = None) -> str:
    """One HTTP request to the configured API (the active profile unless `key` + settings['api'] are given). It cannot
    be cancelled mid-request: Cancel drops the result, the request ends at its timeout."""
    http = http or _ai_http
    key = _ai_key() if key is None else key
    api = settings['api']
    if not key:
        raise AiError('No API key saved (Settings → Own API key).')
    if not api.get('model'):
        raise AiError('Set the model name in Settings → Own API key.')
    if api['provider'] == 'anthropic':
        base = api.get('base_url') or ai_providers()['anthropic_url']
        r = _ai_http_tokens(lambda mt: http(
            base + '/v1/messages', {'x-api-key': key, 'anthropic-version': '2023-06-01'},
            dict({'model': api['model'], 'max_tokens': mt,
                  'messages': [{'role': 'user', 'content': user}]}, **({'system': system} if system else {})),
            settings['timeout']), settings['max_tokens'])
        parts = r.get('content') if isinstance(r, dict) else None
        text = ''.join(p.get('text') or '' for p in parts if isinstance(p, dict)) if isinstance(parts, list) else ''
    else:
        if not api.get('base_url'):
            raise AiError('Set the base URL of the OpenAI-compatible endpoint (e.g. https://host/v1).')
        r = _ai_http_tokens(lambda mt: http(
            api['base_url'] + '/chat/completions', {'Authorization': 'Bearer ' + key},
            {'model': api['model'], 'max_tokens': mt,
             'messages': ([{'role': 'system', 'content': system}] if system else [])
             + [{'role': 'user', 'content': user}]},
            settings['timeout']), settings['max_tokens'])
        try:
            text = r['choices'][0]['message']['content'] or ''
        except (KeyError, IndexError, TypeError):
            text = ''
        if isinstance(text, list):
            text = ''.join(p.get('text') or '' for p in text if isinstance(p, dict))
    text = str(text or '').strip()
    if not text:
        raise AiError('The API returned an empty answer.')
    return text


def ai_nirina_ready(c: 'Client', store: 'LocalStore') -> tuple:
    """(ready, reason) for the NIRINA engine: paired, online, and the token has the "assistant" scope."""
    if not c.token():
        return False, 'Not connected to NIRINA.'
    try:
        r = c.call('GET', 'status', timeout=float(param('ai_status_timeout')))
    except NotPaired:
        return False, 'Not connected to NIRINA.'
    except Exception:
        return False, 'NIRINA is not running.'
    if 'assistant' not in ((r.get('token') or {}).get('scopes') or []):
        return False, 'The owner has not allowed assistant mode for this agent in NIRINA (Connected agents).'
    return True, ''


def ai_run_nirina(c: 'Client', question: str, settings: dict) -> dict:
    try:
        r = c.call('POST', 'ask', body={'question': question, 'source': 'all', 'mode': 'assistant'},
                   timeout=max(param('nirina_timeout'), settings['timeout']))
    except ApiError as e:
        raise AiError(f'NIRINA: {e.message}')
    except (Unreachable, NotPaired):
        raise AiError('NIRINA is not reachable.')
    srcs = [{'n': s.get('n'), 'id': s.get('id') or '', 'title': s.get('title') or '', 'kind': s.get('kind') or 'saved',
             'remote': True} for s in r.get('sources') or [] if isinstance(s, dict)]
    return {'answer': str(r.get('answer') or '')[:param('ai_max_answer_chars')], 'sources': srcs,
            'cited': [n for n in r.get('cited') or [] if isinstance(n, int)], 'model': str(r.get('model') or '')}


def ai_available(c: 'Client', store: 'LocalStore', settings: dict, only: tuple = None) -> dict:
    """{engine: (ready, why)}; `only` limits the check (the NIRINA check is a network call)."""
    out = {}
    if only is None or 'claude_cli' in only:
        found = ai_find_claude(settings)
        out['claude_cli'] = (bool(found), '' if found else 'Claude Code CLI not found.')
    if only is None or 'nirina' in only:
        out['nirina'] = ai_nirina_ready(c, store)
    if only is not None and 'api_key' not in only:
        return out
    has_key = ai_key_set()
    api_ok = has_key and bool(settings['api'].get('model')) and (
        settings['api']['provider'] == 'anthropic' or bool(settings['api'].get('base_url')))
    why = '' if api_ok else ('Add an API key profile in Settings.' if not settings.get('profiles') else
                             'The selected profile has no key.' if not has_key else 'The selected profile is incomplete.')
    out['api_key'] = (api_ok, why)
    return out


def ai_pick(c: 'Client', store: 'LocalStore', settings: dict, wanted: str = None) -> str:
    choice = wanted or settings['engine']
    if choice in AI_ENGINES:
        return choice
    avail = ai_available(c, store, settings)
    for e in settings['order']:
        if avail[e][0]:
            return e
    raise AiError('No AI engine is available: install and log in to Claude Code, connect NIRINA with assistant mode, '
                  'or set your own API key in Settings.')


def ai_summarize(c: 'Client', store: 'LocalStore', question: str, settings: dict = None, engine: str = None,
                 job: dict = None, popen=None, http=None, kind: str = None, project: str = None) -> dict:
    settings = settings or ai_load_settings()
    question = ' '.join(str(question or '').split())[:500]
    if not question:
        raise AiError('Type a question or search words first.')
    eng = ai_pick(c, store, settings, engine)

    def stage(text):
        if job is not None:
            job['stage'] = text
    if eng == 'nirina':
        stage('Asking the NIRINA assistant…')
        r = ai_run_nirina(c, question, settings)
        return {'engine': eng, 'label': AI_LABELS[eng], 'question': question, **r}
    prompt = ai_prompt()
    stage('Gathering sources…')
    sources = ai_sources(store, question, settings, kind=kind, project=project)
    if not sources:
        return {'engine': eng, 'label': AI_LABELS[eng], 'question': question, 'sources': [], 'cited': [],
                'answer': 'No note on this PC matches this question yet. Try other words.'}
    system, user = ai_build(question, sources, prompt)
    stage(f'Asking {AI_LABELS[eng]} ({len(sources)} sources)…')
    text = ai_run_claude(system, user, settings, job=job, popen=popen) if eng == 'claude_cli' \
        else ai_run_api(system, user, settings, http=http)
    text = text[:param('ai_max_answer_chars')]
    return {'engine': eng, 'label': AI_LABELS[eng], 'question': question, 'answer': text,
            'cited': ai_cited(text, len(sources)),
            'sources': [{'n': s['n'], 'id': s['id'], 'title': s['title'], 'kind': s.get('kind') or 'note'} for s in sources]}


def ai_test(c: 'Client', store: 'LocalStore', engine: str, settings: dict = None, popen=None, http=None) -> dict:
    settings = settings or ai_load_settings()
    if engine not in AI_ENGINES:
        raise AiError('Unknown engine.')
    if engine == 'nirina':
        ok, why = ai_nirina_ready(c, store)
        if not ok:
            raise AiError(why)
        return {'ok': True, 'message': 'NIRINA is online and assistant mode is allowed.'}
    prompt = ai_prompt()
    small = dict(settings, timeout=min(settings['timeout'], param('ai_test_timeout')), max_tokens=ai_limits()['max_tokens'][0])
    text = ai_run_claude('', prompt['test'], small, popen=popen) if engine == 'claude_cli' \
        else ai_run_api('', prompt['test'], small, http=http)
    return {'ok': True, 'message': f'{AI_LABELS[engine]} answered: {" ".join(text.split())[:80]}'}
