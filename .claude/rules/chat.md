---
paths:
  - "app_ui/pages/chat.py"
  - "app_ui/tool_trace.py"
  - "app_ui/layout.py"
  - "app_ui/save_chooser.py"
  - "app_ui/memory_save.py"
  - "app_ui/compose_dialogs.py"
  - "app_ui/modules.py"
  - "app_ui/pwa_manifest.py"
  - "app_ui/quick_switcher.py"
  - "app_ui/doc_find.py"
  - "services/chat*.py"
  - "services/docx_export.py"
  - "config/chat_prompts.py"
  - "main.py"
  - "static/**"
---

# Chat page, UI shell, model prompt

### UI

- NiceGUI 4.x (DOM ids are `ng-<id>`: use `element.html_id`, never build one by hand), pages in `app_ui/pages/` (each imports `page_layout` + `require_auth` from `app_ui/layout.py`)
- Pages: `login`, `dashboard`, `browser` (document grid), `chat`, `experts`, `brain` (fact management), `settings`, `admin`, `findings` (workspace, proactive only), `benchmark`
- **The module buttons go into the ☰ menu whenever they would wrap** (`layout.NAV_FIT_JS`,
  `body.pb-nav-compact`), not only below 768 px: the check measures the header, so it
  holds for any number of modules and any language. Compact, that menu button names the
  module the user is in (icon + label).
- **One module registry** (`app_ui/modules.py`): header, menu, help, start page and the
  Settings > General > Modules switches read `visible_modules()`. **The header holds what is used
  daily** (`Module.place`): experts and benchmark are in the user menu, the inbox in the dashboard's
  documents card. A hidden module's URL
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
- **The first keystroke loads a local model** (`services/chat_warm_up.py`; the mic button
  too): a one-token request, which also wakes a sleeping host. Never sent when the model is
  already in memory (it would cost a one-slot server the conversation's prompt cache), while
  another request runs on the host, or during a sync. It listens to `keydown`, not the value: a
  restored draft must not wake the host.
- **One local model per host while several users chat** (`services/chat_model_use.py`,
  process-local, `IN_USE_S`): /chat opens with the model someone else is chatting with on the
  same host (the saved choice is kept), and picking or sending with another one asks first
  (`app_ui/model_in_use_dialog.py`, never names the other user). Not asked when the wanted
  model is in memory already, nor twice for the same pair on one page. The first-keystroke
  load holds back too. The other model is looked up in the user's own registry (host + model
  id); without an entry there the dialog can only offer cancel or go on.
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
