---
name: niowl-page
description: Open the NiOwl page in the browser to browse, search, read, add or delete saved notes and artifacts. Works without NIRINA (runs on this PC only). Use when the user asks to open, see or browse NiOwl.
---

# /niowl-page

Call `niowl_page` and give the user the address it returns (it also opens in the default browser). The page runs on
this PC only (127.0.0.1) and stops by itself after an hour without use; calling `niowl_page` again reopens it.

Without the plugin tool (for example in a plain terminal), the same page starts with:
`python -I -B "<NiOwl folder>/plugin/niowl/mcp/niowl_mcp.py" ui`
