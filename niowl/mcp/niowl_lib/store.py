"""Local note store (SQLite niowl.db): save, search, delete, artifacts, sync of local notes to NIRINA.
"""
import json
import os
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .config import MAX_OUTPUT, config_path
from .client import ApiError, Unreachable

# ---------------------------------------------------------------------------------------------- local store
# NiOwl works without NIRINA: every note is kept in a local SQLite store first (same user folder as the token file).
# When NIRINA is installed and paired, local notes are pushed to it once (idempotent by note id) and search covers both.
LOCAL_DB_NAME = 'niowl.db'
LOCAL_PREFIX = 'loc.'
MAX_LOCAL_TITLE = 200
MAX_LOCAL_BODY = 100_000        # same as the NIRINA plugin API, so every local note can be pushed unchanged
MAX_LOCAL_SOURCES = 30
MAX_LOCAL_TAGS = 12
MAX_SYNC_BATCH = 20
MAX_ARTIFACT_BYTES = 4 * 1024 * 1024
ARTIFACT_EXT = ('.html', '.htm', '.md', '.markdown', '.txt', '.json', '.csv', '.xml')
_SECRET_PATTERNS = (
    r'-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----',
    r'\b(?:sk|pk|rk)-(?:ant-|proj-|live-|test-)?[A-Za-z0-9_\-]{20,}',
    r'\bgh[pousr]_[A-Za-z0-9]{30,}', r'\bgithub_pat_[A-Za-z0-9_]{30,}', r'\bxox[abpr]-[A-Za-z0-9\-]{20,}',
    r'\bAKIA[0-9A-Z]{16}\b', r'\bAIza[0-9A-Za-z_\-]{30,}', r'\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}',
    r'(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|token)\s*[:=]\s*["\']?[^\s"\'<>]{6,}',
    r'(?i)\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:[^\s@/]+@',
)


def local_db_path() -> Path:
    env = os.environ.get('NIOWL_DB')
    return Path(env) if env else config_path().with_name(LOCAL_DB_NAME)


def redact_local(text: str):
    """(text, changed). Common secret shapes replaced with [redacted] before anything is stored or sent."""
    import re
    changed = False
    for pat in _SECRET_PATTERNS:
        text, n = re.subn(pat, '[redacted]', text)
        changed = changed or n > 0
    return text, changed


