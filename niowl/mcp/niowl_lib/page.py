"""The local NiOwl page server (127.0.0.1): key, state file, helpers, HTTP server, open in browser.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
import re as _re

from .config import ENTRY, PLUGIN_ROOT, config_path, key
from .params import param
from .client import ApiError, NotPaired, Unreachable, _OPENER
from .store import sync_notes
from .topics import tx_entities

# ---------------------------------------------------------------------------------------------- local page
# A small NiOwl page served by this script on 127.0.0.1, for users without NIRINA (and handy with it): search, read,
# filter, new note, delete, sync. Standard library only. Guards: loopback bind, exact Host check, a per-user key
# (sent by the page in a header, never in a query string), JSON-only POST, strict CSP, idle shutdown.
UI_PORT = 47711                  # preferred port (a free one is used when it is taken)
UI_MAX_BODY = 256 * 1024


def ui_state_path() -> Path:
    return config_path().with_name('ui.json')


def ui_page_path() -> Path:
    return PLUGIN_ROOT / 'ui' / 'index.html'


def ui_load_state() -> dict:
    try:
        d = json.loads(ui_state_path().read_text(encoding='utf-8'))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def ui_key() -> str:
    """Per-user page key, created once (user-only file next to the token file)."""
    import secrets
    st = ui_load_state()
    if isinstance(st.get('key'), str) and len(st['key']) >= 32:
        return st['key']
    st['key'] = secrets.token_urlsafe(32)
    _ui_save_state(st)
    return st['key']


def _ui_save_state(st: dict) -> None:
    p = ui_state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f'ui.json.{os.getpid()}.tmp')
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(st, f)
    os.replace(tmp, p)


def ui_url(port: int, key: str) -> str:
    return f'http://127.0.0.1:{port}/#k={key}'


def ui_alive(st: dict = None, timeout: float = 1.5) -> bool:
    st = st if st is not None else ui_load_state()
    port, key = st.get('port'), st.get('key')
    if not isinstance(port, int) or not key:
        return False
    try:
        req = urllib.request.Request(f'http://127.0.0.1:{port}/api/health', headers={'X-NiOwl-Key': key})
        with _OPENER.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode('utf-8') or '{}').get('niowl') is True
    except Exception:
        return False


def _ui_hit(note: dict, words: list) -> dict:
    body = ' '.join(str(note.get('body') or '').split())
    pos = -1
    low = body.lower()
    for w in words:
        pos = low.find(w.lower())
        if pos >= 0:
            break
    start = max(0, pos - 120) if pos >= 0 else 0
    snippet = ('…' if start else '') + body[start:start + 360] + ('…' if start + 360 < len(body) else '')
    return {'id': note['id'], 'title': note.get('title', ''), 'kind': note.get('kind'), 'project': note.get('project'),
            'url': note.get('url'), 'tags': note.get('tags') or [], 'created': note.get('created'),
            'sync': note.get('sync_state'), 'snippet': snippet, 'why': _ui_why(note, words)}


def _ui_why(note: dict, words: list) -> list:
    """Why a local note matched (keyword engine: where the words were found; nothing found = spelling match)."""
    if not words:
        return []
    low = {f: ' '.join(str(note.get(f) or '').split()).lower() for f in ('title', 'body', 'project')}
    low['tags'] = ' '.join(note.get('tags') or []).lower()
    hits = [w for w in words if any(w.lower() in v for v in low.values())]
    if not hits:
        return ['similar spelling']
    where = [lbl for f, lbl in (('title', 'title'), ('tags', 'tags'), ('body', 'text'), ('project', 'project'))
             if any(w.lower() in low[f] for w in hits)]
    return [f"words: {', '.join(hits[:4])}"] + [f'in {x}' for x in where[:2]]


def _ui_date(v, end: bool = False):
    """YYYY-MM-DD -> epoch (local midnight; `end` = the next midnight so the day is included); else None."""
    import datetime as _dt
    try:
        d = _dt.datetime.strptime(str(v or ''), '%Y-%m-%d')
    except ValueError:
        return None
    if end:
        d += _dt.timedelta(days=1)
    return d.timestamp()


def _ui_remote_hit(h: dict) -> dict:
    kind = {'kb': 'kb', 'memory': 'memory'}.get(h.get('kind'), 'saved')
    title = str(h.get('title') or '')
    if kind == 'memory' and h.get('label'):
        title = f"{h['label']}: {title}"
    return {'id': str(h.get('id') or ''), 'title': title, 'kind': kind, 'remote': True,
            'date': str(h.get('date') or ''), 'snippet': ' '.join(str(h.get('snippet') or '').split())[:400],
            'why': [str(x) for x in (h.get('why') or [])][:4],
            'origin': 'plugin' if h.get('origin') == 'plugin' else ''}


def _ui_remote_item(c: 'Client', store: 'LocalStore', iid: str):
    """A NIRINA hit (saved answer, KB section, bot memory) opened in the page reader. Read-only."""
    if not iid or len(iid) > 300 or not _re.fullmatch(r'[^\s/\\?#%]+', iid):
        return 404, {'error': 'Not found.'}
    if not c.token():
        return 409, {'error': 'This result is in NIRINA, which is not connected to this page.'}
    if _ui_nirina_state(c, store) != 'online':
        return 503, {'error': 'NIRINA is not running right now.'}
    try:
        r = c.call('GET', 'items/' + urllib.parse.quote(iid, safe='.'), params={'offset': 0})
    except ApiError as e:
        return (404 if e.status == 404 else 502), {'error': e.message or 'NIRINA could not open this result.'}
    except (Unreachable, NotPaired):
        return 503, {'error': 'NIRINA is not reachable right now.'}
    kind = {'kb': 'kb', 'memory': 'memory'}.get(r.get('kind'), 'saved')
    meta = []
    if kind == 'kb':
        meta.append('Knowledge Base' + (f" § {r['section']}" if r.get('section') else ''))
    elif kind == 'memory':
        meta.append('Bot memory' + (f" · {r['label']}" if r.get('label') else ''))
    else:
        meta.append('Saved in NIRINA' + (f" · {r['conversation']}" if r.get('conversation') else ''))
        if r.get('origin') == 'plugin':
            meta.append(f"note from {r.get('client') or 'a coding agent'} (unverified)")
    text = str(r.get('text') or '')
    if r.get('next_offset') is not None:
        text += f"\n\n… (longer in NIRINA: {r.get('total_chars')} characters)"
    return 200, {'id': iid, 'title': str(r.get('title') or ''), 'body': text, 'kind': kind, 'remote': True,
                 'date': str(r.get('date') or ''), 'meta': meta, 'tags': [str(t) for t in r.get('tags') or []][:12],
                 'question': str(r.get('question') or '')[:500], 'keywords': [],
                 'entities': tx_entities(text)[:12], 'related': [], 'sources': []}
_UI_NIRINA = {'at': 0.0, 'state': ''}


def _ui_nirina_state(c: 'Client', store: 'LocalStore', fresh: bool = False) -> str:
    """'unpaired' (no token), 'online' (paired and NIRINA answers), 'offline' (paired, NIRINA not running).
    A paired token alone is not "connected": NIRINA is probed (short timeout, cached). When it is back online,
    waiting notes are copied at once."""
    if not c.token():
        return 'unpaired'
    now = time.time()
    if not fresh and _UI_NIRINA['state'] and now - _UI_NIRINA['at'] < param('nirina_check_ttl'):
        return _UI_NIRINA['state']
    try:
        c.call('GET', 'status', timeout=2.5)
        state = 'online'
    except NotPaired as e:
        if e.revoked:
            store.forget_remote(c.url)
        state = 'unpaired'
    except Exception:                                     # Unreachable or any network error: NIRINA is not running
        state = 'offline'
    if state == 'online' and _UI_NIRINA['state'] != 'online' and store.counts().get('waiting'):
        try:
            sync_notes(c, store)
        except Exception:
            pass
    _UI_NIRINA.update(at=now, state=state)
    return state


def ui_open(c: 'Client') -> str:
    """Start the page server in the background when it is not running; return its address."""
    import subprocess
    st = ui_load_state()
    if ui_alive(st):
        try:
            import webbrowser
            webbrowser.open(ui_url(st['port'], st['key']))
        except Exception:
            pass
        return ui_url(st['port'], st['key'])
    ui_key()
    kw = {'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL, 'close_fds': True}
    if os.name == 'nt':
        kw['creationflags'] = 0x00000200 | 0x08000000          # new process group, no console window
    else:
        kw['start_new_session'] = True
    args = [sys.executable, '-I', '-B', str(ENTRY), 'ui', '--client', c.client]
    if os.environ.get('NIOWL_URL'):
        args += ['--url', c.url]
    subprocess.Popen(args, **kw)
    for _ in range(40):
        time.sleep(0.15)
        st = ui_load_state()
        if ui_alive(st, timeout=0.5):
            return ui_url(st['port'], st['key'])
    raise OSError('the NiOwl page did not start')
