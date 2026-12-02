"""Tunable numbers of the plugin (Topics, Graph, Ontology, page and connection).

Definitions (default, min, max, label, group, help) live in ../params.json, the user's values in view.json next to the
token file. The page Settings dialog is built from the definitions (GET /api/view), so a new number is added in
params.json only, then read here with param(id). Python code never carries its own copy of a default.
"""
import json
import os
import threading
from pathlib import Path

from .config import PLUGIN_ROOT, config_path

PARAMS_PATH = PLUGIN_ROOT / 'params.json'
TYPES = ('int', 'float', 'text')
_lock = threading.Lock()
_cache: dict = {}                 # path -> (mtime, size, data)


def _read(p: Path, parse):
    """parse(p), cached by (mtime_ns, size). On a filesystem with coarse timestamps (FAT, some shares) a same-size
    rewrite inside one tick can be missed until the next change; the plugin's files live on the user's local disk."""
    try:
        st = p.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        sig = None
    with _lock:
        hit = _cache.get(str(p))
        if hit and hit[0] == sig:
            return hit[1]
    data = parse(p) if sig else None
    with _lock:
        _cache[str(p)] = (sig, data)
    return data


def _parse_defs(p: Path) -> dict:
    raw = json.loads(p.read_text(encoding='utf-8'))
    out = []
    for d in raw.get('params') or []:
        if d.get('type') not in TYPES or not d.get('id'):
            raise ValueError(f'params.json: bad entry {d!r}')
        if d['type'] == 'text':
            e = dict(d, default=str(d['default']), min=None, max=None, maxlen=int(d.get('maxlen') or 200))
            _check(e, e['default'])                      # the default must pass its own rule
        else:
            cast = int if d['type'] == 'int' else float
            e = dict(d, default=cast(d['default']), min=cast(d['min']), max=cast(d['max']))
            if not e['min'] <= e['default'] <= e['max']:
                raise ValueError(f'params.json: default of {e["id"]} is outside min..max')
        out.append(e)
    return {'version': raw.get('version', 1), 'groups': raw.get('groups') or [], 'params': out,
            'by_id': {e['id']: e for e in out}}


def definitions() -> dict:
    """{'version', 'groups', 'params': [...], 'by_id': {...}} from params.json (cached by mtime)."""
    d = _read(PARAMS_PATH, _parse_defs)
    if d is None:
        raise RuntimeError(f'NiOwl parameter file missing: {PARAMS_PATH}')
    return d


def defaults() -> dict:
    return {e['id']: e['default'] for e in definitions()['params']}


def limits() -> dict:
    return {e['id']: [e['min'], e['max']] for e in definitions()['params'] if e['type'] != 'text'}


def limit(name: str) -> tuple:
    """(min, max) of one numeric parameter (the guard caps live in params.json too)."""
    e = definitions()['by_id'][name]
    return e['min'], e['max']


def view_settings_path() -> Path:
    return config_path().with_name('view.json')


def _check(e: dict, v):
    """The value as stored, or ValueError (with .field) when outside the definition."""
    if e['type'] == 'text':
        import re
        ok = isinstance(v, str) and len(v.strip()) <= e['maxlen'] and not any(ord(c) < 32 for c in v)
        if ok and e.get('pattern') == 'url':
            ok = bool(re.fullmatch(r'https?://[^\s/?#]+(/[^\s?#]*)?', v.strip()))
        if not ok:
            err = ValueError(f'{e["label"]} must be ' + ('an http(s) address' if e.get('pattern') == 'url' else 'one line')
                             + f' of at most {e["maxlen"]} characters.')
            err.field = e['id']
            raise err
        return v.strip().rstrip('/') if e.get('pattern') == 'url' else v.strip()
    ok = not isinstance(v, bool) and (isinstance(v, int) if e['type'] == 'int' else isinstance(v, (int, float)))
    if ok:
        v = int(v) if e['type'] == 'int' else float(v)
        ok = e['min'] <= v <= e['max']
    if not ok:
        what = 'a whole number' if e['type'] == 'int' else 'a number'
        lo, hi = (f'{e["min"]:g}', f'{e["max"]:g}')
        err = ValueError(f'{e["label"]} must be {what} from {lo} to {hi}.')
        err.field = e['id']
        raise err
    return v


def view_validate(raw: dict, base: dict = None) -> dict:
    """Checked values: `raw` over `base` (or the defaults). null = back to the default. Unknown keys are refused."""
    if not isinstance(raw, dict):
        raise ValueError('settings must be an object.')
    by_id = definitions()['by_id']
    out = dict(defaults(), **(base or {}))
    for k, v in raw.items():
        e = by_id.get(k)
        if e is None:
            err = ValueError(f'Unknown setting "{k}".')
            err.field = k
            raise err
        out[k] = e['default'] if v is None else _check(e, v)
    return out


def _parse_user(p: Path) -> dict:
    try:
        raw = json.loads(p.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def view_load() -> dict:
    """Every parameter: the user's value when it is valid, otherwise the default (one bad value never resets the rest)."""
    user = _read(view_settings_path(), _parse_user) or {}
    out = defaults()
    by_id = definitions()['by_id']
    for k, v in user.items():
        if k in by_id:
            try:
                out[k] = _check(by_id[k], v)
            except ValueError:
                pass
    return out


def user_values() -> dict:
    """Only what the user saved in view.json (raw; not checked)."""
    return dict(_read(view_settings_path(), _parse_user) or {})


_SAVE_LOCK = __import__('threading').RLock()

def param(name: str):
    """One parameter value (KeyError for an id missing from params.json: a programming error)."""
    return view_load()[name]


def view_save(raw: dict) -> dict:
    """Check `raw` over the current values and store only what differs from the defaults, so a later change of a
    default in params.json still reaches every value the user never changed (null = back to the default)."""
    import threading
    import time
    with _SAVE_LOCK:
        data = view_validate(raw, view_load())
        base = defaults()
        keep = {k: v for k, v in data.items() if v != base.get(k)}
        p = view_settings_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f'{p.name}.{os.getpid()}.{threading.get_ident()}.tmp')
        try:
            tmp.write_text(json.dumps(keep, indent=2), encoding='utf-8')
            tries = data.get('file_replace_tries') or 10
            for i in range(tries):
                try:
                    os.replace(tmp, p)
                    break
                except PermissionError:                  # Windows: another process is reading view.json
                    if i == tries - 1:
                        raise
                    time.sleep(0.05 * (i + 1))
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
    return data


def view_payload() -> dict:
    """GET/POST /api/view: values, limits and the definitions the Settings form is built from."""
    d = definitions()
    return {'settings': view_load(), 'limits': limits(), 'groups': d['groups'],
            'params': [{k: e.get(k) for k in ('id', 'group', 'label', 'type', 'default', 'min', 'max', 'unit', 'help', 'form',
                                              'maxlen', 'pattern')}
                       for e in d['params']]}
