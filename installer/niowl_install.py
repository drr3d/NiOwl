"""NiOwl plugin installer (standard library only). Called by install.ps1 / install.sh next to this folder.

    niowl_install.py install claude|agy|all     prepare the plugin for Claude Code and/or the Antigravity CLI
    niowl_install.py uninstall claude|agy|all   undo exactly what install did (reversible)
    niowl_install.py update                      refresh the installed copy for the targets already installed
    niowl_install.py status                      what is installed where
    niowl_install.py pair claude|agy [--url URL] [--kb]   ask the owner for access (code approved in NIRINA Konsol)

Options: --user-home DIR (default: your home), --niowl-home DIR (default: %LOCALAPPDATA%\\NiOwl or
~/.local/share/niowl, or env NIOWL_HOME), --python PATH (default: this interpreter), --force (replace a foreign
``niowl`` MCP entry or link; never a real folder). Aliases: -Uninstall X, -Update.

What it touches:
- Always: ``<niowl-home>/plugin`` (a copy of the plugin with the interpreter path filled in) and
  ``<niowl-home>/install.json`` (what was installed, for uninstall). Tokens stay in ``tokens.json`` (never in the
  plugin or in an agent config) and are removed only by ``niowl_mcp.py forget``.
- claude: nothing outside the NiOwl home. Claude Code installs the plugin itself from the printed commands
  (``/plugin marketplace add <niowl-home>/plugin`` then ``/plugin install niowl@niowl``).
- agy (CLI path only, ``~/.gemini/config/``): one junction (Windows, no admin) or symlink per skill in
  ``skills/``, and a ``niowl`` entry merged into ``mcp_config.json`` (backup first, other entries untouched, UTF-8
  without BOM). It refuses to replace a real folder or a link / entry that is not its own (``--force`` allows replacing
  a foreign link or entry, never a real folder). NIRINA's agy writer profile homes are never touched.
"""
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent                          # addons/niowl/plugin
SKILLS = ('niowl', 'niowl-save', 'niowl-search', 'niowl-ask', 'niowl-page')
MARKER = '.niowl-install'
TARGETS = ('claude', 'agy')
MANIFEST_VERSION = 1
SAFE_ARG = re.compile(r'[A-Za-z0-9_\-./:~+]+')   # means the same unquoted in bash, cmd and PowerShell


class InstallError(Exception):
    pass


def default_niowl_home() -> Path:
    if os.environ.get('NIOWL_HOME'):
        return Path(os.environ['NIOWL_HOME'])
    if os.name == 'nt':
        return Path(os.environ.get('LOCALAPPDATA') or (Path.home() / 'AppData' / 'Local')) / 'NiOwl'
    return Path(os.environ.get('XDG_DATA_HOME') or (Path.home() / '.local' / 'share')) / 'niowl'


# ---------------------------------------------------------------------------------------------- links
def is_link(p: Path) -> bool:
    try:
        st = os.lstat(p)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    return getattr(st, 'st_reparse_tag', 0) == getattr(stat, 'IO_REPARSE_TAG_MOUNT_POINT', 0xA0000003)


def link_target(p: Path) -> str:
    try:
        t = os.readlink(p)
    except (OSError, ValueError):
        return ''
    t = str(t)
    for pre in ('\\\\?\\', '\\??\\'):
        if t.startswith(pre):
            t = t[len(pre):]
    return t


def same_path(a, b) -> bool:
    try:
        return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))
    except (TypeError, ValueError):
        return False


def make_link(link: Path, target: Path) -> None:
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(str(target), str(link), target_is_directory=True)


def remove_link(link: Path) -> None:
    """Remove a junction / symlink only (never its target)."""
    if not is_link(link):
        raise InstallError(f'Refusing to remove {link}: it is not a link.')
    if os.name == 'nt':
        os.rmdir(link)                              # removes the junction itself, the target is untouched
    else:
        os.unlink(link)


