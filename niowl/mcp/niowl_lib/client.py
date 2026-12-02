"""HTTP to the NIRINA NiOwl API and the paired client (pairing, token refresh, calls).
"""
import http.client as _httpclient
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from .params import param
from .config import CLIENTS, VERSION, _PAIR_LOCK, key, load_config, project_name, resolve_url, save_config

# ---------------------------------------------------------------------------------------------- HTTP
class Unreachable(Exception):
    pass


class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))     # loopback only: never via a proxy


def http(method: str, url: str, path: str, token: str = '', body=None, params=None, timeout: float = None):
    full = url.rstrip('/') + '/' + path.lstrip('/')
    if params:
        full += '?' + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    data = json.dumps(body).encode('utf-8') if body is not None else None
    req = urllib.request.Request(full, data=data, method=method)
    req.add_header('Accept', 'application/json')
    req.add_header('User-Agent', f'niowl-mcp/{VERSION}')
    if data is not None:
        req.add_header('Content-Type', 'application/json')
    if token:
        req.add_header('Authorization', 'Bearer ' + token)
    timeout = param('nirina_timeout') if timeout is None else timeout    # outside the try: a bad params.json is not 'unreachable'
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            raw = r.read()
    except _httpclient.HTTPException:
        raise ApiError(502, 'bad_response', 'The address answered, but not like NIRINA (not a valid HTTP answer). '
                                            'Check the NiOwl address.') from None
    except urllib.error.HTTPError as e:
        try:
            info = json.loads(e.read().decode('utf-8') or '{}').get('error') or {}
        except (ValueError, AttributeError, OSError):
            info = {}
        msg = (info.get('message') if isinstance(info, dict) else '') or {404: 'NiOwl plugin API not found at this address (NiOwl or Connected agents '
                                            'off, or a wrong address).'}.get(e.code, f'HTTP {e.code}')
        raise ApiError(e.code, info.get('code') or str(e.code), msg) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        if isinstance(getattr(e, 'reason', None), _httpclient.HTTPException):
            raise ApiError(502, 'bad_response', 'The address answered, but not like NIRINA.') from None
        raise Unreachable(str(getattr(e, 'reason', e))) from None
    try:
        data = json.loads(raw.decode('utf-8') or '{}')
    except ValueError:
        raise ApiError(502, 'bad_response', 'NIRINA sent an unexpected answer.') from None
    if not isinstance(data, dict):
        raise ApiError(502, 'bad_response', 'NIRINA sent an unexpected answer.')
    return data


# ---------------------------------------------------------------------------------------------- client
class NotPaired(Exception):
    def __init__(self, message, revoked: bool = False):
        super().__init__(message)
        self.message = message
        self.revoked = revoked                       # the token NIRINA knew was revoked (not just "not paired yet")


def off_message(url: str) -> str:
    return (f'NIRINA is not running at {url}. NiOwl keeps working with the notes saved on this PC. '
            '(Set NIOWL_URL or pair with --url when the bot runs on another address.)')


