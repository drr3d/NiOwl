"""MCP server: newline-delimited JSON-RPC 2.0 over stdin/stdout.
"""
import json
import queue
import sys
import threading
import time

from .config import PROTOCOL_VERSION, SERVER_NAME, SUPPORTED_PROTOCOLS, VERSION
from .client import Client
from .tools import INSTRUCTIONS, TOOLS, run_tool

# ---------------------------------------------------------------------------------------------- MCP server
class Server:
    def __init__(self, client: Client, out=None):
        self.client = client
        self.out = out or sys.stdout.buffer
        self.lock = threading.Lock()

    def send(self, msg: dict) -> None:
        data = json.dumps(msg, ensure_ascii=True).encode('ascii') + b'\n'
        with self.lock:
            self.out.write(data)
            self.out.flush()

    def result(self, id_, res):
        self.send({'jsonrpc': '2.0', 'id': id_, 'result': res})

    def error(self, id_, code, message):
        self.send({'jsonrpc': '2.0', 'id': id_, 'error': {'code': code, 'message': message}})

    def _call(self, id_, params):
        try:
            text, err = run_tool(self.client, str(params.get('name') or ''), params.get('arguments') or {})
            self.result(id_, {'content': [{'type': 'text', 'text': text}], 'isError': bool(err)})
        except Exception as e:                       # one call never stops the server
            self.error(id_, -32603, f'internal error ({type(e).__name__})')

    def handle(self, msg) -> None:
        if not isinstance(msg, dict):
            self.error(None, -32600, 'Invalid request.')
            return
        method, id_ = msg.get('method'), msg.get('id')
        params = msg.get('params') if isinstance(msg.get('params'), dict) else {}
        if method is None:
            return                                   # a response from the client (id + result/error): no reply
        if id_ is None:
            return                                   # notifications (initialized, cancelled, ...)
        if method == 'initialize':
            asked = str(params.get('protocolVersion') or '')
            self.result(id_, {'protocolVersion': asked if asked in SUPPORTED_PROTOCOLS else PROTOCOL_VERSION,
                              'capabilities': {'tools': {'listChanged': False}},
                              'serverInfo': {'name': SERVER_NAME, 'version': VERSION},
                              'instructions': INSTRUCTIONS})
        elif method == 'ping':
            self.result(id_, {})
        elif method == 'tools/list':
            self.result(id_, {'tools': TOOLS})
        elif method == 'tools/call':
            if params.get('name') not in {t['name'] for t in TOOLS}:
                self.error(id_, -32602, f'Unknown tool: {str(params.get("name"))[:80]}')
                return
            threading.Thread(target=self._call, args=(id_, params), daemon=True).start()
        elif method in ('resources/list', 'prompts/list'):
            self.result(id_, {'resources' if method.startswith('resources') else 'prompts': []})
        else:
            self.error(id_, -32601, f'Method not supported: {str(method)[:80]}')


def serve(client: Client, inp=None, out=None) -> int:
    server = Server(client, out)
    q = queue.Queue()

    def read():
        try:
            for line in (inp or sys.stdin.buffer):
                q.put(line)
        except Exception:
            pass                                      # broken pipe: treated like the end of input
        finally:
            q.put(None)                               # end of input or a dead reader ends the server
    threading.Thread(target=read, daemon=True).start()
    while True:
        line = q.get()
        if line is None:
            time.sleep(0.05)                          # let running calls answer before the pipe closes
            return 0
        if not (line.strip() if isinstance(line, (bytes, str)) else line):
            continue
        try:
            msg = json.loads(line.decode('utf-8', 'replace') if isinstance(line, bytes) else line)
        except ValueError:
            server.error(None, -32700, 'Parse error.')
            continue
        server.handle(msg)