# ---------------------------------------------------------------------------------------------- JSON files
def read_json(p: Path):
    raw = p.read_bytes()
    try:
        return json.loads(raw.decode('utf-8-sig') or '{}'), raw
    except (UnicodeDecodeError, ValueError):
        raise InstallError(f'{p} is not valid JSON; fix it by hand first (nothing was changed).') from None


def short_path(p: str) -> str:
    """Windows 8.3 short form of an existing path ('' when not available, e.g. 8.3 names off on that volume)."""
    if os.name != 'nt':
        return ''
    try:
        import ctypes
        from ctypes import wintypes
        f = ctypes.windll.kernel32.GetShortPathNameW
        f.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        f.restype = wintypes.DWORD
        n = f(str(p), None, 0)
        if not n:
            return ''
        buf = ctypes.create_unicode_buffer(n)
        return buf.value if f(str(p), buf, n) else ''
    except Exception:
        return ''


def write_json(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + '.niowl-tmp')
    tmp.write_bytes((json.dumps(data, indent=2, ensure_ascii=False) + '\n').encode('utf-8'))   # UTF-8, no BOM
    os.replace(tmp, p)


# ---------------------------------------------------------------------------------------------- installer
class Installer:
    def __init__(self, user_home=None, niowl_home=None, python=None, force=False, out=print, source=SOURCE):
        self.user_home = Path(user_home) if user_home else Path.home()
        self.niowl_home = Path(niowl_home) if niowl_home else default_niowl_home()
        # absolute, not resolved: a venv interpreter is a symlink on macOS/Linux and must stay the venv one
        self.python = os.path.abspath(str(python or sys.executable))
        self.force = force
        self.out = out
        self.source = Path(source)
        self._msgs = []
        self.warnings = []

    # ------------------------------------------------------------------ output (printed after the manifest is saved)
    def say(self, teks: str) -> None:
        self._msgs.append(teks)

    def flush(self) -> None:
        msgs, self._msgs = self._msgs, []
        for teks in msgs:
            try:
                self.out(teks)
            except Exception:                         # a console that cannot print never breaks the install
                pass

    # ------------------------------------------------------------------ paths
    @property
    def plugin_dir(self) -> Path:
        return self.niowl_home / 'plugin'

    @property
    def manifest_path(self) -> Path:
        return self.niowl_home / 'install.json'

    @property
    def mcp_script(self) -> Path:
        return self.plugin_dir / 'niowl' / 'mcp' / 'niowl_mcp.py'

    @property
    def agy_config(self) -> Path:
        return self.user_home / '.gemini' / 'config'

    # ------------------------------------------------------------------ manifest
    def manifest(self) -> dict:
        try:
            data = json.loads(self.manifest_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        data.setdefault('version', MANIFEST_VERSION)
        if not isinstance(data.get('installed'), dict):
            data['installed'] = {}
        return data

    def save_manifest(self, data: dict) -> None:
        if data.get('installed'):
            write_json(self.manifest_path, data)
        elif self.manifest_path.exists():
            self.manifest_path.unlink()

    # ------------------------------------------------------------------ plugin copy
    def shell_arg(self, path: str) -> str:
        """One path for a hook command line. The shell Claude Code uses for hooks on Windows is not fixed (bash, cmd
        or PowerShell), so: plain when it only has safe characters; on Windows the 8.3 short form when the path has
        spaces, quotes or non-ASCII characters; otherwise quoted (bash / cmd only, with a warning). POSIX: sh quoting."""
        if os.name != 'nt':
            return path if SAFE_ARG.fullmatch(path) else shlex.quote(path)
        p = path.replace('\\', '/')
        if SAFE_ARG.fullmatch(p):
            return p
        short = short_path(path).replace('\\', '/')
        if short and SAFE_ARG.fullmatch(short):
            return short
        self.warnings.append(f'The path {path} has spaces or special characters and no short (8.3) name: the hook '
                             'command is quoted, which works when Claude Code runs hooks in Git Bash or cmd, not in '
                             'PowerShell. Use --niowl-home without spaces if the SessionStart line does not appear.')
        return '"' + p + '"'

    def _hook_command(self, sub: str, client: str) -> str:
        self.niowl_home.mkdir(parents=True, exist_ok=True)
        py = self.shell_arg(self.python)
        if os.name == 'nt':
            # The script does not exist yet on a first install: the short form is taken from the NiOwl home (which
            # exists) and the safe ASCII tail is added.
            tail = '/plugin/niowl/mcp/niowl_mcp.py'
            home = str(self.niowl_home).replace('\\', '/')
            short = short_path(str(self.niowl_home)).replace('\\', '/')
            if SAFE_ARG.fullmatch(home + tail):
                script = home + tail
            elif short and SAFE_ARG.fullmatch(short + tail):
                script = short + tail
            else:
                script = self.shell_arg(home + tail)
        else:
            script = self.shell_arg(str(self.mcp_script))
        return f'{py} -I -B {script} hook {sub} --client {client}'

    def copy_plugin(self) -> bool:
        """Copy the plugin to <niowl-home>/plugin and fill in the interpreter. Returns True when files changed."""
        src_market = self.source / '.claude-plugin' / 'marketplace.json'
        src_plugin = self.source / 'niowl'
        if not src_market.is_file() or not (src_plugin / '.claude-plugin' / 'plugin.json').is_file():
            raise InstallError(f'Plugin sources not found in {self.source}.')
        if self.plugin_dir.exists() and (is_link(self.plugin_dir) or not (self.plugin_dir / MARKER).is_file()):
            raise InstallError(f'{self.plugin_dir} exists but was not created by this installer; move it away first.')
        new = self.niowl_home / 'plugin.niowl-new'
        if new.exists():
            if is_link(new):
                raise InstallError(f'{new} is a link; remove it by hand.')
            shutil.rmtree(new)
        (new / '.claude-plugin').mkdir(parents=True)
        shutil.copy2(src_market, new / '.claude-plugin' / 'marketplace.json')
        shutil.copytree(src_plugin, new / 'niowl', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        write_json(new / 'niowl' / '.mcp.json', {'mcpServers': {'niowl': {
            'command': self.python, 'args': ['-I', '-B', str(self.mcp_script), '--client', 'claude-code'], 'env': {}}}})
        hooks = {'hooks': {
            'SessionStart': [{'hooks': [{'type': 'command', 'command': self._hook_command('session-start', 'claude-code'),
                                         'timeout': 10}]}],
            'Stop': [{'hooks': [{'type': 'command', 'command': self._hook_command('stop', 'claude-code'),
                                 'timeout': 10}]}]}}
        write_json(new / 'niowl' / 'hooks' / 'hooks.json', hooks)
        # Installed version = source version + "-local.<build>"; the build goes up whenever the installed files change,
        # so Claude Code sees a new version after "update" (it caches plugins per version).
        pj = new / 'niowl' / '.claude-plugin' / 'plugin.json'
        meta = json.loads(pj.read_text(encoding='utf-8'))
        base = str(meta.get('version') or '0.0.0')
        build = self._installed_build()
        meta['version'] = f'{base}-local.{max(build, 1)}'
        write_json(pj, meta)
        changed = not self.plugin_dir.exists() or _tree_digest(new, skip={MARKER}) != _tree_digest(self.plugin_dir,
                                                                                                  skip={MARKER})
        if changed and self.plugin_dir.exists():
            build += 1
            meta['version'] = f'{base}-local.{build}'
            write_json(pj, meta)
        self.version = meta['version']
        (new / MARKER).write_text(json.dumps({'source': str(self.source), 'python': self.python, 'build': max(build, 1),
                                              'time': time.time()}), encoding='utf-8')
        if self.plugin_dir.exists():
            old = self.niowl_home / 'plugin.niowl-old'
            if old.exists() and not is_link(old):
                shutil.rmtree(old)
            os.replace(self.plugin_dir, old)
            os.replace(new, self.plugin_dir)
            shutil.rmtree(old)
        else:
            os.replace(new, self.plugin_dir)
        return changed

    def _installed_build(self) -> int:
        try:
            return int(json.loads((self.plugin_dir / MARKER).read_text(encoding='utf-8')).get('build') or 1)
        except (OSError, ValueError, TypeError, AttributeError):
            return 1

    def remove_plugin_copy(self) -> None:
        if self.plugin_dir.exists():
            if is_link(self.plugin_dir) or not (self.plugin_dir / MARKER).is_file():
                raise InstallError(f'{self.plugin_dir} was not created by this installer; not removed.')
            shutil.rmtree(self.plugin_dir)

    # ------------------------------------------------------------------ claude
    def install_claude(self, m: dict) -> None:
        already = 'claude' in m['installed']
        changed = self.copy_plugin()
        m['installed']['claude'] = {'plugin_dir': str(self.plugin_dir), 'time': time.time()}
        market_path = str(self.plugin_dir)
        market_path = f'"{market_path}"' if ' ' in market_path else market_path
        self.say(('Updated' if changed else 'Up to date') + f': NiOwl plugin {self.version} for Claude Code in '
                 f'{self.plugin_dir}')
        for w in dict.fromkeys(self.warnings):
            self.say('Warning: ' + w)
        if already:
            if changed:
                self.say('In Claude Code run:  /plugin marketplace update niowl   (then restart Claude Code; if the old '
                         'version stays, run /plugin install niowl@niowl again)')
            return
        self.say('Next, in Claude Code (once):')
        self.say(f'  /plugin marketplace add {market_path}')
        self.say('  /plugin install niowl@niowl')
        self.say('NiOwl works right away: notes are kept on this PC. Optional, when NIRINA runs on this PC: ask Claude '
                 'to run niowl_status (or run this installer with "pair claude") and approve the code in NIRINA Konsol; '
                 'local notes are then copied to NIRINA.')

    def uninstall_claude(self, m: dict) -> None:
        m['installed'].pop('claude', None)
        self.say('Claude Code: run these first (or now) so it stops loading the plugin:')
        self.say('  /plugin uninstall niowl@niowl')
        self.say('  /plugin marketplace remove niowl')
        self.say('Removed the NiOwl plugin record for Claude Code.')

    # ------------------------------------------------------------------ agy
    def _agy_entry(self) -> dict:
        return {'command': self.python, 'args': ['-I', '-B', str(self.mcp_script), '--client', 'agy'], 'env': {}}

    @staticmethod
    def _ours(entry, recorded) -> bool:
        """Ours = exactly the entry this installer recorded. An entry the user edited afterwards is theirs: it is not
        overwritten (without --force) and not removed."""
        return isinstance(entry, dict) and recorded is not None and entry == recorded

    def _preflight_agy(self, rec: dict) -> list:
        """Every check before anything changes: agy home, plugin folder, each skill link, mcp_config.json (valid JSON
        object, no foreign "niowl" entry). Returns the link plan [(link, target, action, old_target)]."""
        gemini = self.user_home / '.gemini'
        if not gemini.is_dir() and not self.force:
            raise InstallError(f'Antigravity home not found ({gemini}). Install and start agy once, or use --force.')
        if self.plugin_dir.exists() and (is_link(self.plugin_dir) or not (self.plugin_dir / MARKER).is_file()):
            raise InstallError(f'{self.plugin_dir} exists but was not created by this installer; move it away first.')
        plan = []
        for name in SKILLS:
            link, target = self.agy_config / 'skills' / name, self.plugin_dir / 'niowl' / 'skills' / name
            if is_link(link):
                if same_path(link_target(link), target):
                    plan.append((link, target, 'keep', None))
                    continue
                if not self.force:
                    raise InstallError(f'{link} is a link to {link_target(link)} (not ours). Use --force to replace it. '
                                       'Nothing was changed.')
                plan.append((link, target, 'replace', link_target(link)))
            elif link.exists():
                raise InstallError(f'{link} is a real folder or file; move it away first (never deleted). Nothing was '
                                   'changed.')
            else:
                plan.append((link, target, 'create', None))
        path = self.agy_config / 'mcp_config.json'
        if path.exists():
            data, _raw = read_json(path)
            if not isinstance(data, dict):
                raise InstallError(f'{path} does not hold a JSON object; nothing was changed.')
            servers = data.get('mcpServers', {})
            if servers is not None and not isinstance(servers, dict):
                raise InstallError(f'"mcpServers" in {path} is not an object; nothing was changed.')
            cur = (servers or {}).get('niowl')
            prev = (rec.get('mcp') or {}).get('entry')
            if cur is not None and cur != self._agy_entry() and not self._ours(cur, prev) and not self.force:
                raise InstallError(f'{path} already has an MCP server named "niowl" that this installer did not write '
                                   '(or that was edited after install). Use --force to replace it. Nothing was changed.')
        return plan

    def install_agy(self, m: dict) -> None:
        gemini = self.user_home / '.gemini'
        rec = m['installed'].get('agy') or {'skills': [], 'mcp': {}}
        plan = self._preflight_agy(rec)
        if (gemini / 'antigravity-cli').is_dir() and not self.agy_config.is_dir():
            self.say(f'Note: only the old agy folder {gemini / "antigravity-cli"} exists; agy moves it to '
                     f'{self.agy_config} on its first start. Installing into the new folder.')
        self.copy_plugin()
        skills_dir = self.agy_config / 'skills'
        skills_dir.mkdir(parents=True, exist_ok=True)
        created = []                                   # (link, old target or None) for the rollback
        try:
            for link, target, action, old_target in plan:
                if action == 'keep':
                    continue
                if action == 'replace':
                    remove_link(link)
                make_link(link, target)
                created.append((link, old_target))
            rec['mcp'] = self._merge_mcp(rec.get('mcp') or {})
        except BaseException:
            for link, old_target in reversed(created):       # put everything back as it was
                try:
                    remove_link(link)
                    if old_target:
                        make_link(link, Path(old_target))
                except (OSError, InstallError):
                    pass
            raise
        rec['skills'] = [{'link': str(link), 'target': str(target)} for link, target, _a, _o in plan]
        rec['time'] = time.time()
        m['installed']['agy'] = rec
        self.say(f'Antigravity CLI: {len(plan)} skills linked in {skills_dir}, MCP server "niowl" in '
                 f'{self.agy_config / "mcp_config.json"}.')
        self.say('Restart agy. NiOwl works right away: notes are kept on this PC. Optional, when NIRINA runs on this PC: '
                 'ask agy to run niowl_status (or run this installer with "pair agy") and approve the code in NIRINA '
                 'Konsol; local notes are then copied to NIRINA.')

    def _merge_mcp(self, prev: dict) -> dict:
        path = self.agy_config / 'mcp_config.json'
        entry = self._agy_entry()
        info = {**prev, 'path': str(path), 'entry': entry, 'created_file': prev.get('created_file', False),
                'backups': list(prev.get('backups') or [])}
        if path.exists():
            data, raw = read_json(path)
            if not isinstance(data, dict):
                raise InstallError(f'{path} does not hold a JSON object; not changed.')
        else:
            data, raw = {}, None
            info['created_file'] = True
        servers = data.get('mcpServers')
        if servers is None:
            servers = {}
        if not isinstance(servers, dict):
            raise InstallError(f'"mcpServers" in {path} is not an object; not changed.')
        cur = servers.get('niowl')
        if cur == entry:
            return info                                   # idempotent: nothing to write, no new backup
        if cur is not None and not self._ours(cur, prev.get('entry')):
            self.say(f'Warning: the "niowl" entry in {path} was not written by this installer (or was edited); '
                     'replaced because of --force, and put back on uninstall.')
            if not self.force:
                raise InstallError(f'{path} already has an MCP server named "niowl" that this installer did not '
                                   'write. Use --force to replace it.')
            info['replaced_entry'] = cur                  # --force: put back on uninstall
        if raw is not None:
            backup = path.with_name(f'{path.name}.niowl-backup-{time.strftime("%Y%m%d%H%M%S")}')
            n = 1
            while backup.exists():
                backup = path.with_name(f'{path.name}.niowl-backup-{time.strftime("%Y%m%d%H%M%S")}-{n}')
                n += 1
            backup.write_bytes(raw)
            info['backups'].append(str(backup))
            if 'original_backup' not in prev:
                info['original_backup'] = str(backup)
            else:
                info['original_backup'] = prev['original_backup']
        elif prev.get('original_backup'):
            info['original_backup'] = prev['original_backup']
        servers['niowl'] = entry
        data['mcpServers'] = servers
        write_json(path, data)
        return info

    def uninstall_agy(self, m: dict) -> None:
        rec = m['installed'].get('agy') or {}
        removed = 0
        for item in rec.get('skills') or []:
            link = Path(item['link'])
            if is_link(link) and same_path(link_target(link), item['target']):
                remove_link(link)
                removed += 1
            elif link.exists():
                self.say(f'Left {link} in place: it is no longer the link this installer made.')
        info = rec.get('mcp') or {}
        if info.get('path'):
            self._unmerge_mcp(info)
        m['installed'].pop('agy', None)
        self.say(f'Antigravity CLI: removed {removed} skill links and the "niowl" MCP entry (when it was ours).')

    def _unmerge_mcp(self, info: dict) -> None:
        path = Path(info['path'])
        if not path.exists():
            return
        data, _raw = read_json(path)
        servers = data.get('mcpServers') if isinstance(data, dict) else None
        if not isinstance(servers, dict) or 'niowl' not in servers:
            return
        if not self._ours(servers['niowl'], info.get('entry')):
            self.say(f'Warning: left the "niowl" entry in {path}: it was changed after install, so it is yours now.')
            return
        del servers['niowl']
        if isinstance(info.get('replaced_entry'), dict):
            servers['niowl'] = info['replaced_entry']        # the entry --force replaced comes back
        backup = Path(info['original_backup']) if info.get('original_backup') else None
        without = {k: v for k, v in data.items() if k != 'mcpServers'} if not servers else None
        restored = True
        if info.get('created_file') and not servers and set(data) <= {'mcpServers'}:
            path.unlink()                                   # the file did not exist before install
        elif backup is not None and backup.is_file() and (_same_json(data, backup)
                                                          or (without is not None and _same_json(without, backup))):
            shutil.copyfile(backup, path)                   # nothing else changed: original bytes back
        else:
            write_json(path, data)                          # others edited it meanwhile: only our entry removed
            restored = False
        for b in info.get('backups') or []:                 # keep the original backup only when it was not restored
            try:
                bp = Path(b)
                if bp.is_file() and (restored or backup is None or not same_path(bp, backup)):
                    bp.unlink()
            except OSError:
                pass

    # ------------------------------------------------------------------ commands
    def install(self, target: str) -> None:
        m = self.manifest()
        m.update(python=self.python, source=str(self.source), niowl_home=str(self.niowl_home))
        try:
            for t in (TARGETS if target == 'all' else (target,)):
                getattr(self, f'install_{t}')(m)
                self.save_manifest(m)                 # saved before anything is printed
        finally:
            self.flush()

    def uninstall(self, target: str) -> None:
        m = self.manifest()
        try:
            for t in (TARGETS if target == 'all' else (target,)):
                if t in m['installed']:
                    getattr(self, f'uninstall_{t}')(m)
                    self.save_manifest(m)
                else:
                    self.say(f'{t}: not installed by this installer.')
            if not m['installed']:
                self.remove_plugin_copy()
                self.save_manifest(m)
                self.say(f'Removed {self.plugin_dir}. Tokens (if any) stay in the NiOwl token file until you run '
                         '"niowl_mcp.py forget".')
        finally:
            self.flush()

    def update(self) -> None:
        m = self.manifest()
        try:
            if not m['installed']:
                self.say('Nothing installed yet.')
                return
            for t in [t for t in TARGETS if t in m['installed']]:
                getattr(self, f'install_{t}')(m)
                self.save_manifest(m)
        finally:
            self.flush()

    def status(self) -> None:
        m = self.manifest()
        self.out(f'NiOwl home: {self.niowl_home}')
        self.out(f'Plugin copy: {self.plugin_dir if (self.plugin_dir / MARKER).is_file() else "not installed"}')
        for t in TARGETS:
            self.out(f'{t}: ' + ('installed' if t in m['installed'] else 'not installed'))

    def pair(self, target: str, url: str = '', kb: bool = False) -> int:
        if not self.mcp_script.is_file():
            raise InstallError('Install first (install claude / install agy).')
        client = {'claude': 'claude-code', 'agy': 'agy'}.get(target, 'claude-code')
        cmd = [self.python, '-I', '-B', str(self.mcp_script), 'pair', '--client', client]
        if url:
            cmd += ['--url', url]
        if kb:
            cmd.append('--kb')
        return subprocess.call(cmd)


def _same_json(data, path: Path) -> bool:
    try:
        return json.loads(Path(path).read_bytes().decode('utf-8-sig') or '{}') == data
    except (OSError, UnicodeDecodeError, ValueError):
        return False


def _tree_digest(root: Path, skip=()) -> dict:
    out = {}
    for p in sorted(root.rglob('*')):
        if p.is_file() and p.name not in skip:
            out[str(p.relative_to(root))] = p.read_bytes()
    return out


# ---------------------------------------------------------------------------------------------- CLI
def parse(argv):
    o = {'cmd': '', 'target': '', 'user_home': None, 'niowl_home': None, 'python': None, 'force': False, 'url': '',
         'kb': False}
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ('--user-home', '--niowl-home', '--python', '--url') and i + 1 < len(argv):
            o[a[2:].replace('-', '_')] = argv[i + 1]
            i += 2
            continue
        if a in ('--force', '-Force'):
            o['force'] = True
        elif a == '--kb':
            o['kb'] = True
        elif a.lower() == '-uninstall':
            rest.append('uninstall')
        elif a.lower() == '-update':
            rest.append('update')
        else:
            rest.append(a)
        i += 1
    if rest:
        o['cmd'] = rest[0].lower()
    if len(rest) > 1:
        o['target'] = rest[1].lower()
    if o['cmd'] in ('claude', 'agy', 'all'):                 # "install.ps1 claude" = install claude
        o['cmd'], o['target'] = 'install', o['cmd']
    return o


def _utf8_output() -> None:
    """-I ignores PYTHONUTF8: print non-ASCII paths even on a legacy console code page or into a pipe."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError, OSError):
            pass


def main(argv=None, out=print) -> int:
    _utf8_output()
    o = parse(list(sys.argv[1:] if argv is None else argv))
    inst = Installer(o['user_home'], o['niowl_home'], o['python'], o['force'], out)
    try:
        if o['cmd'] in ('install', 'uninstall'):
            if o['target'] not in ('claude', 'agy', 'all'):
                out(f'Usage: {o["cmd"]} claude|agy|all')
                return 2
            getattr(inst, o['cmd'])(o['target'])
            return 0
        if o['cmd'] == 'update':
            inst.update()
            return 0
        if o['cmd'] == 'status':
            inst.status()
            return 0
        if o['cmd'] == 'pair':
            return inst.pair(o['target'] or 'claude', o['url'], o['kb'])
    except InstallError as e:
        out(f'NiOwl installer: {e}')
        return 1
    out(__doc__)
    return 2


if __name__ == '__main__':
    sys.exit(main())
