"""AI summary settings, the API key file and API key profiles.
"""
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .config import PLUGIN_ROOT, config_path, key
from .params import defaults, limit, param, user_values, view_load, view_save

# ---------------------------------------------------------------------------------------------- AI summary (page)
# "AI summary" on the local page: the top local hits for a question (redacted, size-capped) plus the prompt from
# prompt.json go to one engine. Engines, in the order set on the Settings panel (default below):
#   claude_cli  Claude Code CLI on this PC (`claude -p`, no tools, no MCP, no session saved, the user's own login)
#   nirina      NIRINA's NiOwl assistant (paired + online + "assistant" scope); NIRINA uses its own LLM and key
#   api_key     the user's own API key (Anthropic Messages API or an OpenAI-compatible endpoint), stored user-only
# The plugin never reads NIRINA's keys or files and never reads the Claude login files: it only runs the CLI.
AI_ENGINES = ('claude_cli', 'nirina', 'api_key')
AI_LABELS = {'claude_cli': 'Claude Code CLI', 'nirina': 'NIRINA assistant', 'api_key': 'Own API key'}
AI_PROVIDERS = ('anthropic', 'openai')
AI_SUMMARY_TAG = 'ai-summary'    # notes saved from a summary; left out of sources unless the setting includes them
AI_DEFAULTS = {'engine': 'auto', 'order': list(AI_ENGINES), 'claude_path': '', 'include_summaries': False,
               'api': {'provider': 'anthropic', 'base_url': '', 'model': ''}, 'profiles': [], 'active': ''}
# The four numbers of an AI summary: params.json (group "ai", form "ai"), stored in view.json like every number.
AI_NUM = {'timeout': 'ai_timeout', 'max_sources': 'ai_max_sources', 'max_chars': 'ai_max_chars',
          'max_tokens': 'ai_max_tokens'}


def ai_limits() -> dict:
    return {k: list(limit(p)) for k, p in AI_NUM.items()}


def ai_providers() -> dict:
    """niowl/ai_providers.json: default Anthropic address + quick-fill presets of the API key form."""
    return json.loads((PLUGIN_ROOT / 'ai_providers.json').read_text(encoding='utf-8'))


class AiError(Exception):
    """A message for the page (never contains a key or source text); `field` = the setting it is about."""

    def __init__(self, message: str = '', field: str = ''):
        super().__init__(message)
        self.field = field


def ai_settings_path() -> Path:
    return config_path().with_name('ai.json')


def ai_key_path() -> Path:
    return config_path().with_name('ai_key.json')


def ai_prompt_path() -> Path:
    return PLUGIN_ROOT / 'prompt.json'


