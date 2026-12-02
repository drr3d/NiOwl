"""Claude Code hooks (session start, stop).
"""
import json
import os
from pathlib import Path

from .config import MAX_SUGGESTED, SUGGEST_MIN_KB
from .params import param
from .client import ApiError, Client, Unreachable
from .store import LocalStore

# ---------------------------------------------------------------------------------------------- hooks
def hook_session_start(client: Client, store: LocalStore = None) -> str:
    """One short line of added context. Never starts a pairing request (only an explicit tool call does)."""
    store = store or LocalStore()
    cn = store.counts()
    local = (f"NiOwl: {cn['total']} notes saved on this PC" + (f", {cn['waiting']} waiting to sync to NIRINA"
                                                              if cn['waiting'] and client.token() else '') + '.')
    if not client.token():
        code = client.pending_code()
        if code:
            return local + f' Pairing code {code} is waiting for the owner\'s approval in NIRINA Konsol.'
        if client.denied():
            return local + (' The owner denied NIRINA access for this agent: NiOwl stays local; do not ask for '
                            'NIRINA access again.')
        if not cn['total']:
            return 'NiOwl ready (notes are kept on this PC). Save findings with niowl_save; search them first next time.'
        return local + ' Search them (niowl_search) before re-investigating something that looks like earlier work.'
    try:
        r = client.http('GET', client.url, 'status', token=client.token(), timeout=param('hook_timeout'))
    except Unreachable:
        return local + ' NIRINA not running: local notes only.'
    except ApiError as e:
        if e.status == 401:
            return local + ' This agent\'s NIRINA access was revoked; call niowl_status to pair again.'
        return local + f' NIRINA part unavailable: {e.message}'
    st = r.get('store') or {}
    bot = (r.get('bot') or {}).get('title') or (r.get('bot') or {}).get('id') or 'this bot'
    extra = (f" + {cn['total']} notes on this PC" + (f" ({cn['waiting']} waiting to sync)" if cn['waiting'] else '')
             if cn['total'] else '')
    return (f"NiOwl connected: bot {bot}, {st.get('saved', 0)} saved answers{extra}. Search it (niowl_search) before "
            're-investigating something that looks like earlier work.')


def hook_stop(payload: dict, settings: dict, state_path: Path) -> str:
    """Throttled "suggest saving" (off by default): once per session, only after long sessions. Returns the JSON to
    print, or '' to do nothing."""
    on = settings.get('suggest_save') is True or os.environ.get('NIOWL_SUGGEST_SAVE') == '1'
    if not on or payload.get('stop_hook_active'):
        return ''
    sid = str(payload.get('session_id') or '')[:100]
    if not sid:
        return ''
    try:
        size_kb = Path(str(payload.get('transcript_path') or '')).stat().st_size / 1024
    except (OSError, ValueError):
        size_kb = 0
    min_kb = settings.get('suggest_save_min_kb')
    if size_kb < (min_kb if isinstance(min_kb, (int, float)) and not isinstance(min_kb, bool) else SUGGEST_MIN_KB):
        return ''
    try:
        done = json.loads(state_path.read_text(encoding='utf-8'))
        done = done if isinstance(done, list) else []
    except (OSError, ValueError):
        done = []
    if sid in done:
        return ''
    done = (done + [sid])[-MAX_SUGGESTED:]
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(done), encoding='utf-8')
    except OSError:
        return ''
    return json.dumps({'decision': 'block', 'reason': (
        'NiOwl: before you finish, if this session produced a non-trivial finding worth keeping, suggest saving it '
        'with /niowl:niowl-save in one short line. Do not save anything unless the user agrees. If nothing is worth '
        'saving, just finish.')})
