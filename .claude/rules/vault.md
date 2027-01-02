---
paths:
  - "vault/**"
  - "app_ui/pages/brain.py"
  - "app_ui/vault_editor/**"
  - "app_ui/memo*.py"
  - "services/brain_service.py"
  - "services/memo_service.py"
  - "services/vault*.py"
---

# Vault-backed memory, voice memos, research notes

## Source of truth

- **Markdown files on disk are the source of truth for memory.** ChromaDB is only the index.
  Never treat a Chroma entry as authoritative content — it can always be rebuilt from the `.md`.
- This mirrors the document invariant: Chroma holds the index, the external store holds content.

## Two collections — never merge

- `brain` = agent-curated atomic facts. 1 fact = 1 `.md` = 1 embedding (no chunking).
  Lives in `<vault>/PaperSage Memory/`.
- `vault` = the user's own notes (knowledge base). 1 file = N chunks (markdown-aware chunking).
  Everything in the vault *outside* the brain subfolder.
- Route by path prefix: under `PaperSage Memory/` → `brain`, else → `vault`.
- Separate tools: `brain_search` (recall what the agent knows) vs `vault_search` (search the
  user's notes). Do not collapse them.

## Identity

- `pbrain_id` (UUID in frontmatter) is the **stable identity**, not the path. It survives
  renames/moves. Brain entries are keyed by `pbrain_id`; vault by `pbrain_id:chunk_index`.
  The legacy key `psage_id` is still accepted on read and migrated to `pbrain_id` on write
  (`vault/frontmatter.py`: `ID_KEY`, `get_id()`, `ensure_pbrain_id()`); a one-time reindex
  in `vault/sync.py` (`_reindex_user`, marker-guarded) rewrites the key + re-embeds.
- **Always store `path` in Chroma metadata too** — deletions are driven by git's `D <path>`
  and the file's frontmatter is already gone, so delete via `where path == <path>`.
- A brain file lacking `pbrain_id` → assign one and write it back to frontmatter (idempotent).

## Change detection = git

- Git is the change detector, the manifest, and the audit trail. **Do not write custom hashing
  and do not add a SQLite manifest** for sync.
- Use plain `git` via `subprocess` (`git -C <vault>`). No GitPython.
- `.gitignore` ignores everything except `*.md` (keep Obsidian attachments out of the repo).
- `.git/` must be excluded from Remotely Save (deployment note in settings help text).
- Sync cycle: `diff --name-status HEAD` → route → embed/delete → **commit last**. The commit is
  the "processed up to here" bookmark; crashing before it just re-processes idempotently.

## Sync triggering

- **On user interaction, plus one background check.** The proactive worker asks the app every
  2 min (`proactive/tasks/vault_sync.py`) to sync every vault with uncommitted changes — the
  worker's findings and the user's own Obsidian edits alike — so a chat turn after a sweep night
  does not start by embedding the night's backlog (it used to wait until the batch had been quiet
  for 10 min: on a sweep night, until morning). A clean vault costs one `git status`; the check
  skips while the app is using the model, since the chatting user's turn syncs anyway. No other
  scheduler, no other time-based sync.
- Run `sync_user(username)` at the start of a turn before any brain/vault retrieval.
- Guard with a **per-user `asyncio.Lock`** + **at most once per turn** (per-turn flag / short
  cooldown). Also expose a manual "Sync now" dashboard button.
- **Agent brain writes are synchronous** (write `.md` → embed → commit inline) so the agent
  sees its own new memory immediately. Brain writes take the same per-user lock.

## Topology

- One authoritative copy via the existing per-user bind mount `/mnt/vaults/<username>`.
  **Do not sync a local copy** (that is bidirectional sync — forbidden complexity class).
- The WebDAV endpoint Remotely Save targets **must serve the same directory** PaperSage mounts.
- Atomic writes (temp + rename) within the mount. Ignore `*.conflict.md`.

## Voice memos

Full plan and rationale: `docs/voice-memos-tasks.md`.

- **The memo button is the routing decision.** Memo capture never goes through tool
  selection — no `create_memo` tool, no trigger phrase. `remember_fact`, `create_deadline`
  and "note to myself" are near-synonymous at the language level, so nothing in
  `TOOL_DEFINITIONS` may compete with them.
- **One memo = one file** in `MEMO_SUBFOLDER`, named `YY-MM-DD Topic.md`. Never an
  append-only journal: `vault/sync.py` re-embeds *every* chunk of a changed file, so appending
  would re-embed the whole history each time.
- **Memos are vault notes, not brain facts.** Outside `BRAIN_SUBFOLDER`, chunked, in the
  `vault` collection, found by `vault_search`.
- **`vault/memo_writer.py` indexes inline** (write → embed → commit). Do not delegate to
  `sync_user()`: it diffs against HEAD and commits last, so an already-committed file is
  invisible to it.
- **Whisper hallucinates on silence** — it returns a confident stock phrase, not "". The
  guard in `services/memo_service.looks_like_silence()` is what stops an accidental press
  from filing a convincing memo about nothing. An `if not text` check is not sufficient.
