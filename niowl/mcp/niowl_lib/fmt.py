"""Plain-text formatting of hits, items, status and answers for the MCP tools.
"""

from .params import param

# ---------------------------------------------------------------------------------------------- formatting
def _clip(text: str) -> str:
    n = param('tool_max_output_chars')
    return text if len(text) <= n else text[:n] + '\n[output cut]'


def fmt_status(r: dict) -> str:
    st, tok, se = r.get('store') or {}, r.get('token') or {}, r.get('search') or {}
    kb = se.get('kb') or {}
    bot = (r.get('bot') or {}).get('title') or (r.get('bot') or {}).get('id') or 'this bot'
    access = 'saved answers + own notes' + (', Knowledge Base' + (' (all bots)' if kb.get('all_bots') else '')
                                            if kb.get('allowed') else '') + (
        ', bot memory' if (se.get('memory') or {}).get('allowed') else '') + (
        ', assistant mode' if 'assistant' in (tok.get('scopes') or []) else '')
    return (f"NiOwl connected: bot {bot}, {st.get('saved', 0)} saved answers ({st.get('own_notes', 0)} notes from this "
            f"agent). Access: {access}. Search: keyword{' + meaning' if se.get('meaning') else ''}"
            f"{'; Knowledge Base off in NIRINA' if kb.get('allowed') and not kb.get('available') else ''}.")


def fmt_concepts(r: dict) -> list:
    """Lines for the approved ontology concepts of a search answer ('concepts', 'also_searched'); [] when none. Same
    text as NIRINA's cari_agen.fmt_concepts (agents of both read the same block)."""
    cs = r.get('concepts') or []
    if not cs:
        return []
    lines = ['Concepts approved by the owner (NiOwl ontology); use their definitions and relations:']
    for c in cs:
        lines.append(f"- {c.get('name', '')} ({c.get('class') or 'concept'}): {' '.join(str(c.get('definition') or '').split())}"
                     + (f" Also called: {', '.join(c['also_called'])}." if c.get('also_called') else ''))
        if c.get('relations'):
            lines.append('    ' + '; '.join(c['relations']))
        if c.get('data_map'):                        # approved database tables / columns (from NIRINA Peta Data)
            lines.append('    Data map (approved): ' + '; '.join(c['data_map']))
    if r.get('also_searched'):
        lines.append(f"Also searched: {', '.join(r['also_searched'])}.")
    return lines


def fmt_hits(r: dict) -> str:
    hits = r.get('hits') or []
    mode = r.get('mode') or {}
    how = 'keyword' + (' + meaning' if mode.get('meaning') else '')
    if not hits:
        lines = [f'NiOwl: no hits for "{r.get("query", "")}" ({how}). Investigate normally; consider niowl_save for '
                 'the finding afterwards.']
    else:
        lines = [f'NiOwl: {len(hits)} of {r.get("total", len(hits))} hits for "{r.get("query", "")}" ({how}).']
    lines += fmt_concepts(r)
    for h in hits:
        if h.get('kind') == 'memory':
            head = (f"[{h['n']}] (Bot memory, data) {h.get('label', '')}: {h.get('title', '')}"
                    + (f" · agents cite it as \"{h['reference']}\"" if h.get('reference') else '')
                    + (f" · POSSIBLY SUPERSEDED since {h['possibly_superseded']}" if h.get('possibly_superseded') else ''))
        elif h.get('kind') == 'kb':
            head = (f"[{h['n']}] (Knowledge Base) {h.get('title', '')}" + (f" § {h['section']}" if h.get('section') else '')
                    + (f" · rev {h['revision']}" if h.get('revision') is not None else '')
                    + (f" · bot {h['bot_title'] or h['bot']}" if h.get('bot') else ''))
        else:
            origin = f" (note from {h.get('client') or 'a coding agent'}, unverified)" if h.get('origin') == 'plugin' else ''
            head = (f"[{h['n']}] {h.get('title', '')}{origin} · saved {h.get('date') or '?'}"
                    + (f" · {h['conversation']}" if h.get('conversation') else ''))
        why = ', '.join(h.get('why') or [])
        lines.append(f"{head} · id {h['id']}" + (f' · matched: {why}' if why else ''))
        if h.get('snippet'):
            lines.append('    ' + ' '.join(str(h['snippet']).split())[:400])
    if r.get('kb_excluded'):
        lines.append(r['kb_excluded'])
    if r.get('memory_excluded'):
        lines.append(r['memory_excluded'])
    if hits:
        lines.append('Read one in full with niowl_get(id). Cite by hit number (e.g. [1]); compare dates with the current code.')
    return _clip('\n'.join(lines))


