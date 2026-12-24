"""NiOwl Streamable HTTP MCP bridge (Python 3.8+ standard library only).

Exposes only the seven NiOwl memory tools (niowl_status, niowl_search, niowl_get,
niowl_ask, niowl_save, niowl_delete, niowl_page) over stateless Streamable HTTP
(JSON-RPC 2.0) for clients such as Gemini Desktop and other remote/HTTP MCP hosts.

No shell or file-editing tools are exposed. Every tool call delegates directly to
``niowl_lib.tools.run_tool`` so FTS5/BM25 search, trigram fallback, ontology
expansion, secret redaction, and optional NIRINA sync stay identical to the
Claude Code and Antigravity CLI plugins—and share the same local ``niowl.db``.

Usage:
    python -I -B http_mcp/niowl_http_mcp.py [options]

See http_mcp/README.md for client setup, pairing options, and tunnel guides.
"""
from __future__ import annotations

import argparse
import atexit
import copy
import hmac
import ipaddress
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_HERE = Path(__file__).resolve().parent
_NIOWL_MCP_DIR = _HERE.parent / 'niowl' / 'mcp'
if str(_NIOWL_MCP_DIR) not in sys.path:  # `python -I` omits the script directory
    sys.path.insert(0, str(_NIOWL_MCP_DIR))

from niowl_lib.client import Client  # noqa: E402
from niowl_lib.config import (  # noqa: E402
    CLIENTS,
    PLUGIN_ROOT,
    PROTOCOL_VERSION,
    SERVER_NAME,
    SUPPORTED_PROTOCOLS,
    VERSION,
    config_path,
)
from niowl_lib.params import param  # noqa: E402
from niowl_lib.store import LocalStore  # noqa: E402
from niowl_lib.tools import INSTRUCTIONS, TOOLS, run_tool  # noqa: E402

DEFAULT_HOST = '127.0.0.1'
DEFAULT_PORT = 47712
DEFAULT_TS_PATH = '/niowl-mcp'
MAX_BODY_BYTES = 2 * 1024 * 1024
_TOKEN_RE = re.compile(r'^[A-Za-z0-9_-]{16,128}$')
_TS_PATH_RE = re.compile(r'^/[A-Za-z0-9_/-]+$')
_CF_URL_RE = re.compile(r'(https://[a-zA-Z0-9-]+\.trycloudflare\.com)')
_SERVICE_NAME = 'niowl-http-mcp'


# ---------------------------------------------------------------------------------------------- config & tokens
def default_http_config_path() -> Path:
    return config_path().with_name('http_mcp.json')


