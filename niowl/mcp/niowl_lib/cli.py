"""NiOwl MCP server (stdio) for coding agents: Claude Code, Antigravity, later Codex.

Seven tools: niowl_status, niowl_search, niowl_get, niowl_ask, niowl_save, niowl_delete, niowl_page (a local page). Standard library only (no NIRINA
import), run as ``python -I -B niowl_mcp.py --client <name>``; newline-delimited JSON-RPC 2.0 over stdin/stdout, ASCII
only.

Works with or without NIRINA:
  - Every note (also a published artifact: link + text of its source file) is saved first in a local store of this OS
    user (``niowl.db`` next to the token file, SQLite + FTS5). Without NIRINA, NiOwl is complete in this agent.
  - When NIRINA runs on this PC and the owner paired this agent, local notes are copied to it once (idempotent by note
    id, deletions follow), and search / ask cover NIRINA (saved answers, notes, Knowledge Base if allowed) plus the
    local notes not yet copied. NIRINA unreachable later = local results only, notes queue for the next sync.

Pairing: the first call without a token sends a pairing request and returns a short code; the owner approves it in
NIRINA Konsol (or the NiOwl page, tab "Connected agents") on this PC; the next call fetches the token once. The token
is kept in a user file (``%LOCALAPPDATA%\\NiOwl\\tokens.json`` / ``~/.config/niowl/tokens.json``, override
``NIOWL_CONFIG``), never in the plugin folder or in an agent config file. Any process of the same OS user can read it
(accepted for a single-owner PC).

Also a small CLI for the installer and the hooks:

    niowl_mcp.py [--client claude-code] [--url URL]            MCP server (stdio)
    niowl_mcp.py pair [--client C] [--url URL] [--kb] [--wait SECONDS]
    niowl_mcp.py status [--client C] [--url URL]
    niowl_mcp.py sync [--client C] [--url URL]                  copy local notes to the paired NIRINA now
    niowl_mcp.py ui [--port N] [--no-browser]                    the NiOwl page on this PC (no NIRINA needed)
    niowl_mcp.py forget [--client C] [--url URL]
    niowl_mcp.py hook session-start|stop [--client C]           Agent lifecycle hooks (stdin = hook JSON)

Environment: NIOWL_URL (plugin API address), NIOWL_CONFIG (token file), NIOWL_DB (local store, default niowl.db next
to the token file), NIOWL_SUGGEST_SAVE=1 (Stop hook opt-in).
"""
import json
import os
import sqlite3
import sys
import time

from .config import config_path, load_config
from .client import ApiError, Client, Unreachable, off_message
from .store import LocalStore, sync_notes
from .page import ui_alive, ui_load_state, ui_url
from .params import param
from .page_server import ui_serve
from .tools import run_tool
from .server import serve
from .hooks import hook_session_start, hook_session_start_agy, hook_stop

# ---------------------------------------------------------------------------------------------- CLI
def _args(argv):
    opts = {'client': 'claude-code', 'url': '', 'kb': False, 'wait': param('pair_wait'), 'cmd': '', 'sub': '', 'port': None,
            'browser': True}
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ('--client', '--url', '--wait', '--port') and i + 1 < len(argv):
            opts[a[2:]] = argv[i + 1] if a in ('--client', '--url') else int(argv[i + 1])
            i += 2
        elif a == '--no-browser':
            opts['browser'] = False
            i += 1
        elif a == '--kb':
            opts['kb'] = True
            i += 1
        else:
            rest.append(a)
            i += 1
    if rest:
        opts['cmd'] = rest[0]
    if len(rest) > 1:
        opts['sub'] = rest[1]
    return opts