def fmt_item(r: dict) -> str:
    head = [f"{r.get('title', '')}"]
    meta = []
    if r.get('kind') == 'memory':
        meta.append(f"Bot memory · {r.get('label', '')}" + (f" · cited as \"{r['reference']}\"" if r.get('reference') else '')
                    + (f" · possibly superseded since {r['possibly_superseded']}" if r.get('possibly_superseded') else ''))
    elif r.get('kind') == 'kb':
        meta.append('Knowledge Base' + (f" § {r['section']}" if r.get('section') else '')
                    + (f" · rev {r['revision']}" if r.get('revision') is not None else ''))
    else:
        meta.append(f"saved {r.get('date') or '?'}")
        if r.get('conversation'):
            meta.append(r['conversation'])
        if r.get('origin') == 'plugin':
            meta.append(f"note from {r.get('client') or 'a coding agent'} (unverified)")
    head.append(' · '.join(meta))
    if r.get('question'):
        head.append(f"Question at the time: {r['question']}")
    if r.get('tags'):
        head.append('Tags: ' + ', '.join(r['tags']))
    if r.get('note'):
        head.append(r['note'])
    body = r.get('text') or ''
    start = r.get('offset') or 0
    nxt, total = r.get('next_offset'), r.get('total_chars')
    top = '\n'.join(head) + '\n---\n'
    room = max(1000, param('tool_max_output_chars') - len(top) - 200)   # cut the body, never the paging line
    if len(body) > room:
        body = body[:room]
        total = total if total is not None else start + len(r.get('text') or '')
        nxt = start + room
    tail = ''
    if nxt is not None:
        tail = (f"\n[{start}-{nxt} of {total} characters; call niowl_get with offset={nxt} for more]")
    return _clip(top + body + tail)


def fmt_ask(r: dict) -> str:
    if r.get('mode') == 'assistant':
        src = '\n'.join(f"[{s['n']}] {s.get('title', '')} · id {s['id']}" for s in r.get('sources') or [])
        return _clip(f"{r.get('answer', '')}\n\nSources:\n{src}\n(Answer written by the NiOwl assistant in NIRINA"
                     f"{' · ' + r['model'] if r.get('model') else ''}.)")
    parts = [f"Question: {r.get('question', '')}", r.get('instruction', '')]
    clines = fmt_concepts(r)
    if clines:
        parts.append('\n'.join(clines))
    for s in r.get('sources') or []:
        if s.get('kind') == 'memory':
            head = (f"[{s['n']}] (Bot memory, data) {s.get('label', '')}: {s.get('title', '')}"
                    + (f" · possibly superseded since {s['possibly_superseded']}" if s.get('possibly_superseded') else ''))
        elif s.get('kind') == 'kb':
            head = f"[{s['n']}] (Knowledge Base) {s.get('title', '')}" + (f" § {s['section']}" if s.get('section') else '')
        else:
            origin = f" (note from {s.get('client') or 'a coding agent'}, unverified)" if s.get('origin') == 'plugin' else ''
            head = f"[{s['n']}] {s.get('title', '')}{origin} · saved {s.get('date') or '?'}"
        parts.append(f"{head} · id {s['id']}\n{s.get('text', '')}")
    return _clip('\n\n'.join(p for p in parts if p))
