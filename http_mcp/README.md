# NiOwl Streamable HTTP MCP Bridge

A **zero-dependency** (Python 3.8+ standard library only) Streamable HTTP MCP server for connecting **Gemini Desktop** and other HTTP-based MCP clients to your local NiOwl memory.

It exposes **only the seven NiOwl memory tools** (`niowl_status`, `niowl_search`, `niowl_get`, `niowl_ask`, `niowl_save`, `niowl_delete`, `niowl_page`). No shell execution or file-editing tools are exposed.

Every tool call delegates directly to `niowl/mcp/niowl_lib/tools.py`, so search ranking (FTS5/BM25 + trigram), approved ontology expansion, `[redacted]` secret scrubbing, and optional NIRINA sync behave identically to the Claude Code and Antigravity CLI plugins.

## Quick start

```powershell
# Windows (local loopback only)
powershell -ExecutionPolicy Bypass -File http_mcp\start.ps1

# Windows with Tailscale Funnel (HTTPS) and shared Antigravity CLI pairing
powershell -ExecutionPolicy Bypass -File http_mcp\start.ps1 --client agy --tunnel tailscale
```

```sh
# macOS / Linux (local loopback only)
sh http_mcp/start.sh

# macOS / Linux with Tailscale Funnel (HTTPS) and shared Claude Code pairing
sh http_mcp/start.sh --client claude-code --tunnel tailscale
```

You can also invoke the script directly:

```sh
python -I -B http_mcp/niowl_http_mcp.py --help
```

## Sharing memory across CLI and Desktop UIs

- **Local notes (`niowl.db`):** Always shared across Claude Code, Antigravity CLI (`agy`), the local NiOwl page, and HTTP MCP clients for the same OS user (SQLite WAL mode). Notes saved in Gemini Desktop appear immediately in CLI sessions and vice versa.
- **NIRINA pairing (`--client`):**
  - `--client other` *(default)*: uses its own pairing entry in `tokens.json`.
  - `--client agy` or `--client claude-code`: reuses that CLI's existing NIRINA pairing token (no extra approval step), shares saved-answer/KB access, and allows deleting notes created by that client.
- **Project tagging:** Because the HTTP server runs outside your active repository folder, the MCP instructions direct clients to pass `project` explicitly on `niowl_save` and use an absolute path for artifact `file` arguments.

## Connecting Gemini Desktop

Most remote/desktop HTTP MCP connectors require a public HTTPS endpoint:

1. Start the bridge with a tunnel: `--tunnel tailscale` (recommended, persistent MagicDNS URL) or `--tunnel cloudflared` (temporary Quick Tunnel URL).
2. The generated MCP URL (`https://<host><path>/mcp/<token>`) is printed and copied to your clipboard.
3. In Gemini Desktop: open **Developer Mode → Connect to an MCP server**, paste the MCP URL, and set **Additional settings** to **None**.

Clients that support custom headers can also call `POST /mcp` with `Authorization: Bearer <token>`.

## Options

| Flag | Default | Meaning |
|---|---|---|
| `--client` | `other` | NiOwl client identity (`claude-code`, `agy`, `codex`, `other`) |
| `--url` | *(from config)* | Optional override for the NIRINA plugin API address |
| `--host` | `127.0.0.1` | Bind address |
| `--port` | `47712` | Local HTTP port (next to the local page port `47711`) |
| `--tunnel` | `local` | Exposure mode: `local`, `tailscale`, `cloudflared`, or `auto` |
| `--ts-path` | `/niowl-mcp` | Tailscale Funnel path prefix |
| `--name` | `niowl` | MCP `serverInfo.name` |
| `--token` | *(auto-generated)* | Explicit 16–128 char URL-safe token (also via `NIOWL_HTTP_TOKEN`) |
| `--reset-token` | off | Rotate and persist a new access token |
| `--http-config` | *(next to `tokens.json`)* | Path to `http_mcp.json` (stores token, port, client, tunnel defaults) |
| `--no-clipboard` | off | Do not copy the MCP URL to the clipboard |

## Environment variables

| Variable | Meaning |
|---|---|
| `NIOWL_PYTHON` | Python 3.8+ interpreter used by `start.ps1` / `start.sh` |
| `NIOWL_CONFIG` | Location of `tokens.json` (default: `%LOCALAPPDATA%\NiOwl\tokens.json` or `~/.config/niowl/tokens.json`) |
| `NIOWL_DB` | Location of `niowl.db` |
| `NIOWL_URL` | NIRINA plugin API address override |
| `NIOWL_HTTP_TOKEN` | Explicit HTTP MCP access token (not written to `http_mcp.json`) |

## Security notes

- **Token storage:** Auto-generated tokens are written atomically with user-only permissions (`0600` where supported) to `%LOCALAPPDATA%\NiOwl\http_mcp.json` on Windows or `~/.config/niowl/http_mcp.json` elsewhere—never inside the repository.
- **Auth & logging:** Every MCP request requires either `/mcp/<token>` or `Authorization: Bearer <token>`, verified with `hmac.compare_digest`. Access logs are suppressed so token URLs are not written to stdout.
- **HTTPS outside loopback:** Use `--tunnel tailscale`, `--tunnel cloudflared`, or your own TLS reverse proxy whenever connecting from outside `127.0.0.1`.
- **Shared Tailscale Funnel:** Do not run `tailscale funnel reset` if you serve other apps on the same Funnel host, as it clears all Funnel routes.
- **Protocol:** Stateless Streamable HTTP (`2025-06-18`, `2025-03-26`, `2024-11-05`). `POST` returns JSON-RPC responses (or `202 Accepted` for notifications); `GET` and `DELETE` on MCP paths return `405 Method Not Allowed`. `GET /healthz` returns `{"status": "ok", "service": "niowl-http-mcp", ...}` without exposing secrets.
