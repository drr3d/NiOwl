"""HTTP server of the local page: static files, key check, JSON API, idle stop.
"""
import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .config import key
from .client import ApiError, NotPaired, Unreachable
from .store import LocalStore
from .params import param
from .page import _ui_save_state, ui_key, ui_load_state, ui_page_path, ui_url
from .page_api import ui_api

def ui_serve(c: 'Client', port: int = None, open_browser: bool = True, idle: float = None,
             store: 'LocalStore' = None) -> int:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    store = store or LocalStore()
    idle = float(param('page_idle')) if idle is None else idle
    port = param('page_port') if port is None else port
    key = ui_key()
    page = ui_page_path()
    last = [time.monotonic()]
    csp = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
           "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
    static = {'/': ('index.html', 'text/html; charset=utf-8'), '/index.html': ('index.html', 'text/html; charset=utf-8'),
              '/app.js': ('app.js', 'text/javascript; charset=utf-8'), '/views.js': ('views.js', 'text/javascript; charset=utf-8'),
              '/onto.js': ('onto.js', 'text/javascript; charset=utf-8'),
              '/settings.js': ('settings.js', 'text/javascript; charset=utf-8'),
              '/mermaid_view.js': ('mermaid_view.js', 'text/javascript; charset=utf-8'),
              '/mermaid.min.js': ('mermaid.min.js', 'text/javascript; charset=utf-8'),
              '/niowl.css': ('niowl.css', 'text/css; charset=utf-8'),
              '/niowl_logo.png': ('niowl_logo.png', 'image/png'), '/niowl_ikon.png': ('niowl_ikon.png', 'image/png')}

    class H(BaseHTTPRequestHandler):
        server_version = 'NiOwl'
        sys_version = ''

        def log_message(self, *a):
            pass

        def _send(self, status, data, ctype='application/json; charset=utf-8'):
            raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', csp)
            self.end_headers()
            self.wfile.write(raw)

        def _host_ok(self) -> bool:
            return self.headers.get('Host') in (f'127.0.0.1:{self.server.server_address[1]}',
                                                f'localhost:{self.server.server_address[1]}')

        def _handle(self, method):
            last[0] = time.monotonic()
            u = urllib.parse.urlsplit(self.path)
            if not self._host_ok():
                return self._send(403, {'error': 'Wrong host.'})
            if u.path in static and method == 'GET':
                nama, ctype = static[u.path]
                try:
                    return self._send(200, (page.parent / nama).read_bytes(), ctype)
                except OSError:
                    return self._send(500, {'error': 'Page file missing; reinstall the NiOwl plugin.'})
            if not u.path.startswith('/api/'):
                return self._send(404, {'error': 'Not found.'})
            import hmac
            if not hmac.compare_digest(str(self.headers.get('X-NiOwl-Key') or ''), key):
                return self._send(401, {'error': 'Open the page from the link NiOwl gave (it carries the key).'})
            body = {}
            if method == 'POST':
                if not str(self.headers.get('Content-Type') or '').startswith('application/json'):
                    return self._send(415, {'error': 'JSON only.'})
                n = int(self.headers.get('Content-Length') or 0)
                if n > param('page_max_body_kb') * 1024:
                    return self._send(413, {'error': 'Too large.'})
                try:
                    body = json.loads(self.rfile.read(n).decode('utf-8') or '{}') if n else {}
                except ValueError:
                    return self._send(400, {'error': 'Bad JSON.'})
                body = body if isinstance(body, dict) else {}
            query = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
            try:
                status, data = ui_api(c, store, method, u.path, query, body)
            except (OSError, sqlite3.Error) as e:
                status, data = 500, {'error': f'Local store error ({type(e).__name__}).'}
            except (Unreachable, ApiError, NotPaired) as e:
                status, data = 502, {'error': f'NIRINA: {getattr(e, "message", "") or "not reachable"}'}
            return self._send(status, data)

        def do_GET(self):
            self._handle('GET')

        def do_POST(self):
            self._handle('POST')

    httpd = None
    for p in (port, 0):
        try:
            httpd = ThreadingHTTPServer(('127.0.0.1', p), H)
            break
        except OSError:
            continue
    if httpd is None:
        print('NiOwl page could not start (no free port).')
        return 2
    real = httpd.server_address[1]
    st = ui_load_state()
    st.update(port=real, pid=os.getpid(), key=key, started=time.time())
    _ui_save_state(st)
    url = ui_url(real, key)
    print(f'NiOwl page: {url}\n(Stops after {int(idle // 60)} minutes without use. Ctrl+C to stop now.)', flush=True)
    if open_browser:
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass

    def jaga():
        while True:
            time.sleep(max(0.2, min(10.0, idle / 2)))
            if time.monotonic() - last[0] > idle:
                httpd.shutdown()
                return
    threading.Thread(target=jaga, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        st = ui_load_state()
        if st.get('pid') == os.getpid():
            st.pop('port', None)
            st.pop('pid', None)
            try:
                _ui_save_state(st)
            except OSError:
                pass
    return 0