def cli_pair(c: Client, kb: bool, wait: int, say=print, sleep=time.sleep) -> int:
    if c.token():
        say(f'Already paired with {c.url}. Use "forget" first to pair again.')
        return 0
    try:
        r = c.start_pairing(kb=kb)
    except Unreachable:
        say(off_message(c.url))
        return 2
    except ApiError as e:
        say(f'NiOwl: {e.message}')
        return 2
    say(f"Pairing code: {r['code']}\nApprove it in NIRINA Konsol on this PC (or the NiOwl page, tab "
        f"\"Connected agents\"). Waiting up to {wait} s...")
    end = time.monotonic() + max(0, wait)
    while True:
        try:
            state = c.poll()
        except (Unreachable, ApiError) as e:
            say(f'NiOwl: {getattr(e, "message", e)}')
            return 2
        if state == 'approved':
            say(f'Connected. Token saved in {config_path()} (user-only file; never in the plugin or agent config).')
            return 0
        if state in ('denied', 'expired', 'none'):
            say(f'Pairing {state}.')
            return 1
        if time.monotonic() >= end:
            say('Still waiting. The agent fetches the token on its next niowl_status call after approval.')
            return 1
        sleep(int(param('pair_poll_seconds')))


def _utf8_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError, OSError):
            pass


def main(argv=None) -> int:
    _utf8_output()
    o = _args(list(sys.argv[1:] if argv is None else argv))
    c = Client(o['client'], o['url'])
    if o['cmd'] == '':
        return serve(c)
    if o['cmd'] == 'pair':
        return cli_pair(c, o['kb'], o['wait'])
    if o['cmd'] == 'status':
        store = LocalStore()
        if c.token():
            text, err = run_tool(c, 'niowl_status', {}, store)
        else:
            cn = store.counts()
            text, err = (f"Local NiOwl store: {cn['total']} notes in {store.path}. Not paired with NIRINA (optional: "
                         'run "pair" when NIRINA runs on this PC).'), False
        print(text)
        return 1 if err else 0
    if o['cmd'] == 'sync':
        if not c.token():
            print('Not paired with NIRINA. Run "pair" first (NIRINA must run on this PC).')
            return 1
        try:
            r = sync_notes(c, LocalStore())
        except (OSError, sqlite3.Error) as e:
            print(f'NiOwl: local store error ({type(e).__name__}).')
            return 2
        print(f"Copied {r['pushed']} local notes to NIRINA, {r['deleted']} deletions"
              + (f", {r['failed']} failed ({r['error']})" if r['failed'] or r['error'] else '') + '.')
        return 0 if not r['failed'] and not r['error'] else 1
    if o['cmd'] == 'ui':
        st = ui_load_state()
        if ui_alive(st):
            url = ui_url(st['port'], st['key'])
            print(f'NiOwl page already running: {url}')
            if o['browser']:
                import webbrowser
                webbrowser.open(url)
            return 0
        return ui_serve(c, o['port'], o['browser'])
    if o['cmd'] == 'forget':
        c.forget()
        n = LocalStore().forget_remote(c.url)
        print('NiOwl token for this client and address removed from ' + str(config_path())
              + (f'; {n} notes are local-only again' if n else ''))
        return 0
    if o['cmd'] == 'hook':
        is_agy = o['client'] == 'agy'
        if os.environ.get('NIOWL_IN_SUMMARY'):        # the page's own summary run: stay quiet
            if is_agy:
                print('{}')
            return 0
        try:
            if o['sub'] == 'session-start':
                print(hook_session_start_agy(c) if is_agy else hook_session_start(c))
            elif o['sub'] == 'stop':                  # only the Stop hook reads its input
                try:
                    raw = sys.stdin.buffer.read() if not sys.stdin.isatty() else b''
                    payload = json.loads(raw.decode('utf-8', 'replace') or '{}')
                except (ValueError, OSError, AttributeError):
                    payload = {}
                payload = payload if isinstance(payload, dict) else {}
                out = hook_stop(payload, load_config()['settings'], config_path().with_name('suggested.json'),
                                client=o['client'])
                if out:
                    print(out)
            elif is_agy:
                print('{}')
        except Exception:
            if is_agy:
                print('{}')
        return 0
    print(__doc__)
    return 2