def artifact_text(path: str):
    """(text, note) of a local artifact source file (the file an agent published). HTML is reduced to readable text
    (scripts and styles dropped). Raises ValueError with a message for the agent when the file is not usable."""
    from html.parser import HTMLParser
    p = Path(str(path or '')).expanduser()
    if not p.is_absolute():
        p = Path.cwd() / p
    if p.suffix.lower() not in ARTIFACT_EXT:
        raise ValueError(f'Only text artifacts can be saved ({", ".join(ARTIFACT_EXT)}).')
    try:
        if not p.is_file():
            raise ValueError(f'Artifact file not found: {p}')
        if p.stat().st_size > MAX_ARTIFACT_BYTES:
            raise ValueError(f'Artifact file is larger than {MAX_ARTIFACT_BYTES // (1024 * 1024)} MB.')
        raw = p.read_text(encoding='utf-8', errors='replace')
    except OSError as e:
        raise ValueError(f'Artifact file cannot be read ({type(e).__name__}).') from None
    if p.suffix.lower() not in ('.html', '.htm'):
        return raw, ''

    class _Text(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.parts, self.skip, self.title = [], 0, ''
            self._in_title = False
            self.scripts, self._in_script = [], False

        def handle_starttag(self, tag, attrs):
            if tag in ('script', 'style', 'svg', 'noscript', 'template'):
                self.skip += 1
                self._in_script = tag == 'script'
            elif tag == 'title':
                self._in_title = True
            elif tag in ('p', 'div', 'section', 'article', 'li', 'tr', 'br', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
                         'table', 'ul', 'ol', 'pre', 'header', 'footer', 'main', 'details', 'summary'):
                self.parts.append('\n')
                if tag in ('h1', 'h2', 'h3'):
                    self.parts.append('#' * int(tag[1]) + ' ')
                elif tag == 'li':
                    self.parts.append('- ')

        def handle_endtag(self, tag):
            if tag in ('script', 'style', 'svg', 'noscript', 'template') and self.skip:
                self.skip -= 1
                self._in_script = False
            elif tag == 'title':
                self._in_title = False
            elif tag in ('td', 'th'):
                self.parts.append(' | ')

        def handle_data(self, data):
            if self._in_title:
                self.title += data
            elif self._in_script:
                self.scripts.append(data)
            elif not self.skip:
                self.parts.append(data)
    t = _Text()
    t.feed(raw)
    lines = [' '.join(x.split()) for x in ''.join(t.parts).split('\n')]
    lines = [x for x in lines if x]
    # A heading with nothing under it (filled by a script at runtime) is noise: readers would take it as empty.
    lines = [x for i, x in enumerate(lines)
             if not (x.startswith('#') and (i + 1 == len(lines) or lines[i + 1].startswith('#')))]
    # Paragraphs (blank lines) so readers that excerpt by paragraph (NIRINA's NiOwl assistant) can pick the relevant
    # parts instead of one huge block; a heading starts a new paragraph.
    text = '\n'.join(('\n' + x) if x.startswith('#') and i else x for i, x in enumerate(lines))
    prose = script_prose(''.join(t.scripts))
    if prose:
        # Pages that render their content from data in a script (steps, tables, cards) keep that text there. When the
        # script holds most of the content it goes first, so readers that only see the start get the substance.
        bagian = '## Text in the page scripts\n\n' + '\n\n'.join(prose)
        if sum(len(x) for x in prose) > len(text):
            text = bagian + ('\n\n## Static page text\n' + text if text else '')
        else:
            text += '\n\n' + bagian
    return text, ' '.join(t.title.split())


def script_prose(code: str) -> list:
    """Readable sentences inside JavaScript string literals (data of script-rendered pages), in order, without
    duplicates. Code-like strings (selectors, CSS, URLs, identifiers, base64) are skipped; HTML tags are stripped."""
    import re
    out, seen = [], set()
    for m in re.finditer(r'"((?:\\.|[^"\\\n])*)"|\'((?:\\.|[^\'\\\n])*)\'|`((?:\\.|[^`\\])*)`', code):
        raw = next(g for g in m.groups() if g is not None)
        txt = (raw.replace('\\n', ' ').replace('\\"', '"').replace("\\'", "'").replace('\\\\', '\\'))
        txt = re.sub(r'<[^>]{0,200}>', ' ', txt)
        txt = re.sub(r'\$\{[^}]{0,200}\}', ' ', txt)
        # pieces of HTML built by concatenation ('<span class="chip" id="cnt-' + i + '">'): an open tag without its
        # end, the end of a tag from the previous piece, and attribute text are markup, not prose
        txt = re.sub(r'<[a-zA-Z/!][^>]*$', ' ', txt)
        txt = re.sub(r'^[^<>]*?["\']\s*/?>', ' ', txt)
        txt = ' '.join(txt.split())
        if re.search(r'[<>]|\b[\w-]+=["\']|^["\']', txt):
            continue
        if txt in seen:
            continue
        if re.fullmatch(r'[0-9a-f]{7,40}', txt):                  # commit hashes stay searchable
            seen.add(txt)
            out.append(txt)
            continue
        if len(txt) < 12 or ' ' not in txt:
            continue
        letters = sum(c.isalpha() for c in txt)
        if letters < 0.4 * len(txt) or re.search(r'[{};]|=>|function\b|\bvar\b|\bconst\b|^[.#@][\w-]|https?://\S+$', txt):
            continue
        seen.add(txt)
        out.append(txt)
    return out
SCHEMA_VERSION = 2
OPTIMIZE_EVERY = 200             # index merge after this many writes (keeps the inverted index compact)
_SCHEMA_READY: dict = {}         # path -> (fts, trigram) once the schema was checked in this process


class LocalStore:
    """Notes of this OS user, kept by the plugin itself (SQLite, standard library only).

    Search engine, the same principles as web search at a small scale:
      - inverted index (FTS5, external content: the text is stored once, in `notes`) with prefix indexes for
        type-ahead, kept in step with `notes` by triggers;
      - ranking: weighted BM25 (title 10, tags 5, project 2, body 1), newer first on ties; all words first, any word
        when nothing has all of them;
      - a trigram index as the fallback for typos, partial words and compound names (no hit in the word index);
      - snippets cut by SQLite around the matched words; paging; periodic index merge (`optimize`).
    """

    def __init__(self, path=None, clock=time.time):
        self.path = Path(path) if path else local_db_path()
        self.clock = clock
        self.fts = True
        self.trigram = True

    def _db(self):
        import sqlite3
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(str(self.path), timeout=5)
        db.row_factory = sqlite3.Row
        siap = _SCHEMA_READY.get(str(self.path))
        if siap is not None and self.path.exists():
            self.fts, self.trigram = siap
            return db
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript('''
            CREATE TABLE IF NOT EXISTS notes (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL, sources TEXT NOT NULL DEFAULT '[]',
                tags TEXT NOT NULL DEFAULT '[]', project TEXT NOT NULL DEFAULT '', client TEXT NOT NULL DEFAULT '',
                kind TEXT NOT NULL DEFAULT 'note', url TEXT NOT NULL DEFAULT '', created REAL NOT NULL,
                sync_state TEXT NOT NULL DEFAULT 'pending', remote_id TEXT NOT NULL DEFAULT '',
                remote_url TEXT NOT NULL DEFAULT '', sync_error TEXT NOT NULL DEFAULT '',
                deleted INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS notes_sync ON notes (sync_state, deleted);
            CREATE INDEX IF NOT EXISTS notes_created ON notes (deleted, created);
            CREATE INDEX IF NOT EXISTS notes_project ON notes (project);''')
        with db:
            self._index_schema(db)
        _SCHEMA_READY[str(self.path)] = (self.fts, self.trigram)
        return db

    def _index_schema(self, db) -> None:
        """Create / migrate the search indexes. v1 had a content copy (notes_fts): dropped and rebuilt as v2."""
        versi = db.execute('PRAGMA user_version').fetchone()[0]
        if versi < SCHEMA_VERSION:
            db.execute('DROP TABLE IF EXISTS notes_fts')
            for t in ('notes_ai', 'notes_ad', 'notes_au'):
                db.execute(f'DROP TRIGGER IF EXISTS {t}')
        cols = 'title, body, tags, project'
        try:
            db.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS notes_idx USING fts5({cols}, content='notes', "
                       "content_rowid='rowid', prefix='2 3', tokenize='unicode61 remove_diacritics 2')")
        except Exception:
            self.fts = self.trigram = False          # Python built without FTS5: plain LIKE search
            return
        try:
            db.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS notes_tri USING fts5({cols}, content='notes', "
                       "content_rowid='rowid', tokenize='trigram')")
        except Exception:
            self.trigram = False                     # SQLite older than 3.34: no typo / substring fallback
        idx = ['notes_idx'] + (['notes_tri'] if self.trigram else [])
        baru = 'new.rowid, new.title, new.body, new.tags, new.project'
        lama = 'old.rowid, old.title, old.body, old.tags, old.project'
        tambah = ' '.join(f'INSERT INTO {t}(rowid, {cols}) VALUES ({baru});' for t in idx)
        hapus = ' '.join(f"INSERT INTO {t}({t}, rowid, {cols}) VALUES ('delete', {lama});" for t in idx)
        db.execute(f'CREATE TRIGGER IF NOT EXISTS notes_ai AFTER INSERT ON notes BEGIN {tambah} END')
        db.execute(f'CREATE TRIGGER IF NOT EXISTS notes_ad AFTER DELETE ON notes BEGIN {hapus} END')
        db.execute(f'CREATE TRIGGER IF NOT EXISTS notes_au AFTER UPDATE OF title, body, tags, project ON notes '
                   f'BEGIN {hapus} {tambah} END')
        if versi < SCHEMA_VERSION:
            for t in idx:                            # index every existing note once (migration / new index)
                db.execute(f"INSERT INTO {t}({t}) VALUES ('rebuild')")
            db.execute(f'PRAGMA user_version={SCHEMA_VERSION}')

    def optimize(self) -> None:
        """Merge the index segments (what search engines do in the background)."""
        if not self.fts:
            return
        with self._tx() as db:
            for t in ['notes_idx'] + (['notes_tri'] if self.trigram else []):
                db.execute(f"INSERT INTO {t}({t}) VALUES ('optimize')")

    def _tx(self):
        """One connection per operation: committed on success, rolled back on error, always closed (an open handle
        would keep the file locked on Windows)."""
        from contextlib import contextmanager

        @contextmanager
        def tx():
            db = self._db()
            try:
                with db:
                    yield db
            finally:
                db.close()
        return tx()

    @staticmethod
    def _row(r) -> dict:
        d = dict(r)
        d.pop('rank_', None)
        for k in ('sources', 'tags'):
            try:
                d[k] = json.loads(d.get(k) or '[]')
            except ValueError:
                d[k] = []
        d['ref'] = d['id']
        d['id'] = LOCAL_PREFIX + d['id']
        return d

    def save(self, *, title: str, body: str, sources=(), tags=(), project: str = '', client: str = '',
             kind: str = 'note', url: str = '') -> dict:
        import uuid
        title = ' '.join(str(title or '').split())[:MAX_LOCAL_TITLE]
        body = str(body or '').strip()
        if not title or not body:
            raise ValueError('title and body are required.')
        if len(body) > MAX_LOCAL_BODY:
            raise ValueError(f'body is longer than {MAX_LOCAL_BODY} characters.')
        title, r1 = redact_local(title)
        body, r2 = redact_local(body)
        src, tg, r3 = [], [], False
        for s in list(sources or ())[:MAX_LOCAL_SOURCES]:
            s2, ch = redact_local(str(s)[:500])
            src.append(s2)
            r3 = r3 or ch
        for t in list(tags or ())[:MAX_LOCAL_TAGS]:
            tg.append('-'.join(str(t).split())[:40])
        nid = uuid.uuid4().hex
        with self._tx() as db:
            db.execute('INSERT INTO notes (id, title, body, sources, tags, project, client, kind, url, created) '
                       'VALUES (?,?,?,?,?,?,?,?,?,?)',
                       (nid, title, body, json.dumps(src, ensure_ascii=False), json.dumps(tg, ensure_ascii=False),
                        str(project or '')[:120], str(client or '')[:40], kind, str(url or '')[:500], self.clock()))
            jumlah = db.execute('SELECT MAX(rowid) FROM notes').fetchone()[0] or 0
        if self.fts and jumlah % OPTIMIZE_EVERY == 0:
            try:
                self.optimize()
            except sqlite3.Error:
                pass
        return {'id': LOCAL_PREFIX + nid, 'ref': nid, 'title': title, 'redacted': r1 or r2 or r3}

    def get(self, item_id: str):
        ref = str(item_id or '')[len(LOCAL_PREFIX):] if str(item_id or '').startswith(LOCAL_PREFIX) else ''
        if not ref:
            return None
        with self._tx() as db:
            r = db.execute('SELECT * FROM notes WHERE id=? AND deleted=0', (ref,)).fetchone()
        return self._row(r) if r else None

    def by_remote(self, remote_id: str):
        with self._tx() as db:
            r = db.execute('SELECT * FROM notes WHERE remote_id=? AND deleted=0', (str(remote_id or ''),)).fetchone()
        return self._row(r) if r else None

    SNIPPET_OPEN, SNIPPET_CLOSE = '\u0002', '\u0003'      # match markers in snippets (never in stored text)

    def revision(self) -> tuple:
        """Changes whenever a note is added or removed (topics and graph are cached per revision)."""
        try:
            with self._tx() as db:
                r = db.execute('SELECT COUNT(*), COALESCE(MAX(rowid), 0), COALESCE(SUM(rowid), 0), '
                               'COALESCE(MAX(created), 0) FROM notes WHERE deleted=0').fetchone()
            return tuple(r)
        except sqlite3.Error:
            return (0, 0, 0, 0)

    def all_notes(self, limit: int) -> list:
        """Newest notes with their text, for topics and the graph."""
        with self._tx() as db:
            rows = db.execute('SELECT * FROM notes WHERE deleted=0 ORDER BY created DESC LIMIT ?',
                              (max(1, int(limit)),)).fetchall()
        return [self._row(r) for r in rows]

    def search(self, query: str, limit: int = 8, skip_synced: bool = False, *, kind: str = None,
               project: str = None, newest: bool = False, offset: int = 0, since: float = None,
               until: float = None) -> list:
        """Ranked notes (dicts; `snip` = snippet around the matched words with SNIPPET_OPEN/CLOSE markers)."""
        import re
        words = re.findall(r'\w+', str(query or ''), re.UNICODE)[:12]
        cond, arg = ' AND n.deleted=0', []
        if skip_synced:
            cond += " AND n.sync_state != 'synced'"
        if kind in ('note', 'artifact'):
            cond, arg = cond + ' AND n.kind=?', arg + [kind]
        if project:
            cond, arg = cond + ' AND n.project=?', arg + [project]
        if since is not None:
            cond, arg = cond + ' AND n.created >= ?', arg + [float(since)]
        if until is not None:
            cond, arg = cond + ' AND n.created < ?', arg + [float(until)]
        page = [max(1, int(limit)), max(0, int(offset))]
        with self._tx() as db:
            if not words:
                return [self._row(r) for r in db.execute(
                    'SELECT n.* FROM notes n WHERE 1=1' + cond + ' ORDER BY n.created DESC LIMIT ? OFFSET ?',
                    (*arg, *page)).fetchall()]
            if not self.fts:
                like = ' AND '.join('(n.title LIKE ? OR n.body LIKE ? OR n.tags LIKE ?)' for _ in words)
                larg = [x for w in words for x in (f'%{w}%',) * 3]
                return [self._row(r) for r in db.execute(
                    'SELECT n.* FROM notes n WHERE ' + like + cond + ' ORDER BY n.created DESC LIMIT ? OFFSET ?',
                    (*larg, *arg, *page)).fetchall()]
            order = 'n.created DESC' if newest else 'rank_, n.created DESC'

            def run(table: str, match: str, weights: str):
                sql = (f"SELECT n.*, snippet({table}, 1, ?, ?, '…', 28) AS snip, bm25({table}, {weights}) AS rank_ "
                       f"FROM {table} JOIN notes n ON n.rowid = {table}.rowid WHERE {table} MATCH ?" + cond
                       + f' ORDER BY {order} LIMIT ? OFFSET ?')
                return db.execute(sql, (self.SNIPPET_OPEN, self.SNIPPET_CLOSE, match, *arg, *page)).fetchall()
            q = lambda w: '"' + w.replace('"', '') + '"'      # noqa: E731
            weights = '10.0, 1.0, 5.0, 2.0'
            rows = run('notes_idx', ' '.join(q(w) + '*' for w in words), weights)       # every word (prefix)
            if not rows and len(words) > 1:
                rows = run('notes_idx', ' OR '.join(q(w) + '*' for w in words), weights)  # any word
            if not rows and self.trigram:
                tri = [w for w in words if len(w) >= 3]
                if tri:                              # typo / substring fallback (trigram index)
                    rows = run('notes_tri', ' OR '.join(q(w) for w in tri), weights)
                    if not rows:
                        grams = sorted({w[i:i + 3] for w in tri for i in range(len(w) - 2)})[:40]
                        rows = run('notes_tri', ' OR '.join(q(g) for g in grams), weights)
        return [self._row(r) for r in rows]

    def projects(self) -> list:
        with self._tx() as db:
            return [r[0] for r in db.execute("SELECT project FROM notes WHERE deleted=0 AND project != '' "
                                             'GROUP BY project ORDER BY MAX(created) DESC LIMIT 100').fetchall()]

    def delete(self, item_id: str) -> str:
        """'deleted' | 'queued' (also delete in NIRINA on the next sync) | 'missing'."""
        n = self.get(item_id)
        if n is None:
            return 'missing'
        with self._tx() as db:
            if n['remote_id']:
                db.execute("UPDATE notes SET deleted=1, sync_state='delete_pending' WHERE id=?", (n['ref'],))
            else:
                db.execute('DELETE FROM notes WHERE id=?', (n['ref'],))
        return 'queued' if n['remote_id'] else 'deleted'

    def pending(self, limit: int = MAX_SYNC_BATCH) -> list:
        with self._tx() as db:
            rows = db.execute("SELECT * FROM notes WHERE deleted=0 AND sync_state IN ('pending', 'failed') "
                              'ORDER BY created LIMIT ?', (limit,)).fetchall()
        return [self._row(r) for r in rows]

    def deletions(self, limit: int = MAX_SYNC_BATCH) -> list:
        with self._tx() as db:
            rows = db.execute("SELECT * FROM notes WHERE deleted=1 AND sync_state='delete_pending' LIMIT ?",
                              (limit,)).fetchall()
        return [dict(r) for r in rows]

    def mark(self, ref: str, state: str, remote_id: str = '', remote_url: str = '', error: str = '') -> None:
        with self._tx() as db:
            if state == 'purge':
                db.execute('DELETE FROM notes WHERE id=?', (ref,))
            elif remote_id:
                db.execute('UPDATE notes SET sync_state=?, remote_id=?, remote_url=?, sync_error=? WHERE id=?',
                           (state, remote_id, remote_url, error[:300], ref))
            else:
                db.execute('UPDATE notes SET sync_state=?, sync_error=? WHERE id=?', (state, error[:300], ref))

    def forget_remote(self, remote_url: str) -> int:
        """After `forget` / a revoked token for that NIRINA: notes synced there become local-only again."""
        with self._tx() as db:
            n = db.execute("UPDATE notes SET sync_state='pending', remote_id='', remote_url='' WHERE remote_url=? "
                           'AND deleted=0', (remote_url,)).rowcount
            db.execute("DELETE FROM notes WHERE remote_url=? AND deleted=1", (remote_url,))
        return n

    def counts(self) -> dict:
        try:
            with self._tx() as db:
                r = db.execute("SELECT COUNT(*) AS total, SUM(sync_state IN ('pending','failed')) AS waiting, "
                               "SUM(sync_state='synced') AS synced, SUM(kind='artifact') AS artifacts "
                               'FROM notes WHERE deleted=0').fetchone()
            return {k: int(r[k] or 0) for k in ('total', 'waiting', 'synced', 'artifacts')}
        except Exception:
            return {'total': 0, 'waiting': 0, 'synced': 0, 'artifacts': 0}


def _revoked(c: 'Client', store: LocalStore, done: dict) -> dict:
    """The token was revoked in NIRINA: drop it, and notes synced there become local-only (pushed again on re-pair)."""
    c._unsaved = None
    c._update(lambda d: d['connections'].pop(c.k, None))
    store.forget_remote(c.url)
    done['error'] = 'access revoked in NIRINA'
    return done


def sync_notes(c: 'Client', store: LocalStore) -> dict:
    """Push local notes waiting for NIRINA (and queued deletions) while paired. Never starts pairing. Each note is sent
    with its local id as `ref`, so a retry after a lost answer does not create a duplicate in NIRINA."""
    done = {'pushed': 0, 'deleted': 0, 'failed': 0, 'error': ''}
    tok = c.token()
    if not tok:
        return done
    for n in store.deletions():
        try:
            c.http('DELETE', c.url, 'notes/' + urllib.parse.quote(n['remote_id'], safe='.'), token=tok)
            store.mark(n['id'], 'purge')
            done['deleted'] += 1
        except ApiError as e:
            if e.status in (403, 404):
                store.mark(n['id'], 'purge')       # already gone in NIRINA, or not ours to delete
            elif e.status == 401:
                return _revoked(c, store, done)
            else:
                done['failed'] += 1
        except Unreachable:
            return done
    for n in store.pending():
        body = {'title': n['title'], 'body': n['body'], 'sources': n['sources'], 'tags': n['tags'],
                'project': n['project'], 'ref': n['ref'], 'kind': n.get('kind') or 'note',
                'url': artifact_url_clean(n.get('url'))}      # a 0.3 note with a link NIRINA refuses still syncs
        try:
            r = c.http('POST', c.url, 'notes', token=tok, body=body)
            store.mark(n['ref'], 'synced', remote_id=str(r.get('id') or ''), remote_url=c.url)
            done['pushed'] += 1
        except ApiError as e:
            if e.status == 401:
                return _revoked(c, store, done)
            store.mark(n['ref'], 'failed', error=e.message)
            done['failed'] += 1
            done['error'] = e.message
        except Unreachable:
            return done
    return done


def fmt_local_hit(n: int, note: dict) -> list:
    kind = 'local artifact' if note.get('kind') == 'artifact' else 'local note'
    when = time.strftime('%Y-%m-%d', time.localtime(note.get('created') or 0))
    head = (f"[{n}] ({kind}) {note.get('title', '')} · saved {when}"
            + (f" · {note['project']}" if note.get('project') else '')
            + (f" · {note['url']}" if note.get('url') else '') + f" · id {note['id']}")
    snip = note.get('snip')
    if snip:
        snippet = ' '.join(str(snip).replace(LocalStore.SNIPPET_OPEN, '«').replace(LocalStore.SNIPPET_CLOSE, '»').split())
    else:
        snippet = ' '.join(str(note.get('body') or '').split())[:400]
    return [head, '    ' + snippet[:500]] if snippet else [head]


def fmt_local_item(note: dict, offset: int = 0, connected: bool = False) -> str:
    when = time.strftime('%Y-%m-%d %H:%M', time.localtime(note.get('created') or 0))
    meta = [('Artifact' if note.get('kind') == 'artifact' else 'Local note') + f' saved {when}']
    if note.get('project'):
        meta.append(note['project'])
    if note.get('url'):
        meta.append(note['url'])
    state = note.get('sync_state')
    meta.append('also in NIRINA' if state == 'synced' else 'sync to NIRINA failed, retried later' if state == 'failed'
                else 'waiting to sync to NIRINA' if connected else 'on this PC only')
    lines = [note.get('title', ''), ' · '.join(meta)]
    if note.get('tags'):
        lines.append('Tags: ' + ', '.join(note['tags']))
    if note.get('sources'):
        lines.append('Sources: ' + '; '.join(note['sources']))
    body = str(note.get('body') or '')
    part = body[offset:offset + MAX_OUTPUT - 2000]
    tail = ''
    if offset + len(part) < len(body):
        tail = (f'\n[{offset}-{offset + len(part)} of {len(body)} characters; call niowl_get with '
                f'offset={offset + len(part)} for more]')
    return '\n'.join(lines) + '\n---\n' + part + tail


def artifact_url_clean(url) -> str:
    """An artifact link in the form NIRINA accepts: http(s) (scheme in any case, stored lower case), no spaces or
    < > ", at most 500 characters. '' when it does not qualify (same rule as plugin_api._artifact_url)."""
    import re
    u = str(url or '').strip()
    m = re.fullmatch(r'(?i)(https?)(://[^\s<>"]+)', u)
    if not m or len(u) > 500:
        return ''
    return m.group(1).lower() + m.group(2)