class Client:
    def __init__(self, client: str = 'claude-code', url: str = '', http_fn=http, clock=time.time):
        self.client = client if client in CLIENTS else 'other'
        self.url = resolve_url(self.client, url)
        self.http, self.clock = http_fn, clock
        self._unsaved = None                         # connection received once but not yet written to the file

    @property
    def k(self) -> str:
        return key(self.client, self.url)

    def _update(self, change) -> None:
        """Read-modify-write of the token file under the lock. OSError propagates (tool error)."""
        with _PAIR_LOCK:
            data = load_config()
            change(data)
            save_config(data)

    # ------------------------------------------------------------------ token
    def token(self) -> str:
        if self._unsaved:
            self._try_store(self._unsaved)
            return str(self._unsaved.get('token') or '')
        c = load_config()['connections'].get(self.k) or {}
        return str(c.get('token') or '')

    def _try_store(self, conn: dict) -> None:
        """The token arrives once: keep it in memory and retry the write until it lands in the file."""
        self._unsaved = conn

        def change(data):
            data['pending'].pop(self.k, None)
            data['connections'][self.k] = conn
            data['urls'][self.client] = self.url      # later runs of this client use the paired address
        try:
            self._update(change)
            self._unsaved = None
        except OSError:
            pass

    def forget(self) -> None:
        self._unsaved = None

        def change(data):
            data['connections'].pop(self.k, None)
            data['pending'].pop(self.k, None)
        self._update(change)

    def denied(self) -> bool:
        return bool((load_config().get('denied') or {}).get(self.k))

    def start_pairing(self, kb: bool = False) -> dict:
        """Send a pairing request. Also the explicit way out of an owner's denial (the `pair` command)."""
        scopes = ['kb'] if kb else []
        r = self.http('POST', self.url, 'pair/start', body={'client': self.client, 'project': project_name(),
                                                            'scopes': scopes})

        def change(data):
            if isinstance(data.get('denied'), dict):
                data['denied'].pop(self.k, None)
            data['pending'][self.k] = {'pair_id': r['pair_id'], 'poll_secret': r['poll_secret'], 'code': r['code'],
                                       'expires': self.clock() + int(r.get('expires_in') or 600)}
        self._update(change)
        return r

    def poll(self) -> str:
        """'approved' | 'pending' | 'denied' | 'expired' | 'none'. Keeps the token on approval."""
        with _PAIR_LOCK:
            p = load_config()['pending'].get(self.k)
            if not p:
                return 'none'
            if self.clock() > float(p.get('expires') or 0):
                self._update(lambda d: d['pending'].pop(self.k, None))
                return 'expired'
            try:
                r = self.http('POST', self.url, 'pair/poll', body={'pair_id': p['pair_id'],
                                                                   'poll_secret': p['poll_secret']})
            except ApiError as e:
                if e.status == 404 and e.code == 'unknown_pairing':
                    self._update(lambda d: d['pending'].pop(self.k, None))
                    return 'expired'
                raise
            state = r.get('state') or 'expired'
            if state == 'pending':
                return 'pending'
            if state == 'approved' and r.get('token'):
                self._try_store({'url': self.url, 'client': self.client, 'token': r['token'],
                                 'token_id': r.get('token_id'), 'scopes': r.get('scopes') or [],
                                 'paired_at': self.clock()})
                return 'approved'

            def change(data):
                data['pending'].pop(self.k, None)
                if state == 'denied':
                    data.setdefault('denied', {})[self.k] = self.clock()   # sticks until an explicit `pair`
            self._update(change)
            return state if state != 'approved' else 'expired'

    def pending_code(self) -> str:
        p = load_config()['pending'].get(self.k) or {}
        return str(p.get('code') or '')

    def ensure_token(self) -> str:
        """Token, or NotPaired with a message telling the developer what to do (pairing started if needed). After the
        owner denied a request, nothing is sent again until the user runs the explicit `pair` command."""
        with _PAIR_LOCK:
            tok = self.token()
            if tok:
                return tok
            state = self.poll()
            if state == 'approved':
                return self.token()
            if state == 'pending':
                raise NotPaired(self._wait_text(self.pending_code()))
            if self.denied():
                raise NotPaired('The owner denied NiOwl access for this agent. Do not retry. If the user wants to ask '
                                'again, they run the installer command "pair" themselves.')
            r = self.start_pairing()
            raise NotPaired(self._wait_text(r['code']))

    def _wait_text(self, code: str) -> str:
        return (f'NiOwl is not connected yet. Pairing code: {code}. Tell the user: "Approve code {code} in NIRINA '
                'Konsol on this PC (or the NiOwl page, tab Connected agents)." Then call niowl_status again. Do not '
                'retry in a loop.')

    def call(self, method: str, path: str, body=None, params=None, timeout: float = None):
        tok = self.ensure_token()
        try:
            return self.http(method, self.url, path, token=tok, body=body, params=params, timeout=timeout)
        except ApiError as e:
            if e.status == 401:
                self._unsaved = None
                self._update(lambda d: d['connections'].pop(self.k, None))
                raise NotPaired('NiOwl access of this agent was revoked or is unknown. Tell the user; calling '
                                'niowl_status again sends a new pairing request to the owner.', revoked=True) from None
            raise
