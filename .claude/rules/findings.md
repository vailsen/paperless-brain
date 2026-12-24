---
paths:
  - "app_ui/pages/findings.py"
  - "app_ui/findings_*.py"
  - "app_ui/dossier_save.py"
  - "app_ui/global_settings.py"
  - "app_ui/model_tasks_settings.py"
  - "app_ui/worker_admin.py"
  - "app_ui/pages/settings.py"
  - "proactive/**"
  - "services/dossier_*.py"
  - "services/model_choices.py"
  - "static/sw.js"
---

# Findings workspace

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
- **The admin area is grouped like Settings** (`admin._GROUPS`, `?s=<group>`, Settings' CSS):
  Search & index, Document reading, AI, Sign-in, System. The sections are built in one column
  as before and moved into their group after `_mark(group)` — add a section between the right
  marks. A read-only section in Settings links to its group (`global_settings.admin_note`).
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