- **Speech recognition is optional and the admin's choice** (`services/service_setup.py`, Admin >
  Voice): off (default; hidden everywhere), on this server (`services/whisper_local.py`,
  faster-whisper, model downloaded when picked) or a remote OpenAI-compatible endpoint.
- **Dictation language is a user preference, never derived from the UI language**
  (`get_pref("dictation_language")`, ISO-639-1, `""` = fall back to
  the admin's default, then the UI language). Speaking German into an English
  interface is the normal case. One setting feeds both engines: `transcribe(…,
  language=…)` overrides the admin's default per request, and `speech_recognition_lang()`
  maps it to the BCP-47 tag the Web Speech API demands.
- The chat mic engine is a **user preference** (`get_pref("chat_mic_engine")`,
  `whisper` | `browser`, default `whisper`), because the two differ in kind, not only in
  quality: Web Speech streams interim words, Whisper answers only after the round trip.
  Whichever engine the browser cannot provide falls back to the other. Either way the chat
  mic inserts the **raw** transcript — only the memo path runs the rewrite. The chat mic
  must never call `/api/memo/rewrite`: it is a second model round trip on top of the
  slower half, and it would put words in a message the user is composing as their own.
- **Whisper dictation sends itself; browser dictation does not.** The user already waited
  for the round trip, so `chat_mic_engine == "whisper"` submits the transcript the moment
  it arrives (`__pbMicAutoSend`). Web Speech has no such moment — it streams while you
  speak — so it leaves the text in the input. Two consequences, both load-bearing:
  - The transcript travels in the `chat_mic_send` event, and the auto-send path **never
    writes the textarea**. A Vue input event that lands after `do_send()`'s clear would
    put the sent message back in the box.
  - Whisper's mic is **click-to-toggle, not hold-to-talk**. With auto-send, a `pointerleave`
    stop (a finger sliding off) would fire half a sentence at the model, and there is no
    unsend.
  - **The send button is hidden for the whole cycle** — recording and the transcribe wait —
    leaving the mic as the only control, since a send press there can only post the text the
    transcript is about to replace. One exception, checked at hide time: mid-turn that same
    button is the stream's stop control, and it must never be taken away.
- **Transcription and rewrite are separate phases with separate routes**
  (`/api/memo/transcribe`, `/api/memo/rewrite`). Not for the server's sake — so the status
  line can say which of the two waits the user is in. One request for both would leave it
  on "Transcribing …" through the longer half.
- **The rewrite can be switched off** (pref `memo_ai_cleanup`, `memo_routes.memo_ai_enabled`,
  read by username so the quick memo's background task sees it): `rewrite_payload` then
  returns the transcript as spoken, appended to the memo so far, topic from its first words.
- **A memo is one voice.** The conversation mode (speaker turns via diarization, its own
  prompt and caps) was removed 2026-12-05: nobody used it, and the transcription service
  was set up for it (diarization on, beam 5). Dictation wants beam 1 and no diarization.

## Tools & UI

- **The agent may write its own memory; the user's notes are read-only to it.** There is no
  tool that creates, edits, renames or deletes a vault note, and there must not be one — a
  `vault_write` would sit next to `remember_fact` in meaning ("note that down" is ambiguous
  between them) and a wrong pick rewrites the user's own To-Dos. Because nothing enforces
  this at the tool layer, the model only knows it from wording: `vault_search`'s description
  and the `vault` prompt block both say read-only and forbid offering to write, and
  `tests/test_tool_store_boundaries.py` pins that. Keep the three stores distinct in any new
  tool text: Paperless documents (`create_note` = a comment on a document), the agent's
  memory (`remember_fact` / `update_brain_fact` / `delete_brain_fact`), the user's notes
  (`vault_search`, read).
- Brain **read** tools (`brain_search`) stay byte-identical. New `vault_search` mirrors them.
- **`vault_search` has a literal mode** (`text`: case-insensitive, any whitespace between the
  words, `_vault_text_matches`) next to `query` (meaning + title) — "testnote" is a word, not
  a meaning. It searches the vault *index* (`where_document $regex`), so it sees exactly what
  semantic search sees, the findings folder only as `index_meta` lets it in. Not merged into
  `search_exact`: Paperless documents and the user's notes stay separate tools.
- Brain **write** tools keep their signatures but are re-implemented on the file+git+embed
  primitive (no direct Chroma upsert).
- The Chroma-direct memory UI is gone. `/brain` is a **file-backed note explorer** over the
  whole vault (`app_ui/pages/brain.py`): tree, CodeMirror markdown editor, Obsidian-style
  properties panel. Obsidian stays supported; it is no longer the only way to edit a note.
  The editor is `app_ui/vault_editor` — CodeMirror 6 with Obsidian-style live preview
  (decorations only; markup shows on the lines being edited while focused), checkboxes,
  `[[links]]` with completion, Linked mentions; the bundle is committed
  (`scripts/build_vault_editor.sh`). What the editor may not become:
  - **It never re-serializes Markdown** (no rich-text model): an untouched note keeps its
    bytes, CRLF included (`VaultEditor._line_ends`).
  - **The properties panel scrolls inside its own height** (`.vault-props-box`, 45 % of the
    screen, 40 % on a phone): the main column clips, and a long frontmatter filled a phone.
  - **The write-locked managed folders are hidden in the tree by default** (pref
    `vault_show_system`, the eye button in the tree's header); memos always show. Their notes
    stay reachable through search and quick open.
  - **Managed folders** (`vault/managed.py`, names from the settings): notes open read-only
    until "Unlock to edit" (this note only); memos edit freely; no managed root folder can
    be renamed, moved or deleted. A UI guard, not security — the app's writers are unaffected.
  - **Tree events go through document listeners** (`brain._NODE_EVENTS_JS`, `data-node`):
    a `ui.tree` slot's `$parent.$emit` reaches the tree only from top-level nodes, so
    "⋯", right-click and drop inside a folder did nothing.
  - **Renames and moves rewrite links automatically** (`vault/links.py`, Obsidian
    resolution; through `save_note`, link targets only — also inside managed folders).
  - **Search reads the notes' text** (`vault/search.py` over `vault/scan.py`, a read cache by
    mtime/size — no index, no manifest).
  - **It writes files and nothing else** — no Chroma call, no git commit. Indexing stays with
    `sync_user()`, which runs at the start of every chat turn, so an edit is always indexed
    before the retrieval that needs it and an editing session costs one commit, not one per
    keystroke. The dirty working tree is the pending queue (`git status --porcelain` feeds
    the "not indexed yet" dot; never `diff_name_status`, which stages).
  - **Frontmatter goes through `vault/note_text.py`, never `frontmatter.write`.** The latter
    re-dumps the whole YAML block, so with autosave merely opening a note would rewrite its
    comments, key order and scalar formatting. Invariant: a save with no edits produces
    byte-identical bytes.
  - **`pbrain_id` is never minted by the UI.** `sync._embed_file` assigns it under the same
    lock; a second identity path is exactly what this subsystem must not have.
  - **Every path goes through `vault.notes.resolve`** — the one place traversal and symlink
    escape are rejected. The page never builds a `Path`.
  - **Concurrent edits are resolved by hash, not by hope.** `save_note` compares a sha256 of
    the file under `get_user_lock` and three-way merges on mismatch; only a genuine overlap
    reaches the user. The lock also serialises against sync's `git add -A` … `commit` window,
    where a write would otherwise be committed without ever being embedded.
  - **Other users' `common: true` facts are shown, never copied.** The tree's virtual
    "Shared by others" section (`SHARED_ROOT` ids, `BrainService.get_shared_by_others`) is
    read from the `brain` index — the file stays in its owner's vault — and is read-only:
    opening one leaves `st["rel"]` empty, so no save, poll or properties path can reach it.
    `common` only means something under `BRAIN_SUBFOLDER`; the panel says so elsewhere.

## Research notes

`vault/research.py`, PDF route `app_ui/research_routes.py`.

- **Every finished Werkbank v2 run is a note in `RESEARCH_SUBFOLDER`**
  (`PaperlessBrain Research/`), written by `pipeline.start_run` right after the
  report. That note is the lasting copy: deleting the run removes the board, never
  the note. Nothing goes back into Paperless.
- **The note is an ordinary vault note, indexed at once.** `research.index` runs the
  same `sync_user(force=True)` a chat turn would (embed, mint `pbrain_id`, commit) right
  after the note is written and before the "done" message — otherwise the next chat
  question started by embedding a long report. Never fatal: the next sync catches up.
- **`werkbank_run` in the frontmatter is the note's identity for code** — the file
  may be renamed or moved inside the folder. A run that finishes again rewrites its
  note in place.
- **Links are Obsidian links** (`[[PaperlessBrain Research/26-10-29 …|label]]`): the
  finding's `research_note`, its body, and the dossier's `research` list. The
  findings page turns one into the PDF link; the PDF is rendered on demand, only
  from that folder of the signed-in user's own vault.
- **A dossier's `research` list is code-written** and survives model rebuilds — the
  model never sees it.
- Older runs get their note lazily (`research.backfill` on opening the Werkbank,
  `note_for_run` on opening a finding) — while the run still exists.

## Embedding

- Reuse the existing embedding path (`ChromaClient` → `services/embeddings.py`); it handles the
  active model's query instruction. Passages embedded as-is; `*_search` queries get the
  instruction. Do not reinvent the embedding path.

## Do-not list

- ❌ SQLite manifest / custom hashing for sync (git already does this).
- ❌ Bidirectional sync / local working copy.
- ❌ Merging `brain` and `vault` collections.
- ❌ Time-based / scheduled sync.
- ❌ GitPython or other new heavy deps where `subprocess` + PyYAML suffice.
- ❌ Removing the memory UI entirely.