def _ai_restrict(p: Path) -> None:
    """User-only access: chmod 600, and on Windows an ACL with only the current user (best effort)."""
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    if os.name == 'nt':
        import subprocess
        user = os.environ.get('USERNAME') or ''
        if user:
            try:
                subprocess.run(['icacls', str(p), '/inheritance:r', '/grant:r', f'{user}:F'], capture_output=True,
                               timeout=int(param('os_command_timeout')), check=False,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            except (OSError, subprocess.SubprocessError):
                pass


def _ai_write(p: Path, data: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f'{p.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(data, f, indent=2, ensure_ascii=True)
        tries = param('file_replace_tries')
        for i in range(tries):
            try:
                os.replace(tmp, p)
                break
            except PermissionError:
                if i == tries - 1:
                    raise
                time.sleep(0.05 * (i + 1))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    _ai_restrict(p)


def _ai_int(v, name: str) -> int:
    lo, hi = limit(AI_NUM[name])
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise AiError(f'{name} must be a number.', name)
    if not lo <= n <= hi:
        raise AiError(f'{name} must be between {lo} and {hi}.', name)
    return n


def _ai_text_ok(s: str, maks: int) -> bool:
    return len(s) <= maks and not any(ord(ch) < 32 or ord(ch) == 127 for ch in s)


def ai_validate(raw: dict, base: dict = None) -> dict:
    """Complete, checked settings from a (partial) dict; AiError with a readable message."""
    import copy
    out = copy.deepcopy(base or dict(AI_DEFAULTS, **_ai_numbers()))
    if not isinstance(raw, dict):
        raise AiError('Settings must be an object.')
    if 'engine' in raw:
        if raw['engine'] not in ('auto',) + AI_ENGINES:
            raise AiError('Unknown engine.', 'engine')
        out['engine'] = raw['engine']
    if 'order' in raw:
        order = raw['order']
        if not isinstance(order, list) or not all(isinstance(x, str) for x in order) \
                or sorted(order) != sorted(AI_ENGINES) or len(set(order)) != len(AI_ENGINES):
            raise AiError('The order must list each engine once.', 'order')
        out['order'] = list(order)
    if 'claude_path' in raw:
        cp = str(raw['claude_path'] or '').strip()
        if not _ai_text_ok(cp, 500):
            raise AiError('Claude path is not valid.', 'claude_path')
        if cp:
            if not os.path.isabs(cp):
                raise AiError('Claude path must be a full path (or empty to find `claude` on PATH).', 'claude_path')
            why = _ai_exe_problem(cp)
            if why:
                raise AiError(why, 'claude_path')
        out['claude_path'] = cp
    for k in AI_NUM:
        if k in raw:
            out[k] = _ai_int(raw[k], k)
    if 'include_summaries' in raw:
        if not isinstance(raw['include_summaries'], bool):
            raise AiError('include_summaries must be true or false.', 'include_summaries')
        out['include_summaries'] = raw['include_summaries']
    if 'api' in raw:
        api = raw['api']
        if not isinstance(api, dict):
            raise AiError('API settings must be an object.')
        prov = api.get('provider', out['api']['provider'])
        if prov not in AI_PROVIDERS:
            raise AiError('Provider must be anthropic or openai.', 'provider')
        base_url = str(api.get('base_url', out['api']['base_url']) or '').strip().rstrip('/')
        model = str(api.get('model', out['api']['model']) or '').strip()
        if not _ai_text_ok(base_url, 300):
            raise AiError('Base URL is not valid.', 'base_url')
        if not _ai_text_ok(model, 120):
            raise AiError('Model is not valid (up to 120 characters, one line).', 'model')
        if base_url:
            import re
            u = urllib.parse.urlsplit(base_url)
            try:
                u.port
            except ValueError:
                raise AiError('Base URL has an invalid port.', 'base_url')
            host = u.hostname or ''
            local = host in ('127.0.0.1', 'localhost', '::1')
            host_ok = bool(re.fullmatch(r'[A-Za-z0-9.\-]{1,253}|[0-9a-fA-F:]{2,39}', host))
            if u.scheme not in ('https', 'http') or (u.scheme == 'http' and not local) or not host_ok \
                    or u.username or u.password or u.query or u.fragment:
                raise AiError('Base URL must be https:// (http:// only for this PC), with a valid host and without '
                              'user, query or fragment.', 'base_url')
        out['api'] = {'provider': prov, 'base_url': base_url, 'model': model}
    return out


def ai_load_settings() -> dict:
    """Settings with the key profiles; `api` = the active profile (what the Own-key engine uses). A 0.3 single-key
    file (and its provider/model/base URL) becomes the first profile once."""
    import re
    with _AI_CFG_LOCK:
        try:
            raw = json.loads(ai_settings_path().read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raw = {}
        raw = raw if isinstance(raw, dict) else {}
        moved = _ai_numbers_migrate(raw)
        plain = {k: v for k, v in raw.items() if k not in ('profiles', 'active') and k not in AI_NUM}
        try:
            s = ai_validate(plain)
        except AiError:
            s = ai_validate({})
        profiles, seen = [], set()
        for p in raw.get('profiles') if isinstance(raw.get('profiles'), list) else []:
            c = _ai_profile_clean(p)
            if c and c['id'] not in seen:
                seen.add(c['id'])
                profiles.append(c)
        profiles = profiles[:limit('ai_max_profiles')[1]]   # the setting limits adding, never drops saved profiles
        active = raw.get('active') if raw.get('active') in seen else (profiles[0]['id'] if profiles else '')
        legacy = _ai_keys_raw().get('key')
        legacy = legacy if isinstance(legacy, str) and legacy else ''
        keys = _ai_keys()
        changed, target = False, ''
        if legacy or ('profiles' not in raw and s['api']['model']):     # a 0.3 file: once
            # a migration cut short after ai.json was written left this keyless profile: reuse it
            target = next((p['id'] for p in profiles if p['label'] == 'My API key' and p['id'] not in keys), '')
            if not target:
                target = _ai_new_id(profiles)
                profiles.append({'id': target, 'label': 'My API key', **s['api'], 'added': time.time(),
                                 'tested': 0.0, 'test_ok': None, 'test_msg': ''})
                changed = True
            active = active or target
        ids = {p['id'] for p in profiles}
        for kid in keys:                    # a key without profile (ai.json lost or reset): keep it usable
            if kid not in ids and re.fullmatch(r'p[0-9a-f]{8}', kid) and len(profiles) < limit('ai_max_profiles')[1]:
                profiles.append({'id': kid, 'label': 'Recovered key', 'provider': 'anthropic', 'base_url': '',
                                 'model': '', 'added': time.time(), 'tested': 0.0, 'test_ok': None, 'test_msg': ''})
                ids.add(kid)
                active = active or kid
                changed = True
        if changed or legacy or moved:
            s['profiles'], s['active'] = profiles, active
            _ai_write(ai_settings_path(), {k: v for k, v in s.items() if k not in AI_NUM})                # ai.json first, then the key file
            if legacy:
                _ai_keys_write(dict({k: v for k, v in keys.items() if k in ids}, **{target: legacy}))
        s['profiles'], s['active'] = profiles, active
        act = next((p for p in profiles if p['id'] == active), None)
        if act:
            s['api'] = {k: act[k] for k in ('provider', 'base_url', 'model')}
        s.update(_ai_numbers())
        return s


def _ai_numbers() -> dict:
    v = view_load()
    return {k: v[p] for k, p in AI_NUM.items()}


def _ai_numbers_migrate(raw: dict) -> bool:
    """0.4 kept the four numbers in ai.json: copy the ones that differ from the default to view.json (unless the user
    already set them there). True when ai.json still holds numbers: the caller rewrites it without them, so this runs
    once and a reset in Settings is never undone by an old ai.json value."""
    if not any(k in raw for k in AI_NUM):
        return False
    base, mine = defaults(), user_values()
    new = {}
    for k, p in AI_NUM.items():
        v = raw.get(k)
        if isinstance(v, bool) or not isinstance(v, (int, float, str)) or p in mine:
            continue
        try:
            v = int(float(v))
        except (TypeError, ValueError):
            continue
        if v != base[p]:
            new[p] = v
    for p, v in new.items():
        try:
            view_save({p: v})
        except ValueError:
            pass                                          # an invalid old value: the default stays
    return True


def ai_save_settings(raw: dict) -> dict:
    """Save general settings (profiles are changed with ai_profile_*). A legacy `api` dict edits the active profile."""
    with _AI_CFG_LOCK:
        cur = ai_load_settings()
        d = ai_validate({k: v for k, v in (raw or {}).items() if k not in ('profiles', 'active')}, cur)
        if isinstance(raw, dict) and 'api' in raw and d['active']:
            for p in d['profiles']:
                if p['id'] == d['active']:
                    p.update(d['api'])
        nums = {AI_NUM[k]: d[k] for k in AI_NUM if isinstance(raw, dict) and k in raw}
        if nums:
            view_save(nums)                                   # numbers live in view.json with every other number
        _ai_write(ai_settings_path(), {k: v for k, v in d.items() if k not in AI_NUM})
        return ai_load_settings()


def ai_key_set() -> bool:
    return bool(_ai_key())


def _ai_key(pid: str = None) -> str:
    return _ai_keys().get(pid or ai_load_settings()['active'], '')


def ai_key_save(value: str, pid: str = None) -> None:
    """Key of a profile (default: the active one; with no profile yet, one is made from the current settings)."""
    v = _ai_key_check(value)
    with _AI_CFG_LOCK:
        s = ai_load_settings()
        pid = pid or s['active']
        if not pid:
            pid = _ai_new_id(s['profiles'])
            s['profiles'].append({'id': pid, 'label': 'My API key', **s['api'], 'added': time.time(), 'tested': 0.0,
                                  'test_ok': None, 'test_msg': ''})
            s['active'] = pid
            _ai_write(ai_settings_path(), {k: v for k, v in s.items() if k not in AI_NUM})
        elif not any(p['id'] == pid for p in s['profiles']):
            raise AiError('That profile no longer exists.')
        keys = _ai_keys()
        keys[pid] = v
        _ai_keys_write(keys)


def ai_key_delete(pid: str = None) -> bool:
    with _AI_CFG_LOCK:
        keys = _ai_keys()
        if keys.pop(pid or ai_load_settings()['active'], None) is None:
            return False
        _ai_keys_write(keys)
        return True


# ---- API key profiles: several saved keys (label, provider, base URL, model); the Own-key engine uses the active one.
# Profiles live in ai.json (no keys); keys live per profile in ai_key.json (user-only, never returned to the page).
_AI_CFG_LOCK = threading.RLock()


def _ai_profile_clean(p):
    """A stored profile, checked leniently (a broken entry is dropped instead of resetting every setting)."""
    import re
    if not isinstance(p, dict) or not re.fullmatch(r'p[0-9a-f]{8}', str(p.get('id') or '')):
        return None
    try:
        api = ai_validate({'api': {k: str(p.get(k) or '') for k in ('provider', 'base_url', 'model')}})['api']
    except AiError:
        return None

    def num(v):
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0
    label = ' '.join(str(p.get('label') or '').split())[:60]
    return {'id': p['id'], 'label': label if _ai_text_ok(label, 60) and label else 'API key', **api,
            'added': num(p.get('added')), 'tested': num(p.get('tested')),
            'test_ok': p.get('test_ok') if isinstance(p.get('test_ok'), bool) else None,
            'test_msg': ' '.join(str(p.get('test_msg') or '').split())[:200]}


def _ai_keys_raw() -> dict:
    try:
        d = json.loads(ai_key_path().read_text(encoding='utf-8'))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _ai_keys() -> dict:
    keys = _ai_keys_raw().get('keys')
    return {k: v for k, v in keys.items() if isinstance(k, str) and isinstance(v, str) and v} \
        if isinstance(keys, dict) else {}


def _ai_keys_write(keys: dict) -> None:
    _ai_write(ai_key_path(), {'keys': keys})


def _ai_new_id(profiles: list) -> str:
    import uuid
    used = {p['id'] for p in profiles}
    while True:
        pid = 'p' + uuid.uuid4().hex[:8]
        if pid not in used:
            return pid


def _ai_key_check(value) -> str:
    v = str(value or '').strip()
    if not 8 <= len(v) <= 500 or any(ch.isspace() or ord(ch) < 33 or ord(ch) == 127 for ch in v):
        raise AiError('The key looks wrong (8-500 characters, no spaces).', 'key')
    return v


def ai_profile_save(raw: dict, key: str = None) -> str:
    """Add (no id) or edit (id) a profile; `key` empty = keep the saved key (required for a new profile)."""
    if not isinstance(raw, dict):
        raise AiError('Profile must be an object.')
    label = ' '.join(str(raw.get('label') or '').split())
    if not label or len(label) > 60 or not _ai_text_ok(label, 60):
        raise AiError('Give the profile a name (1-60 characters).', 'label')
    api = ai_validate({'api': {'provider': raw.get('provider'), 'base_url': str(raw.get('base_url') or ''),
                               'model': str(raw.get('model') or '')}})['api']
    if not api['model']:
        raise AiError('Model is required: the model name your provider uses.', 'model')
    if api['provider'] == 'openai' and not api['base_url']:
        raise AiError('Base URL is required for an OpenAI-compatible provider (e.g. https://host/v1).', 'base_url')
    key = _ai_key_check(key) if str(key or '').strip() else ''
    with _AI_CFG_LOCK:
        s = ai_load_settings()
        profiles = s['profiles']
        pid = str(raw.get('id') or '')
        if pid:
            p = next((x for x in profiles if x['id'] == pid), None)
            if p is None:
                raise AiError('That profile no longer exists.')
            if any(p[k] != api[k] for k in api):
                p.update(tested=0.0, test_ok=None, test_msg='')
            p.update(label=label, **api)
        else:
            if len(profiles) >= param('ai_max_profiles'):
                raise AiError(f"At most {param('ai_max_profiles')} profiles (Settings → AI summary).")
            if not key:
                raise AiError('Paste the API key for this profile.', 'key')
            p = {'id': _ai_new_id(profiles), 'label': label, **api, 'added': time.time(), 'tested': 0.0,
                 'test_ok': None, 'test_msg': ''}
            profiles.append(p)
        names = {x['label'].casefold() for x in profiles if x is not p}
        base, n = p['label'], 2
        while p['label'].casefold() in names:               # names stay unique: "OpenRouter (2)"
            p['label'] = f'{base[:54]} ({n})'
            n += 1
        if not s['active']:
            s['active'] = p['id']
        _ai_write(ai_settings_path(), {k: v for k, v in s.items() if k not in AI_NUM})                    # ai.json first: a crash leaves a profile without key,
        if key:                                             # never a key without profile
            keys = _ai_keys()
            keys[p['id']] = key
            _ai_keys_write(keys)
        return p['id']


def ai_profile_delete(pid: str) -> bool:
    with _AI_CFG_LOCK:
        s = ai_load_settings()
        left = [p for p in s['profiles'] if p['id'] != pid]
        if len(left) == len(s['profiles']):
            return False
        keys = {k: v for k, v in _ai_keys().items() if k != pid}     # the key goes first (no key left behind)
        if ai_key_path().exists():
            _ai_keys_write(keys)
        s['profiles'] = left
        if s['active'] == pid:
            s['active'] = left[0]['id'] if left else ''
        _ai_write(ai_settings_path(), {k: v for k, v in s.items() if k not in AI_NUM})
        return True


def ai_profile_use(pid: str) -> None:
    with _AI_CFG_LOCK:
        s = ai_load_settings()
        if not any(p['id'] == pid for p in s['profiles']):
            raise AiError('That profile no longer exists.')
        s['active'] = pid
        _ai_write(ai_settings_path(), {k: v for k, v in s.items() if k not in AI_NUM})


def ai_profiles_view() -> dict:
    s = ai_load_settings()
    keys = _ai_keys()
    return {'profiles': [dict(p, key_set=p['id'] in keys) for p in s['profiles']], 'active': s['active'],
            'presets': ai_providers()['presets'], 'max': param('ai_max_profiles')}


def _ai_exe_problem(path: str) -> str:
    """'' when `path` is a usable native executable, else a readable reason. On Windows only .exe works (npm shims
    without extension, .cmd, .bat and .ps1 would need a shell); elsewhere the file must be executable."""
    if not os.path.isfile(path):
        return 'Claude path does not point to an existing file.'
    suf = Path(path).suffix.lower()
    if os.name == 'nt':
        if suf in ('.cmd', '.bat', '.ps1'):
            return 'This is a launcher script; use the native claude.exe (e.g. %USERPROFILE%\\.local\\bin\\claude.exe).'
        if suf != '.exe':
            return 'On Windows the Claude path must be claude.exe (an npm shim without extension cannot be run directly).'
        return ''
    if not os.access(path, os.X_OK):
        return 'Claude path is not executable.'
    return ''