def load_http_config(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_http_config(path: Path, data: Dict[str, Any]) -> None:
    """Atomic user-only JSON write (retries briefly on Windows file sharing errors)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.name.lower() == 'niowl':
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
    tmp = path.with_name(f'{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(data, f, indent=2, ensure_ascii=True)
        try:
            tries = max(1, int(param('file_replace_tries')))
        except Exception:
            tries = 10
        for i in range(tries):
            try:
                os.replace(tmp, path)
                return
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


def normalize_ts_path(raw: str) -> str:
    cleaned = '/' + str(raw or DEFAULT_TS_PATH).strip().strip('/')
    if '..' in cleaned.split('/'):
        raise ValueError(f'Invalid Tailscale Funnel path: {raw!r}')
    if cleaned != '/' and not _TS_PATH_RE.match(cleaned):
        raise ValueError(f'Invalid Tailscale Funnel path: {raw!r} (use letters, digits, _, -, /).')
    return cleaned


def is_loopback_host(host: str) -> bool:
    h = str(host or '').strip().lower()
    if h == 'localhost':
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _format_url_host(host: str) -> str:
    h = str(host or DEFAULT_HOST).strip()
    if ':' in h and not (h.startswith('[') and h.endswith(']')):
        return f'[{h}]'
    return h


def _tunnel_backend_host(host: str) -> str:
    h = str(host or '').strip()
    if h in ('', '0.0.0.0', '::', '[::]'):
        return '127.0.0.1'
    return h


# ---------------------------------------------------------------------------------------------- instructions & tools
def _read_agents_rules() -> str:
    p = PLUGIN_ROOT / 'rules' / 'AGENTS.md'
    try:
        return p.read_text(encoding='utf-8').strip()
    except OSError:
        return ''


def build_instructions(client_name: str) -> str:
    parts: List[str] = [str(INSTRUCTIONS).strip()]
    rules = _read_agents_rules()
    if rules:
        parts.append(rules)
    parts.append(
        'HTTP MCP bridge notes:\n'
        f'- Local notes in `niowl.db` are shared across all NiOwl clients for this OS user (`--client={client_name}`).\n'
        '- When calling `niowl_save`, always pass `project` explicitly (the server cwd may differ from your active repo).\n'
        '- When saving an artifact with `file`, pass an absolute local file path.\n'
        '- Always show a proposed note to the user and ask for confirmation before calling `niowl_save`.'
    )
    return '\n\n'.join(p for p in parts if p)


def build_http_tools() -> List[Dict[str, Any]]:
    """Copy tool definitions from niowl/tools.json and clarify HTTP-specific niowl_save fields."""
    out: List[Dict[str, Any]] = []
    for raw in TOOLS:
        t = copy.deepcopy(raw)
        if t.get('name') == 'niowl_save':
            t['description'] = (
                str(t.get('description') or '').strip()
                + ' Always pass `project` explicitly with the active repository or project name.'
            )
            props = (t.get('inputSchema') or {}).get('properties') or {}
            if isinstance(props.get('project'), dict):
                props['project']['description'] = (
                    'Active repository or project name (set explicitly when calling over HTTP MCP).'
                )
            if isinstance(props.get('file'), dict):
                props['file']['description'] = (
                    'Absolute path to the local artifact source file (.html/.md/.txt/.json/.csv); '
                    'its readable text is indexed so the artifact is searchable.'
                )
        out.append(t)
    return out


# ---------------------------------------------------------------------------------------------- JSON-RPC app
class NiOwlRpcApp:
    """Stateless JSON-RPC 2.0 dispatcher wrapping niowl_lib.tools.run_tool."""

    def __init__(
        self,
        client: Client,
        store: Optional[LocalStore] = None,
        *,
        server_name: str = SERVER_NAME,
    ) -> None:
        self.client = client
        self.store = store or LocalStore()
        self.server_name = server_name
        self.instructions = build_instructions(client.client)
        self.tools = build_http_tools()
        self.tool_names = {str(t.get('name') or '') for t in self.tools}

    def _ok(self, msg_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
        return {'jsonrpc': '2.0', 'id': msg_id, 'result': result}

    def _err(self, msg_id: Any, code: int, message: str) -> Dict[str, Any]:
        return {'jsonrpc': '2.0', 'id': msg_id, 'error': {'code': code, 'message': message}}

    def handle_message(self, msg: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(msg, dict):
            return self._err(None, -32600, 'Invalid Request.')
        if 'jsonrpc' in msg and msg['jsonrpc'] != '2.0':
            return self._err(msg.get('id'), -32600, 'Invalid JSON-RPC version.')
        method = msg.get('method')
        if method is None:
            return None  # response from client
        if not isinstance(method, str):
            return self._err(msg.get('id'), -32600, 'Invalid Request.')
        if 'id' not in msg or msg.get('id') is None:
            return None  # notification (initialized, cancelled, ...)
        msg_id = msg['id']
        params = msg.get('params')
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return self._err(msg_id, -32602, 'Invalid params.')

        if method == 'initialize':
            asked = str(params.get('protocolVersion') or '')
            proto = asked if asked in SUPPORTED_PROTOCOLS else PROTOCOL_VERSION
            return self._ok(
                msg_id,
                {
                    'protocolVersion': proto,
                    'capabilities': {'tools': {'listChanged': False}},
                    'serverInfo': {'name': self.server_name, 'version': VERSION},
                    'instructions': self.instructions,
                },
            )
        if method == 'ping':
            return self._ok(msg_id, {})
        if method == 'tools/list':
            return self._ok(msg_id, {'tools': self.tools})
        if method == 'tools/call':
            name = str(params.get('name') or '')
            if name not in self.tool_names:
                return self._err(msg_id, -32602, f'Unknown tool: {name[:80]}')
            args = params.get('arguments')
            if args is None:
                args = {}
            if not isinstance(args, dict):
                return self._err(msg_id, -32602, 'Tool arguments must be an object.')
            try:
                text, is_err = run_tool(self.client, name, args, self.store)
                return self._ok(
                    msg_id,
                    {'content': [{'type': 'text', 'text': str(text)}], 'isError': bool(is_err)},
                )
            except Exception as exc:
                return self._err(msg_id, -32603, f'internal error ({type(exc).__name__})')
        if method == 'resources/list':
            return self._ok(msg_id, {'resources': []})
        if method == 'prompts/list':
            return self._ok(msg_id, {'prompts': []})
        return self._err(msg_id, -32601, f'Method not supported: {method[:80]}')

    def handle_payload(self, payload: Any) -> Tuple[int, Optional[Any]]:
        """Return (HTTP status, JSON body or None for empty 202 Accepted)."""
        if isinstance(payload, list):
            if not payload:
                return 400, self._err(None, -32600, 'Invalid Request.')
            replies: List[Dict[str, Any]] = []
            for item in payload:
                r = self.handle_message(item)
                if r is not None:
                    replies.append(r)
            if not replies:
                return 202, None
            return 200, replies
        reply = self.handle_message(payload)
        if reply is None:
            return 202, None
        return 200, reply


# ---------------------------------------------------------------------------------------------- HTTP server
class _NiOwlHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != 'nt'
    daemon_threads = True


def _read_request_body(handler: BaseHTTPRequestHandler, max_bytes: int) -> Tuple[Optional[bytes], Optional[Tuple[int, str]]]:
    te = str(handler.headers.get('Transfer-Encoding') or '').lower()
    if 'chunked' in te:
        buf = bytearray()
        while True:
            line = handler.rfile.readline(128)
            if not line:
                return None, (400, 'Incomplete chunked body.')
            size_part = line.split(b';', 1)[0].strip()
            try:
                chunk_size = int(size_part, 16)
            except ValueError:
                return None, (400, 'Invalid chunk size.')
            if chunk_size < 0:
                return None, (400, 'Invalid chunk size.')
            if chunk_size == 0:
                while True:
                    trailer = handler.rfile.readline(4096)
                    if not trailer or trailer in (b'\r\n', b'\n'):
                        break
                return bytes(buf), None
            if len(buf) + chunk_size > max_bytes:
                return None, (413, 'Request body too large.')
            chunk = handler.rfile.read(chunk_size)
            if len(chunk) != chunk_size:
                return None, (400, 'Incomplete chunk data.')
            buf.extend(chunk)
            crlf = handler.rfile.readline(4)
            if crlf not in (b'\r\n', b'\n'):
                return None, (400, 'Malformed chunk terminator.')

    raw_len = handler.headers.get('Content-Length')
    if raw_len is None:
        return b'', None
    try:
        length = int(raw_len)
    except ValueError:
        return None, (400, 'Invalid Content-Length header.')
    if length < 0:
        return None, (400, 'Invalid Content-Length header.')
    if length > max_bytes:
        return None, (413, 'Request body too large.')
    data = handler.rfile.read(length) if length else b''
    if len(data) != length:
        return None, (400, 'Incomplete request body.')
    return data, None


def _check_auth(path: str, auth_header: str, token: str) -> Tuple[bool, int, str]:
    """Return (allowed, http_status_if_denied, message)."""
    token_path = f'/mcp/{token}'
    if path == token_path or path == token_path + '/':
        return True, 200, ''
    if path in ('/mcp', '/mcp/'):
        if auth_header.lower().startswith('bearer '):
            candidate = auth_header[7:].strip()
            if candidate and hmac.compare_digest(candidate, token):
                return True, 200, ''
        return False, 401, 'Missing or invalid Bearer token.'
    if path.startswith('/mcp/'):
        return False, 403, 'Invalid NiOwl HTTP MCP token.'
    return False, 404, 'Not found.'


def create_server(
    app: NiOwlRpcApp,
    *,
    token: str,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    max_body_bytes: int = MAX_BODY_BYTES,
) -> ThreadingHTTPServer:
    if not _TOKEN_RE.match(token or ''):
        raise ValueError('HTTP MCP token must be 16-128 URL-safe characters (A-Z, a-z, 0-9, _, -).')

    class Handler(BaseHTTPRequestHandler):
        server_version = 'NiOwlHTTP'
        sys_version = ''

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass  # never log request paths because they may contain the access token

        def _send_bytes(
            self,
            status: int,
            raw: bytes,
            ctype: str = 'application/json; charset=utf-8',
            extra_headers: Optional[Sequence[Tuple[str, str]]] = None,
        ) -> None:
            self.send_response(status)
            if raw:
                self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            for k, v in extra_headers or ():
                self.send_header(k, v)
            self.end_headers()
            if raw:
                self.wfile.write(raw)

        def _send_json(
            self,
            status: int,
            data: Any,
            extra_headers: Optional[Sequence[Tuple[str, str]]] = None,
        ) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode('utf-8')
            self._send_bytes(status, raw, 'application/json; charset=utf-8', extra_headers)

        def _path(self) -> str:
            return urllib.parse.urlsplit(self.path).path

        def do_GET(self) -> None:  # noqa: N802
            path = self._path()
            if path == '/healthz':
                return self._send_json(200, {'status': 'ok', 'service': _SERVICE_NAME, 'version': VERSION})
            allowed, status, msg = _check_auth(path, str(self.headers.get('Authorization') or ''), token)
            if not allowed:
                hdrs = [('WWW-Authenticate', 'Bearer realm="niowl"')] if status == 401 else None
                return self._send_json(status, {'error': msg}, hdrs)
            return self._send_json(
                405,
                {'error': 'Stateless HTTP MCP endpoint accepts POST requests only.'},
                [('Allow', 'POST')],
            )

        def do_DELETE(self) -> None:  # noqa: N802
            allowed, status, msg = _check_auth(self._path(), str(self.headers.get('Authorization') or ''), token)
            if not allowed:
                hdrs = [('WWW-Authenticate', 'Bearer realm="niowl"')] if status == 401 else None
                return self._send_json(status, {'error': msg}, hdrs)
            return self._send_json(405, {'error': 'Stateless HTTP MCP server has no sessions.'}, [('Allow', 'POST')])

        def do_POST(self) -> None:  # noqa: N802
            path = self._path()
            allowed, status, msg = _check_auth(path, str(self.headers.get('Authorization') or ''), token)
            if not allowed:
                hdrs = [('WWW-Authenticate', 'Bearer realm="niowl"')] if status == 401 else None
                return self._send_json(status, {'error': msg}, hdrs)
            ctype = str(self.headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
            if ctype != 'application/json':
                return self._send_json(415, {'error': 'Content-Type must be application/json.'})
            raw, err = _read_request_body(self, max_body_bytes)
            if err is not None:
                return self._send_json(err[0], {'error': err[1]})
            try:
                payload = json.loads((raw or b'').decode('utf-8'))
            except (UnicodeDecodeError, ValueError):
                return self._send_json(
                    400,
                    {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Parse error.'}},
                )
            code, reply = app.handle_payload(payload)
            if reply is None:
                return self._send_bytes(code, b'')
            return self._send_json(code, reply)

    return _NiOwlHTTPServer((host, port), Handler)


# ---------------------------------------------------------------------------------------------- tunnels & clipboard
def _subprocess_opts() -> Dict[str, Any]:
    if os.name == 'nt' and hasattr(subprocess, 'CREATE_NO_WINDOW'):
        return {'creationflags': subprocess.CREATE_NO_WINDOW}
    return {}


def find_tailscale() -> Optional[str]:
    found = shutil.which('tailscale')
    if found:
        return found
    for cand in (
        Path('C:/Program Files/Tailscale/tailscale.exe'),
        Path('/Applications/Tailscale.app/Contents/MacOS/Tailscale'),
    ):
        if cand.is_file():
            return str(cand)
    return None


def read_tailscale_dns(ts_bin: str) -> Optional[str]:
    try:
        res = subprocess.run(
            [ts_bin, 'status', '--json'],
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=10,
            check=False,
            **_subprocess_opts(),
        )
        if res.returncode != 0:
            return None
        doc = json.loads(res.stdout or '{}')
        dns = str((doc.get('Self') or {}).get('DNSName') or '').strip().rstrip('.')
        return dns or None
    except Exception:
        return None


def enable_tailscale_funnel(ts_bin: str, host: str, port: int, ts_path: str) -> Tuple[Optional[str], str]:
    dns = read_tailscale_dns(ts_bin)
    if not dns:
        return None, 'Tailscale MagicDNS not available (make sure Tailscale is running).'
    target = f'http://{_format_url_host(_tunnel_backend_host(host))}:{port}'
    res = subprocess.run(
        [ts_bin, 'funnel', '--bg', '--yes', f'--set-path={ts_path}', target],
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=15,
        check=False,
        **_subprocess_opts(),
    )
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or '').strip()[:240]
        return None, f'Tailscale Funnel failed ({detail}).'
    return dns, f'Tailscale Funnel active: {ts_path} -> {target}'


def find_cloudflared() -> Optional[str]:
    found = shutil.which('cloudflared')
    if found:
        return found
    for cand in (
        Path('C:/Program Files (x86)/cloudflared/cloudflared.exe'),
        Path('C:/Program Files/cloudflared/cloudflared.exe'),
        Path.home() / 'AppData' / 'Local' / 'Microsoft' / 'WinGet' / 'Links' / 'cloudflared.exe',
    ):
        if cand.is_file():
            return str(cand)
    return None


def start_cloudflared(cf_bin: str, host: str, port: int, token: str) -> Tuple[subprocess.Popen, Optional[str], Path]:
    fd, tmp_log = tempfile.mkstemp(prefix='niowl_cf_', suffix='.log')
    os.close(fd)
    log_path = Path(tmp_log)
    target = f'http://{_format_url_host(_tunnel_backend_host(host))}:{port}'
    with log_path.open('w', encoding='utf-8') as log_fh:
        proc = subprocess.Popen(
            [cf_bin, 'tunnel', '--no-autoupdate', '--url', target],
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=log_fh,
            **_subprocess_opts(),
        )
    url: Optional[str] = None
    for _ in range(30):
        if proc.poll() is not None:
            break
        try:
            text = log_path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            text = ''
        m = _CF_URL_RE.search(text)
        if m:
            url = f'{m.group(1)}/mcp/{token}'
            break
        time.sleep(0.5)
    return proc, url, log_path


def copy_clipboard(text: str) -> bool:
    candidates: List[List[str]]
    if os.name == 'nt':
        candidates = [['clip.exe']]
    elif sys.platform == 'darwin':
        candidates = [['pbcopy']]
    else:
        candidates = [['wl-copy'], ['xclip', '-selection', 'clipboard'], ['xsel', '--clipboard', '--input']]
    for cmd in candidates:
        exe = shutil.which(cmd[0])
        if not exe:
            continue
        try:
            subprocess.run(
                [exe] + cmd[1:],
                input=text,
                text=True,
                encoding='utf-8',
                check=True,
                timeout=5,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception:
            continue
    return False


# ---------------------------------------------------------------------------------------------- CLI
def _utf8_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError, OSError):
            pass


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description='NiOwl Streamable HTTP MCP bridge (zero-dependency stdlib, 7 memory tools only).'
    )
    p.add_argument(
        '--client',
        choices=CLIENTS,
        default=None,
        help='NiOwl client identity for NIRINA pairing (default: other; use agy or claude-code to reuse CLI pairing).',
    )
    p.add_argument('--url', default='', help='Optional override for NIRINA plugin API URL.')
    p.add_argument('--name', default=SERVER_NAME, help=f'MCP serverInfo name (default: {SERVER_NAME}).')
    p.add_argument('--host', default=DEFAULT_HOST, help=f'Bind address (default: {DEFAULT_HOST}).')
    p.add_argument('--port', type=int, default=None, help=f'Local HTTP port (default: {DEFAULT_PORT}).')
    p.add_argument(
        '--tunnel',
        choices=('local', 'tailscale', 'cloudflared', 'auto'),
        default=None,
        help='Exposure mode (default: local). Use tailscale or cloudflared for remote HTTPS access.',
    )
    p.add_argument(
        '--ts-path',
        default=None,
        help=f'Tailscale Funnel path prefix (default: {DEFAULT_TS_PATH}).',
    )
    p.add_argument('--token', default='', help='Explicit access token (16-128 URL-safe chars; not saved to config).')
    p.add_argument('--reset-token', action='store_true', help='Generate and persist a new access token.')
    p.add_argument('--http-config', default='', help='Path to HTTP bridge config JSON (default: http_mcp.json next to tokens.json).')
    p.add_argument('--no-clipboard', action='store_true', help='Do not copy the MCP URL to the clipboard.')
    return p.parse_args(list(argv) if argv is not None else None)


def main(argv: Optional[Sequence[str]] = None) -> int:
    _utf8_output()
    args = parse_args(argv)
    cfg_file = Path(args.http_config).expanduser() if args.http_config else default_http_config_path()
    saved = load_http_config(cfg_file)

    client_name = args.client if args.client is not None else str(saved.get('client') or 'other')
    if client_name not in CLIENTS:
        client_name = 'other'
    port = int(args.port if args.port is not None else (saved.get('port') or DEFAULT_PORT))
    tunnel = args.tunnel if args.tunnel is not None else str(saved.get('tunnel') or 'local')
    if tunnel not in ('local', 'tailscale', 'cloudflared', 'auto'):
        tunnel = 'local'
    try:
        ts_path = normalize_ts_path(args.ts_path if args.ts_path is not None else str(saved.get('ts_path') or DEFAULT_TS_PATH))
    except ValueError as exc:
        print(f'NiOwl HTTP MCP: {exc}', file=sys.stderr)
        return 2

    explicit_token = str(args.token or os.environ.get('NIOWL_HTTP_TOKEN') or '').strip()
    if explicit_token:
        if not _TOKEN_RE.match(explicit_token):
            print(
                'NiOwl HTTP MCP: token must be 16-128 URL-safe characters (A-Z, a-z, 0-9, _, -).',
                file=sys.stderr,
            )
            return 2
        token = explicit_token
    else:
        saved_tok = str(saved.get('token') or '')
        if not args.reset_token and _TOKEN_RE.match(saved_tok):
            token = saved_tok
        else:
            token = secrets.token_urlsafe(24)
        save_http_config(
            cfg_file,
            {
                'version': 1,
                'client': client_name,
                'port': port,
                'tunnel': tunnel,
                'ts_path': ts_path,
                'token': token,
            },
        )

    client = Client(client_name, args.url)
    store = LocalStore()
    app = NiOwlRpcApp(client, store, server_name=args.name)
    try:
        httpd = create_server(app, token=token, host=args.host, port=port)
    except OSError as exc:
        print(f'NiOwl HTTP MCP: could not bind {args.host}:{port} ({exc}).', file=sys.stderr)
        return 2

    cf_proc: Optional[subprocess.Popen] = None
    cf_log: Optional[Path] = None

    def _cleanup() -> None:
        nonlocal cf_proc, cf_log
        if cf_proc is not None and cf_proc.poll() is None:
            try:
                cf_proc.terminate()
                cf_proc.wait(timeout=4)
            except Exception:
                try:
                    cf_proc.kill()
                except Exception:
                    pass
        cf_proc = None
        if cf_log is not None:
            try:
                cf_log.unlink(missing_ok=True)
            except OSError:
                pass
            cf_log = None

    atexit.register(_cleanup)

    real_port = httpd.server_address[1]
    local_url = f'http://{_format_url_host(_tunnel_backend_host(args.host))}:{real_port}/mcp/{token}'
    active_url = local_url
    tunnel_note = 'Local loopback only.' if is_loopback_host(args.host) else f'Bound to {args.host} (use HTTPS reverse proxy outside loopback).'

    mode = tunnel
    ts_bin = find_tailscale()
    cf_bin = find_cloudflared()
    if mode == 'auto':
        if ts_bin and read_tailscale_dns(ts_bin):
            mode = 'tailscale'
        elif cf_bin:
            mode = 'cloudflared'
        else:
            mode = 'local'

    if mode == 'tailscale':
        if not ts_bin:
            tunnel_note = 'Tailscale not found; serving local URL only.'
        else:
            if ts_path == '/':
                print('Warning: --ts-path=/ configures the root Tailscale Funnel route.', file=sys.stderr, flush=True)
            dns, msg = enable_tailscale_funnel(ts_bin, args.host, real_port, ts_path)
            tunnel_note = msg
            if dns:
                prefix = '' if ts_path == '/' else ts_path
                active_url = f'https://{dns}{prefix}/mcp/{token}'
    elif mode == 'cloudflared':
        if not cf_bin:
            tunnel_note = 'cloudflared not found; serving local URL only.'
        else:
            print('Starting Cloudflare Quick Tunnel...', flush=True)
            cf_proc, cf_url, cf_log = start_cloudflared(cf_bin, args.host, real_port, token)
            if cf_url:
                active_url = cf_url
                tunnel_note = 'Cloudflare Quick Tunnel active.'
            else:
                tunnel_note = 'Cloudflare Quick Tunnel did not return a URL; serving local URL only.'

    copied = False if args.no_clipboard else copy_clipboard(active_url)
    counts = store.counts()
    paired = 'paired' if client.token() else 'local only (not paired)'

    print('', flush=True)
    print(f'=== NiOwl HTTP MCP v{VERSION} ===', flush=True)
    print(f'  Tools     : {", ".join(sorted(app.tool_names))}', flush=True)
    print(f'  Client    : {client.client} (NIRINA: {paired})', flush=True)
    print(f'  Store     : {store.path} ({counts["total"]} notes)', flush=True)
    print(f'  Config    : {cfg_file}' + (' (token overridden via CLI/env)' if explicit_token else ''), flush=True)
    print(f'  Tunnel    : {tunnel_note}', flush=True)
    print(f'  Local URL : {local_url}', flush=True)
    print(f'  MCP URL   : {active_url}' + ('  [copied to clipboard]' if copied else ''), flush=True)
    print('  Bearer    : POST /mcp with header "Authorization: Bearer <token>" is also supported.', flush=True)
    print('  Health    : /healthz', flush=True)
    print('  Ctrl+C to stop. (Do not run "tailscale funnel reset" if you share Funnel paths with other apps.)', flush=True)
    print('', flush=True)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        _cleanup()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
