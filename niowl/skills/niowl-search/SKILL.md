---
name: niowl-search
description: Search NiOwl (notes and artifacts saved on this PC; with NIRINA connected also its saved answers, agent notes and the Knowledge Base if allowed) and print the ranked hits. Use when the user asks to search or look something up in NiOwl.
argument-hint: "<query>"
---

# /niowl-search

Search NiOwl for the words the user gave with this command (in Claude Code they are `$ARGUMENTS`; elsewhere, take
them from the user's message). In Claude Code the command is `/niowl:niowl-search` (or `/niowl-search`).

1. Call `niowl_search` with `query` = the words above (keep table, file and function names exactly as written),
   `source` = `all`, `limit` = 8. If the user asked for saved answers only or the Knowledge Base only, use `saved` or
   `kb`.
2. Print the hits as the tool returned them: number, title, date (or document section), why it matched, and id.
   Do not invent hits or reorder them. When the answer has a block of approved concepts (NiOwl ontology), show it
   first, short: name, class, definition, other names, relations and "Also searched".
3. Offer to open one with `niowl_get` (by id), or to ask a question over the hits with `/niowl-ask`.
4. Remind the user that hits can be stale when they are old or when the code they mention changed.
