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
- agy (Antigravity CLI native plugin in ``~/.gemini/config/plugins/niowl/``): a self-contained plugin folder with
  ``plugin.json``, ``mcp_config.json`` (``--client agy``), ``hooks.json`` (``SessionStart`` + ``Stop``),
  ``rules/AGENTS.md``, ``skills/``, ``mcp/``, and ``ui/``. Refuses to overwrite a foreign folder or link (even with
  ``--force``). Upgrading from an older skill-link + global ``mcp_config.json`` install cleans up the old links and
  entry automatically. NIRINA's agy writer profile homes are never touched.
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

    @property
    def agy_plugin_dir(self) -> Path:
        return self.agy_config / 'plugins' / 'niowl'

    @property
    def agy_mcp_script(self) -> Path:
        return self.agy_plugin_dir / 'mcp' / 'niowl_mcp.py'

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

    def _hook_command(self, sub: str, client: str, base_dir: Path = None, tail: str = '/plugin/niowl/mcp/niowl_mcp.py') -> str:
        base_dir = base_dir or self.niowl_home
        base_dir.mkdir(parents=True, exist_ok=True)
        py = self.shell_arg(self.python)
        if os.name == 'nt':
            # The script may not exist yet on a first install: take the 8.3 short form from the existing parent folder
            # and append the safe ASCII tail.
            home = str(base_dir).replace('\\', '/')
            short = short_path(str(base_dir)).replace('\\', '/')
            if SAFE_ARG.fullmatch(home + tail):
                script = home + tail
            elif short and SAFE_ARG.fullmatch(short + tail):
                script = short + tail
            else:
                script = self.shell_arg(home + tail)
        else:
            script = self.shell_arg(str(base_dir) + tail)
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

        def _ignore_claude(folder, names):
            drop = {n for n in names if n == '__pycache__' or n.endswith('.pyc')}
            if Path(folder) == src_plugin:
                drop |= {'.antigravity-plugin', 'mcp_config.json', 'hooks.json'}
            return drop

        shutil.copytree(src_plugin, new / 'niowl', ignore=_ignore_claude)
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
        return {'command': self.python, 'args': ['-I', '-B', str(self.agy_mcp_script), '--client', 'agy'], 'env': {}}

    @staticmethod
    def _ours(entry, recorded) -> bool:
        """Ours = exactly the entry this installer recorded. An entry the user edited afterwards is theirs: it is not
        overwritten (without --force) and not removed."""
        return isinstance(entry, dict) and recorded is not None and entry == recorded

    def _preflight_agy(self, rec: dict) -> None:
        """Every check before anything changes: agy home and target plugin directory."""
        gemini = self.user_home / '.gemini'
        if not gemini.is_dir() and not self.force:
            raise InstallError(f'Antigravity home not found ({gemini}). Install and start agy once, or use --force.')
        src_plugin = self.source / 'niowl'
        if not (src_plugin / '.claude-plugin' / 'plugin.json').is_file():
            raise InstallError(f'Plugin sources not found in {self.source}.')
        if self.agy_plugin_dir.exists() and (is_link(self.agy_plugin_dir) or not (self.agy_plugin_dir / MARKER).is_file()):
            raise InstallError(f'{self.agy_plugin_dir} exists but was not created by this installer; move it away first.')
        global_mcp = self.agy_config / 'mcp_config.json'
        if global_mcp.exists():
            try:
                data, _raw = read_json(global_mcp)
                cur = (data.get('mcpServers') or {}).get('niowl') if isinstance(data, dict) else None
            except InstallError:
                cur = None
            prev = (rec.get('mcp') or {}).get('entry')
            if cur is not None and not self._ours(cur, prev):
                self.warnings.append(f'{global_mcp} already defines an MCP server named "niowl"; remove it if you '
                                     'want only the native plugin server.')

    def _copy_agy_plugin(self) -> tuple:
        """Build a native Antigravity plugin in ~/.gemini/config/plugins/niowl. Returns (changed, version)."""
        src_plugin = self.source / 'niowl'
        plugins_root = self.agy_plugin_dir.parent
        plugins_root.mkdir(parents=True, exist_ok=True)
        new = plugins_root / 'niowl.niowl-new'
        if new.exists():
            if is_link(new):
                raise InstallError(f'{new} is a link; remove it by hand.')
            shutil.rmtree(new)

        def _ignore(folder, names):
            drop = {n for n in names if n == '__pycache__' or n.endswith('.pyc')}
            if Path(folder) == src_plugin:
                drop |= {'.claude-plugin', '.antigravity-plugin', '.mcp.json', 'hooks'}
            return drop

        shutil.copytree(src_plugin, new, ignore=_ignore)
        agy_src_meta = src_plugin / '.antigravity-plugin' / 'plugin.json'
        src_meta = json.loads((agy_src_meta if agy_src_meta.is_file() else src_plugin / '.claude-plugin' / 'plugin.json').read_text(encoding='utf-8'))
        meta = {k: src_meta[k] for k in ('$schema', 'name', 'displayName', 'version', 'description', 'logo',
                                         'suggestedPrompts', 'author', 'homepage', 'repository', 'license', 'keywords')
                if k in src_meta}
        meta.setdefault('name', 'niowl')
        if 'logo' not in meta and (new / 'ui' / 'niowl_ikon.png').is_file():
            meta['logo'] = 'ui/niowl_ikon.png'
        write_json(new / 'plugin.json', meta)
        write_json(new / 'mcp_config.json', {'mcpServers': {'niowl': self._agy_entry()}})
        hooks = {'niowl': {
            'SessionStart': [{'type': 'command',
                              'command': self._hook_command('session-start', 'agy', plugins_root, '/niowl/mcp/niowl_mcp.py'),
                              'timeout': 10}],
            'Stop': [{'type': 'command',
                      'command': self._hook_command('stop', 'agy', plugins_root, '/niowl/mcp/niowl_mcp.py'),
                      'timeout': 10}],
        }}
        write_json(new / 'hooks.json', hooks)
        changed = not self.agy_plugin_dir.exists() or _tree_digest(new, skip={MARKER}) != _tree_digest(
            self.agy_plugin_dir, skip={MARKER})
        version = str(meta.get('version') or '0.0.0')
        (new / MARKER).write_text(json.dumps({'source': str(self.source), 'python': self.python, 'target': 'agy',
                                              'version': version, 'time': time.time()}), encoding='utf-8')
        if self.agy_plugin_dir.exists():
            old = plugins_root / 'niowl.niowl-old'
            if old.exists() and not is_link(old):
                shutil.rmtree(old)
            try:
                os.replace(self.agy_plugin_dir, old)
                os.replace(new, self.agy_plugin_dir)
                shutil.rmtree(old)
            except PermissionError:
                # On Windows a running agy MCP server can hold the directory handle; sync files in place instead.
                _sync_tree_in_place(new, self.agy_plugin_dir)
                shutil.rmtree(new, ignore_errors=True)
        else:
            os.replace(new, self.agy_plugin_dir)
        return changed, version

    def _cleanup_legacy_agy(self, rec: dict) -> int:
        """Remove legacy skill links and global mcp_config.json entry created by older installer versions."""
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
        return removed

    def install_agy(self, m: dict) -> None:
        gemini = self.user_home / '.gemini'
        rec = m['installed'].get('agy') or {}
        self._preflight_agy(rec)
        if (gemini / 'antigravity-cli').is_dir() and not self.agy_config.is_dir():
            self.say(f'Note: only the old agy folder {gemini / "antigravity-cli"} exists; agy moves it to '
                     f'{self.agy_config} on its first start. Installing into the new folder.')
        changed, version = self._copy_agy_plugin()
        if rec.get('skills') or (rec.get('mcp') or {}).get('path'):
            self._cleanup_legacy_agy(rec)
        m['installed']['agy'] = {'plugin_dir': str(self.agy_plugin_dir), 'version': version, 'time': time.time()}
        self.say(('Updated' if changed else 'Up to date') + f': NiOwl plugin {version} for Antigravity in '
                 f'{self.agy_plugin_dir} (MCP server, {len(SKILLS)} skills, hooks, rules).')
        for w in dict.fromkeys(self.warnings):
            self.say('Warning: ' + w)
        self.say('Restart agy. NiOwl works right away: notes are kept on this PC. Optional, when NIRINA runs on this PC: '
                 'ask agy to run niowl_status (or run this installer with "pair agy") and approve the code in NIRINA '
                 'Konsol; local notes are then copied to NIRINA.')

    def uninstall_agy(self, m: dict) -> None:
        rec = m['installed'].get('agy') or {}
        removed_plugin = False
        pdir = Path(rec['plugin_dir']) if rec.get('plugin_dir') else self.agy_plugin_dir
        if pdir.exists():
            if is_link(pdir) or not (pdir / MARKER).is_file():
                self.say(f'Left {pdir} in place: it was not created by this installer.')
            else:
                shutil.rmtree(pdir)
                removed_plugin = True
        removed_legacy = self._cleanup_legacy_agy(rec)
        m['installed'].pop('agy', None)
        if removed_plugin:
            self.say(f'Antigravity: removed plugin {pdir}.')
        elif removed_legacy or (rec.get('mcp') or {}).get('path'):
            self.say(f'Antigravity: removed {removed_legacy} legacy skill links and the "niowl" MCP entry (when it was ours).')
        else:
            self.say('Antigravity: removed the NiOwl plugin record.')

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
            agy_rec = m['installed'].get('agy') or {}
            if 'claude' not in m['installed'] and not agy_rec.get('skills') and self.plugin_dir.exists():
                self.remove_plugin_copy()
                self.say(f'Removed {self.plugin_dir}.')
            if not m['installed']:
                self.save_manifest(m)
                self.say('Tokens (if any) stay in the NiOwl token file until you run "niowl_mcp.py forget".')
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
        self.out(f'Antigravity plugin: {self.agy_plugin_dir if (self.agy_plugin_dir / MARKER).is_file() else "not installed"}')
        for t in TARGETS:
            self.out(f'{t}: ' + ('installed' if t in m['installed'] else 'not installed'))

    def pair(self, target: str, url: str = '', kb: bool = False) -> int:
        script = self.agy_mcp_script if target == 'agy' and self.agy_mcp_script.is_file() else self.mcp_script
        if not script.is_file():
            raise InstallError('Install first (install claude / install agy).')
        client = {'claude': 'claude-code', 'agy': 'agy'}.get(target, 'claude-code')
        cmd = [self.python, '-I', '-B', str(script), 'pair', '--client', client]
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


def _sync_tree_in_place(src: Path, dst: Path) -> None:
    """Copy files from src into an existing dst folder and prune removed files (Windows live-update fallback)."""
    keep = set()
    for p in sorted(src.rglob('*')):
        rel = p.relative_to(src)
        target = dst / rel
        if p.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif p.is_file():
            keep.add(rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, target)
    for p in sorted(dst.rglob('*'), reverse=True):
        rel = p.relative_to(dst)
        if p.is_file() and rel not in keep:
            try:
                p.unlink()
            except OSError:
                pass
        elif p.is_dir():
            try:
                if not any(p.iterdir()):
                    p.rmdir()
            except OSError:
                pass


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
