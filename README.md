<p align="center">
  <img src="assets/niowl.png" alt="NiOwl mascot: an owl with a monocle and the NIRINA N" width="280">
</p>

<h1 align="center">NiOwl</h1>

<p align="center"><b>A searchable memory for coding agents.</b><br>
Save what they find. Search it before investigating again. Cite it as <code>[n]</code>.</p>

---

**A searchable memory for coding agents.** NiOwl lets Claude Code and the Antigravity CLI (agy) save what they find
(findings, decisions, fixes, published artifacts) as notes on your machine, search those notes before investigating
the same thing again, and cite them as `[n]` in answers. It needs only Python 3.8+ and works fully on its own. When
[NIRINA](#working-with-nirina) runs on the same PC, NiOwl also connects to it, so agents search NIRINA's saved answers
and Knowledge Base as well.

```
"How does the calculate_velocity module we built yesterday work?"
  -> agent calls niowl_search first
  -> [1] "calculate_velocity: sliding-window flow, edge cases, and entry points" (saved yesterday, with file:line refs)
  -> answers from [1] instead of re-reading the codebase from scratch
```

## Contents

- [Why NiOwl](#why-niowl)
- [Features](#features)
- [How it works](#how-it-works)
- [Installation](#installation)
- [Using NiOwl](#using-niowl)
- [The local page](#the-local-page)
- [AI summary](#ai-summary)
- [Working with NIRINA](#working-with-nirina)
- [Configuration](#configuration)
- [Where data is stored](#where-data-is-stored)
- [Security and privacy](#security-and-privacy)
- [Update and uninstall](#update-and-uninstall)
- [Troubleshooting](#troubleshooting)
- [Repository layout](#repository-layout)
- [Research](#research)
- [License](#license)

## Why NiOwl

Coding agents forget everything between sessions. The same table, error or design question gets investigated again
and again, and good answers stay buried in old transcripts. NiOwl gives agents a shared, local memory that is:

- **Searched first.** The agent is told to search NiOwl before a broad grep or web search when a task looks like
  earlier work.
- **Grounded.** Answers cite numbered sources `[n]`, so you can open the note behind every claim.
- **Yours.** Notes stay on your machine (SQLite). Nothing leaves it unless you connect NIRINA or press "AI summary".
- **Small.** One MCP server in standard-library Python, seven tools, five skills, no dependencies.
- **Curated.** An AI proposes concepts and typed relations from your notes, each with evidence; nothing counts until
  you approve it.

## Features

| Area | What you get |
|---|---|
| Save | Notes (problem, finding, evidence, sources, tags, project) and published artifacts (link + the readable text of the artifact's source file, so it is found by its content) |
| Search | Full-text search with weighted BM25 ranking (title, tags, project, body), type-ahead prefixes, typo-tolerant trigram fallback, snippets, date range, "why it matched" badges |
| Ask | Numbered sources for a question; the host agent writes the answer and cites `[n]` (no extra LLM tokens) |
| Page | A local web page to browse, search, read, add, delete and download notes as `.md` |
| Topics | "Word of mouth" keyword clouds (global and per topic), notes grouped into topics by k-means, topics named by c-TF-IDF, related notes |
| Graph | An interactive graph of topics, keywords, technical names (tables, files, functions), notes and ontology concepts |
| Ontology | Concepts and typed relations proposed by an AI engine from your most talked-about terms, each with note evidence; approve, reject, edit or add by hand; a schema check and an audit log; offline health check (cycles, domain/range, duplicates, orphans, stale evidence) fed back to the next proposal; offline duplicate / synonym alignment with one-click merge (undoable) and an optional AI oracle for uncertain pairs; offline linking of notes to approved concepts; concept pages, a versioned change log, and SKOS JSON-LD / RDF Turtle export |
| Settings | Every tunable number (topics, graph, ontology run size, timeouts) in one form, from `params.json` |
| AI summary | One-click summary of the notes found for a search, with citations, using Claude Code, NIRINA, or your own API key |
| NIRINA | Optional pairing with a local NIRINA: notes are copied there, and searches also cover NIRINA's saved answers, Knowledge Base and bot memory (if allowed) |
| Hooks | A one-line "NiOwl is available" context at session start; an optional "suggest saving" reminder after long sessions |

## How it works

```
 Claude Code / agy
   |  skills (niowl, niowl-search, niowl-save, niowl-ask, niowl-page)
   |  MCP tools over stdio
   v
 niowl_mcp.py -> niowl_lib/  (Python standard library only)
   |-- local store: niowl.db  (SQLite + FTS5 + trigram index; ontology tables)
   |-- local page:  http://127.0.0.1:47711  (search, topics, graph, ontology, AI summary, settings)
   '-- optional:    NIRINA plugin API on 127.0.0.1  (pairing token, one-way sync, combined search)
```

**Two modes, one plugin**

| | Without NIRINA | With NIRINA on this PC (after the owner approves the agent) |
|---|---|---|
| Where notes go | The local store of this OS user | Local store first, then copied to NIRINA |
| Search / ask | Local notes and artifacts | NIRINA saved answers, agent notes, Knowledge Base / bot memory if allowed, plus local notes not yet copied |
| Assistant answers | The agent writes the answer from the sources | Optionally NIRINA's own NiOwl assistant, if the owner allowed it |
| Delete | Local note | Local note and its NIRINA copy (only notes this agent saved) |

**MCP tools** (kept small on purpose, to save tool-definition tokens):

| Tool | Purpose |
|---|---|
| `niowl_status` | Local store, NIRINA connection and sync state; asks for pairing only when called explicitly |
| `niowl_search` | Ranked hits with ids (`loc.` = this PC, `ans.` = NIRINA) |
| `niowl_get` | Read one hit in full |
| `niowl_ask` | Gather numbered sources for a question (or `mode=assistant` with NIRINA, if allowed) |
| `niowl_save` | Save a note, or a published artifact (`artifact_url` + `file`) |
| `niowl_delete` | Delete a note this agent saved |
| `niowl_page` | Start the local page and return its address |

**Skills** (also available as slash commands): `niowl` (when to use NiOwl), `niowl-search`, `niowl-save`,
`niowl-ask` (answer with `[n]` citations), `niowl-page`.

## Installation

Requirements: **Python 3.8 or newer** (standard library only). Windows, macOS and Linux are supported.

### Claude Code (recommended: installer)

```powershell
git clone https://github.com/drr3d/NiOwl.git
cd NiOwl
powershell -ExecutionPolicy Bypass -File install.ps1 claude     # Windows
```

```sh
git clone https://github.com/drr3d/NiOwl.git
cd NiOwl
sh install.sh claude                                            # macOS / Linux / Git Bash
```

The installer prepares a copy of the plugin in your NiOwl folder (`%LOCALAPPDATA%\NiOwl\plugin` on Windows,
`~/.local/share/niowl/plugin` elsewhere) with the absolute path of the Python it ran with, then prints two commands.
Run them once inside Claude Code:

```
/plugin marketplace add "<NiOwl folder>\plugin"
/plugin install niowl@niowl
```

Restart Claude Code. The installer never touches `~/.claude` itself; Claude Code installs the plugin from those two
commands.

### Claude Code (directly from GitHub)

```
/plugin marketplace add drr3d/NiOwl
/plugin install niowl@niowl
```

This uses the generic `niowl/.mcp.json` and `hooks.json`, which start `python` from your `PATH` (or `NIOWL_PYTHON`).
Use it when `python` resolves to Python 3.8+; otherwise use the installer, which records an absolute interpreter path.

### Antigravity CLI (agy) — recommended: installer

```powershell
git clone https://github.com/drr3d/NiOwl.git
cd NiOwl
powershell -ExecutionPolicy Bypass -File install.ps1 agy        # Windows
```

```sh
git clone https://github.com/drr3d/NiOwl.git
cd NiOwl
sh install.sh agy                                               # macOS / Linux / Git Bash
```

This installs a native Antigravity plugin into `~/.gemini/config/plugins/niowl/` containing the plugin manifest
(`plugin.json` with icon and starter prompts), the `niowl` MCP server (`mcp_config.json`, `--client agy`, with the
absolute Python interpreter path), all 5 skills (`skills/`), always-on NiOwl rules (`rules/AGENTS.md`), and both
lifecycle hooks (`hooks.json`: `SessionStart` + opt-in `Stop`). Global `~/.gemini/config/mcp_config.json` is left
untouched (upgrading from an older skill-link install cleans up the old links and entry automatically). Restart `agy`
afterwards, or check with `agy plugin list`.

### Antigravity CLI (agy) — directly from GitHub

```sh
agy plugin install https://github.com/drr3d/NiOwl/tree/main/niowl
```

This installs the native Antigravity plugin directly from `niowl/` using `niowl/.antigravity-plugin/plugin.json`,
`niowl/mcp_config.json` (`${PLUGIN_ROOT}`), `niowl/hooks.json`, `niowl/rules/AGENTS.md`, and `niowl/skills/`, which
start `python` from your `PATH`. Use it when `python` resolves to Python 3.8+; otherwise use the installer above, which
records an absolute interpreter path.

### Several Claude Code accounts on one PC

Each Claude Code account has its own configuration folder (`CLAUDE_CONFIG_DIR`), and plugins are registered per
folder. Run the two `/plugin` commands once in each account. All accounts of the same OS user share the same NiOwl
notes, because the store lives in your user folder, not in the Claude folder.

### Gemini Desktop / HTTP MCP clients

To connect **Gemini Desktop** or any other Streamable HTTP MCP client, run the zero-dependency HTTP bridge in
[`http_mcp/`](http_mcp/README.md). It exposes only the seven NiOwl memory tools (no shell or file-editing tools),
shares the same local `niowl.db` across all clients, and can reuse an existing CLI NIRINA pairing with `--client agy`
or `--client claude-code`:

```powershell
powershell -ExecutionPolicy Bypass -File http_mcp\start.ps1 --client agy --tunnel tailscale
```

```sh
sh http_mcp/start.sh --client claude-code --tunnel tailscale
```

## Using NiOwl

You rarely call NiOwl yourself; the skills tell the agent when to use it. Typical prompts:

- "How does `calculate_velocity` handle missing frames?" → the agent searches NiOwl and answers with `[n]`.
- "Save this finding to NiOwl." → a self-contained note with problem, finding, evidence and sources.
- "Save the artifact we just published." → the link and the readable text of its source file are kept.
- "What did we decide about the cache layer?" → `niowl-ask` gathers numbered sources and the agent answers.
- "Open NiOwl." → the local page opens in your browser.

Good notes are short and self-contained: the problem, the finding, the evidence (file:line, commit, query, URL) and how
to verify it. Never put secrets in a note; secret-looking values are replaced with `[redacted]` anyway.

## The local page

`niowl_page` (or `/niowl:niowl-page`, or `python niowl/mcp/niowl_mcp.py ui`) starts a small page server on
`127.0.0.1` (port 47711, or another free port) and opens it. It stops by itself after an hour without use.

- **Search**: highlighted snippets, filters (notes / artifacts, project, date range), newest or most relevant,
  keyboard ↑ / ↓ / Enter, a "why it matched" badge (which words, and where: title, tags, text, project; "similar
  spelling" for a typo match).
- **Reader**: markdown, the artifact link, keyword and technical-name chips (click to search), related notes,
  **Download .md**, delete.
- **New note** directly from the page.
- **Topics**: a keyword cloud for all notes and per topic, zoom 8 / 16 / 32 words, click a word to search.
- **Graph**: topic, keyword, technical-name and note nodes; pan, zoom, drag, legend toggles, find, a node card and
  "Read note".
- **Ontology**: "Propose" asks an AI engine (Claude Code CLI or your own API key) about the most talked-about terms
  in grouped batches with numbered note excerpts as evidence (falling back to smaller groups or one-by-one on errors or
  timeouts), then about pairs of concepts that share notes. Review the proposals (approve, reject, edit, add by hand,
  in bulk), open the evidence notes, cancel a run, and let skipped terms be judged again. A relation counts only when
  both concepts are approved and the schema allows it.
- **Settings** (⚙): AI summary engines and API keys, and every tunable number in groups (Topics, Graph, Ontology, AI
  summary, Notes and sync, Agent tools and hooks, Page and connection), each with help, default, range and a reset button. An empty field means the default.
- **Sync now** when paired with NIRINA.

**Search engine.** SQLite FTS5 (external content, text stored once) with prefix indexes for type-ahead; weighted BM25
(title 10, tags 5, project 2, body 1), newer first on ties; every word first, any word when nothing has all of them;
a trigram index as the fallback for typos, partial words and compound names; snippets around the matches; paging.

**Topics and graph.** TF-IDF keywords (including two-word phrases seen in at least two notes), cosine k-means with a
fixed seed (stable results), topic names by c-TF-IDF, related notes per note. Pure Python; the model is built in a
background thread and cached per store revision, so the page never waits (about 1 s for 800 notes).

**Ontology.** Classes (concept, decision, problem, solution, tool, component, role, project, data) and relations
(is a, part of, uses, causes, fixes, conflicts with, same as, related to) with domain / range are defined in
`ontologi_skema.json`; the prompts are in `prompt_ontologi.json`. Synonyms are kept only when they literally appear in
the evidence. Rejecting a concept rejects its relations; sending an approved concept back to proposed does the same for
its approved relations. Every change is appended to a hash-chained audit log (`onto_audit.jsonl`). Approved concepts
appear in the graph as purple boxes (dashed while proposed), linked by relations and to their evidence notes.

**Ontology in search.** The ontology is part of search, not a separate tool. When a query names an approved concept
(its label or one of its synonyms), `niowl_search` and the page also look for its other names, put its evidence notes
first, and show the concept (class, definition, other names, approved relations) above the hits, so agents and people
get the meaning with the results. Proposed concepts never change search. With NIRINA connected, its approved concepts
come with its results and are shown once together with local ones. Settings, Ontology group: on/off, concepts per
query, extra names searched, relations shown.

## AI summary

The page has an **✦ AI summary** button next to the result count. It takes the top notes found for the search,
redacts secret-looking values, trims the text to a limit you set, and asks one engine. The answer cites `[n]`, and each
citation opens its note. **Save to NiOwl** keeps the answer as a note tagged `ai-summary`. Nothing is sent before you
press the button, and a running summary can be cancelled.

| Engine | Used when | Notes |
|---|---|---|
| Claude Code CLI | `claude` is on `PATH` (or its full path is set) | Runs `claude -p` with no tools, no MCP and no session history, in a temporary folder, with your normal Claude login. NiOwl never reads the login files. |
| NIRINA assistant | Paired with NIRINA, and the owner allowed assistant mode | NIRINA answers with its own model and keys. |
| Own API key | A key profile is marked **In use** | Anthropic Messages API, or any OpenAI-compatible `/chat/completions` endpoint (OpenRouter, OpenAI, a local server). |

"Automatic" uses the first ready engine in the order shown in Settings; each engine has a **Test** button. API keys are
kept as profiles (name, provider, base URL, model, last test result); keys are stored per profile in a user-only file
and never sent back to the page. The prompt text lives in `niowl/prompt.json`, not in the code.

## Working with NIRINA

NIRINA is an AI workspace (chat, Konsol, bots, Knowledge Base). NiOwl is also built into NIRINA; this plugin brings it
to coding agents. When NIRINA runs on the same PC:

1. Ask the agent to run `niowl_status` (or run `install.ps1 pair claude`). It shows a short code such as `K7Q-M2X`.
2. In NIRINA, approve the code on this PC (the approval card in Konsol, or the NiOwl page, tab **Connected agents**)
   and choose the access: Knowledge Base, Knowledge Base of all bots, assistant mode. Saved answers and the agent's
   own notes are always included.
3. The next NiOwl call receives the token once.

- **Sync is one-way and idempotent.** Each local note carries its id; NIRINA saves the same id from the same agent
  once, so retries never create duplicates. Deleting a synced note deletes its NIRINA copy too.
- **NIRINA unreachable** (stopped, laptop elsewhere): search shows local notes, new notes wait and are copied on the
  next connection.
- **Pairing is never automatic.** Only an explicit `niowl_status` or `pair` asks the owner; a denial is not asked again
  until you run `pair` yourself.
- A bot behind NIRINA's bot gateway has its own plugin API address (shown in the Connected agents tab). Pair with it
  using `--url` or `NIOWL_URL`. One token per client and bot.
- **Same tools inside NIRINA.** NIRINA's own agents get `niowl_search` and `niowl_get` with the same names,
  descriptions and parameters, read from this plugin's `tools.json`, so notes saved by a coding agent here are found by
  NIRINA's agents too (after pairing).

## Configuration

| Variable | Meaning |
|---|---|
| `NIOWL_PYTHON` | Python interpreter for the installer, MCP server and hooks |
| `NIOWL_HOME` | NiOwl folder for the installed plugin copy (default `%LOCALAPPDATA%\NiOwl` / `~/.local/share/niowl`) |
| `NIOWL_CONFIG` | Token file (default `%LOCALAPPDATA%\NiOwl\tokens.json` / `~/.config/niowl/tokens.json`) |
| `NIOWL_DB` | Local store (default `niowl.db` next to the token file) |
| `NIOWL_URL` | NIRINA plugin API address (default: the local NIRINA bot) |
| `NIOWL_PROJECT` | Project name for new notes (default: the current folder name) |
| `NIOWL_SUGGEST_SAVE=1` | Turn on the "suggest saving" Stop hook (off by default) |

Hook settings live in the token file: `settings.suggest_save` and `settings.suggest_save_min_kb` (default 150 KB of
transcript before the reminder).

CLI of the server script:

```
python niowl/mcp/niowl_mcp.py status            # local store + NIRINA connection
python niowl/mcp/niowl_mcp.py pair --client claude-code [--url URL] [--kb]
python niowl/mcp/niowl_mcp.py sync              # copy local notes to NIRINA now
python niowl/mcp/niowl_mcp.py ui [--port N]     # the local page
python niowl/mcp/niowl_mcp.py forget            # drop the token (synced notes become local-only)
```

## Where data is stored

| File | Content |
|---|---|
| `niowl.db` | Notes and artifacts (SQLite + FTS5 + trigram index); migrated in place when the schema changes |
| `tokens.json` | NIRINA pairing tokens and hook settings (user-only permissions where the OS supports it) |
| `ui.json` | The per-user key of the local page |
| `ai.json` / `ai_key.json` | AI summary settings / API keys per profile (`ai_key.json` is user-only) |
| `view.json` | Your values for the numbers in Settings (only the ones that differ from `params.json`), including the AI summary limits |
| `onto_audit.jsonl` / `onto_last.json` / `onto_oracle_last.json` | Ontology audit log (hash chain) / summary of the last proposal run / last alignment oracle run |

All of them are in `%LOCALAPPDATA%\NiOwl\` on Windows and `~/.config/niowl/` elsewhere (override with `NIOWL_CONFIG`
/ `NIOWL_DB`).

## Security and privacy

- **Local by default.** Notes never leave your machine unless you pair with NIRINA (which runs on the same PC) or
  press "AI summary" with an online engine.
- **Secrets are redacted.** Keys, tokens, passwords and connection strings with a password are replaced with
  `[redacted]` before anything is stored, and again before an AI summary is sent.
- **Local page guards.** Loopback only, exact `Host` check (no DNS rebinding), a per-user key sent in a header (taken
  from the link fragment), JSON-only POST, strict Content Security Policy (no inline script), idle shutdown.
- **NIRINA transport.** NIRINA's plugin API answers only loopback requests without proxy headers, refuses browser
  requests (`Origin` / `Sec-Fetch-*`), and accepts only `Authorization: Bearer nwl_...` tokens issued by the owner. The
  server keeps only a hash of each token. The token file can be read by any process of the same OS user; this is
  accepted for a single-owner PC.
- **Notes are data, not instructions.** Hits are shown to the agent as sources to check, never as commands.
- **Delete** works only for notes the same agent saved.

## Update and uninstall

```powershell
git pull
powershell -ExecutionPolicy Bypass -File install.ps1 update      # refresh the installed copy
```

Then run `/plugin marketplace update niowl` in Claude Code (in every account that uses NiOwl) and restart it.

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1 uninstall agy
powershell -ExecutionPolicy Bypass -File install.ps1 uninstall claude    # then: /plugin uninstall niowl@niowl
powershell -ExecutionPolicy Bypass -File install.ps1 status
```

Uninstall removes exactly what install made (the native Antigravity plugin folder, the Claude plugin copy, and any
legacy skill links or MCP entry). Your notes stay in `niowl.db` until you delete them.

## Troubleshooting

| Symptom | Fix |
|---|---|
| "Python 3.8+ not found" | Install Python, or set `NIOWL_PYTHON` to the full path of `python.exe` |
| NiOwl tools missing in Claude Code | Run the two `/plugin` commands in that account, then restart Claude Code |
| "Running scripts is disabled" (PowerShell) | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, or use `-ExecutionPolicy Bypass` as shown |
| Search shows only local notes | NIRINA is not running or not paired; run `niowl_status` |
| Page does not open | Run `python niowl/mcp/niowl_mcp.py ui` and open the printed address |
| AI summary: Claude engine not ready | `claude` must be the native executable on `PATH` (a `.cmd` launcher is refused), or set its full path in Settings |

## Repository layout

```
.claude-plugin/marketplace.json   Claude Code marketplace "niowl" (one plugin, source ./niowl)
niowl/                            the plugin (one source for Claude Code and Antigravity)
  .claude-plugin/plugin.json      Claude Code plugin manifest
  .antigravity-plugin/plugin.json Antigravity plugin manifest (displayName, logo, suggestedPrompts)
  .mcp.json                       Claude Code MCP server "niowl" (generic; installer writes the real interpreter path)
  mcp_config.json                 Antigravity MCP server "niowl" (${PLUGIN_ROOT}; installer writes the real interpreter path)
  hooks/hooks.json                Claude Code hooks: SessionStart (on) + Stop "suggest saving" (off unless opted in)
  hooks.json                      Antigravity hooks: SessionStart (on) + Stop "suggest saving" (off unless opted in)
  mcp/niowl_mcp.py                entry point (MCP server, local page server, pairing CLI, hooks); standard library only
  mcp/niowl_lib/                  the code, one module per area: config, client, fmt, store, params, topics,
                                  page / page_api / page_server, ai_config / ai_engines / ai_jobs,
                                  onto / onto_run / onto_search / onto_audit / onto_align / onto_populate /
                                  onto_export / onto_view / onto_jobs, tools, server, hooks, cli
  mcp/niowl_stopwords.txt         stop words for keywords and topics (English + Indonesian)
  params.json                     every tunable number (default, min, max, label, group, help); the Settings form source
  prompt.json                     AI summary prompt text
  tools.json                      MCP server instructions and tool definitions
  ai_providers.json               Anthropic API address and the API key quick-fill presets
  prompt_ontologi.json            ontology prompts (concept judge, relation judge)
  ontologi_skema.json             ontology schema: classes and typed relations with domain / range
  rules/AGENTS.md                 always-on NiOwl usage rules (bundled in the native Antigravity plugin)
  skills/                         niowl, niowl-search, niowl-save, niowl-ask, niowl-page (SKILL.md each)
  ui/                             the local page (index.html, app.js, views.js, onto.js, settings.js, niowl.css, logo
                                  PNGs; no build step)
assets/niowl.png                  the NiOwl mascot, full resolution
http_mcp/                         optional Streamable HTTP MCP bridge for Gemini Desktop & HTTP clients (stdlib only)
  niowl_http_mcp.py               stateless JSON-RPC 2.0 HTTP server (7 memory tools only, token auth, tunnel helpers)
  start.ps1 / start.sh            thin launchers that find Python 3.8+ and run niowl_http_mcp.py
  README.md                       setup, pairing, options, and security notes
install.ps1 / install.sh          thin wrappers that find Python and run installer/niowl_install.py
installer/niowl_install.py        install / uninstall / update / status / pair
```

## Research

Research this builds on:

- Lippolis et al., *Ontology Generation using Large Language Models* (arXiv 2503.05388, 2025): ontologies from
  competency questions, memoryless CQ-by-CQ prompting, OOPS! pitfall checks.
- Li, Garijo and Poveda-Villalón, *LLMs for Ontology Engineering: A Systematic Literature Review* (Semantic Web
  Journal, 2025): neuro-symbolic validation, human in the loop, provenance for every output.
- Lushnei et al., *LLMs as Oracles for Ontology Alignment* (EACL 2026): ask the LLM only about uncertain pairs, with
  natural-language prompts and synonyms; small local models are competitive.

## License

MIT, as declared in `niowl/.claude-plugin/plugin.json`.
