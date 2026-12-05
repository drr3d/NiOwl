"""Constants, file locations and the token file (pairing state) of the NiOwl plugin.
"""
import json
import os
import threading
import time
from pathlib import Path

ENTRY = Path(__file__).resolve().parent.parent / 'niowl_mcp.py'   # mcp/niowl_mcp.py (the script agents start)
PLUGIN_ROOT = ENTRY.parent.parent                                  # the plugin's niowl/ folder (prompts, ui/)
SERVER_NAME = 'niowl'
VERSION = '0.7.2'
PROTOCOL_VERSION = '2025-06-18'
CLIENTS = ('claude-code', 'agy', 'codex', 'other')
CLIENT_LABELS = {'claude-code': 'Claude Code', 'agy': 'Antigravity', 'codex': 'Codex', 'other': 'Coding agent'}
# Every tunable number is in params.json (read with params.param); texts in tools.json / prompt*.json.
SUPPORTED_PROTOCOLS = ('2025-06-18', '2025-03-26', '2024-11-05')
_PAIR_LOCK = threading.RLock()  # every token-file write of this process goes through it


# ---------------------------------------------------------------------------------------------- config
def config_path() -> Path:
    env = os.environ.get('NIOWL_CONFIG')
    if env:
        return Path(env)
    if os.name == 'nt':
        base = os.environ.get('LOCALAPPDATA') or str(Path.home() / 'AppData' / 'Local')
        return Path(base) / 'NiOwl' / 'tokens.json'
    base = os.environ.get('XDG_CONFIG_HOME') or str(Path.home() / '.config')
    return Path(base) / 'niowl' / 'tokens.json'


def load_config() -> dict:
    try:
        data = json.loads(config_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault('version', 1)
    for k in ('connections', 'pending', 'urls', 'settings'):
        if not isinstance(data.get(k), dict):
            data[k] = {}
    return data


def save_config(data: dict, sleep=time.sleep) -> None:
    """Atomic write (temp file per process and thread, then replace). On Windows a reader holding the file makes the
    replace fail for a moment, so it is retried; the temp file never stays behind. OSError when it still fails."""
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.parent.name.lower() == 'niowl':            # only our own folder, never the home folder itself
        try:
            os.chmod(p.parent, 0o700)
        except OSError:
            pass
    tmp = p.with_name(f'{p.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(data, f, indent=2, ensure_ascii=True)
        from .params import param
        tries = param('file_replace_tries')
        for i in range(tries):
            try:
                os.replace(tmp, p)
                return
            except PermissionError:
                if i == tries - 1:
                    raise
                sleep(0.05 * (i + 1))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def key(client: str, url: str) -> str:
    return f'{client} {url}'


def resolve_url(client: str, url: str = '') -> str:
    if url:
        return url.rstrip('/')
    env = os.environ.get('NIOWL_URL')
    if env:
        return env.rstrip('/')
    data = load_config()
    from .params import param
    return str(data['urls'].get(client) or data['urls'].get('*') or param('nirina_url')).rstrip('/')


def project_name() -> str:
    for env in ('CLAUDE_PROJECT_DIR', 'ANTIGRAVITY_WORKSPACE', 'NIOWL_PROJECT'):
        if os.environ.get(env):
            return Path(os.environ[env]).name[:120] if env in ('CLAUDE_PROJECT_DIR', 'ANTIGRAVITY_WORKSPACE') else os.environ[env][:120]
    try:
        return Path.cwd().name[:120]
    except OSError:
        return ''
