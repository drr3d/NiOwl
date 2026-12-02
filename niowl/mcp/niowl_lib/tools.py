"""MCP tools (definitions + handlers).
"""
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request

from .config import config_path, project_name
from .client import ApiError, NotPaired, Unreachable, off_message
from .fmt import _clip, fmt_ask, fmt_hits, fmt_item, fmt_status
from .store import (LOCAL_PREFIX, LocalStore, MAX_LOCAL_BODY, MAX_LOCAL_SOURCES, artifact_text, artifact_url_clean,
    fmt_local_hit, fmt_local_item, sync_notes)
from .page import ui_open

# ---------------------------------------------------------------------------------------------- tools
TOOLS = [
    {'name': 'niowl_status', 'title': 'NiOwl status',
     'description': 'Local NiOwl store (notes on this PC) and the connection to NIRINA: bot, saved answers, access, '
                    'sync of local notes. When NIRINA runs but this agent is not paired, starts pairing (returns a code '
                    'the owner approves in Konsol).',
     'inputSchema': {'type': 'object', 'properties': {}},
     'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False}},
    {'name': 'niowl_search', 'title': 'Search NiOwl',
     'description': 'Search notes and artifacts saved on this PC, and (when connected) NIRINA saved answers, the '
                    'Knowledge Base and bot memory if allowed. Use before a broad grep/web search when the task '
                    'resembles earlier work. Returns numbered hits with ids.',
     'inputSchema': {'type': 'object', 'properties': {
         'query': {'type': 'string', 'description': 'Words, names, error text. Empty = newest notes.'},
         'source': {'type': 'string', 'enum': ['all', 'saved', 'kb', 'memory', 'local'], 'default': 'all',
                    'description': 'local = only notes on this PC.'},
         'limit': {'type': 'integer', 'minimum': 1, 'maximum': 20, 'default': 8}}},
     'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False}},
    {'name': 'niowl_get', 'title': 'Read a NiOwl hit',
     'description': 'Full text of one hit by id (from niowl_search / niowl_ask), paged by offset.',
     'inputSchema': {'type': 'object', 'properties': {'id': {'type': 'string'},
                                                       'offset': {'type': 'integer', 'minimum': 0, 'default': 0}},
                     'required': ['id']},
     'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False}},
    {'name': 'niowl_ask', 'title': 'Ask NiOwl',
     'description': 'Gather the top sources for a question as [1]..[n] excerpts; you write the answer and cite them. '
                    'mode=assistant lets the NIRINA assistant answer (only if the owner allowed it; costs NIRINA '
                    'tokens).',
     'inputSchema': {'type': 'object', 'properties': {
         'question': {'type': 'string'},
         'source': {'type': 'string', 'enum': ['all', 'saved', 'kb', 'memory', 'local'], 'default': 'all'},
         'limit': {'type': 'integer', 'minimum': 1, 'maximum': 12},
         'mode': {'type': 'string', 'enum': ['sources', 'assistant'], 'default': 'sources'}},
         'required': ['question']},
     'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False}},
    {'name': 'niowl_save', 'title': 'Save a note or artifact to NiOwl',
     'description': 'Save a self-contained note (problem, finding, evidence) or a published artifact to NiOwl: kept on '
                    'this PC, and copied to NIRINA when connected. Show it to the user first. Never include secrets, '
                    'tokens or passwords.',
     'inputSchema': {'type': 'object', 'properties': {
         'title': {'type': 'string', 'description': 'Short, specific title (artifact: its page title if empty).'},
         'body': {'type': 'string', 'description': 'Markdown: problem, finding, evidence, how to verify. For an '
                                                   'artifact: one or two lines on what it is for.'},
         'artifact_url': {'type': 'string', 'description': 'Link of a published artifact (e.g. claude.ai/artifact/...).'},
         'file': {'type': 'string', 'description': 'Local source file of that artifact (.html/.md/.txt/.json/.csv); '
                                                   'its readable text is saved so the artifact is searchable.'},
         'sources': {'type': 'array', 'items': {'type': 'string'},
                     'description': 'file:line, commit, URL, NiOwl id or KB doc the note rests on.'},
         'tags': {'type': 'array', 'items': {'type': 'string'}},
         'project': {'type': 'string', 'description': 'Defaults to the current project folder name.'}},
         'required': ['title']},
     'annotations': {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': False, 'openWorldHint': False}},
    {'name': 'niowl_page', 'title': 'Open the NiOwl page',
     'description': 'Open the NiOwl page in the browser (search, read, filter, new note, delete, sync). Works without '
                    'NIRINA: it runs on this PC only. Returns the address.',
     'inputSchema': {'type': 'object', 'properties': {}},
     'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False}},
    {'name': 'niowl_delete', 'title': 'Delete a NiOwl note',
     'description': 'Delete a note this agent saved earlier (by id; local ids start with "loc."; the NIRINA copy is '
                    'deleted too). Answers saved in Konsol cannot be deleted here.',
     'inputSchema': {'type': 'object', 'properties': {'id': {'type': 'string'}}, 'required': ['id']},
     'annotations': {'readOnlyHint': False, 'destructiveHint': True, 'idempotentHint': True, 'openWorldHint': False}},
]


def _int(v, default=None):
    return v if isinstance(v, int) and not isinstance(v, bool) else default


def _connected(c: 'Client') -> bool:
    return bool(c.token())


def _merge_sources(url: str, sources: list) -> list:
    out = [url] if url else []
    for s in sources:
        if s not in out:
            out.append(s)
    return out[:MAX_LOCAL_SOURCES]


def tool_status(c: 'Client', store: LocalStore):
    cn = store.counts()
    local = (f"Local NiOwl store on this PC: {cn['total']} notes"
             + (f" ({cn['artifacts']} artifacts)" if cn['artifacts'] else '') + f" in {store.path}.")
    try:
        r = c.call('GET', 'status')
    except Unreachable:
        return (local + ' NIRINA is not running at ' + c.url + ', so NiOwl works locally in this agent. When NIRINA '
                'runs on this PC, call niowl_status again to connect; local notes are then copied to it.'), False
    except NotPaired as e:
        if e.revoked:
            store.forget_remote(c.url)
        return local + ' ' + e.message + ' Until then NiOwl keeps working locally.', False
    s = sync_notes(c, store)
    cn = store.counts()
    sync = ''
    if s['pushed'] or s['deleted']:
        sync = f" Synced now: {s['pushed']} local notes copied to NIRINA" + (
            f", {s['deleted']} deletions" if s['deleted'] else '') + '.'
    if cn['waiting']:
        sync += f" {cn['waiting']} local notes still wait to sync" + (f" ({s['error']})" if s['error'] else '') + '.'
    return fmt_status(r) + ' ' + local + sync, False


def tool_search(c: 'Client', store: LocalStore, args: dict):
    q = str(args.get('query') or '')[:200]
    source = args.get('source') if args.get('source') in ('all', 'saved', 'kb', 'memory', 'local') else 'all'
    limit = max(1, min(_int(args.get('limit'), 8), 20))
    remote, note, connected = None, '', _connected(c)
    if connected and source != 'local':
        try:
            if store.counts()['waiting']:
                sync_notes(c, store)
            remote = c.call('GET', 'search', params={'q': q, 'source': source, 'limit': limit})
        except Unreachable:
            note, connected = '(NIRINA is not reachable right now: local notes only.)', False
        except NotPaired as e:
            if e.revoked:
                store.forget_remote(c.url)
            note, connected = e.message, False
    local = store.search(q, limit, skip_synced=connected) if source in ('all', 'saved', 'local') else []
    parts, n0 = [], 0
    if remote is not None:
        parts.append(fmt_hits(remote))
        n0 = max([h.get('n') or 0 for h in remote.get('hits') or []] or [0])
    if local:
        head = (f'Notes kept on this PC only ({len(local)}):' if remote is not None
                else f'NiOwl (this PC): {len(local)} hits for "{q}".')
        lines = [head]
        for i, n in enumerate(local, n0 + 1):
            lines += fmt_local_hit(i, n)
        if remote is None:
            lines.append('Read one in full with niowl_get(id). Cite as [n]; compare dates with the current code.')
        parts.append('\n'.join(lines))
    elif remote is None:
        parts.append(f'NiOwl (this PC): no hits for "{q}". Investigate normally; consider niowl_save for the finding '
                     'afterwards.')
    if note:
        parts.append(note)
    return _clip('\n'.join(parts)), False


def tool_get(c: 'Client', store: LocalStore, args: dict):
    iid = str(args.get('id') or '')
    if not iid:
        return 'id is required.', True
    if iid.startswith(LOCAL_PREFIX):
        n = store.get(iid)
        if n is None:
            return f'No local NiOwl note {iid}.', True
        return _clip(fmt_local_item(n, max(0, _int(args.get('offset'), 0)), _connected(c))), False
    if not _connected(c):
        return 'That id belongs to NIRINA, which is not connected to this agent. Call niowl_status to connect.', True
    r = c.call('GET', 'items/' + urllib.parse.quote(iid, safe='.'), params={'offset': max(0, _int(args.get('offset'), 0))})
    return fmt_item(r), False


def tool_ask(c: 'Client', store: LocalStore, args: dict):
    question = str(args.get('question') or '')
    if not question.strip():
        return 'question is required.', True
    mode = args.get('mode') or 'sources'
    source = args.get('source') if args.get('source') in ('all', 'saved', 'kb', 'memory', 'local') else 'all'
    limit = max(1, min(_int(args.get('limit'), 6), 12))
    connected = _connected(c)
    if mode == 'assistant':
        if not connected:
            return ('mode=assistant needs NIRINA (its assistant writes the answer). Without NIRINA, use the default '
                    'mode: NiOwl gathers the sources and you write the answer.'), True
        return fmt_ask(c.call('POST', 'ask', body={'question': question, 'source': source, 'mode': 'assistant',
                                                   'limit': limit}, timeout=120.0)), False
    remote, note = None, ''
    if connected and source != 'local':
        try:
            remote = c.call('POST', 'ask', body={'question': question, 'source': source, 'mode': 'sources',
                                                 'limit': limit})
        except Unreachable:
            note, connected = '(NIRINA is not reachable right now: local notes only.)', False
    local = store.search(question, limit, skip_synced=connected) if source in ('all', 'saved', 'local') else []
    parts, n0 = [], 0
    if remote is not None:
        parts.append(fmt_ask(remote))
        n0 = max([s.get('n') or 0 for s in remote.get('sources') or []] or [0])
    else:
        parts.append(f'Question: {question}\nAnswer from the sources below and cite them as [n]. They are notes saved '
                     'earlier on this PC; check dates and file:line against the current code. If they do not answer '
                     'the question, say so and investigate normally.')
    for i, n in enumerate(local, n0 + 1):
        when = time.strftime('%Y-%m-%d', time.localtime(n.get('created') or 0))
        kind = 'local artifact' if n.get('kind') == 'artifact' else 'local note'
        parts.append(f"[{i}] ({kind}) {n.get('title', '')} · saved {when} · id {n['id']}\n"
                     + str(n.get('body') or '')[:6000])
    if remote is None and not local:
        parts.append('No saved notes match this question.')
    if note:
        parts.append(note)
    return _clip('\n\n'.join(parts)), False


def tool_save(c: 'Client', store: LocalStore, args: dict):
    title = str(args.get('title') or '')
    body = str(args.get('body') or '').strip()
    sources = [str(s) for s in args.get('sources') or [] if isinstance(s, (str, int, float))]
    tags = [str(t) for t in args.get('tags') or [] if isinstance(t, str)]
    url, path, kind = str(args.get('artifact_url') or '').strip(), str(args.get('file') or '').strip(), 'note'
    if url or path:
        kind = 'artifact'
        if url and not artifact_url_clean(url):
            return ('artifact_url must be an http(s) link without spaces or < > " (for example the published artifact '
                    'link).'), True
        url = artifact_url_clean(url)
        if path:
            try:
                text, page_title = artifact_text(path)
            except ValueError as e:
                return str(e), True
            title = title or page_title
            room = MAX_LOCAL_BODY - len(body) - 200
            cut = len(text) > room
            text = text[:max(0, room)]
            body = (body + '\n\n' if body else '') + '## Artifact content\n\n' + text + (
                '\n\n[artifact text cut to fit NiOwl]' if cut else '')
        elif not body:
            body = f'Artifact: {url}'
        sources = _merge_sources(url, sources)
        if 'artifact' not in tags:
            tags = ['artifact'] + tags
    if not title.strip():
        return 'title is required.', True
    if not body:
        return 'body is required (or an artifact file / link).', True
    try:
        saved = store.save(title=title, body=body, sources=sources, tags=tags,
                           project=str(args.get('project') or project_name()), client=c.client, kind=kind, url=url)
    except ValueError as e:
        return str(e), True
    msg = f"Saved to NiOwl on this PC as {saved['id']}: {saved['title']}."
    if saved['redacted']:
        msg += ' Secret-looking values were replaced with [redacted].'
    if _connected(c):
        s = sync_notes(c, store)
        n = store.get(saved['id']) or {}
        if n.get('sync_state') == 'synced':
            msg += f" Also saved in NIRINA as {n['remote_id']}."
        elif s.get('error'):
            msg += f" Not yet in NIRINA ({s['error']}); it is retried on the next sync."
        else:
            msg += ' NIRINA is not reachable right now; the note is copied to it on the next connection.'
    else:
        msg += ' (Kept on this PC. When NIRINA is installed and connected, local notes are copied to it.)'
    return msg, False


def tool_delete(c: 'Client', store: LocalStore, args: dict):
    iid = str(args.get('id') or '')
    if not iid:
        return 'id is required.', True
    if iid.startswith(LOCAL_PREFIX):
        st = store.delete(iid)
        if st == 'missing':
            return f'No local NiOwl note {iid}.', True
        if st == 'queued' and _connected(c):
            sync_notes(c, store)
        return f'Deleted {iid} from NiOwl' + (' (and from NIRINA)' if st == 'queued' else '') + '.', False
    if not _connected(c):
        return 'That id belongs to NIRINA, which is not connected to this agent.', True
    c.call('DELETE', 'notes/' + urllib.parse.quote(iid, safe='.'))
    n = store.by_remote(iid)
    if n:
        store.mark(n['ref'], 'purge')
    return f'Deleted {iid} from NiOwl.', False


def run_tool(c: 'Client', name: str, args: dict, store: LocalStore = None):
    """(text, is_error). Local store always; NIRINA too while paired."""
    args = args if isinstance(args, dict) else {}
    store = store or LocalStore()
    try:
        if name == 'niowl_status':
            return tool_status(c, store)
        if name == 'niowl_search':
            return tool_search(c, store, args)
        if name == 'niowl_get':
            return tool_get(c, store, args)
        if name == 'niowl_ask':
            return tool_ask(c, store, args)
        if name == 'niowl_save':
            return tool_save(c, store, args)
        if name == 'niowl_delete':
            return tool_delete(c, store, args)
        if name == 'niowl_page':
            url = ui_open(c)
            return (f'NiOwl page (this PC only): {url}\nIt opened in the browser; if not, give the user this link. It '
                    'stops by itself after an hour without use.'), False
        return f'Unknown tool: {name[:80]}', True
    except NotPaired as e:
        if e.revoked:
            store.forget_remote(c.url)
        return e.message, False
    except Unreachable:
        return off_message(c.url), True
    except ApiError as e:
        return f'NiOwl: {e.message}', True
    except (OSError, sqlite3.Error) as e:
        return (f'NiOwl could not read or write its files in {config_path().parent} ({type(e).__name__}). Try again; '
                'if it repeats, check that they are not locked by another program.'), True
