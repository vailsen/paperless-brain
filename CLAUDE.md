# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

**PaperlessBrain** — AI-powered frontend for [Paperless-ngx](https://docs.paperless-ngx.com/). Built with NiceGUI + FastAPI. Lets users chat with their document archive (invoices, contracts, letters) via Claude or Ollama LLMs, with full tool-call agentic loop.

## Running

```bash
# Local dev
python main.py
# App runs at http://0.0.0.0:8080

# Release: tag it; CI publishes latest / lean / the version
git tag vX.Y.Z && git push origin main --tags   # .github/workflows/release.yml
```

The dev server deploys itself: every merge to `main`, and every manual
"Run workflow" on any branch, publishes `:dev` (never `:latest`), and a systemd
timer on the server (`paperlessbrain-autodeploy`, every 2 min) pulls it,
restarts both containers and prunes old images. It waits up to 3 h for a
running Werkbank run, which a restart would stop. Watchtower is gone: it
recreated containers past Compose and raced manual deploys.

## Dependencies

Single source of truth: `pyproject.toml` (direct deps only, range pins;
name `paperless-brain`, version from `config/version.py` via hatchling).
The old `requirements*.txt` files are gone.

```bash
# GPU machine (dev)
pip install -e ".[crawl,i18n]"

# CPU-only (LXC/Docker) — +cpu torch wheel outranks the CUDA build on PyPI
pip install --extra-index-url https://download.pytorch.org/whl/cpu -e ".[crawl,i18n]"
playwright install chromium   # only needed with the [crawl] extra

# Docker
docker build -t paperless-brain .                    # full
docker build --build-arg LEAN=1 -t paperless-brain . # no crawl4ai/chromium
docker compose up -d
```

Extras: `[crawl]` = crawl4ai + headless Chromium (JS-heavy page fetching —
app degrades to trafilatura-only without it); `[i18n]` = pybabel workflow.

## Configuration

All settings via `.env` file (loaded by `config/settings.py` via pydantic-settings). Required keys:

- `APP_PATH` — absolute path to repo root (with trailing slash)
- `PAPERLESS_URL`, `PAPERLESS_SUPERUSER_TOKEN` — Paperless-ngx API
- `IGNORE_INBOX_TAG_AT_SYNC` — tag name to skip during sync
- `EMBEDDING_MODEL`, `CHROMA_PATH`, `CHROMA_COLLECTION`, `EXTRACTION_SIDECAR_PATH`, `THUMB_PATH`
  (`EMBEDDING_MODEL` only seeds the admin's model list on the first start)
- `ADMIN_USERS` — *optional*, Paperless usernames with `/admin`. Never settable in the UI.
- Sign-in needs nothing in `.env` beyond `STORAGE_SECRET`; email codes use the `SMTP_*` keys
  when set (see *Sign-in (passwordless)*).
- **What stays in `.env`**: anything needed before anyone logs in, secrets,
  access to other machines, the file layout, and the addresses of the services
  the server depends on (`PAPERLESS_URL`, `SEARXNG_HOST`, `WHISPER_URL`, …).
  The admin area holds what is *administered* — the embedding models.
- `OLLAMA_SERVER`, `OLLAMA_INGEST_MODEL` — *optional*, vision LLM for ingestion
  (both also settable in Settings > Processing, which wins). Chat and Werkbank
  never read them — those use per-user models with their own `base_url`.
  A sleeping GPU host sits behind a wake-on-request proxy; `OLLAMA_SERVER` and
  the models' `base_url` then point at the proxy (docs/operations.md).
- **Every Anthropic SDK client comes from `services/anthropic_client.async_client`.**
  SDK 2.x sends the key as `Authorization: Bearer`; for a custom base URL the
  factory moves it back to `X-Api-Key` (gateways read that). Sampling parameters
  are never sent on the Anthropic path (2026-10-21 rejects them with a 400).
- No provider API key belongs in `.env`. Every chat/research/vision model is managed
  per user in the UI (Settings > AI Models, `services/model_registry.py`): one entry per
  **service** (backend `anthropic` / `openai_compatible`, base URL, key, lane) with any
  number of **models** below it — which is what makes AI gateways (OpenRouter, Requesty,
  LiteLLM, Portkey …) work with no code.
  - **`get_models()` stays the flat view** (one dict per model, service fields merged in).
    Everything that runs a model reads that; only the settings editor sees the tree.
  - **A model is referenced by its display name**, everywhere (chat choice, ingest model,
    memo/dream model, Werkbank). The ingest model is a *global* setting resolved in whichever
    user's registry triggers the sync, so a per-user id would not do. Hence display names are
    unique across all services (enforced on save), and a rename re-points the stored choices.
  - **Every model dropdown goes through `app_ui/model_picker.model_select`**, which groups by
    service. Never a raw `ui.select` over model names.
  - The flat list of older versions (`llm_models`) is migrated on first read and left in place
    as a fallback copy. A base URL is normalized on save — a pasted `/chat/completions` or
    `/v1/messages` doubled the path and produced a bare 404.
- `SEARXNG_HOST` — self-hosted SearXNG instance
- `STORAGE_SECRET` — NiceGUI session secret

## Architecture

### Data flow

1. **Sync** (`pipelines/paperless_db_sync.py`): compares Paperless-ngx doc list against ChromaDB; calls `ingest_document` for new docs, `delete_document` for removed ones.
2. **Ingest** (`pipelines/ingest.py`): downloads PDF → reads it per the active profile — *Hybrid*: Docling per page, the vision model only where needed (see *Hybrid ingestion*); *Vision only*: every page as an image to the vision model → stores extracted JSON sidecar + ChromaDB embeddings. Started from the dashboard's Document reading card (`pipelines/ingest_job.py`).
3. **Sidecar** (`services/sidecar_service.py`): per-document JSON files at `{EXTRACTION_SIDECAR_PATH}/{doc_id}.json` — contain full summary, page texts, actions/deadlines, cross-references, tables.
4. **Cross-ref index** (`services/cross_ref_index.py`): built from all sidecars at startup; maps invoice numbers / file references to document IDs for the `get_related_documents` tool. **An identifier links on its value alone** (`links_by_value`: a digit in it, ≥ 5 characters mixed, ≥ 6 digits only; no date, statute or amount — five digits alone is a postcode) — the label is whatever the form printed ("Typ" here, "SAP-Nr." there). Names, words and short numbers still need the same normalised label. A value naming two identifiers ("D 042.2205 (31932300)") is indexed as both (`expand`). **The form's own "label: value" identifiers join the model's** (`cross_ref_index.complete`, at ingest and when the index is built, so older sidecars too): "Gehäuse: D 044.0101", never sender data (phone, IBAN, tax, register, postcode — they would relate every letter of a company), measured values (a unit, thousands grouping, a decimal) or a field of several values. **Noise is never indexed** (`is_noise`, also dropped at ingest): a measurement ("35 mm²/s" — the same viscosity on two reports), a part of the document ("Diagramm 3", "KW48/26"), a page counter ("00001 von 00004") or a dated stamp; nor a value every page prints with its own count (`varies_by_page`: a form number per sheet, ≥ 3 variants on different pages), and one value under two labels is one reference. A report number's century is dropped in the key ("VS 2026/199" = "VS 26/199", `_normalise`), and a series with one prefix ("VS 25/147, /158, 26/16") is one reference each (`expand`). The chat's Library drawer groups by reference too (`doc_library.reference_nodes`, only the listed documents' references); the browser filters by one (facet `reference`, address key `r`, the compact key). A Library group's name opens the browser filtered to it (`group_url`); its filter matches a row by its group's name too (`_FILTER_JS`), or a group found by name had no rows to unfold.
5. **Chat** (`services/chat_service.py`): agentic loop with `MAX_ITERATIONS=16`. **The last
   round has no tools** (`_LAST_ROUND_MSG`; Anthropic `tool_choice: none`, OpenAI-compatible
   without `tools`): a model that kept checking used up its rounds and answered nothing; one that
   still writes nothing gets `_no_answer_text`, never an empty bubble. Two backends: `ClaudeChatBackend` (Anthropic API streaming) and `OllamaChatBackend` (httpx POST). Both emit the same `ChatEvent` union type. Tools are defined in `TOOL_DEFINITIONS` (list of dicts, Claude format); converted to Ollama format via `_to_ollama_tools()`.

### Literal matches and visibility in search

- **`search_exact`'s `text` ignores case, spaces and separators.** `_build_where_document`
  finds the identifier runs in the text (`_code_runs`: tokens with a digit, letter groups
  of 1–3, lone separators) and sends Chroma one `$regex` per spelling (`(?i)`,
  `[\s\-./:]*` between every two characters) — 'DE89 3704…' = 'de893704…', 'VR 1000631423'
  = 'VR1000631423'. Prose words next to an identifier are not searched (they matched half
  the archive); a variant too weak alone (a bare '244') is dropped. The cross-reference
  index keys on the same compact form (`cross_ref_index._normalise`).
- **Filters come before ranking, and nothing outside them enters a result**: tag-name hits
  are intersected with the filtered candidates (they leaked in before). The browser filters
  its catalogue in memory (`app_ui/doc_facets.py`, expert-scope semantics) and passes the
  set as `search(candidates=…)`. Document lists fetch metadata only
  (`PaperlessClient.list_catalogue`, `fields=`, parallel pages) and are not cached.
- **`search` ranks only what the reader can see.** The document collection holds every
  user's chunks; the user's visible ids (`PaperlessClient.visible_ids`, cached per token,
  stale-while-revalidate) go into the Chroma query as `paperless_id $in`, fetched while the
  query is embedded (`ChromaClient.query(where_pending=…)`). Stale ids cost at most a result
  slot, never access: every hit is still fetched with the user's token.
- **Ranking is exact**: `ChromaClient._search` compares the query with every vector (one
  matrix product; reloaded after any write through any `ChromaClient`) instead of Chroma's
  HNSW, which in 1.5.9 returned a different tail for the same query in two processes. Above
  `chroma.EXACT_MAX` vectors it falls back to HNSW. A write that bypasses `ChromaClient`
  leaves the matrix stale until the count changes.
- **Chunk header v2, text v5** (`chunking.HEADER_VERSION` 5): `Dokument: <title> | <type, correspondent,
  date> — Inhalt: <first sentence of the summary> — <text>`, and no chunk longer than the
  model's window (`embeddings.token_budget`, capped at 512): the old word budget left 41 % cut
  off. Chunks are built from the sidecar in one place (`pipelines/rechunk.py`), for ingest,
  the admin's "Rebuild document chunks" (metadata `header` below the version) and after a
  title rename. **The app rebuilds outdated chunks on its own** 90 s after a start
  (`embedding_index.auto_rechunk`, the same job, no vision model) — a chunking change needs
  only a `HEADER_VERSION` step. Below a page's text come a `[Table: caption — columns — n rows]`
  paragraph per table and an `[Image n – belongs_to: context — description]` paragraph per picture
  (`rechunk.page_texts`), each one line; signatures are left out. A long one (a chart's close look) is cut
  into sentences, and a chunk that starts inside it opens with its head (`chunking._PICTURE_HEAD_RE`, v5). The rebuild also
  repairs a sidecar whose page text lacks one of its tables (`table_text.repair_sidecar`). **Everything shown or cited goes through `strip_context_prefix`** — the
  header's title and summary are not the document's words.
- Measured with `eval/harness` (`docs/hybrid-search-eval-results.md`): lexical fusion in
  `search` was a NO-GO; rerun the harness after any retrieval change.

### Key singletons (`services/clients.py`)

Module-level singletons created at import time — one `PaperlessClient`, one `ChromaClient` for documents, one `ChromaClient` for brain facts (collection `"brain"`), `BrainService`, `SidecarService`, `CrossRefIndex`, `ThumbnailService`, `OllamaVisionClient`.

`get_session_paperless()` returns a user-scoped `PaperlessClient` using the session token from NiceGUI storage (falls back to admin token outside browser context).

### Brain / long-term memory

`services/brain_service.py` + `BrainService` stores user facts in the `"brain"` ChromaDB collection. Per-user isolation via `user` metadata field; `common=True` facts visible to all users. The chat `search` tool automatically queries brain for hints and prepends them to search results.

### UI

- NiceGUI 4.x (DOM ids are `ng-<id>`: use `element.html_id`, never build one by hand), pages in `app_ui/pages/` (each imports `page_layout` + `require_auth` from `app_ui/layout.py`)
- Pages: `login`, `dashboard`, `browser` (document grid), `chat`, `experts`, `brain` (fact management), `settings`, `admin`, `findings` (workspace, proactive only), `benchmark`
- **The module buttons go into the ☰ menu whenever they would wrap** (`layout.NAV_FIT_JS`,
  `body.pb-nav-compact`), not only below 768 px: the check measures the header, so it
  holds for any number of modules and any language. Compact, that menu button names the
  module the user is in (icon + label).
- **One module registry** (`app_ui/modules.py`): header, menu, help, start page and the
  Settings > General > Modules switches read `visible_modules()`. A hidden module's URL
  still opens (push links, citations) with a "Show it again" notice; nothing it does in
  the background stops. **Hiding is about the module's page only** (2026-11-28): what it
  offers inside other pages stays — experts in the chat's picker, "Deep research from this
  chat". The old "Use experts" pref only migrates into hiding the Experts page. `/start` is
  the installed app's entry point (start page pref, or the module used last).
- **The chat's history drawer docks on a wide screen** (≥ 1024 px): open, it is a column
  beside the chat (`body:has(.chat-history-drawer.open) .chat-main-col { left: --hist-w }`),
  not an overlay; picking a conversation keeps it open (`_close_history_overlay`), and the
  user's open/closed choice is remembered (pref `chat_hist_open`, applied on wide screens
  only). Its width is `--hist-w` on `:root`, dragged and kept per device (`localStorage`).
  Narrower, it stays the overlay with a scrim that closes after a pick.
- **Pinned conversations can live in folders** (`chat_pin_folders`, column `pin_folder`; the
  "Pinned" heading and its "New folder" button show even with nothing pinned):
  filing a conversation pins it, unpinning takes it out, deleting a folder leaves its
  conversations pinned and loose. Folded folders are a pref (`chat_pin_folders_closed`).
  The list fills the drawer before a section folds (rows from the window height,
  `_s["view_h"]`); a row carries its expert's icon unless that is Universal or the section
  already names it.
- **The model names a conversation** after its first and third answer
  (`services/chat_titles.py`, one call without tools, in the background after
  `_persist_turn`). A title the user set with "Rename" is never replaced: `title_source =
  'user'`, checked in the same UPDATE (`chat_history_service.set_auto_title`), which leaves
  `updated_at` alone.
- **One PWA; extra home-screen icons are manifest `shortcuts`** (`app_ui/pwa_manifest.py`, `id` pinned to "/" — never change it; the 192 px shortcut icons are inline data URIs, since a WebAPK cannot fetch them from a private server; they are one large glyph with the bottom-right corner free, where Android paints the app badge (`SHORTCUT_ICON_VERSION`),
  served by a route: names from `Accept-Language`, no memo shortcut without Whisper).
  Never a second manifest on the same origin — it would share scope and service worker.
- **A conversation can be edited** (`services/chat_edit.py`, "Edit conversation"): single
  messages removed, notes added (`<pb-note>`, a bar, never a bubble), a selection compacted
  (the rest removed). Everything keyed by message position — `chat_turn_meta`, kept tool
  histories — is re-keyed with the edit's `index_map`, never dropped; undo lives in memory
  until the page is left. **The model always gets `chat_edit.for_model(messages)`**, never
  the stored list as it is: notes framed as notes, same-role neighbours joined.
- **Stop cancels a turn that shows nothing** (`chat._request_stop`): no event for
  `STOP_IDLE_S` — a request held by the model host, a model that never answers — and no tool
  running, and the turn task is cancelled (the HTTP stream closes, the model stops). A turn
  that streams stops at its next event as before; a running tool is never cut off.
- **`do_send` and anything it calls run without a UI slot** (`asyncio.ensure_future`): JS
  goes through an element's `client.run_javascript`, UI inside `with messages_container:` —
  a bare `ui.run_javascript` there ended every send before it began (2026-11-27).
- **Ctrl/Cmd+K is the app-wide quick switcher** (`app_ui/quick_switcher.py`); pages open a
  target from `?open=` (browser: a document id, vault: a note path).
- Dialogs: `app_ui/document_dialog.py`, `app_ui/cluster_dialog.py`
- **The document dialog's "Full text" tab searches the document in the browser**
  (`app_ui/doc_find.py`, no round trip per keystroke): every hit marked, prev/next,
  Ctrl/Cmd+F. Case, spaces and separators are ignored (`__pbFindNorm`, the rule
  `search_exact` follows). The pages with hits are chips that open the page viewer with
  the hits marked on the PDF's own text layer (`__pbViewer.openDoc(…, find)`).
- **NiceGUI pattern**: use `@ui.refreshable` for dynamic content in plain columns. `QTabPanels`/`element.clear()` silently fails.
- Chat events stream via `AsyncGenerator[ChatEvent, None]` — UI iterates with `async for` and updates reactively.
- **A chat turn outlives its page.** The prompt is stored before the model is asked, the answer
  in `do_send`'s `finally` (`_persist_turn`) — leaving /chat for another module mid-answer must
  not lose either; past `reconnect_timeout` the page is deleted and creating UI raises. A /chat
  page opened while a turn runs (`_LIVE_TURNS`, per user, process-local) shows that conversation
  and the answer as it streams, whatever "open with" says, then reloads it from the store.

### Reconnecting after the app was in the background

`app_ui/layout.SOCKET_REVIVE_JS` (every page) + `pb_alive` in `main.py`. The
server keeps a page for `reconnect_timeout=300`; the socket is what dies. On
visible / `pageshow` / `online` a down socket reconnects at once, an "up" one
must answer `pb_alive` within 1.5 s or is replaced; the retry backoff starts at
150 ms. A manual reconnect writes `next_message_id` into the socket query first,
as NiceGUI's own `reconnect_attempt` does — without it the server replays from a
stale position. Every reload NiceGUI triggers (and a page Android discarded) is
reported to `/api/pb-client-log` and logged as `[revive]`; the connect timeout is
60 s and the replay buffer 5 000 messages. A half-typed chat message survives a
reload (`layout.DRAFT_JS`, per address, cleared on send).

### What needs no model is a button, not a tool

**One "Save…"** (`app_ui/save_chooser.py`, 2026-11-28) in an answer's "…" menu and in the
conversation menu replaces the three save items of two menus: a chooser names the
destinations by purpose — "Remember this" (memory; never for a whole conversation),
"Add to a dossier" (only with Findings on), "File in Paperless" — and opens the dialog each
always had. What is saved comes from where it was opened: the selected text, the answer, or
the whole conversation (the dossier dialog then starts in conversation mode). The findings
dock keeps its own "Save to dossier" button.

**"Save as memory"** (`app_ui/memory_save.py`) writes the selection
(else the plain answer) as a memory through `vault_brain_writer.create_memory`, the path the
`remember_fact` tool takes: the user edits it first, a near-duplicate is shown with "Save
anyway", and a single cited document becomes the fact's source. Its **keywords** are the
memory note's `tags:` property — never Paperless tags, so the field says "Keywords" —
suggested from the user's own memories (words found in the text first, then the most used).
"Save to dossier" offers **AI summary** (the merge round) or **Save verbatim**.

**Word next to every PDF of generated text** (`services/docx_export.py`): the deep research
report, a research note (`/api/research/docx`, linked beside each note's PDF), a finding
(`/api/findings/docx`), and the chat's answer and conversation downloads. It takes the
PDF's own preparation (`plain_citations`), then markdown2 → Word's built-in styles (headings,
lists, tables, quotes, real hyperlinks, inline pictures), so a user can restyle it.

Saving the chat (through "Save…") and starting a deep-research run (2026-11-14), and writing a
letter or an email (2026-11-15) are items in the conversation "…" menu and quick chips
(`_save_conversation`, `_research_from_chat`, `_compose`); downloading a document is the
icon on its row in an answer's source box (`/api/doc-download/{id}`, the user's own access
check). The tools `generate_chat_pdf`, `create_kanban_task`, `download_document`,
`trigger_docx_generation` and `create_email` are gone — each was a tool schema the model read
on every call only to open a dialog. The letter dialog (`app_ui/compose_dialogs.py`)
drafts from the conversation with **one model call without tools**, only when opened; the
fields stay editable and nothing is sent or saved without the user. **The email is a small
conversation of its own** (2026-11-25, `open_email_dialog`): still no tools, the chat it came
from in its system prompt; the model asks back until it knows enough and **decides when the
draft is ready** by answering with an `<email>{to, subject, body}</email>` block
(`email_draft`), which switches the dialog to the editable preview (copy, open in the mail
app). "Ask for changes" goes back; a preview the user edited is sent along with the next
request, so the model revises the user's version.

### The fixed part of every model call

System prompt (`config/chat_prompts.py`) + tool schemas are read on every call, and again
whenever a local model's prompt cache misses (prefill ~3 700 tok/s on the 27B). So:

- **Each rule lives in one place.** How a tool and its parameters work → its description;
  priorities between tools, citation, honesty → the prompt. `tests/test_chat_slim_prompt.py`
  fails on a prompt identifier that is no tool or parameter, and on size creep.
- **Earlier turns are sent as questions and answers only** — their tool results are not
  (context window, prefill). `_CORE` says so and tells the model to read a document again
  when a follow-up needs more than its answer said; without it, the model wondered in every
  follow-up whether the tools behind its own `[^…]` markers had ever run.
- **Nothing in the prompt changes between turns but its tail.** Today's date is the last line
  (`today_line`, so "newest"/"next week" need no `get_current_date` round trip). The archive
  map in the prompt is compact (`briefings.map_markdown(compact=True)`: counts and names — no
  series, no newest documents, which changed with every upload); the Briefing tab keeps the
  full one. The Universal map is warmed when /chat opens (`expert_prompt.warm_map`) so it does
  not appear only from turn 2 on.

### Files uploaded into a chat

`services/chat_attachments.py`, the "+" in the input row. A PDF or picture the user asks about
without filing it.

- **Nothing goes to Paperless, Chroma or the vault.** The text lives in the stored user message
  as a `<pb-attachment>` block after the user's words — the history keeps only role + content,
  the model needs the file on later questions too, and an unchanged message keeps the prompt
  cache valid. The bubble shows a chip (`attachments.split`); titles, the tool history heading
  and exports use `strip_for_title`.
- **The text layer first; vision only for pages without one and for pictures** — the chat's
  own model (its backend's `vision_client()`) with the ingest extraction prompt, never the
  ingestion model: a chat calls the one model it runs.
  Caps: `MAX_BYTES`, `MAX_PAGES`, `MAX_CHARS` (the block says when it was cut).
- **No reference numbers**: the block tells the model to cite the upload in words; `[^…]`
  belongs to Paperless documents only.

**Behind the answer** (the tool history, `app_ui/tool_trace.py`, `TraceView`; the name since 2026-11-26 — it holds prompt, thinking, tools and answer): its own icon in the answer's footer
from the moment the turn starts, beside the "…" menu that joins it when the answer is done.
It holds the turn's lists and redraws while open (`update()` per event), so the user watches
the loop work. Steps on the left, one **round** per model request: "Thinking" (the model's
own time — reading the prompt, thinking, writing its tool calls — with its thinking text),
then the tools it asked for, which run after it; the last round's step is "Final answer",
with the answer — its thinking a step of its own before it. The Prompt section starts folded.
The bubble's old "Thoughts" box and its setting are gone: the thinking lives here. While the loop
works, the top of the bubble shows **live steps** (`_live_steps`): the current step with a
spinner at the bottom, the three before it above, done and fading (the oldest barely), on one line with numbered station
dots — only tool calls are stations, numbered as the turn's calls; "💭 Thinking" (once a round's tools are back)
holds the next number and turns into the tool call it leads to, or into "✍️ Writing the answer", which has none
(`chat.push_live_step` / `live_steps_html`); removed when the answer is done. The round heading carries model + tools. The step list is one scroll box that outlives its refresh (re-created, it jumped to the top on every pick); so is the step on the right, which is redrawn only when what it shows changed (`_detail_sig`) and starts at its top only for another step — a live event elsewhere threw the reader back up. The chosen step is on the right
(a phone shows one at a time, with "All steps"); only its content reaches the browser.
Several tools in one round are parallel tool use: one answer asked for all of them.
`open()` opens before it draws — `update()` draws only an open dialog, so a history closed
mid-turn and reopened showed nothing new. A **Prompt** section comes first (`chat._prompt_parts`):
the system prompt, then each per-user block cut out of it and named (`TurnExpert.kinds`: expert scope, briefing, archive map, skills; personality), this question's context prefix, the
earlier messages exactly as sent, the tool definitions. **One record per answer**
(`tool_trace.keep` / `kept` / `view_for`, keyed user + conversation + message index, the last
`MAX_KEPT` in process memory): the live bubble, a /chat page reopened mid-turn (`_LIVE_TURNS`
entry `trace_rec`) and the stored answer after a reload all show it; a restart forgets it. Every model request (tokens, first token, total time — `ModelCallEvent`) and
tool call (duration, the whole result). Downloads: the history, and the raw
request of the last model call (`TranscriptEvent`: system prompt, tool schemas, messages;
thinking removed). Live only — nothing is stored. The trace's `output` stays capped at
2 000 chars: provenance, web links and skills read it at that length; `output_full` is
for display.

**A manual deadline** (`create_deadline`) is a memory note (dashboard, `get_actions`,
recall) and, with proactive on and the user opted in, also a deadline finding
(`proactive.deadlines.manual`, status `relevant`, key `deadline:manual:<pbrain_id>`) that
carries only the reminders.

### Sign-in (passwordless)

`docs/passwordless-login-plan.md`. Code: `services/auth_store.py` (the user record),
`services/session_auth.py` (the browser's session), `services/auth_flow.py` (sign-in steps),
`auth_passkeys.py`, `auth_codes.py`, `auth_approvals.py`, `auth_settings.py`, `mailer.py`;
pages `app_ui/pages/login.py`, `app_ui/signin_settings.py` (Settings > Sign-in),
`app_ui/signin_requests.py`, routes `app_ui/auth_routes.py`.

- **The Paperless password is not how a user signs in.** Sign-up is pasting the API token;
  Paperless names its user (`paperless.who_is` → `/api/ui_settings/`). Then a passkey, an email
  code, or approving on another device. The token always works again (recovery). Password
  sign-in only while an admin switched it on in /admin (`auth_settings.password_enabled`, off
  by default) — in /admin, not `.env`, by decision: token sign-up always works, so an admin can
  always get in to change it.
- **The token is stored once per user, sealed** (`data/auth/<user>.json`, AES-GCM from
  `STORAGE_SECRET`, username bound in). The browser storage holds a session id and the
  username; the record holds the id only as a hash. **`get_session_token()` keeps its
  signature** — every caller is unchanged. A browser from the password era (sealed token in
  its storage) is converted on its first request, never signed out by the update.
- **Sessions:** "Stay signed in" (off by default, remembered per browser) = 90 days without
  use (the session cookie's `max_age` in `main.py` matches); off = 12 hours and it cannot
  approve other devices.
- **The login card asks nothing up front**: passkey, then "Email me a code" / "Approve on
  another device" (one column, equal buttons) — the username only after one is chosen. The
  API token (and the password, when allowed) sit behind "Can't use any of these?".
- **A passkey is offered after another sign-in only on a remembered device and while the
  user's pref `passkey_offer` is on** ("Don't ask again" turns it off; Settings > Sign-in
  turns it back on). The stored token is
  asked again every 15 min (`_maybe_recheck`); rejected → every session sends the user to
  /login, which asks for the new token.
- **Generations:** a different token bumps `generation`. Old sessions end; passkeys and the
  email address of an older generation sign nobody in until kept in the review (the session
  pasting the new token keeps itself and the passkey it used). Default of the review: remove.
- **Passkeys** are verified by `webauthn` (Duo Labs) — never hand-rolled checks. RP id and
  origin come from the request (Host, forwarded scheme); discoverable credentials; the user
  handle is random, never the username. A challenge is per browser, single use, 120 s.
  Browsers refuse an IP address as RP id, so `__pbPasskey.supported()` needs a host name.
- **Email codes:** hashed, single use, 5 min, 5 tries; only to an address confirmed with a
  code; `request_code` answers the same for any username. SMTP is `services/mailer.py`,
  shared with proactive email, read from the same `SMTP_*` keys whether proactive is on or not.
- **Approve on another device:** in memory, 2 min, number matching (three numbers, one right;
  a wrong pick denies). Only *trusted* (remembered) sessions are asked; a request for nobody
  looks the same. Push via the worker's `push_event` where proactive push is set up.
- End-to-end check with a virtual authenticator: `tests/e2e/signin_server.py` +
  `tests/e2e/signin_e2e.mjs` (needs a browser; not run by pytest).

### Credential store

IMAP and CalDAV credentials per user stored via `services/credential_store.py`, encrypted with the user's session token. Chat tools load them at call time.

### AI document titles

`pipelines/title_rename.py` + `app_ui/title_rename_settings.py` (Settings > Documents).

- **Paperless has no writable file name** — `original_file_name` / `archived_file_name` are
  read-only. PaperlessBrain sets the **title** from the user's template; Paperless re-derives
  the stored file name on every save, so with `PAPERLESS_FILENAME_FORMAT={{ title }}` (in
  Paperless' `docker-compose.env`) the title change *is* the rename.
- **The model fills only `{description}`** (and `{doc_type}` when Paperless has none). Date and
  correspondent come from Paperless metadata, never from the model.
- **The automatic step renames only documents a sync ingested.** Each is queued the moment it
  is ingested (`title_rename.enqueue`, section `queued` of the record) and leaves the queue once
  renamed or no longer renameable — so a sync stopped before its rename step leaves its documents
  to the next sync. The rest of the archive is renamed solely through the Settings backfill,
  which always starts with a dry run.
- **A document is renamed once** (by the template; a field rule's own rename is the
  exception, see *Custom fields and field rules*). The record (`data/title_renames.json`: old title, new title,
  cached model answer) lives outside the sidecar folder — re-ingest rewrites sidecars, and other
  scanners read every `.json` there. A renamed document is never touched again, so a later hand
  edit stays.

### Pictures in chat

Plan and calibration: `docs/image-retrieval-plan.md`. Code: `services/page_images.py` (boxes,
rendering), `services/doc_image_service.py` (access gate + cache), `app_ui/doc_image_routes.py`,
`app_ui/chat_images.py`, tool `show_document_image` in `services/chat_service.py`.

- **Boxes come from code where possible, from the model otherwise, and are always validated in
  code.** A model box is a claim, not a fact (`validate_box`). A PDF image object only ever
  *refines* a picture the model reported — never adds one: the PDF cannot tell a photo from a
  letterhead logo (seen on the live archive). Touching image objects are merged first; producers
  store one picture as several strips.
- **Coordinates are stored resolution-free** — `bbox` = `[x, y, w, h]` in page fractions,
  top-left origin. The model answers on a 0–1000 grid (calibrated with Qwen3.8; a coordinate above
  1000 means pixels and is converted with the render size, never guessed without it).
- **Stamps and seals are pictures; signatures are not** (0.5 made all three pictures; 0.7 took
  signatures out again — a scribble's description was noise in every letter's index). 0.7
  re-ingests nothing (`_SCOPED_CHANGES` step `_never`); an older sidecar's signature pictures
  stay in the sidecar and are kept out of the embedding by `page_images.is_signature`. Logos,
  letterheads, QR codes and initials are not pictures — every letter has a logo, every
  contract page initials. The letterhead's
  *text* (address, phone, IBAN, opening hours) stays in `page_text`: Qwen3.8 read "skip
  letterheads" as dropping it, until 0.6 said otherwise.
- **Picture descriptions live in `pages[i]["images"]`, never inline in `page_text`.** The old
  `[Image description: …]` marker was translated by the model and is unparseable. Descriptions
  reach the embedding as `[Image n: …]` lines appended in ingest only — `page_text` / `full_text`
  are pushed back into Paperless by the text write-back.
- **A picture is tied to its document after all pages are read** (`services/picture_context.py`):
  one text-only call per document with pictures gives each a `context` ("test piece 5 at
  120 bar, failed after 624 800 cycles"), embedded and shown after the description, which stays
  as read. **Every number in a context must be in the document's text or the description**
  (`numbers_supported`), else it is dropped — a picture's text is citation evidence. New ingests
  only; never fatal.
- **Charts, diagrams and drawings get a close look before that** (`picture_context.refine_details`,
  `PROMPT_VERSION` 0.8: the page pass names each picture's `kind`): the stored box is cut out of
  the PDF at high resolution and described again — with its own page's text and the document's
  summary **with every number masked** (`masked_summary`; a page that is only a chart says nothing
  on its own), never the rest of the document's text, so a value in the description was read off
  the picture and is not an echo of page 1. The crop takes a margin around the box (`page_images.crop_box`, `DETAIL_MARGIN`) so axis titles and dimensions printed outside the plot come along — the display crop and `analyze_picture` too; the stored `bbox` stays the picture's own (citations mark it). Plain text, no Markdown (`picture_context.plain`); the page's glossary terms are reading help. A picture that keeps its first description logs why (`[picture-detail]`). The document dialog says a description is a close look and keeps the first one folded. The first description stays as `page_description`. A sentence of the close look made mostly of its page's printed words (the footer, copied) is dropped (`drop_page_echo`). **Photos of at least `PHOTO_MIN_AREA` of the page get one too** (`wants_close_look`, 2026-12-09): a test piece's marking ("5/120" read as "51420" at page resolution) and where its crack runs are a few pixels on the page. Stamps and small photos keep theirs.
  0.8 re-ingests nothing; a large picture the page pass gave no kind is judged like a photo (the model leaves it out now and then).
- **How a document is read is the admin's ingestion profile** (`services/ingest_profiles.py`, admin
  area "Ingestion profile", global settings, never per user). Shipped, read-only: **"Hybrid"**
  (`mode: hybrid`, see *Hybrid ingestion*) and **"Vision only"** (every page through the vision
  model, no close look); the admin's own are copies with their thresholds. The old "Default" maps
  to Vision only, an active "Thorough" became the admin's copy `thorough` (`_migrate`). The sidecar
  records the profile it was read with (`ingest_profile`). A profile is not part of
  `PROMPT_VERSION`: switching it re-ingests nothing.
- **Ingestion is the dashboard's "Document reading" card** (`app_ui/ingest_control.py`, run
  `pipelines/ingest_job.py`; "reading" is the UI's word for ingestion, 2026-12-18), not an
  unlabelled sync icon: "Read new documents (n)" (only while there are), "Update outdated (m)"
  (granted, only while there are) and **"Overview", always there** — the dialog opens any time,
  with a one-line state (read / new / outdated / hybrid / vision only / rescan recommended).
  Tabs New (all ticked) / Outdated (none ticked) / **Read** (every document already read: how —
  version, Hybrid with pages by vision or Vision only, profile, outdated, rescan — and when, the
  sidecar's date; tickable with the grant, so **any** read document can be read again, not only
  outdated ones), a filter over title, correspondent and that line ("All shown" ticks what it
  lets through; hidden rows keep their tick), thumbnails
  (`/api/doc-thumb/{id}`, Paperless' own, access-checked), sortable columns, a profile per
  document (bulk "Apply" or per row, preset = the active one), and the time it will take,
  learned from earlier runs (`services/ingest_stats.py`: seconds per page per profile, else per
  mode, else a default — said as "roughly" until learned). **A run reads only documents its user
  can see** (catalogue as them, `readable_ids` again at start); documents deleted in Paperless
  are removed for everyone. After the run: deadline review, text push, renames, field rules,
  index, a push — what the old sync did. One run at a time in the app (`sync_state`), its log
  the starter's; a restart forgets it. Nothing re-ingests outdated documents on its own any more.
- **A run has two queues: reading and embedding** (`ingest_job._run`, 2026-12-18): reading
  (Docling + the model, on the model host when configured) goes on with the next document while
  this server embeds and stores the last one (`ingest_document(defer_store=True)` returns the
  storing step as `store`; nothing of the document is in the index or on disk before it runs).
  At most `EMBED_QUEUE_MAX` read documents wait. A stop ends the reading; what is read is still
  embedded. Every other caller of `ingest_document` stores inline, as before.
- **The run is drawn, not only logged** (`app_ui/ingest_run_view.py`, the card's "Reading run"
  button): the two lanes now (reading on the model host with its step and tok/s, the queue,
  embedding on this server), an activity chart of the last 5 minutes (Docling / model requests in
  flight / embedding, one sample a second, `ingest_job._sampler`), and every document on one time
  axis (its Docling / LLM / embedding phases, the wait, times, chunks, pages by path); the raw log
  folds below. Each lane says how far it is (`services/ingest_progress.py`: the steps report Docling's
  pages, the number check's and vision's pages, the reading's parts, the embedded chunks into the
  run's per-task reporter; outside a run nothing listens). docling-serve gets `REMOTE_RUN_MAX`
  pages per request, so its progress moves. The three kinds of work have a colour each (asked for,
  always named beside it, embedding hatched); the LLM and embedding lanes carry the model's name.
  While a run works the card shows the last 2 minutes small. Every vision client's request is
  tracked (`inference_activity.track`) — the OpenAI-compatible and Anthropic ones were not, so the
  LLM lane and the dashboard showed nothing while they read. The thumbnails in every tab of the reading dialog are Paperless'
  own (`/api/doc-thumb`) and open the card hover preview.
- **Reading again (Outdated / Read tabs) is an admin's, or a user's the admin granted it to** (`pipelines/reingest.py`
  `granted`: admins always; others per grant for 1/3/7 days or until revoked, names only — the
  admin never sees the documents; `app_ui/reingest_settings.grants_section`). New documents need
  no grant. Settings has no re-ingest section any more.
- **Greek symbols are not script drift** (`services/script_drift.drifted`, every check of a
  model answer for another script): Cyrillic, CJK, kana and Hangul count from the first character,
  Greek only as a word of three letters. The old check flagged any Greek character and dropped
  every close look, picture context and summary that wrote "Δp" or "β" (VS 2026/199 lost half).
- **Ingestion sends the model entry's sampling** (`build_vision_client` → `sampling.overrides`,
  as chat and benchmark); the page pass leaves the penalties out. The Ollama fallback client
  turns thinking off on `/v1` with `reasoning_effort: "none"`. **The condensed summary invents
  no number** (`numbers_supported` against the page summaries, retried once, else ""), and a
  chunk header without it takes the page summaries' first sentence.
- **A born-digital page keeps its own spelling of Greek and decimals** (`services/text_layer.py`):
  a Symbol font without ToUnicode yields "Dp" for Δp (`symbol_to_greek`, also for the citation
  word boxes), and a model's "31.0" for the page's "31,0" is put back (`correct`, only when the
  page prints the number the other way and never this way).
- **A page's tables are in its text, enforced in code** (`services/table_text.py`): a model
  sometimes writes a table only as structure, and its values were then in no chunk, citation
  or fact check. Ingest appends a table whose rows are not in the page text as "label: value"
  lines (`with_tables`); presence is judged row by row on distinctive values only (≥ 4 digits
  or ≥ 4 letters — "100" and "Ausfall" are on every test report).
- **A born-digital page shows no word its PDF text lacks** — when its raster pictures cover
  under `RASTER_MAX_SHARE` (logos only), a page_text paragraph whose words the layer mostly
  lacks is the model's own prose (a chart described in page_text) and is dropped
  (`text_layer.drop_unsupported`); the picture descriptions keep that content.
- **A born-digital page's own text is the vision model's spelling reference**
  (`services/text_layer.py`): in the prompt (order and superscripts still from the image — the
  layer's are wrong), and after the answer a code correction (`text_layer.correct`): a word the
  layer lacks becomes the one layer word ≤ 2 edits away with the same ending and first letter;
  a word mixing Latin and Cyrillic is repaired from the layer, else transliterated. Scans are
  left out — Paperless' archive PDF of a scan carries Tesseract's layer, no better than the
  model. Like the reading hint, not part of `PROMPT_VERSION`.
- **Every image request checks the user's own Paperless access** — sidecars and the render cache
  have no access control. No access and no such document both answer 404.
- **`analyze_picture` looks at one listed picture, nothing else** (always on, unlike
  `view_document_page`): document, page and the picture's `[i]` from the sidecar — code crops the
  stored box through `doc_image_service.get_image` (expert scope checked first) and sends the
  crop, its description and context, and the question to **the model running the turn** (`chat_service._current_backend`, set by `run_turn`) — never the ingestion model, which is for ingestion only; the same holds for `view_document_page`. A chat calls the one model it runs. No box, no
  analysis. Forbidden for Werkbank agents.
- **The vision tools read, the chat model computes.** `vision._READ_RULE` (both prompts): values as
  printed with where they stand, totals beside their parts, never a sum of its own; the result gets a
  code note (`chat_service._vision_arithmetic_note`) to compute with `calculate` and check parts
  against printed totals. Asked for a sum, the model added the chain it saw and missed one printed
  sideways. `analyze_picture` sends its crop at `ANALYZE_LONG_SIDE` (2000 px): sideways text was read
  at 1200 px one time in three.
- **`show_document_image` is display-only.** The model never receives the pixels from it; that is
  what `view_document_page` (visual analysis) is for. It is in the always-on `documents` group and
  in `forbidden_tools` for Werkbank agents.
- **Pictures in an answer are Markdown in the stored message** (`chat_images.with_images`), so
  they survive a reload; the PDF export inlines them as data URIs after the same access check.
  **Shown as a preview, not the page** (`chat_images.rich_captions`, render time, older answers
  too): at most 340 × 260 px, its caption one line with an expand control (the whole description
  and context from `/api/doc-image-info`, same access check), the place ("#12, page 3") a
  `data-cite` link that opens the page in the Source pane with the picture marked. A tap on the
  picture opens the picture box (`_IMGBOX_JS`: zoom buttons, Ctrl/⌘+wheel, double click, drag,
  the description below, a download button) — never a new tab.
- **Re-ingest goes through `PROMPT_VERSION`**, not a second versioning mechanism.
  `sidecar_service.is_outdated` decides; `_SCOPED_CHANGES` maps version steps that concern only
  some documents to a test (0.2 → 0.3: pictures), and a sidecar the test does not match is current.
  Add a step there only if nothing else in the prompt changed — otherwise documents silently keep
  an outdated extraction. `outdated_ids()` orders documents with pictures first, then newest.

### Hybrid ingestion

`docs/hybrid-ingestion-plan.md`. Code: `pipelines/hybrid_read.py` (pre-check, routing, the
page reading), `services/docling_reader.py`, `services/number_check.py`,
`services/scan_quality.py`, `pipelines/doc_reading.py` (the one call per document).

- **Docling is core, not an extra.** With `DOCLING_URL` (docling-serve, `.env`: it is a server's
  address) every page goes there; without, it runs in the app on the server's CPU, one run at a
  time, at most `LOCAL_RUN_MAX` pages and holding `pdfium_lock` (pdfium is not thread-safe). The
  GPU host's docling-serve sits behind the wake-on-request proxy on a port of its own
  (wol-llm-proxy `listen_port`), so a request wakes the host like an inference request.
- **Per page, cheapest reading that is good enough**, decided in code from measures, never by a
  model: a pre-check (text layer? raster cover?) → born-digital pages from their text layer
  (`docling`; lines Docling dropped come back from the layer, `restore_lost_lines`), scans by
  RapidOCR (`docling_ocr`). A page goes to the vision model (`vision`) on a low scan score, a
  blurred scan, low OCR/parse/layout scores, too little text, or a failed Docling run — never
  lost. Thresholds are the profile's.
- **A form's labels and values stay on one line** (`docling_reader.join_field_rows`, run by
  `page_markdown`, `HYBRID_VERSION` 2): Docling reads a block of fields as two columns — every
  label, then every value — so "Kennz.: KA-ZY 244" lost its pairing. Inside a `key_value_area` /
  `form_area` group the items are sorted into rows by their vertical centre and joined left to
  right.
- **OCR's numbers are checked by the vision model** (`number_check`, thinking off, one call per
  page): every OCR line with a number is cut out at 300 dpi and read again; a number group the
  reading writes otherwise replaces OCR's (`merge`: only digit-bearing tokens, never words,
  not when the reading has "?" or differs only in spacing). When more than `check_max_rate` of
  at least `check_min_items` rows changed (handwriting), the whole page goes to vision. The
  page's `number_check` record keeps what differed (`taken`: groups taken over, `kept`: rows
  where OCR's text stayed), not only the counts. Measured
  on 36 numbers: OCR 14, OCR + check 26, vision 27, this hybrid 31.
- **OCR that lost words or tables is caught in code** (`HYBRID_VERSION` 3, #731): a paragraph
  with a gap of three spaces or more (`line_check.garbled` — RapidOCR on tight typewriter lines
  wrote "Abn   tr r r (Rte" for two whole lines, at page confidence 0.99) is cut out and read
  again by the vision model (`line_check.check_page`, the number check's strips; the reading
  replaces OCR's only when it keeps OCR's sound words, `accept`); more than `MAX_ITEMS` such
  paragraphs, or a table Docling read as blocks (`docling_reader.collapsed_tables`: a cell with
  three numbers, or two cells with two — no value kept its label), send the page to vision.
  The page record keeps `line_check` (items, replaced, examples).
- **The scan score is stored per page** (`scan_quality`: resolution, sharpness, contrast,
  lighting, straightness, OCR) and per document (`scan_score`, the worst page). The document
  dialog shows it with the weak parts; below `RESCAN_BELOW` it says "rescan recommended", and
  the browser's PaperlessBrain facet offers "Rescan recommended" (`index.json` `scan_scores`).
- **Actions are one per obligation** (`services/action_dedupe.py`): the page pass and the document
  reading word one payment twice; on one day, the same amount (compared by value, "1189.00 EUR" =
  "1.189,00 €", years excluded) is one obligation whatever the words, and an action naming several
  amounts ("297,00 € Einkommensteuer und 20,00 € Soli") stands for the single ones it covers. An
  action due before the document's own date is dropped at ingest (`before_document`): a misread
  table cell, not something the letter asks.
- **A scan page read by vision is corrected against OCR's spelling** (`spelling_ref` of
  `analyze_document`, after the answer only, never in the prompt): words OCR read alike at least
  twice in the document, through `text_layer.correct` — one OCR slip cannot "correct" the model.
- **One text-only call per document, thinking on** (`doc_reading.read`, `DOCUMENT_READING_PROMPT`,
  its own `DOCUMENT_PROMPT_VERSION`): page summaries for pages the vision model did not read,
  summary, actions (ISO deadlines only), cross-references (only values the text holds), type.
  The summary passes `numbers_supported`, as everywhere.
- **Docling's pictures** (`page_pictures`): its classifier names the kind; logos, icons,
  signatures and codes are dropped, the rest from `figure_min_pct` of the page get a close look
  at their crop (`describe_pictures`), else their caption.
- **Outdated, for a hybrid sidecar** (`extractor: hybrid`): its `hybrid_version` or
  `document_prompt_version` is older than the code's; a `PROMPT_VERSION` step only when one of
  its pages was read by the vision model.
- **A document card's hover preview** (`app_ui/card_preview.py`, pointer devices only): the
  small page renders of the Source pane, loaded as they scroll into view — a popover over the
  card as in Paperless (title, then a `HEIGHT` px window scrolling the pages at full width), never
  the window's height.

### Glossary

`services/glossary.py`, dialog `app_ui/glossary_dialog.py`, entry at the top of the dashboard.
The dialog is a child of the page (`ui.context.client.content`): opened from the banner, which
is redrawn after every accept or reject, it closed itself.

- **One file per user is the glossary**: `<memory folder>/Glossary.md`, one term per line
  (`- **DWP**: Druckwechselprüfung (#956)`); code reads only lines in that pattern and changes
  one entry at a time (`set_term` / `remove_term`, through `save_note`). **An entry may carry
  the user's explanation** — the indented line below it. It goes to the chat model with the
  term (`lines_for(explain=True)`, cut at `EXPLAIN_CHARS`), never to ingestion: in a summary
  it would read as the document's words. Only the user writes it; no model drafts one. **Never indexed**
  (`is_glossary_path` in `vault/sync._embed_file`): two hundred terms in one memory embedding
  match nothing — it is looked up by exact match (abbreviations as written, other terms in any case).
- **Its use is the model meeting a term in a document**, not the user typing one: the chat
  loop appends `Glossary (…not the document's words…)` lines to document tools' results
  (`chat_service._with_glossary`, `_GLOSSARY_TOOLS`) — in the loop only, never in
  `execute_tool`, whose text the Werkbank keeps as raw output for quote grounding; not in a
  benchmark run. Ingestion gives a born-digital page the terms its text layer holds as reading
  help (`GLOSSARY_HINT`, page_text stays verbatim; not part of `PROMPT_VERSION`) and writes the
  summary knowing the document's terms — the summary is in every chunk header, so
  "Druckwechselprüfung" finds a report that only says "DWP".
- **Suggestions are code, never a model** (`scan`, run by the dashboard after it loads, over the
  sidecars of every document the user can open; skipped while no sidecar changed): terms a
  document defines ("Maximum-Likelihood (MLH)", Schwartz–Hearst `definitions`) and capital
  abbreviations (letters only) recurring in `UNKNOWN_MIN_DOCS` documents without one — for the
  user to fill in. A word that also occurs in ordinary case is a heading, not an abbreviation.
  Stored in `data/glossary/<user>.json`, never in the file: only the user's "Add" writes a
  line, "Reject" is kept for good. At most `MAX_SUGGESTIONS` are kept; a capped list is
  scanned again once half of it is done (`capped`). A capital word glued to another by a dot
  or slash is a card payment's shop or place name, never a suggestion (`_glued`).
- **Sharing is off by default** (`common: true` in the file's frontmatter). Shared terms join
  other users' lookups at use time, never copied, without their sources; a user's own term
  wins. Ingestion uses the document owner's glossary plus the shared ones.

### Reading hints on re-ingest

`services/ingest_hints.py`, field in the re-ingest dialog (`app_ui/document_dialog.py`).

- **The hint lives in `data/ingest_hints.json`, not in the sidecar.** Every re-ingest deletes the
  sidecar first; a correction kept there would be gone after the next `PROMPT_VERSION` re-ingest
  and the misreading would come back unnoticed.
- **`ingest_document(hint=None)` reads the stored hint**, so the sync path needs no change.
  Pass `hint=` only where the user just typed one.
- **`USER_READING_HINT` is appended only for documents that have a hint** — it is not part of
  `PROMPT_VERSION`, and changing its wording does not make the archive outdated.

### Citations in chat answers

`services/citations.py`, rendering in `app_ui/pages/chat.py` (`_inject_doc_links`, "Source" tab).

- **The model names the page, never the passage.** Tool results print a reference next to
  document content (`[^241-p3]`, `[^241]`, `services.citations.cite_ref`); the model copies it.
  Asking it to quote would be one more thing to get wrong.
- **The passage is found in code**, from the claim (the sentence before the marker, read from the
  rendered bubble in the browser) and the search's own matched chunks: `best_passage` picks the
  1–3 segments covering most of the claim's words, numbers counting triple. No overlap → no
  highlight. A wrong highlight is a confident false statement; a missing one is not.
- **Boxes come from the PDF's own text layer** (`pdf_words` / `align_words`), the same cached file
  the page render uses, behind the same access check (`doc_image_service.fetch_source`). OCR text
  and vision text differ, so the match is a best window, not a search — and a scan without a
  text layer just shows the page. A rotated page (/Rotate) is shown turned: its words
  are turned the same way (`citations._turn`), and pdfium's page size already includes
  the rotation — turning it again made a landscape page portrait and put every mark
  beside its target. A marked picture is framed (`.pb-src-hl.is-pic`), not washed
  over. A filled-in form stores its values at the end of the text
  stream, far from their labels; for a short passage no window holds both, so `_anchor_boxes`
  marks the passage's tokens that occur exactly once on the page (a number, or two long words).
- **Every citation has its own number, 1 … n in reading order** (`number_citations`, since
  2026-11-25). One number per page put the same "1" behind five sentences, and a reader
  could not tell which one a tap showed. The source box groups by page instead
  (`group_sources`: one chip "1, 4, 7 · p. 3"). A tap marks the tapped sentence's passage
  and, fainter, the passages of every other sentence citing the same page
  (`locate(other_claims=…)`, gathered by `data-cite`, `.pb-src-hl.is-other`), so the page
  shows everything taken from it.
  A citation without a page (`[^361]`) gets its one page from all sentences citing the
  document together (`document_page`); picked per tapped sentence, they went to pages 2, 1, 5 and 5.
- **Titles in the source box come from Paperless as the user** (`_resolve_cite_titles`), never
  from the sidecar: a made-up `[^id]` must not reveal the title of a document they cannot see.
- **A picture is a passage too.** On an X-ray page the text is a header and "Seite 5 von 5";
  what the answer says comes from the picture's description, so when a description covers the
  claim better than any text window, the picture's `bbox` is marked (`best_pictures`) — all
  pictures close to the best, since "four radiographs" is four. Page numbers ("Seite 5 von 5",
  a claim headed "Seite 5:") are dropped before scoring: the 5 alone, counting triple, marked
  the footer.
- **A tool prints the page next to a fact wherever code can find it.** `get_document_details`
  tags each summary sentence, action and cross-reference with `page_for` (one page clearly
  best, else the bare `[^id]`). The model copies what it is shown; given only `[^361]` it cites
  the whole document, and that number opens no particular place.
- **Weak evidence is no evidence.** Only a distinctive number (an amount, an id) counts triple;
  a year or a one/two-digit number counts once, and a code like "4F60" is one token — the lone
  "4" of a barcode matched "um 4 %", "2018" in a footer outscored the tax-id line. A passage
  must cover half the claim's weight (at most `MIN_SUPPORT`). Ids match grouped or not, an
  amount's euros match a form's separate euro field.
- **A table amount marks its row.** A table's text layer holds the label column first, the
  values after; when an amount of the passage is not in the aligned window, the line through
  that amount is marked (`_row_boxes`), not a sentence below repeating the label.
- **A marker on the wrong page is re-pointed before the answer is stored**
  (`repair_pages`): no support on the cited page, clear support on another page of the same
  document → the marker names that page and gets its own number. A supported marker is never
  touched; `claim_before` applies the browser's claim rule.
- **Hard facts get a green check when code finds them in a cited source**
  (`services/fact_check.py`, 2026-11-28 — no model). Amounts, full dates and ids
  (IBAN, invoice/file numbers) in an answer are looked up on the pages of the documents it
  cites — the sentence's own citation first, then its line (a table row), then every cited
  document; a document named by number (`#251`, `[#251](#251)`) counts as cited, since a table
  lists one invoice per row that way, without a marker — forgiving spaces, separators, case, OCR's O/0 and l/1, number formats (compared
  by value; "1.240" by both readings) and date formats; never a piece of a longer number or
  id. Checked at render time against sidecar text, and **only documents a tool returned to
  this user in this conversation** (`turn_meta` `docs` + `read`, `dossier_merge.returned_ids`):
  a mark must reveal nothing about a document they cannot open. The mark sits behind the
  fact's unit ("4.693 mm✓", `fact_check.mark_at`); a touch screen shows its tooltip for a
  moment on the tap (`.pb-fact-tip`). A tap opens the page with the fact boxed on the PDF's
  text layer (`citations.locate_fact`, same access check) — the text layer is another reading
  than the one checked, so `word_spans` looks in widening circles (strict; something glued on;
  one character off in a long id; the parts apart, as in two table cells). No mark is not an
  accusation; nothing marks a fact as unverified. A fact inside a formula (`$…$`, `$$…$$`)
  gets no mark (`fact_check._MATH_RE`): the mark's HTML landed in the LaTeX and the
  formula showed as raw `<span …>`.
- **Pictures from web pages** (`services/web_images.py`, tool `web_page_images`, group `web`):
  code lists a page's pictures (crawl4ai's rendered HTML when installed, else plain HTML;
  og:image, `<img>`/srcset/lazy `data-src`, figcaption; no icons, pixels, SVG). The model shows
  one as `![…](url)` with a listed URL; before the answer is stored `link_images` points it at
  `/api/web-image` (signed for the user, server-side fetch, public addresses only — every
  redirect checked again —, image types only, `MAX_BYTES`), and any other external picture
  becomes its description: a made-up URL is never loaded. Forbidden for Werkbank agents.
- **A web source is a link, resolved from the tool log** (`services/web_citations.py`). A
  model verifying on the web writes `[^Cleveland Clinic]`; before the answer is stored, each
  such marker becomes `([Cleveland Clinic](url))` — matched by site or title against pages a
  web tool *returned this turn* (a failed fetch is none). A model-made URL is never linked; an
  unmatched name stays plain `(name)`, also the render fallback for older answers. Links in
  an answer open in a new tab.
- **Markers become placeholders before `#id` linking**, or `[^#241-p3]` turns into a document
  link mid-marker.
- **A footnote the model defines with a web address is a web source**
  (`web_citations._web_footnotes`): `[^1]` with `[^1]: [Title](url)` was read as
  document #1. Its markers become inline links, the definitions go; at store
  time only a page a tool returned keeps its link. `[Title](#356)` is a
  document link (`chat._MD_DOC_LINK_RE`), not an anchor in the chat page.
- **The model cites web pages with `[^Site name]` after each sentence** (prompt
  block `web` in `config/chat_prompts.py`) — it used to be told to write
  Markdown links, so it wrote a "Quellen" list and no numbers. A trailing
  source list it writes anyway goes into the source box, numbered
  (`web_citations.split_source_list`, render time).
- **A web source is a reference number like a document's** (`chat._WEB_CITE_RUN_RE`,
  at render — older answers too): the stored `([Name](url))` becomes a number
  after the documents' numbers that opens the page in a new tab, and the
  source box lists name and site as links. A screenshot of the page with the
  passage marked was built and reverted (2026-11-07): consent walls
  (Sourcepoint, contentpass, …) covered nearly every news page, and
  clicking "accept" for the user is not ours to do.
- **Source pages are pictures with a text layer** (`/api/doc-words`, same access
  check; `page_viewer` lays the PDF's words over the picture as transparent
  HTML spans, each stretched to the next word), so text can be selected and
  copied. Not SVG text: Chrome painted selected SVG text white over the page. A click
  that ends a selection does not open the viewer. A scan without a text layer
  has none.
- **Pages load only near the screen** (`page_viewer`: `data-pb-src` + one
  IntersectionObserver, for pictures and text layers alike). The Source pane shows a small
  render (`?s=1`, `SMALL_LONG_SIDE`); the viewer swaps in the full one per page as it comes
  into view. A 60-page contract used to request every page and every text layer at once,
  and the viewer then forced all pages to load — it never finished. Paperless' "yes" to the
  access check is kept `ACCESS_TTL_S` (60 s) per token and document; a "no" never is.
- **Emails and calendar entries are sources too** (`services/personal_refs.py`, 2026-12-01).
  `search_emails` / `search_calendar` print a stable reference per item — `[^mail-xxxxxx]` from
  its Message-ID, `[^cal-xxxxxx]` from its iCal UID + start — and the model copies it like a
  document's. Numbered after the documents (each citation its own number), web pages after
  them; a Source row per item. **Only an item a tool returned may be cited** (`resolve` at store
  time: this turn's trace or the conversation's earlier records; anything else is removed).
  The turn keeps **where to find it again** (folder + Message-ID, UID + start) and its heading —
  **never its text**: a tap fetches it live with the user's own credentials
  (`imap_service.fetch_email`, `caldav_service.fetch_event`) and shows it as plain text, never
  its HTML (no remote images, no scripts), the passage marked by `best_passage`. Hard facts are
  checked at store time against the text the tool showed (`verify_facts`, memory only) and
  stored as positions (`personal_facts`). `web_citations` must leave these markers alone.
- **A finding's evidence carries reference numbers** (`findings.cite_evidence`,
  page by `page_for` at render time — no rescan): a tap opens the dock chat's
  own source viewer over the chat (`chat-src-overlay`, "Back to the chat"),
  which is also where the dock's own reference numbers open.

### Formulas

- **`PROMPT_VERSION` 0.4 asks for LaTeX**, and is a *scoped* step: `sidecar_service._SCOPED_CHANGES`
  re-ingests only sidecars whose text shows mathematics (`_mentions_math`). Steps are walked from
  the sidecar's version, so 0.2 → 0.4 checks pictures and formulas.
- **Formulas render as MathML on every screen** (`app_ui/markdown_extras.py`): every
  `ui.markdown` that shows model or document text takes `MD_EXTRAS` (with `latex`), and the
  document dialog's page text goes through `math_in_html` — inline `$…$` only when it holds
  something only a formula has, so "$5 and $10" stays money. PDF and Word exports do not
  render formulas (WeasyPrint draws no MathML).
- **`vision.repair_latex_escapes` runs on every page answer.** `\frac`, `\times`, `\beta` are
  valid JSON escapes (form feed, tab, backspace) — a model that forgets to double the backslash
  loses the command without any parse error.

### Sleeping GPU host, GPU yield

**paperless-brain has no power management.** No Wake-on-LAN, no idle shutdown, no power buttons (removed — a wake-on-request proxy in front of the GPU host does that; contract in docs/operations.md, "Sleeping GPU host"). Do not add any back. Leftover settings only log a warning once (`config/deprecations.py`).

`services/model_host.py` is all the app knows of that proxy: `proxy_status(url)` (`GET /proxy/status` → `{"host": "asleep|waking|up|shutting_down"}`, None for a plain server), `headers()` for local inference (`X-Idle-Profile: background` in the worker process, `X-No-Wake: 1` inside `no_wake()`), and `READ_TIMEOUT_S` (330 s: a held request waits for boot + model load — every local-inference read timeout must cover it). Requests to a local model host merge `model_host.headers()` into their own (llm_lane, vision, embeddings, chat stream).

The proactive gate (`proactive/gate.py`) decides by `/proxy/status`: with `may_wake` (inside a sweep window or a fresh user request) `asleep`/`waking` count as ready — the job's request wakes the host; otherwise only `up`. The worker runs a job outside a window inside `model_host.no_wake()`, so a host that fell asleep meanwhile is not woken. Without a proxy the gate probes the endpoint. The chat shows "The model host is starting…" (right away when the proxy says asleep/waking, after ~5 s without output from a plain server, never when the proxy says up) until the model's first output — thinking, text or a tool call, never the round's start, which comes before the request is sent; "Thinking" shows only once the model thinks; a Werkbank run checks its endpoint first (`pipeline.ensure_host`: a proxy counts as there, a plain server must answer).

`services/gpu_yield.py` is *not* power logic: the app stamps its inference requests (`touch()`, only in the app process) into `data/activity_state.json`; the worker starts no LLM job while `app_busy()` (within `APP_YIELD_S`). `chat_touch`/`chat_busy` are process-local (Werkbank runs, embedding syncs wait for a chatting user). The worker calls `set_role("worker")` at start.

**"Pause background work"** (dashboard, under the model host's compute lines, `app_ui/background_pause.py`; only with proactive on): any user pauses the worker's model jobs for 1 h, 3 h or until 07:00 (`gpu_yield.pause` / `paused`, same file). One model host, so one user's pause is everyone's; every dashboard shows who and "Resume now". While it holds the worker claims no LLM job, local or cloud; jobs without a model (reminders, polls) still run, the job already running finishes, and a pause past its end is simply over. It does not stop a sync, a chat or a Werkbank run the app is doing.

### Compute status

`services/inference_activity.py`, shown by `app_ui/inference_status.py` on the dashboard.
The dashboard never waits for its slowest service: the last answers (`dashboard._STATUS_CACHE`)
are painted at once and each row again as its own probe answers; the deadline access check
asks Paperless for ids only (`PaperlessClient.readable_ids`, never a cache — deadline text is
document content).
Ollama's `/api/ps` says what is loaded, never whether it generates — so every model
request of the app *and* the worker is bracketed with `inference_activity.track(base_url,
model)` (shared file `data/inference_activity.json`, `flock`, written at start and end
only). A new call path to a model goes through `track` too, or the dashboard calls the
host idle while it works. Tracking never fails a request.

**The row is "Local inference", not "Ollama"** (2026-12-16), and the app knows no engine or proxy
by name: any OpenAI-compatible endpoint. Up or not is the standard `/v1/models` (plus the
sleeping-host contract's asleep / waking, `model_host`). **What is in memory comes from that
same list**: a server that marks each model `"status": {"value": "loaded"}` (`"asleep"` when its
engine freed the VRAM) — llama.cpp's router, or a proxy in front of several engines that follows
it (wol-llm-proxy does, Basalt included) — else Ollama's `/api/ps`
(`inference_activity.loaded_models`). Never a proxy-specific field. Tokens/s is the app's own
timing of its requests (`track`), whatever answers.
**Every tracked request leaves a history line** (`data/inference_history.jsonl`,
`inference_activity.history`, 14 days, pruned under the same lock): start, duration, model,
purpose, user (`inference_activity.user`, else the chat turn's owner), tokens, ok. The
timeline button on that row opens `app_ui/inference_timeline.py` — a 24-hour track per day,
the five busiest models in validated colours (by name, so a colour stays), the rest grey, and
the same numbers as tables (by model / use; by user and the users in tooltips for an admin
only — `for_viewer` drops the field before anything is drawn).

A loaded model partly outside VRAM (`inference_activity.cpu_share`, from
`/api/ps` `size` vs `size_vram`) is what makes a fast model crawl: the dashboard
shows the share, the chat yields `OffloadEvent` once per turn, and every local
request logs `[chat-timing]` (prompt size, first token, tokens/s). **A chat turn
runs as a background task with no UI slot**: anything that creates UI from it
(`ui.notify` included) goes inside `with messages_container:` — a bare
`ui.notify` for that warning raised and ended every answer (0.20.x, hotfixed).

**The context ring is an estimate of what the model reads**: system prompt +
tool schemas of the last turn (`ctx_base_chars`) + the stored messages. Never
Ollama's `prompt_tokens` alone — it counts only the tokens it evaluated, not a
prefix reused from its cache (`chat_service.reported_or_estimate`).

## Model benchmark

Page `/benchmark` (`app_ui/pages/benchmark.py`, module hidden by default), code
`services/benchmark/` (`store`, `score`, `runner`, `testset`), hidden documents
`services/test_docs.py`, editor `app_ui/benchmark_case_dialog.py`, admin section
in `app_ui/pages/admin.py`.

- **Hard facts are scored in code, never by a model** (`benchmark/score.py`): expected
  facts go through `fact_check` (numbers by value, dates by day, ids without
  separators), documents through the answer's own `[^id-pN]` markers, forbidden facts
  in code only; "must refuse" through a refusal phrase and no forbidden fact. An
  asterisk makes a word match inside a compound (`*grau`, `Halteverbot*`).
- **A judge model confirms only soft criteria, with proof** (`benchmark/judge.py`, pref
  `bench_judge`, "" = code only): words of a fact whose numbers/dates/ids code already
  found, expected words, a refusal — only what code could not confirm
  (`score.judge_criteria`). A "yes" counts only with a quote code finds in the answer
  (`judge.verify`). Verdicts are stored with the judge's model id and count only while
  that model is the judge (`details["judge_id"]`); switching judges rescores. The judge
  reads answers in a background pass after a run, never between its timed answers.
  A forbidden fact (a look-alike) counts only when the answer gives it *instead
  of* the expected facts — named beside them it is context. The answer is read
  without Markdown emphasis and LaTeX number formatting (`1{,}250`), singular
  and plural as one word ("three-month" states "three months"). A change to
  the scoring bumps `score.SCORE_VERSION`; stored answers are scored again on
  page load (`runner.rescore`, only where the test is unchanged).
- **The chart plots the score against any measure of the ranking** (`X_METRICS`, pref `bench_x`:
  times, tool calls, tokens, output / prefill tok/s — the last two "more is better"); a run
  without the measure (`metric_value` None) is left out and counted below. **Speeds are
  ratios of sums** (`tok_rate`): output = tokens after each request's first token over that
  time, prefill = tokens the server evaluated (`input_tokens + cache_write`; a cached prefix
  is not read again) over the time to the first token — stored per answer
  (`bench_results.gen_*` / `prefill_*`), summed over a batch. The legend is the chart's
  filter (`bench_hide`, pref `bench_hidden`; the axes fit what is shown); hovering a mark or
  entry picks out the model's family (`.fam fN`, `.bm-chart:has(...)`, no JS). Spread,
  single runs and temperature lines are switches (`bench_chart_sd`, `bench_scatter`,
  `bench_chart_lines`). Scores show one decimal (`_pct`).
- **The chart has no text on the plot** — a legend below it names every mark; the ranking
  sorts by any column (score, passed, median, first word, tools and tokens per test; pref
  `bench_sort`). Its axes start where the marks start (`nice_ticks`), never at 0: the models
  sit close together near 100. **A model's colour is the model's, the shape its setting**
  (`series_of` → (colour, shape)); its temperatures are joined by a dashed line, the ranking
  groups them (pref `bench_group`), and "Settings by model" is a model × setting table.
  Bars and heat-map cells take the model's colour; a model's other settings are dimmed
  (`series_colour`, `bm-sub`, `td.dim`).
- **"Temperature variation"** (`runner.start_many(temperatures=…)`) runs every ticked model
  once per temperature (None: the model's own), each a run of its own; the temperature is
  that run's only (`runner.with_temperature`) — the model entry is never changed. Clicks inside `ui.html` go through the page's one delegated listener
  (`data-bm-*` attributes): its sanitizer strips inline `onclick`.
- **"Runs each" repeats every model and setting n times** (`start_many(repeats=…)`, pref
  `bench_repeats`): the repeats share a `batch` (column of `bench_runs`), and the ranking, chart
  and heat map show the **mean of the latest batch** per series (`benchmark.batch_row`, ± = the
  runs' standard deviation); a run without a batch is a batch of its own. One run of a local
  model swung 33 ↔ 100 on the same hard test, so a single run ranks noise.
  **Nothing hides behind the mean**: the ranking has a sortable "Spread" column (SD, single
  runs last) and a band of ± SD on the bar; a batch row unfolds into its runs (state keyed by
  batch, so a finishing run does not fold it); the chart draws ± SD and, toggled (pref
  `bench_scatter`), each run as a dim dot in the model's colour tied to its mean; a heat-map
  tooltip lists each run's score. Chart and "Settings by model" share a row (`.bm-pair`).
- **The ranking's bar shows the column it is sorted by** (`bar_value` / `bar_scale`: shares
  and the score on 0–100, everything else against the largest value shown); the score stays
  beside it, and its head stays tappable. **"Best setting only"** (pref `bench_best_only`,
  `best_setting_only`) shows each model once, with its highest-scoring setting — the ranking
  only; chart and tables keep every setting.
- **Run controls stay at reading width** (`.bm-narrow`, 1080 px); only the results use a wide screen.
- **A redraw never moves the reader** (`benchmark._KEEP_SCROLL_JS`): every control and the
  run poll rebuild a refreshable, and the page, briefly shorter, was clamped to the top. The
  page keeps its height while a redraw is under way (`min-height` from a MutationObserver,
  before layout) and the window and every `bm-*` scroll box return to where the reader was;
  only the reader's own scrolling moves that place. Opening a run goes to the top
  (`__bmTop`). A new control needs nothing extra.
- **Completion time is every test's answer added up** (`total_ms`, column "Total"): no warm-up,
  no judge pass. The chart's time axis is median per answer or completion time (pref `bench_x`);
  legend and "Settings by model" follow it.
- **Loading time is measured, never counted** (`runner._cold_load`, `bench_runs.load_ms`):
  one token from another model on the same server first (the user's own entry there, else
  one the server lists), so the tested model has to load again; the warm-up's time is the
  loading time. Standard requests only — no proxy or engine API. Where the server reports
  the tested model still loaded (`/v1/models` status, Ollama's `/api/ps`), Ollama is asked
  to drop it (`keep_alive: 0`); still there, no other model, or a cloud model: "–".
- **The model is loaded before the clock starts** (`runner._warm_up`): one
  untimed request with the run's prompt and tools, so a model switch in Ollama
  is not timed as the first test.
- **The user overrules the check, nobody else** ("Mark as correct" on any result below 100,
  `store.set_override`, undoable): the code's score is kept beside the decision
  and a rescore keeps it.
- **Each user benchmarks on their own archive, frozen** (`bench_snapshots`): the
  first run stores the ids the user sees; every run sees exactly those
  (`test_docs.set_run_ids` → `ScopedPaperlessClient`). A snapshot id the user can
  no longer open invalidates every run of that user (`runner.check_snapshot`,
  on page load and before a run). New uploads change nothing.
- **A test is shown only to users who can open every document it expects**
  (`store.cases_for`). `owner=''` = the admin's (synthetic or on a real
  document, which keeps its owner); a user's own tests are theirs alone.
- **Results are keyed by the model id** (`model_id`, what the backend is asked
  for), never the display name, which can be renamed — and by the settings the run
  sent (`store.series_key`): two temperatures of one model are two rows.
- **Sampling: an empty field sends nothing** (`services/sampling.py`), so the model's
  own values apply (Ollama's Modelfile: Qwen T 1 / top_k 20, Gemma top_k 64); a fixed
  app default of 0.3 overrode exactly the value every model agreed on. Chat and
  benchmark build their backend from the same entry; a run stores what it sent and
  the model's own values (`bench_runs.settings`), a resumed run keeps them. Only
  temperature, top_p and the presence/frequency penalties are overrides: Ollama's `/v1`
  ignores `top_k`, `min_p`, `repeat_penalty` per request (measured), so those are shown,
  never sent. The Anthropic backend sends none.
  **"Thinking off" reaches Ollama as `reasoning_effort: "none"`**: its `/v1` ignores
  `think` (measured: thinking stayed on), and its other efforts (low/medium/high) change
  nothing measurable. Sent only to a server that answered the Ollama context probe.
- **A run measures the model on the archive and nothing else**: tools
  `chat_service.BENCHMARK_TOOLS` only (`execute_tool` refuses any other inside a
  run) — visual analysis (`view_document_page`, group `visual` with its prompt rule)
  among them, for picture tests; it looks with **the model under test** (`chat_service._current_backend`), never the ingestion model — a picture test measures the model's own eyes, and a second model on one GPU swapped both in and out on the clock. No memory/note hints in `search`, no manual deadlines in `get_actions`,
  the Universal prompt without map, briefing, skills or personality. It does
  **not** yield to a chat (timing), but marks the GPU busy (`gpu_yield.touch`,
  `chat_touch`). One run at a time; a restart stops it, the user continues it.
- **Several models run one after the other** (`runner.start_many`, ticked in a checkbox list
  grouped by service, pref `bench_models`): each is a run of its own; a failed model is
  passed, a stopped one ends the queue (`runner.queue_of`, process-local — a restart forgets
  it). The run list keeps its open state across a refresh (a delete folded it).
- **Test documents carry the admin's tag and are hidden from everything but a
  run** (`services/test_docs.py`, superuser lookup cached 60 s): the scoped
  client (every user-facing path — `get_session_paperless`, chat tools,
  `expert_prompt`) and `proactive/paperless_ro` drop them. The sync (superuser)
  still ingests them. A new user-facing document path goes through
  `scoped_client`, never a bare `PaperlessClient(token)`.
- **The shipped set is only what separates models** (2026-12-04): single-fact lookups every
  model passed in every run were retired. A test's number is its id (`en-1-NN`) for good —
  results and overrides are keyed by it — so a removed test goes into `RETIRED` (and
  `write_cases` deletes it), never renumbered.
- **The shipped set is English** (`benchmark/testset.py`): invented, distinctive
  names so a real archive does not answer by accident; uploaded without owner
  and with only the test tag (an inbox tag would keep the sync from reading
  them). `tests/test_benchmark.py` checks every expected fact is in its
  documents. **The install is a background job** (`testset.start_install`,
  polled by the admin page): Paperless reads uploads one after the other,
  behind whatever else it imports, so the wait is up to an hour; a document a
  cut-off install left behind is taken over (by title under the tag, or the id
  in Paperless' "duplicate" refusal), never uploaded twice.

## Embedding models and indexes (admin)

`docs/embedding-models.md`. Code: `services/embeddings.py` (text → vectors),
`services/embedding_registry.py` (the admin's models, which is active),
`services/vector_index.py` (collections per model, `ActiveCollection`),
`services/embedding_index.py` (build, catch up, activate, delete, parity,
compare), page `app_ui/pages/admin.py`, `services/admin.py`.

- **Chroma never embeds.** Collections are opened with `embedding_function=None`
  and `ChromaClient` passes vectors on every write and query. Text without
  vectors would silently fall back to Chroma's own default model (MiniLM, 384
  dimensions) — a new Chroma call path goes through `ChromaClient`, never
  `collection.add/upsert/update/query` with text alone.
- **`services.clients.chroma` / `brain._chroma` / `vault_chroma` are
  `ActiveCollection`s**: each access resolves the active model's collection.
  Switching the model needs no restart.
- **Each model has its own three collections** (`<base>` for the first model,
  `<base>__<model id>` after). One index belongs to one model; local and
  remote are two ways to run it. Moving an index between them needs a passed
  parity check (`PARITY_MIN_MEAN`): Ollama's GGUF copy is not bit-identical.
- **A new index is the stored text embedded again** — never a re-ingest.
  Document chunks store exactly what was embedded; brain and vault entries
  get their context header back from `path` / `heading_path`
  (`embedding_index.embed_text_for` — keep it equal to what the writers embed).
- **One mechanism: make index B equal to index A** (`sync_role`), for the
  first build, a dormant index's catch-up and the pass before activation.
  **Activation always catches up first** — a stale active index makes Paperless
  sync re-ingest the missing documents with the vision model.
- **Exactly one index is active; it cannot be deleted.** A dormant index is not
  updated. Deleting an index (or removing a model) also deletes the model's
  files from this server's Hugging Face cache (`embeddings.delete_local_files`)
  — only a Hugging Face id, never a folder path, never the active model's,
  never anything on a remote endpoint. A build interrupted by a restart is paused, never resumed on its own.
- **As few local models in RAM as needed** (`embeddings.set_pinned`): the
  active one, plus one being built locally. The comparison loads each model
  exclusively, one after the other, and reloads the active one after.
- **Every query instruction comes from `query_prompt`**: `encode(prompt="")`, so a
  model's own sentence-transformers default prompt never lands on passages, nor
  twice on queries. e5-instruct and Qwen3 both instruct the query only.
- **The comparison is semantic search only** — documents, distances, timings;
  never an LLM answer. Titles come from Paperless as the admin.
- **Distance thresholds are per model and always distances** (`embedding_registry.thresholds`,
  `memory_hint_limits`): memory/note hint max. distance and window, archive hint,
  similar fact — the number the tool log prints. Unset keys fall back to what every
  install ran with: the old global similarity in `werkbank_settings`
  (`BRAIN_HINT_THRESHOLD`, converted `1 − s`) or `.env`. They are no longer in
  Settings (a per-user page editing a global, model-bound value); the admin area
  holds them, plus the global max. search results.
- **Where a model embeds is a switch on its card** ("Embeds on: This server / Remote
  endpoint", `admin._choose_use`), reversible at any time: before a build it is free;
  with an index the parity check runs first and the switch happens only if it passes.
  The guide (`admin._next_step`) is about the index alone — build, continue, then
  compare / thresholds / make active. An earlier "keep it remote" step made the
  choice look final. "Dormant" means *was* active (`was_active`). The card counts
  documents *and* chunks (`embedding_index.counts`): ~500 documents are ~2 600 chunks,
  and a bare chunk count read as the number of documents.

## Experts

`docs/experts.md`. Code: `services/experts.py`, `services/expert_scope.py`,
`services/skills.py`, `services/briefings.py`, `services/expert_prompt.py`,
page `app_ui/pages/experts.py`.

- **The expert scope is enforced in the Paperless client, never in the prompt.**
  `chat_service._user_paperless()` returns a `ScopedPaperlessClient` for the
  turn's `_current_scope`; every document tool goes through it, and out of scope
  answers exactly like "no such document" (`tests/test_experts.py` pins five
  tools). The chat page's own lookups (citation titles, pins, downloads) use
  `_scoped_pl()`. A new document path goes through one of them.
- **Opt-in per dimension**: empty = no restriction; filled dimensions AND,
  values within one OR. **Opt-out** (`exclude_*`) takes documents out whatever
  else matches. A scope is focus, not security — that stays the token.
- **Long pickers on a phone go through `app_ui/multi_pick.MultiPick`** (a
  dialog with Done that the back gesture closes), not a `q-select` menu.
- **The personality is the old custom-instructions slot** (header, 2 000-char
  cap); scope, briefing and skill blocks come before it and are code-framed.
  Settings > AI no longer edits instructions; the Universal expert inherited
  them once (`custom_instructions_migrated`), the old value stays as fallback.
- **The Universal expert** (`expert_id: universal`) cannot be narrowed,
  renamed or deleted — not from the UI, not from an edited file; a deleted
  file is recreated.
- **An expert is fixed per conversation** (`chat_conversations.expert_id`);
  switching in the chat asks for a new conversation. Moving a whole conversation to
  another expert is a deliberate drawer action ("Move to another expert"), plain chats only.
- **Hiding the Experts module hides its page, nothing else** (2026-11-28): the chat's
  picker, the default expert and "Move to another expert" stay (`experts.enabled()` is
  gone). "Edit conversation" switches the open conversation's expert in place — the
  picker in the chat header still asks for a new conversation. The findings dock never
  inherits `/chat`'s last expert — dossier default (`expert`), else the user's
  default expert; picking one in a dossier's dock sets that dossier's default.
- **One default expert per user** (pref `default_expert_id`, read only through
  `experts.default_id()`, which falls back to Universal when the switch is off
  or the expert is gone). New chats start with it — never with the last one
  picked.
- **Every expert keeps memory and vault** (`experts.ALWAYS_ON_GROUPS`). Experts
  never run in the Werkbank (`use_skill` is in `forbidden_tools`).
- **Experts and skills are configuration, never embedded**
  (`vault.router.is_config_path`); identity is `expert_id` / `skill_id`, no
  `pbrain_id`. A shared skill (`common: true`) is read from its owner's folder
  at use time; un-sharing takes it away at once; "Duplicate" is the only copy.
- **Skills are inlined per skill, else listed for `use_skill`**: short ones
  always, the rest smallest first within a budget scaled to the model's context
  window (`skills.inline_budget`). A skill loaded with `use_skill` is inlined on
  every later turn of that conversation (`chat_turn_meta.skills`) — the history
  keeps only answer text, so the loaded body would otherwise be gone. The wizard drafts; only the user saves. Its lint flags tool
  names that do not exist; its trial runs read-only tools only.
- **The Universal expert's map is counts, not a study** (`briefings.MAP_HEADER`, not
  `BRIEFING_HEADER`): the top names spelled as in Paperless and the date range, so a
  filter hits on the first try; a name it lacks is answered by the tool's own name hint.
- **A briefing is a map, not evidence.** Archive map = code; orientation =
  model, checked by `briefings.validate` (studied ids only, numbers must be in
  the cited summaries, facts need a source) — dropped items are shown in the
  Briefing tab. Refs are `(#id)`, never `[^id]`, so they can never become
  citations. Built from sidecar summaries, in the app, yields to chat; a
  restart loses a running study, nothing restarts on its own.

## Custom fields and field rules

`docs/field-rules-plan.md`. Code: `services/custom_fields.py` (definitions, display,
matching), `services/field_rules.py` (the rule engine, pure), `pipelines/field_fill.py`
(storage, write table, job), `app_ui/field_rules_settings.py` (Settings > Documents).

- **Custom fields are Paperless data everywhere**: `PaperlessDocument.custom_fields`
  (`FieldValue`, definition merged in; a field whose definition the token cannot see is
  left out), the document dialog's metadata (never the tag row), the browser's facets
  (`doc_facets.FIELD_PREFIX`, address key `k`) and quick filter, the quick switcher,
  `get_document_details`, the search result lines, `search_exact` (`field`, and `text`
  matches field values), the Library's and browser's "Custom fields" grouping
  (`doc_library.field_nodes`: field → value → documents; in the facet panel the fields sit
  under one "Custom fields" heading). Values compare in every spelling (`custom_fields.matches`).
- **A field rule is a user's configuration, no model, no domain code.** Candidates from
  page text, tables, cross-references and the title; a label next to the value marks it
  as the field's, a not-after word as a mention. Two values at one step = ambiguous =
  nothing written. Patterns come from examples (slots; a year slot is written with four
  digits; a tail like "-E" is part of the value). Or from the user's regular expression ("From
  examples" / "Regular expression"): its `^`/`$` are dropped (`field_rules._unanchored`),
  or it matched only a cell or reference holding nothing else.
- **A value is the rules' only while Paperless holds exactly what they wrote**
  (`data/field_rules/<user>.json` `fills`). A value set by hand is never touched, a value
  removed by hand is never written again (`cleared`). Writes read the document's fields
  right before, merge, and refuse when the value changed meanwhile (`FieldConflict`) —
  Paperless' PATCH replaces the whole list, and `bulk_edit` is asynchronous.
- **Only existing fields, only the user's token** (`field_fill.user_client`: test documents
  hidden, no expert scope or source tag). Saving an active rule rescans every document the
  user can see; a sync runs the catch-up (`catch_up_after_sync`: changed sidecars or rule
  revisions only; other users through their background grant).
- **A rule may say where the value is printed** (`Rule.region`: page — n, last, every —
  and a `shape` the user drew, freehand, on a reference document: a polygon in page
  fractions, `simplify_shape`; dialog `app_ui/field_area_dialog.py`, its script installed
  at page build). An older rule's `top`/`bottom` band is read as a full-width rectangle
  (`region_shape`). Checked on the PDF's own text layer (`field_rules.region_filter`, a
  word's centre inside the polygon, positions from the rule's pattern over
  `citations.pdf_words`, `word_spans` as fallback), never guessed — no text layer or value
  not found there = not taken; the title is not looked at. **When the layer itself prints
  the pattern inside the area, that decides**: the fallback only places values on a page
  where it does not — a reference the model wrote "VS 2026/18 -E" landed on the first word
  of "VS 2026/18-E" and made the area ambiguous.
- **The title is read only when the rule says so** (`Rule.use_title`, "Also look in the
  title", off by default).
- **A rule may take everything in its area** (`Rule.extract` `text` / `terms`, no pattern):
  `area_candidates` reads the lines inside the shape from the text layer — one value as
  written, or one per line (`area_terms`). It needs no sidecar; an area on every page reads
  at most `field_fill.AREA_MAX_PAGES`. Text layers are cached in memory (`field_fill._WORDS`, keyed by
  document, modified, page; read only after the access check), and a preview asks Paperless
  about access a hundred documents at a time (`doc_image_service.check_access_many`).
- **A rule may rename the documents it fills** (`Rule.rename`, template with `{value}`,
  default off, prefilled with the general template). Only while the title is still one
  PaperlessBrain or Paperless set (the rule's last title in `titles`, the template rename's
  `done`, the file name) — a title typed by hand is never renamed. It renames again when the
  value changes (the one exception to "renamed once"), shares the template rename's
  description cache and records the title in its `done`, so the template rename leaves the
  document alone. `{value}` goes in with "_" for spaces, slashes and the like
  (`field_fill.title_value`): a "/" in the title made Paperless file it in a folder.
- **Field rules are an app write path, like AI titles and the text write-back — not
  proactive.** The proactive system's "read-only on Paperless" stays; the worker never
  runs a rule.

## Source tag and debug mode

`services/source_tag.py`, `app_ui/source_tag_settings.py` (Settings > Documents);
`services/doc_debug.py`, `app_ui/doc_debug_routes.py` (admin area).

- **The source tag is a per-user pool, enforced in the Paperless client.** It becomes
  `Scope.required_tags` (all-of — never folded into the expert's any-of `tags`), laid over
  the expert scope: chat turn (`chat._pooled`), the chat page's own lookups (`_scoped_pl`),
  Werkbank tool calls (`ToolBelt._call`), skill trials, the document browser, its dialogs,
  the quick switcher and the dashboard's deadlines (`source_tag.session_client`). Out of the
  pool = "no such document".
- **Stored as tag id + name**; a deleted tag leaves an empty pool, never the whole archive.
- **Beyond the client:** memories whose `source_doc_id` is outside the pool are dropped
  (`chat_service._source_ok`, `brain.search_hints(source_ok=)`; memories without a source
  stay); an expert's briefing stays out (it was studied on the whole scope); the Universal
  map is built per pool (`expert_prompt._map_cache` keyed by user + tag).
- **Not pooled, by decision:** findings and dossiers, the findings dock (embedded chat,
  `pooled=not _embed`), a proactive deep dive (`source_tag.suspended`), the rest of the
  dashboard, the benchmark. Manual deadlines follow the memory rule (sourced ones only
  from the pool). The user's notes (`vault_search`) are not documents and are not filtered.
- **The document dialog's lookups go through the page's client** (`client_fn`, default the
  session's) — never the superuser's, which named documents the user cannot open.
- **Debug mode is global, the button admin-only** (`werkbank_settings` key `debug_mode`).
  The bundle is everything kept about one document except the PDF and the render cache,
  behind the admin's own access check; a new per-document record belongs in it.

## Findings workspace

`docs/findings-workspace.md`. Code: `app_ui/pages/findings.py`,
`proactive/dossiers.py`, `services/dossier_merge.py`, `app_ui/dossier_save.py`.

- **The dock is the chat page, embedded** (`/chat?embed=1&dossier=…`): one chat
  implementation. Embedded, the chat has no header and keeps its conversation
  out of the browser's `/chat` state (`_cstore`). **The dock follows the
  selection** (`_dock_follow`) unless it is busy — text in the input or an
  answer running; only then it keeps its conversation and offers "Talk about
  the selection".
- **Compact until maximized, and maximized in place.** The embedded chat starts
  `body.pb-compact` (no history drawer, title, context bar, quick actions, tool
  switches, compaction or document drawer — `_EMBED_CSS`); the dock's maximize
  button is a class on the findings page (`dock-max`) plus a `pb-dock-mode`
  message, never a navigation: leaving for `/chat` lost the half-typed message
  and the running answer, and the way back. The bottom switch stays visible.
  Maximize / back sit in the chat's own header row (`chat-dock-max` /
  `-min`, a `pb-dock-max` message up); on a phone the dock has no row of its
  own except to offer "Talk about the selection".
- **Desktop: the dock is a column on the right, always there** (width dragged at
  the handle, `--pbm-dock-w`); a phone stacks it under the item. While dragging,
  the frame ignores the pointer (`pbm-dragging`) — released over it, the drag
  stuck. Maximize never reloads a frame that is there (it holds the input); a
  chat opened without a context offers "Talk about the selection" instead.
- **Chat pickers narrow by width, never by orientation** — a dock dragged low
  is wider than tall, and orientation rules let the pickers run off screen.
- **The folder tree under `Dossiers/` is the dossier tree**; a dossier is found
  by its `topic`, never by its path (`dossiers._path` scans).
- **A folder opens its overview** (`proactive/folder_overview.py`, `_Overview.md`
  in the folder): links come from code, the model writes only the text and one
  line per dossier (numbers not in its input are dropped). Out of date is
  computed — a fingerprint of the inner dossiers' name, state and questions —
  never marked; `dossier_stale_check` queues `folder_overview` for stale ones
  in the sweep window, after their dossiers' rescans. The file has no `topic`:
  never a dossier, never indexed.
- **Dossier sections carry `<!-- pb:… -->` anchors** (headings are translated).
  **Insights are code-owned** like `research`: a rebuild
  never edits or drops them, the rebuild model sees them read-only.
- **Provenance comes from the tool log** (`dossier_merge.provenance`, stored per
  answer in `chat_turn_meta`), never from a model: cited documents a tool
  returned, web pages a tool returned or read. Nothing is written to a dossier
  before the user saw the preview; the merge output passes `numbers_missing`.
- `/findings/{id}?action=` deep links still never apply on load.
- **The dock frame keeps its own URL.** NiceGUI reloads a page whose socket
  timed out on reconnect (a phone back from standby on a train); the embedded
  chat never `replaceState`s, and a finding's dock reopens that finding's
  latest conversation (`context = finding:<id>`), as a dossier's does. The
  findings page reloads a frame that is still dead 8 s after the page comes
  back (`pbmDockHeal`) — never one with text in the input.
- **A source in the dock opens in the chat's drawer below 768 px**, Source tab
  (`_EMBED_CSS`); the full-screen `chat-src-overlay` is only for a wide compact
  dock, which has no drawer. `__pbSrcHost` picks the Source pane by its area on
  screen — the hidden ones still have an `offsetParent`.
- **Hand-added documents (`added_docs`) are code-owned** like insights: a
  rebuild reads them and never drops them. "Rescan" (job `dossier_relook`) is
  user-requested, so it may run outside the sweep windows and wake the host.
- **"Find with AI" in "Add documents"** (`services/dossier_search.py`): the user describes the
  matter; code collects the candidates as the user (scoped client: archive search for the
  description and the name, the latest documents of senders already in the dossier — never what
  it has or excluded, at most `MAX_CANDIDATES`), the model for reminders and insights
  (`resolve_model`, cloud rules as for proactive work) picks among them in one call with a
  reason each; an id it was not offered is dropped. The picks arrive ticked — only the user's
  "Add" writes (`add_documents`, which marks the dossier for a rescan).
- **Filing a finding into a dossier moves its topic**; membership stays the
  topic key, there is no second link. Renaming a dossier changes only `label`.
- **A dossier that exists gets every new document of its topic** (triage, in
  code) — the model's `dossier_update` flag only starts one.
- **Open questions are the user's to tick off, reopen, remove or add**
  (`dossiers.resolve_question` / `reopen_question` / `drop_question` /
  `add_question`); ticked ones live in `resolved`, removed ones in
  `dropped_questions`, both code-owned, so no rebuild brings them back.
  "Ask the chat" only fills the dock's input — the user sends it.
- **A model's list may arrive as a JSON string** (`dossiers._as_list`); iterating
  it filed every character as a question.
- **Archive and trash are shelves, not states**: `Dossiers/_Archive/` and
  `Dossiers/_Deleted/`, outside the tree, `load` and `list_dossiers`. An
  archived topic writes new findings as done and only notes new documents;
  a reset deletes the dossier and its findings and queues `doc_reprocess`.
  A deleted dossier is a record in `_Deleted/` — restorable, resettable.
- **A finding's dock chat is about that finding** (its dossier comes along as
  context), a fresh conversation per finding, and pins nothing: pins are the
  user's across every chat, and the inbox left each finding's documents there.
- **The user's own marks are flags, not statuses** (`proactive/findings.py`): `marked_relevant`
  keeps a finding under "Relevant" after a reminder put it back in the inbox; `pressing`
  (`reactions.set_pressing`) puts it under "Pressing" whatever its urgency; `remind_on`
  (`reactions.set_reminder`, deadlines only, in the future and never past the date) is one extra
  reminder on top of the offsets, at a day and time the user picks, sent by `deadline_tick` and
  then cleared. Closing a finding clears all three.
- **A dossier records what the user did with its findings** (`dossiers.marks`, code-owned,
  2026-12-16): a finding marked done or dismissed — or open again — queues `dossier_mark`
  (worker, no model), and `sync_marks` writes a line into every dossier it concerns — its
  topic's, and every dossier holding one of its documents (`mark_dossiers`: a deadline's topic
  comes from its letter's analysis and need not be the dossier's key) — under the paragraph
  of the state it concerns (`mark_paragraph`: shared amounts/dates count triple, else at the state's end;
  `with_marks` on every write, `_strip_marks` on parse, so a rebuilt state gets them again and
  the rebuild model is told via `user_marks`; the dossier page shows the state through `with_marks`
  too — the parsed state has none). Nothing is written when the dossier already says
  so. `dossier_mark_backfill` runs at every worker start and queues only findings whose dossier
  lacks the mark. A vault hit of a finding names its status (`chat._finding_mark`), and
  `vault_search`'s `text` also finds a note by its file name.
- **Saving to a dossier never proposes questions** — the model only says which
  existing ones the excerpt answers; its new ones were invented.
- **The chat never offers to change a finding or dossier** (`chat._CTX_READ_ONLY`
  in both context blocks): no tool does it, so "shall I update the finding?"
  ended in nothing. In the dock, "Save to dossier" is a button of its own.
- **What applies to every user is set in /admin, never in Settings** (2026-12-16,
  `app_ui/global_settings.py`): processing of new documents (vision model, no-ingest tag,
  extraction profile, summary language), the defaults of filed PDFs, the deep research roles'
  prompts and token limits — all global `werkbank_settings`. Settings shows each read-only at
  its old place ("set by the admin", a link for an admin); one user's change used to change
  everyone's.
- **Settings save by one rule**, said at the top of the menu: a single choice saves at once
  (with "Saved"); fields that belong together (an account, a sender profile, reminder times,
  quiet hours, token limits, a prompt) have one Save button. A voice setting the page reads when
  it is built reloads the page itself.
- **Background models are preferences, not credentials** (`services/model_choices.py`:
  `dream_model`, `memo_model`): the credential file is encrypted with the Paperless token, so a
  new token lost them. The first read with the token moves an old value over and drops the copy.
- **Settings > AI > "Model per task"** (`app_ui/model_tasks_settings.py`) shows every model
  choice side by side — chat, ingestion, dreaming, memo cleanup, proactive — writing the same
  stores as their own sections, which keep their pickers. Pickers of one task `register` and
  `mirror` each other on the page; a mirrored change never saves twice (`mirrored`). The
  ingestion row is read-only there too.
- **The admin area shows the worker's queue** (`app_ui/worker_admin.py`, `jobs.overview` —
  kind, user, timing, tries, last error, never a payload): why nothing moves (heartbeat,
  pause, a chatting user, the sweep window), "Due now" for a waiting job, "Retry" for a failed
  one, and the dossier-mark check on demand. The worker needs no trigger: it reads the queue
  every tick.
- **Settings are a menu and one pane** (`settings._group` / `_show`, `?s=<group>`):
  a fixed layout where only the pane scrolls, tabs on a phone — the expansion
  panels had become one long scroll.
- **Triage is offered every dossier by name** (`triage._labels`), similar
  documents carry the dossier they are in (`_doc_dossiers` — hand-added ones
  too), and every topic key goes through `dossiers.resolve_topic` (own key,
  a merged-in alias, a renamed dossier's name) — in triage and for deadlines.
  Names are never matched by similarity: "Altersvorsorge" is part of
  "Altersvorsorge - Metallrente".
- **Merge and move are code-owned**: `dossiers.merge` hands over findings,
  documents, insights, questions and research and keeps the source key as an
  alias (the source becomes a `_Deleted/` record with `merged_into`);
  `move_documents` puts documents into `excluded_docs` of the source for good
  (a rebuild or a finding cannot bring them back) and takes a finding along
  when all its documents moved.
- **A hand change marks the dossier `stale`** (add, move, take out, merge,
  filing a finding with new documents); only a rescan (`dossier_relook`, it
  reads every document) clears it — an update for one new letter keeps it.
  The navigator lists them under "Rescan pending" with "Rescan all" — hand-changed
  ones and those with documents of the matter not read in yet (`needs_rescan`);
  `topics.dossier_stale_check` queues exactly that list inside a sweep window, so
  nothing waits past the night (it took only the hand-changed ones until 2026-12-03).
  What a rescan was given but could not read (gone, no access, beyond its newest
  `RELOOK_MAX_DOCS`) is `rescanned_docs`: covered, not pending — else the dossier
  asked for a rescan forever.
- **Every findings dialog is a child of the page** (`findings._page_dialog`),
  never of the navigator or viewer: their re-render (the 20 s watch after a
  worker write, or the action itself) took the dialog's buttons with them —
  "Rename" and "Merge" hung until F5.
- **The overview is one row per topic** (`app_ui/findings_chart`), never a
  chart: every chart cut the topic names.
- **A deadline's title says what to do** (`deadlines.title_for`, the
  analysis' description), not "<kind>: <file name> (<date>)".
- **A push tap keeps its path** (`static/sw.js`): any address of the app is
  mapped onto the installed one; a window the worker cannot navigate is told
  by message (`layout.PUSH_OPEN_JS`), and the login returns to the target.

## Deployment target

LXC container (see `.deploy.env` for target host), remote path from `DEPLOY_REMOTE_DIR`, systemd service `paperlessbrain`. Server uses Python 3.14.

---

## Feature: KI-Werkbank (autonomes Agenten-Modul)

Spezifikation (v2, maßgeblich): `docs/werkbank-architecture.md`
Bauplan + Umsetzungsstand: `docs/werkbank-tasks.md`
Bestandsaufnahme, Tool-Inventar, Tool→Archetyp-Zuordnung: `docs/werkbank-v2-findings.md`

`/werkbank` ist `werkbank/v2/ui/page.py`, ein Lauf geht durch
`werkbank/v2/pipeline.py`, die Chat-Übergabe startet einen v2-Lauf. v1
(Orchestrator, Splitter, Kompaktierung, Task-Tabellen) ist gelöscht (0.20.0).
Außerhalb von `v2/` liegen nur noch geteilte Teile: `repository.py` (Archetypen),
`models.py`, `archetypes.py`, `settings_store.py`, `export.py` (`upload_pdf` für
den Chat), `llm_lane.py`, `ui/archetype_dialog.py`.

### v2 — nicht verhandelbar

Leitsatz: **Ehrlichkeit entsteht nicht durch Prompt-Anweisungen, sondern dadurch,
dass das Schema einen Platz für „weiß ich nicht" hat und deterministischer Code
prüft, was das LLM behauptet.** Alles Folgende ist eine Konsequenz daraus.

- **Der `Fact` ist das zitierfähige Substrat**, Prosa ist abgeleitet. `narrative`
  darf ausschließlich Fact-IDs referenzieren, sonst schreibt der Writer Prosa aus
  Prosa aus Prosa.
- **`gaps` ist ein First-Class-Feld.** Gibt es keinen gebahnten Weg für „nicht
  gefunden", nimmt das Modell den Weg zu „ja".
- **Diese Felder setzt nie das LLM:** `Source.trust`, `Source.hits`,
  `Fact.confidence`, `SelfCheck`. Sie kommen aus dem Tool-Log;
  `models.strip_llm_controlled()` entfernt sie beim Parsen, statt im Prompt
  darum zu bitten.
- **D1–D9 laufen vor dem LLM-Critic und sind nicht überstimmbar**
  (`werkbank/v2/checks.py`). Was die Checks verworfen haben, sieht der Critic
  nicht mehr.
- **Quote-Grounding braucht den Rohtext.** `execute_tool()` liefert nur die für
  das Modell formatierte Zeichenkette — v2 ruft Tools über eine eigene Schicht,
  die `raw_text` pro Call ablegt (`wb2_tool_calls`). Ohne die ist D2 tot.
- **Ein Ähnlichkeitsmaß allein reicht für Zitate nicht.** Ein getauschtes Wort
  oder eine getauschte Zahl lässt zwei Sätze zu >90 % übereinstimmen und dreht
  die Aussage um — deshalb zusätzlich `unsupported_tokens()`: Zahlen exakt,
  lange Wörter nahezu vollständig.
- **Ein Toolaufruf, der nicht lief, ist kein Beleg für Abwesenheit.** Jeder
  Aufruf wird als `ok` / `empty` / `failed` klassifiziert
  (`werkbank/v2/tools.classify`). `empty` heißt „gesucht, nichts da" — das *ist*
  Evidenz. `failed` heißt „nie gelaufen" (keine Zugangsdaten, blockierte
  Suchmaschine, Paywall-Stub, Exception) und trägt deshalb **kein** `hits`,
  **kein** Tool-Trust und **nichts Zitierfähiges**; Lücken dahinter werden zu
  `source_unavailable`. Die Klassifikation rät an Prosa, die in einem anderen
  Modul steht — deshalb ist jede reale Rückgabezeichenkette in
  `tests/test_werkbank_v2_tool_outcomes.py` festgenagelt. Wer eine Tool-Meldung
  umformuliert, bricht dort einen Test statt still „keine E-Mails vorhanden" zu
  berichten.
- **`hits` gibt es nur für Suchen** (`tools.SEARCH_TOOLS`), und zwar aus der
  Paginierungs-Gesamtzahl, nicht aus der Seitengröße. D3 akzeptiert
  Query+Hits als Beleg — eine aus dem Navigationsmenü einer Webseite gezählte
  Trefferzahl macht eine unbelegte Aussage prüfbar.
- **Trust hängt am Tool, nicht am Agenten und nicht am Speicher.** Eine
  Sidecar-Zusammenfassung (`get_document_details`) ist `derived`, nicht
  `authoritative` — sie ist die Paraphrase eines Modells, nicht der Wortlaut des
  Dokuments.
- **Kein Agent schreibt.** `create_note`, `remember_fact`, `create_deadline`,
  `update_brain_fact`, `delete_brain_fact` sind aus allen Archetypen
  ausgeschlossen; ein Rechercheauftrag verändert die Daten des Nutzers nicht.
- **Archetypen bleiben nutzerdefinierbar**, aber die v2-Defaults sind
  versioniert und jederzeit wiederherstellbar.
- **`config/agents.yaml` ist die einzige Quelle der Default-Archetypen.**
  `werkbank/archetypes.py` seedet daraus; die vier v1-Archetypen (`retriever`,
  `researcher`, `secretary`, `writer`) sind entfernt, unveränderte Zeilen werden
  beim ersten Seed gelöscht. Zwei Default-Sätze in derselben Tabelle hieß: der
  Planner sah neun Agenten, vier davon ohne Prompt-Datei und damit ohne
  Belegregeln. Eine vom Nutzer *überschriebene* v1-Zeile bleibt — als sein
  eigener Archetyp.
- **Ein editierter Shipped-Agent verliert sein `requires` nicht.** Der
  Capability-Filter ist das, was den Planner davon abhält, `comms_researcher`
  ohne Mail-Konto zu vergeben; eine Prompt-Änderung darf ihn nicht abschalten.
  Übernommen werden nur Tools, Beschreibung und Prompt (`prompt_text` schlägt
  `prompt_file`).
- **Rollen-Prompts sind editierbar, Checks nicht.** `werkbank/v2/prompts.py`
  legt einen Nutzer-Override über den ausgelieferten Prompt; ein Override ändert,
  was eine Rolle *gefragt* wird. Was *geprüft* wird, liegt in `checks.py` und ist
  von dort nicht erreichbar — deshalb ist das Freigeben der Prompts überhaupt
  vertretbar. `checks.py` importiert weder `settings_store` noch `prompts`, und
  ein Test hält das fest.
- **Fortschritt kommt aus dem Store, nicht aus einem Callback.** Ein Lauf
  überlebt den Tab, der ihn gestartet hat; ein `progress`-Callback erreicht nur
  diese eine Sitzung. Die Seite pollt.
- **Nach einem Neustart ist ein Lauf fortsetzbar, nie automatisch fortgesetzt.**
  Jeder Subtask kostet Modellaufrufe, also entscheidet der Nutzer, nicht der
  Prozessstart (`store.reset_stale_runs()`).

### Prinzipien aus v1 (gelten in v2 weiter)

- **Der Orchestrator ist deterministischer Python-Code, kein LLM.** Steuerung
  (Reihenfolge, Status, Retries, Fehler) ist Python; kognitive Arbeit nur innerhalb
  der Rollen. Das LLM dirigiert sich nie selbst.
- **Scoped Prompts + Tool-Subsets pro Rolle.** Kein Agent bekommt alle Tools —
  Tool-Überladung degradiert lokale Modelle.
- **Isolierte Kontexte + Kompaktierung.** Nachgelagerte Sub-Tasks sehen nur die
  kompaktierten Summaries der Abhängigkeiten, nie rohe Tool-Outputs.
- **Review-vor-Persist.** Niemals Web-/abgeleitete Inhalte automatisch in den
  `documents`-Index — das würde die Verlässlichkeit des Dokumenten-Gehirns
  untergraben. In v2 gehen Berichte gar nicht mehr nach Paperless (kein
  „Save to Paperless"), sondern als Notiz in den Vault (`vault/research.py`,
  siehe *Research notes*).
- **User-Scoping auf JEDER Repository-Query.** `user_id` liegt auf jeder Tabelle
  (`agent_archetypes`, `wb2_*`, auch denormalisiert als Defense-in-Depth).

### Architektur-Entscheidungen mit Begründung

- **Persistenz = SQLite (WAL), nicht Chroma.** Kanban-State ist strukturierte
  relationale Daten ohne Ähnlichkeitsbezug. Chroma bleibt für Vektoren.
- **Nebenläufigkeit = per-Backend-Lanes.** Lokale Ollama-Instanz = `Semaphore(1)`;
  Claude-API = `Semaphore(N)`. Limitierende Ressource ist die GPU, nicht "ein Task
  global".
- **Sub-Tasks = DAG via `depends_on`.** Subsumiert die lineare Kette. Ready-Set-Walk:
  ausführbar, wenn alle Abhängigkeiten `DONE`.
- **System-Rollen (Briefer/Planner/Critics/Writer) vs. Worker-Archetypen.**
  Erstere: Prompts in Settings überschreibbar (`werkbank/v2/prompts.py`). Letztere:
  Nutzer-CRUD in SQLite, Defaults aus `config/agents.yaml`.
- **Failed-Policy = weitermachen.** Gescheiterter Sub-Task → Platzhalter, Synthesizer
  vermerkt die Lücke. Kein Gesamt-Abbruch.
- **Stop/Resume durch Persistenz.** Jedes Sub-Task-Ergebnis wird sofort gespeichert;
  Stop pausiert nach aktuellem Sub-Task, Resume macht beim ersten nicht-`DONE` weiter.

### Projektspezifische Fakten (gelten ggf. projektweit)

- Embedding-Modell: vom Admin gewählt (`services/embedding_registry.py`),
  Start mit `intfloat/multilingual-e5-large-instruct`. Die Anfrage bekommt die
  Instruktion des Modells (`query_prompt`), gespeicherter Text nie — sonst
  sinkt die Retrieval-Qualität und Distanzen werden untrennscharf.
- Lokale Inferenz über Ollama; per-User Claude-API-Key liegt verschlüsselt pro User
  (vorhandene Datei), nie Klartext in SQLite.
- Bestehende Komponenten anbinden, nicht neu bauen: LLM-Client, Tool-Registry,
  Chroma-Zugriff, Paperless-Client, Embedding-Service, Settings, Auth/User-Kontext.

## Proactive system

Reference: `docs/proactive-architecture.md`, tasks: `docs/proactive-tasks.md`, diagnostics: `docs/proactive-diagnostics.md`.

### Invariants
- `PROACTIVE_ENABLED=false` means nothing proactive runs or is registered: worker exits, no UI, no tools, no DB file, no embedding of findings. Every new proactive code path checks the settings object, never `os.environ`.
- The proactive system is **read-only on Paperless-ngx**. It never writes documents, tags or custom fields.
- Every user-specific job runs with **that user's Paperless token**. Access is checked against Paperless (`GET /api/documents/{id}/`) before any user-specific analysis. Never use the ingestion superuser token for user-facing work.
- One finding belongs to one user. Notifications go only to channel addresses linked by that user.
- The app never delivers a proactive message itself; it enqueues a job and the worker sends it. (Telegram was a channel until 2026-10-27 and was removed in favour of push.)
- **Web Push (`proactive/notify/webpush.py`) has no buttons** — iOS shows none; a tap opens the link, and the reactions live on the finding page. Devices are registered from the user's own session (`proactive/push_routes.py`, same-origin only), endpoints only on the browser vendors' push hosts. "Sync finished" / "Werkbank run done" go to push only, each behind its own switch, never to email.
- Findings/dossiers/`_interests.md` in the user's vault are the source of truth for status. `proactive.db` is disposable except channel links and push subscriptions; notification dedupe derives from finding frontmatter.
- The findings folder (`proactive/paths.py`) is never written to by `vault/sync._embed_file`, and only `proactive/retrieval.index_meta` decides what of it is indexed: surfaced/interested/researched/done findings and dossiers, with `source_type` and `trust: low`; held, snoozed, dismissed, new and `_interests.md` never; nothing while the switch is off. Retrieval marks such hits as not evidence, and `FINDINGS_RULE` tells the model to cite the documents.
- **The worker never imports `services.clients`** (embedding model + Chroma). Work that needs Chroma or the chat tools (similar documents, deep dives, dossiers) goes through the app's signed internal API (`proactive/internal_api.py`, HMAC from `STORAGE_SECRET`); a request names the user, the app takes the token from their grant.
- Proactive Werkbank runs set `werkbank.v2.tools.web_query_guard`, so the guard screens every agent's `web_search`; interactive runs leave it unset.
- Every finding write goes through `proactive/findings.update` (→ `vault.notes.save_note`: cross-process lock, hash check, per-key merge, re-read and re-decide once). Reactions from any channel go through `proactive/reactions.react`; the state machine is `proactive/states.py`.
- Code computes priority, interest weights, trust levels, caps and the disclaimer. The LLM proposes topic, urgency and content only.
- Every recommendation needs a verbatim document quote and a web URL fetched in the same run; otherwise the recommendation is dropped by the validator.
- Every proactive web query passes the code-level query guard. Prompt instructions are not a substitute.
- Default notification content is title + urgency + link. Full text only with per-channel user opt-in.
- The worker never wakes or shuts down the inference host itself. A proxy in front of a sleeping host does; the worker only marks its requests (`X-Idle-Profile: background`, outside windows `X-No-Wake: 1`).
- No admin role. Operator settings live in `.env`; channels, model, offsets, quiet hours, findings language and opt-in are per-user settings.
- **No weekly message limit** (removed 2026-10-27): every finding over the push threshold is sent; a busy week while the archive is swept is accepted. What stays held: low priority and muted topics (critical ones are never held).
- **Push and email are send-only.** A message is a title, the urgency and one link to the finding; answers happen on the finding page. Nothing reads a mailbox: the IMAP reply poller moved every unread mail of a personal inbox into its "processed" folder, and was removed (2026-10-27).
- Model resolution order: `PROACTIVE_MODEL_FIXED` → user choice (must be in `PROACTIVE_MODEL_ALLOWLIST` if set) → `PROACTIVE_MODEL_DEFAULT` → chat model. Resolved in one function only. LLM jobs are grouped by model within a window.
- No proactive LLM job runs on a cloud backend unless `PROACTIVE_CLOUD_ALLOWED=true`, and then within the per-user daily cap.
- Proactive LLM work outside new-doc triage happens only inside configured sweep windows and within the doc budget — or when the user asks for it ("Analyse now", `sweep.start_now`, one document per job on the same cursor).
- **A chatting user gets the GPU first.** The worker starts no LLM job while the app made an inference request within `gpu_yield.APP_YIELD_S` (`app_busy`); a running job finishes first. A deep dive runs in the app, so it yields on its own: `werkbank.llm_lane.yield_to_chat` makes every local-lane call of that run wait while `chat_busy()` (a chat request within `APP_YIELD_S`, process-local).
- **A deep dive does not hold a request open for the length of a run.** `deep_dive` starts the Werkbank run in the app (listed at once, status "running"), writes `research_run` into the finding, and `deep_dive_poll` (not gated: the run keeps `app_busy` true) asks for the result. A deleted run leaves the finding interested and unresearched; a run nothing works on (app restart) waits for the user to resume it in the Werkbank. Every "Interesting" clears `research_run`/`research_note` — a new interest is a new research (reusing a deleted run's id polled nothing forever); the finding page offers "Research again" when nothing runs or is queued. Links to a deleted run or note render as deleted.
- **The user sees an inbox: open, relevant, done, dismissed** (`states.DISPLAY` / `display_status`). The stored statuses stay — new / surfaced / held / snoozed are the notification bookkeeping behind "open", relevant / interested / researched sit behind "relevant" — but no UI lists them as statuses; the notification and the research are hints on the card (`findings_view.notice` / `research`). "Relevant" takes a finding out of the inbox and counts as interest for its topic; a deadline reminder puts it back (`remind` → surfaced). "Later" is no longer offered (the reaction stays for old message links).
- **A finding body is a timeline, newest first** (`findings.split_timeline` / `join_timeline`): research results (`## Research result (date)`) and the user's notes (`## Note (date)`, `findings.add_note`; edited or deleted with `change_note`, which names the note by its whole entry as read, never by position — a research result landing on top shifts positions), each closed by `---`, above the original finding, which has no heading of its own in the file (the page and the PDF label it `original_heading`). A second research — "Research again" on a researched finding, `researched → interested` — stacks above the first instead of replacing it. Series merges rebuild only the original and keep the entries above it. The research request carries the user's notes and ends with the findings language (`RESEARCH_LANGUAGE`): the request is English, and every Werkbank role answers "in the language of the request".
- **Paperless ignores filters it does not know** (`id__gt` among them) and answers as if unfiltered. Id ranges are filtered in code (`paperless_ro.ids_after`); never trust a document filter that no test pins against a real response.
- **Every proactive message waits out the user's quiet hours** (`notify.quiet_wait`, per user, default 22:00–07:00) — the night sweep's findings go out when they end; only the test message and a reminder the user set for a time of their own (`remind_on` with a time), which they just asked for, do not. App events (sync, Werkbank) are not proactive messages.
- **Reminders follow the user's clock** (`tasks/daily.deadline_tick`, every 5 min, no LLM): the offsets at their reminder time (`prefs.reminder_time`, Settings, else `PROACTIVE_DAILY_RUN_TIME`), their own reminder at the day and time they picked (`remind_on` = `YYYY-MM-DDTHH:MM`; an older bare date means that day's reminder time). Idempotent by the finding (`reminders_sent`, `remind_on` cleared). Work the user started (`windows.USER_REQUESTED_KINDS`) queues the ledger scan at once (`jobs._announce_soon`), so its findings are not left for the next 5-minute tick.
- **Triage judges from today, in the findings language.** It gets today's date and a rule that an option whose window has closed is history; the language instruction is repeated last, because a German document otherwise pulls the answer into German. Findings language is its own per-user setting (`content_language`), not the app language.
- **A background process gets a user's token only from `services/background_access.token_for(user)`** — an explicit, revocable grant the user made in their own session. No grant (None) → skip the user; a 401 → `mark_needs_reauth()`. Never persist a token anywhere else, never create a grant without the user's action.
- **`_interests.md` survives a sync client's conflict copy** (`interests._backups`): OneDrive's
  Linux client, when the file changed during an upload, renamed it to
  `_interests-<host>-safeBackup-0001.md`, and the app started a new file from zero
  (2026-11-07). Such copies are read with the file and folded in on the next write, then
  deleted — added up when they are another record (`pbrain_id`), the larger count when they
  are a copy of the same one.
- **The vault lock is cross-process** (`vault/locks.py`: `asyncio.Lock` + `flock` on `data/vault_locks/{user}.lock`). Worker and app both take `get_user_lock(user)` for every vault write and sync.

### Do not
- Do not add APScheduler, Celery, arq, Redis, n8n or LiteLLM. Tick loop + SQLite only.
- Do not use a Paperless webhook as the primary trigger; poll with the `id__gt` cursor.
- Do not add adaptive scan-frequency heuristics.
- Do not let the LLM write `_interests.md` or set priority/trust values.
- Do not read, mark, move or delete mail in any mailbox. Email is send-only.
- Do not send to any address other than the user's linked (code-confirmed) one.
- Do not cite findings or dossiers as evidence in RAG answers.
- Do not produce reminders for past dates.
- Do not add SSH/shutdown logic to the worker or an admin settings UI.
- Do not add per-channel `.env` switches; availability derives from config presence.
- Do not overwrite a finding file that changed on disk since it was read (hash check as in `vault/notes.save_note`, re-read, retry once).
- Do not implement Phase 8 before Werkbank phases 1–3 exist.

---

# CLAUDE.md — Vault-Backed Memory section

> Append to the project `CLAUDE.md`. These are hard invariants for the vault/memory
> subsystem. Full rationale in `vault-architecture.md`; task breakdown in `vault-tasks.md`.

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
- **Transcription is bring-your-own-endpoint** (`WHISPER_URL`, OpenAI-compatible). No bundled
  model, no new runtime dependency. Empty URL = feature hidden everywhere.
- **Dictation language is a user preference, never derived from the UI language**
  (`get_pref("dictation_language")`, ISO-639-1, `""` = fall back to
  `WHISPER_LANGUAGE`, then the UI language). Speaking German into an English
  interface is the normal case. One setting feeds both engines: `transcribe(…,
  language=…)` overrides the env default per request, and `speech_recognition_lang()`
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

# Localization (i18n)

> Append this section to `CLAUDE.md`. It is the authoritative spec for adding
> multi-language support to PaperSage. Work it **one phase at a time** with
> `/clear` between phases. Do not deviate from the invariants or the do-not list.

## Goal

English is the source language (since the open-source language inversion,
2026-07-18); German is a first-class translation. English is the default and
the fallback. The user picks their language in user settings; the choice
persists in server-side user storage.

## Mechanism (fixed decisions — do not re-litigate)

- **gettext** is the translation mechanism. The English source string **is** the
  `msgid`. This means English needs **no** catalog file: when no translation is
  found, gettext returns the `msgid`, which is already the correct English text.
- **pybabel** drives the extract → translate → compile workflow.
- The **mapping file** the human (or Claude Code) edits is the per-language
  `.po` file, e.g. `locales/de/LC_MESSAGES/messages.po`. English `msgid` on top,
  German `msgstr` below. That `.po` is the single place where the en→de mapping
  lives.
- Module-level constants that feed `_()` at render time (e.g. `NAV_ITEMS`) are
  marked with `N_()` from `i18n.py` — a no-op that pybabel extracts (it is in
  Babel's default keywords).
- Language preference is a **per-user preference** (`services/user_prefs.py`:
  `get_pref("language")` / `set_pref`), stored in NiceGUI's own server-side
  `app.storage.general` under the Paperless username — the same place every
  other user setting lives. **No new settings table, no new persistence layer.**
  It used to be `app.storage.user`, which NiceGUI keys by browser cookie, so the
  desktop and the phone had different settings and an idle browser lost them.
- The translator is resolved **per page / per render** from the current user's
  language. There is **no global `_`**. NiceGUI runs a single async worker; a
  global translator installed via `gettext.install()` would leak one user's
  language into every other concurrent session (race condition). This is the
  single most important invariant in this document.

## File layout

```
project_root/
├── babel.cfg                                  # extraction config (one line)
├── i18n.py                                    # translator + language registry
└── locales/
    ├── messages.pot                           # template (all msgids, generated)
    └── de/
        └── LC_MESSAGES/
            ├── messages.po                    # DE mapping — edit this
            └── messages.mo                    # compiled — runtime reads this
```

There is deliberately **no `locales/en/`** directory. English is the `msgid`
fallback.

`i18n.py` may live at the project root or under `config/`; adjust `LOCALES_DIR`
accordingly. Keep it to **one** module so the language registry has a single
source of truth.

## Reference implementation

### `babel.cfg`

```ini
[python: **.py]
```

(Dot-prefixed directories — `.venv`, `.claude`, `.nicegui` — are skipped by
pybabel automatically. Do not add `--ignore-dirs`; it is buggy with multiple
patterns. If a normal source folder must be excluded later, add an
`[ignore: folder/**]` line **above** the `[python: ...]` line.)

### `i18n.py`

```python
import gettext
from pathlib import Path
from services.user_prefs import get_pref

LOCALES_DIR = Path(__file__).parent / "locales"   # adjust if i18n.py is not at root
DEFAULT_LANG = "en"

# SINGLE SOURCE OF TRUTH for available languages: code -> display name.
# To add a language: add one entry here, then run the pybabel init/translate/
# compile cycle for that code. Nothing else changes.
SUPPORTED_LANGUAGES: dict[str, str] = {
    "en": "English",
    "de": "Deutsch",
}

def get_translator():
    """Return the gettext callable for the current user's language.

    MUST be called inside a page function or event handler — it reads the
    user's preferences, which need a connected client/session.
    """
    lang = get_pref("language", DEFAULT_LANG)
    if lang == DEFAULT_LANG:
        return gettext.NullTranslations().gettext        # msgid IS English
    try:
        return gettext.translation("messages", LOCALES_DIR, languages=[lang]).gettext
    except FileNotFoundError:
        return gettext.NullTranslations().gettext        # graceful fallback to English
```

### Usage in a page

```python
@ui.page("/documents")
def documents_page():
    _ = get_translator()                  # first line of every page builder
    ui.label(_("Upload document"))
    ui.button(_("Save"))
    ui.notify(_("{n} documents loaded").format(n=count))   # NEVER _(f"...")
```

For reusable component/helper functions that build UI, either call
`get_translator()` inside them (they run within the page context) or accept the
translator as a parameter. Never cache `_` at module level.

### Language selector in user settings

Render this **first, at the top** of the settings page.

```python
from i18n import SUPPORTED_LANGUAGES
from nicegui import ui
from services.user_prefs import get_pref, set_pref

def language_setting():
    current = get_pref("language", DEFAULT_LANG)

    def on_change(e):
        set_pref("language", e.value)
        ui.navigate.reload()              # re-render everything with new language

    ui.select(
        options=SUPPORTED_LANGUAGES,      # {'en': 'English', 'de': 'Deutsch'}
        value=current,
        label="Sprache / Language",
        on_change=on_change,
    )
```

**Switching language = write storage + reload the page.** Do not attempt to
live-update already-rendered labels reactively; a reload is correct, simple, and
re-runs every `get_translator()` cleanly.

## Workflow commands

```bash
# 1. Extract all _( ) strings from the codebase into the template
pybabel extract -F babel.cfg -o locales/messages.pot .

# 2. Create a language catalog (run ONCE per language, e.g. German)
pybabel init -i locales/messages.pot -d locales -l de

# 2b. On later runs, UPDATE the existing catalogs instead of init
pybabel update -i locales/messages.pot -d locales

# 3. (translate: fill every msgstr in locales/de/LC_MESSAGES/messages.po)

# 4. Compile .po -> .mo so the runtime can read it
pybabel compile -d locales
```

The loop is: wrap more strings → `extract` → `update` → translate the new
entries → `compile`. Repeatable any number of times; only new/changed entries
need attention.

## What counts as translatable

**Wrap** (human sees it in the UI): button captions, labels, menu items, tab
titles, table headers, tooltips, placeholder text, dialog titles/bodies,
`ui.notify` messages, validation/error text **shown to the user**, empty-state
text. These live mostly in `app_ui`, but also wherever `services/`, `pipelines/`,
or `werkbank/` produce a message that surfaces in the UI or in a user-facing
Telegram/Hermes reply.

## Do NOT

- **Do NOT** use `gettext.install()` or any global/module-level `_`. Resolve per
  page via `get_translator()`.
- **Do NOT** wrap: log messages, exception text meant only for logs, internal
  dict/enum keys, config keys, Paperless-ngx custom-field names, API identifiers,
  `pbrain_id`/frontmatter keys, or anything not rendered to a human.
- **Do NOT** put an f-string inside `_()`. Use
  `_("{n} items").format(n=n)` — never `_(f"{n} items")`. f-strings produce a
  different literal per call and nothing becomes translatable.
- **Do NOT** wrap strings evaluated at **import time** (module-level constants,
  class attributes, default arg values). There is no user context then. Move the
  `_()` call to the point of render. If a module-level dict maps state→German
  label, store the keys and translate at render instead.
- **Do NOT** create a `locales/en/` catalog. English is the `msgid`.
- **Do NOT** add a settings table or any new persistence for the language. It
  lives in the per-user preferences (`services/user_prefs.py`).
- **Do NOT** edit `.mo` files by hand. Edit the `.po`, then `compile`.
- **Do NOT** live-update the UI on language change; set storage and
  `ui.navigate.reload()`.
- **Do NOT** translate placeholders (`{n}`, `{name}`), proper nouns (PaperSage,
  Paperless-ngx, Obsidian, Telegram, ChromaDB), or technical tokens.

## Auto-translation guidance (Phase 2)

When filling English `msgstr` values:

- Translate naturally for a professional document-management UI, not literally.
- Buttons/actions: imperative English ("Save", "Upload", "Delete").
- Keep terminology consistent across the whole catalog (always "Document" for
  "Dokument", always "Settings" for "Einstellungen", etc.).
- Preserve every `{placeholder}` exactly, including position adjustments natural
  to English word order.
- Leave proper nouns and technical tokens unchanged.
- Resolve any `fuzzy` flags pybabel adds; do not ship fuzzy entries unreviewed.

## Plurals (deferred)

Singular/plural ("1 Dokument" vs. "3 Dokumente") needs `ngettext`, not plain
`gettext`. For now, wrap such strings as ordinary `_()` calls and leave a
`# TODO i18n-plural` comment at each site. A later phase introduces `ngettext`
and the `Plural-Forms` header. Do not build the plural mechanism now.

## Adding a language later

1. Add the entry to `SUPPORTED_LANGUAGES` in `i18n.py` (e.g. `"fr": "Français"`).
2. `pybabel init -i locales/messages.pot -d locales -l fr`
3. Translate `locales/fr/LC_MESSAGES/messages.po`.
4. `pybabel compile -d locales`

No code changes beyond step 1. The selector picks it up automatically.

---

## Phased tasks

### Phase 0 — Scaffold the mechanism on ONE page (end-to-end)

Prove the full loop works before touching the rest of the app.

- Create `babel.cfg`, `i18n.py`, and the `locales/` directory.
- Confirm `ui.run(..., storage_secret=...)` is set (required for
  `app.storage.user`). If absent, add it.
- Add `language_setting()` to the top of the user settings page.
- Wrap **only** the strings on one representative page (e.g. the documents page).
- Run: extract → init en → translate just those few strings → compile.

**Acceptance:**
- Selecting English in settings reloads and flips that one page to English.
- Selecting German shows the original German text with no `.mo` needed.
- A fresh session with no stored preference defaults to German.
- No other page is affected yet.

### Phase 1 — Full string sweep

- Find and wrap every UI-visible string across `app_ui`, plus user-facing
  messages emitted from `services`, `pipelines`, and `werkbank`.
- Apply the do-not list rigorously (no logs, keys, import-time constants).
- Add `# TODO i18n-plural` at any singular/plural site.

**Acceptance:**
- `pybabel extract` collects all wrapped strings into `messages.pot`.
- No hardcoded German remains in any rendered UI surface.
- The app still runs fully in German (fallback path) with no regressions.

### Phase 2 — Translate and compile

- `pybabel update -i locales/messages.pot -d locales` to fold in all new strings.
- Fill **every** English `msgstr` per the auto-translation guidance.
- Resolve all `fuzzy` flags.
- `pybabel compile -d locales`.

**Acceptance:**
- The entire app switches de↔en via the settings selector.
- No empty `msgstr` remains (an empty one would render German in the English UI).
- All `{placeholders}` are intact; proper nouns untouched.
- No fuzzy entries ship unreviewed.

### Phase 3 — Plurals & further languages (later, optional)

- Introduce `ngettext` at the `# TODO i18n-plural` sites.
- Document/exercise the "Adding a language later" steps once with a third locale.

**Acceptance:**
- Count-dependent strings read correctly for n=1 and n>1 in both languages.
- A third language can be added with only the four documented steps.

---

# UI visual discipline

Hard invariants for anything rendered to a user. Full rationale and the phased
work that established them: `docs/ui-polish-tasks.md`.

- **Colour encodes state, not identity — with three exceptions, all asked for by the user.** Tag
  chips inherit hue from Paperless because the user assigned it and it enables cross-document
  grouping. Finding topics get the colour the user picks (`app_ui/topic_colors.py`, tokens
  `--topic-1…8`, outline of the card only). The benchmark's models are a chart series
  (`benchmark.marker_svg`, `--bm-s1…8`): colour *and* shape, so identity never rests on colour
  alone, assigned by when a model was first tested so a sort never repaints them; one model's
  settings share its colour and differ in shape. Everything else in the UI (icons, borders, buttons,
  badges) is neutral unless it represents a state the user must react to.
- **Tag row = Paperless data only.** Anything PaperSage generates (action flags, ingestion
  status, confidence) renders outside the tag row with its own treatment.
- **One accent meaning.** Steel (`--c-accent`) = the user's own input, the active selection
  and the primary action. Nothing else. Its lighter forms are tokens too (`--c-accent-text`,
  `-soft`, `-border`); never write a hex. The base is uncoloured: graphite in dark mode, a
  soft paper grey in light mode (the default) — no pure-white surface, which is what glared.
- **No Tailwind/Quasar colour classes for the accent** (`bg-purple-700`, `color="purple"`, …).
  Quasar's colour classes are `!important` inside a CSS layer, and nothing outside the layer
  can override them — a palette change would leave them behind. Use `bg-primary` /
  `color="primary"` (follows `--q-primary`, set per theme) or `pb-accent-text`.
- **The theme is per device, not per user** — the `pb_theme` cookie (`theme.current_theme()`),
  read server-side because `ui.dark_mode` and the editor theme are set while rendering. The
  per-user `theme` pref is only the fallback for a device without the cookie.
- **Marked passages on a page are a yellow highlighter** (`--c-hl`), not the accent: it reads
  on white paper in both themes.
- **The mark and word mark live in `app_ui/brand.py`.** Inline SVG, so the header can never
  show a broken image. "PaperlessBrain" is one word, split by weight and colour — two spans in
  a flex row put the row's gap between them. Icon files are rendered from the same path by
  `scripts/make_icons.py` and carry `ICON_VERSION` in their names: installed PWAs cache an
  icon by URL, so a new look needs a new URL (and a `CACHE_NAME` bump in `sw.js`).
- **Icons inherit text colour.** No coloured icons anywhere. Active state is the only
  differentiator in navigation.
- **Sentence case everywhere.** No ALL CAPS labels, no emoji in UI chrome.
- **Nothing may scroll the page sideways on a phone.** Wide content — markdown tables,
  code blocks, model lists — scrolls inside its own container. Monospace strings (paths,
  URLs, model ids) have no spaces, so a browser treats each as one unbreakable word: give
  them `break-all` / `overflow-wrap: anywhere`.

  Two NiceGUI-specific traps make truncation silently do nothing:

  - **`ui.column()` sets `align-items: flex-start`**, so a child label is sized to its own
    content. `text-overflow: ellipsis` has nothing to truncate against and the label walks
    out of its card. **Add `w-full` to any label inside a `ui.column()` that must
    ellipsise** — `min-w-0` on the ancestors is not enough on its own.
  - **A flex item's automatic `min-width: auto` beats `max-width`.** A `max-width: 85%`
    bubble still grows past the screen around a `max-content` table until the item also
    gets `min-width: 0`. Both the chat bubbles and `.chat-md` carry it.
  - **Model tables size their prose columns** (`layout.TABLE_FIT_JS`, every page): a column
  whose longest cell is long text gets a floor of about a third of a rem per character
  (12–24 rem), so it wraps into a few lines and the table scrolls sideways inside its bubble —
  squeezed to the bubble's width, rows grew a dozen lines high. Empty columns collapse.
- **Every `ui.scroll_area()` holding variable-width content needs
    `.q-scrollarea__content { max-width: 100% }`.** Quasar positions that box absolutely
    with `min-width: 100%`, so it shrink-to-fits to max-content: one wide table and the
    whole list grows and scrolls sideways, taking every percentage width inside it along.
    `.chat-results-scroll` and `.chat-messages-scroll` both carry the cap. A page that
    scrolls sideways *inside* a scroll area looks fine at the viewport edge — absence of
    overflow past the screen is not evidence the layout is contained.

  Verify layout claims by measuring, not by reading CSS: serve the page with auth stubbed
  and drive it with Playwright at a 390px viewport (both traps above passed review and a
  hand-built replica, and were caught only by measuring the real page).

- **The app does not pinch-zoom; pages do.** The viewport is fixed (`user-scalable=no`,
  `body { touch-action: pan-x pan-y }`) because zooming the whole UI stuttered even on an S24
  Ultra. Anything a user must read up close opens in `app_ui/page_viewer.py`
  (`window.__pbViewer`), which zooms only its pages: a CSS transform while the fingers move,
  committed as a width on release so native scrolling pans.

Practical consequences:

- Tag chips go through `app_ui/tag_style.py` (`render_tag_chips` / `tag_chip`), never a raw
  `ui.badge(tag, color=...)`. The helper preserves hue and clamps saturation and lightness so
  no tag can outshout another, caps cards at 4 chips plus a muted `+N`, and sorts
  alphabetically so the visible four are stable across renders.
- Theme tokens live in `app_ui/theme.py`: `--c-text` / `--c-text-2` / `--c-text-muted` for the
  neutral ramp, `--c-accent` for the one accent meaning, `--c-warn` / `--c-warn-bg` for
  "you must react to this". Reach for a token, not a hex.
- Card action icons use the `card-action-btn` class (muted at rest → `--c-text-2` on card
  hover → `--c-text` on icon hover), and `is-pinned` for the active-selection accent.
