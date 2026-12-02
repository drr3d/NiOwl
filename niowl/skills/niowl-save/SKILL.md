---
name: niowl-save
description: Save a finding or a published artifact from this session to NiOwl (problem, finding, evidence, sources; or the artifact link and its source file). Use when the user asks to save, remember or keep a finding or an artifact in NiOwl.
argument-hint: "[note or what to save]"
---

# /niowl-save

Save a note to NiOwl from the last answer, or from the text the user gave with this command (in Claude Code it is
`$ARGUMENTS`; elsewhere, take it from the user's message). In Claude Code the command is `/niowl:niowl-save` (or
`/niowl-save`).

## Steps

1. Write the note so that it makes sense months later to someone who did not see this session:
   - **Title**: short and specific (names the table, module, error or decision).
   - **Body** (markdown): the problem or question, the finding, the evidence (what was run or read, with results),
     and how to verify it again. Keep it under about 400 words.
   - **Sources**: `file:line`, commit hashes, URLs, NiOwl ids or Knowledge Base documents the note rests on.
   - **Tags**: 2-5 lowercase words.
2. Remove anything secret: tokens, passwords, keys, connection strings, personal data. Replace them with a
   placeholder such as `<redacted>`.
3. Show the note to the user and ask for a go-ahead (a short "save it?" is enough). Do not save without it.
4. Call `niowl_save` with `title`, `body`, `sources` and `tags`. The project defaults to the current folder name.
5. Report the id it returns (`loc.` = kept on this PC; it also says when the note was copied to NIRINA). Nothing else
   is needed when NIRINA is not installed.

## Saving an artifact

When the thing to keep is an artifact you published (a page, report or plan with a link such as
`https://claude.ai/artifact/...`):

1. `title`: the artifact's name (may be left empty: the page title is used). `body`: what it is for, then a compact
   summary of its main content as a short list (the steps with their key commands, the decisions, the numbers that
   matter), about 10-20 lines. Readers such as NIRINA's NiOwl assistant often see only the start of a long note, so
   the substance belongs in the body, not only in the artifact text.
2. `artifact_url`: the published link. `file`: the local source file you published (`.html`, `.md`, `.txt`, `.json`,
   `.csv`). NiOwl saves the readable text of that file, so the artifact is found by its content later. Without a file,
   only the link and your description are saved.
3. Ask the user before saving, as for notes, and never save an artifact that holds secrets or personal data.
