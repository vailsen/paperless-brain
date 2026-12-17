# Changelog

All notable changes to PaperlessBrain are documented here.

Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Versioning is [semantic](https://semver.org/) from `v0.2.0` onward.

## [Unreleased]

### Changed

- **Breaking: sign-in without the Paperless password.** The login page asks
  for your Paperless API token once (Paperless → My Profile → API Auth Token);
  after that you sign in with a passkey (HTTPS and a host name), an email code
  (when `SMTP_*` is set) or by approving on a device that is already signed
  in, picking the number it shows. Settings → Sign-in lists passkeys, the
  email address and every signed-in device. Regenerating the token in
  Paperless signs every device out and asks you to review what was set up
  with the old one. Password sign-in is off by default; an admin can switch
  it back on in /admin. Nothing changes in `.env`, and browsers signed in
  before the update stay signed in. New dependency: `webauthn`.
  ([docs/passwordless-login-plan.md](docs/passwordless-login-plan.md))

### Removed

- **The voice memo's conversation mode** (Memo / Conversation switch, speaker
  turns from a diarizing transcription service). Memos are one voice. Its
  settings `CONVERSATION_MAX_UPLOAD_MB` / `CONVERSATION_MAX_SECONDS` are
  ignored; an uploaded audio file now has the memo cap (`MEMO_MAX_UPLOAD_MB`).
  With hwdsl2/whisper-server, set `WHISPER_DIARIZATION=false` and
  `WHISPER_BEAM=1` — dictation transcribes about twice as fast.

- **Breaking: the built-in Wake-on-LAN, idle shutdown and the dashboard's
  power buttons are gone.** paperless-brain no longer wakes or shuts down a
  GPU host. A host that sleeps gets a wake-on-request proxy in front of it,
  which holds requests while it boots and shuts down only what it woke
  (docs/operations.md, "Sleeping GPU host", with the proxy contract and the
  migration steps). Before updating, empty `OLLAMA_HOST_LAN_MAC_ADDRESS_WOL`
  and `OLLAMA_SSH_USER` and point `OLLAMA_SERVER` and the local models' base
  URLs at the proxy — otherwise two watchdogs shut down the same host. These
  settings do nothing any more and log a warning once if still set:
  `OLLAMA_HOST_LAN_MAC_ADDRESS_WOL`, `OLLAMA_SSH_USER`,
  `OLLAMA_IDLE_SHUTDOWN_MINUTES`, `OLLAMA_CHAT_IDLE_SHUTDOWN_MINUTES`,
  `OLLAMA_WAKE_TIMEOUT_S`, `SHUTDOWN_PASSWORD`, `PROACTIVE_WOL_AUTO`,
  `PROACTIVE_IDLE_SHUTDOWN_MINUTES`. The compose file needs neither
  `network_mode: host` nor an SSH key for this any more.

### Changed

- **Benchmark chart: any measure on the x-axis, a filter, fewer layers.** Plot the
  score against median, total, first word, load, tool calls, tokens, output tok/s
  or prefill tok/s. A tap in the legend hides a model's marks (the axes follow
  what is shown); hovering a mark or a legend entry picks out every mark of that
  model. Spread, single runs and temperature lines are switches; lines start off.
- **Scores show one decimal** (87.5) in the ranking, chart, heat map and run details.
- **Live steps in the chat count only tool calls.** "Thinking" takes the next
  number and turns into the tool call it leads to, or into "Writing the answer".

- **Field rules: regular expression next to the examples.** A switch under
  "What should it take?" picks "From examples" (default) or "Regular
  expression"; the expression field sits right under the examples, which are
  checked against it. It left the "More" panel.
- **Field rules: a rule's rename writes `{value}` with "_"** for spaces,
  slashes and the like ("VS 2026/7" → `VS_2026_7`) — a "/" in a title made
  Paperless file the document in a sub-folder.
- **Field rules: an area rule's preview is faster.** Access to the documents
  is asked of Paperless a hundred at a time instead of once each, and the
  PDF text layers read are kept in memory, so each change in the editor no
  longer parses every page again.

- **Field rules: draw where the value is printed.** The "% from the top" band
  is replaced by a drawing: pick a reference document from the rule's scope,
  turn to the page and draw around the value, freehand. Then say whether the
  area holds on that page only, the last page or every page. The dialog shows
  what the area holds on the document in view, so flipping through other
  documents checks the area fits. Rules with a band keep working (a
  full-width rectangle).
- **Field rules: take everything in an area.** Besides values of a pattern, a
  rule can take what is printed in its area — as written (one value, line
  breaks kept in a long text field) or as separate terms (one per line, also
  split at ";" and "|"). No pattern needed; the PDF's text layer is read, so
  no analysis is needed either.
- **Field rules: "Which documents?" is a step of its own**, and narrows also
  by documents that have a value in a custom field.
- **Library and browser: custom fields.** The chat's Library and the
  browser's grouped view group by "Custom fields" (field → value →
  documents). The browser's filter panel puts every custom field under one
  "Custom fields" heading instead of one heading each.
- **Voice memos without AI cleanup.** Settings > Memos: "Tidy memos up with
  AI" off files the transcript as spoken, named after its first words — no
  model is asked.
- The temporary note about models grouped by service (Settings > AI Models)
  is gone.
- **One "Save …" instead of three save items.** Under an answer and in the
  chat menu, "Save …" asks where it goes — "Remember this", "Add to a
  dossier" or "File in Paperless" — each with what it is for. Under an answer
  it saves the selected text or the answer; in the chat menu the whole
  conversation. An answer can now also be filed in Paperless on its own.
- **The conversation list uses the drawer's height** instead of folding every
  section after six rows; conversations with an expert other than Universal
  show its icon, and the list's menus have icons.
- "Save to dossier": the two ways are called **AI summary** and **Save
  verbatim** (was "Fit into dossier").
- **Duplicates on the dashboard are confirmed, not guessed.** The vectors
  still pick the candidates; each pair is then checked against Paperless —
  the same original file (its checksum) or the same text with the same
  numbers. Monthly invoices on one template no longer show up as duplicates,
  and each pair says which kind it is.
- **Hiding a module hides its page, nothing else.** With the Experts page
  hidden, experts can still be picked in the chat; "Deep research from this
  chat" stays when Deep research is hidden.
- **The conversation drawer docks beside the chat on a wide screen** instead
  of covering it, stays open while you switch conversations, and reopens as
  you left it.
- **Behind a wake-on-request proxy** the dashboard shows the host as asleep /
  waking / up, and the chat says "The model host is starting…" while it
  wakes (without a proxy: after about 5 s without a first token).
- **The proactive worker never wakes the host by day.** Inside a sweep window a
  sleeping host counts as ready (its request wakes it through the proxy);
  outside one its requests carry `X-No-Wake: 1`. All its requests carry
  `X-Idle-Profile: background`, so the proxy can shut a host it woke for them
  down sooner.
- Read timeouts for local inference are 330 s, enough for a proxy to wake the
  host and load the model.

### Fixed

- **The benchmark page no longer jumps to the top** when a control redraws it
  (sorting, chart axis and layers, legend, heat map, grouping, model ticks, the
  poll during a run); the model list keeps its own scroll position too.

- An email's sender in the chat's source box no longer pushes the row out of the
  box: it is cut with an ellipsis (full text on hover).

- **Field rules: a regular expression with `^` / `$`** found its value only
  where a cell, reference or title held nothing else — "VS 2026/7" in running
  text was never taken. The anchors are dropped; the rule's own word
  boundaries keep the match whole.

- The document dialog looked up cross-referenced documents (titles, and the
  document a reference opens) with the superuser token, so it could name
  documents the user cannot open. It now asks as the user.
- A fact's green check stood between the number and its unit ("4.693✓ mm");
  it goes behind the unit now. On a phone, a tap on it shows "Fact verified
  against source" for a moment. More checked facts are marked on the page
  when the PDF's own text writes them differently (glued to the next word,
  one character misread, split across two table cells).
- "Continue in a new chat" carried the answer over as plain text: tables
  showed as `| Parameter | Result |` lines. The carried-over note renders
  Markdown and its reference numbers like the answer did.
- **Reference numbers showed as raw text** (`^[435-p1]`) when the model
  wrote the caret outside the bracket, Pandoc-style. That form counts as a
  reference now, in stored answers too.
- **Every chat answer failed** with "The current slot cannot be determined"
  when the local model ran partly on the CPU: the new warning was shown from
  the background task that runs the turn. It is shown in the chat's context
  now, and a hint can no longer end an answer.

- **The findings chat came back empty after the phone slept.** On a weak
  connection the chat frame reloads itself; it had rewritten its own address
  to the full chat, and a finding's chat always started a new conversation.
  It now reloads into the same conversation, and the findings page reloads a
  frame that did not come back on its own (never one with a half-typed
  message).
- **A reference number in the findings chat on a phone** opens the document
  drawer on its Source tab with the passage marked, as in the full chat. The
  maximized chat opened a full-screen page view on top of the drawer, at the
  wrong place.
- **The context ring counts what the model reads**: the system prompt and the
  tool definitions, not only the messages (a long chat showed 2 % of 141k).
  The prompt size a local model reports no longer undercounts either: Ollama
  leaves out what it reused from its cache.

### Changed

- **Conversation menu above the chat** (⋮ next to the pickers): download and
  delete the conversation. On a phone, tools and compression moved there too,
  so the input row is the input, the mic and send.
- **Chroma no longer embeds.** The app computes every vector itself and opens
  the collections without an embedding function, so Chroma never loads a
  second copy of the model. `EMBEDDING_MODEL` only seeds the model list on the
  first start; after that, the admin area decides.
- **Search thresholds moved to the admin area** and are distances
  everywhere, per embedding model: memory and note hints (max. distance and
  window), archive hint, similar fact. Settings no longer shows them — they
  apply to every user and belong to the model. Your old setting carries over
  (similarity 0.82 = distance 0.18). Max. search results is under Admin >
  Search.
- **The admin page says what to do next** with a model: build (remotely when
  an endpoint is set), check against this server, switch over, compare, set
  thresholds, make active — one step and its button at a time. Where a model
  embeds (this server or the remote endpoint) is a switch on its card, both
  ways at any time; with an index the check that both give the same vectors
  runs on its own first. The card counts documents and their chunks
  separately.
- **The header collapses its modules into the ☰ menu** whenever they would
  wrap into a second row (a half-width window), not only on a phone.

### Added

- **Benchmark speeds: output tok/s and prefill tok/s** per run (ranking columns,
  run details, chart axis). Output counts the tokens written after each request's
  first token; prefill the prompt tokens the server evaluated up to it. Measured
  for new runs only; older ones show "–".

- **Source tag (Settings > Documents).** Pick one Paperless tag and only
  documents carrying it are sources for the chat, the Werkbank and the
  document browser (quick switcher included) and the dashboard's deadlines —
  for showing PaperlessBrain to
  others while personal documents stay in the archive. Enforced in the
  Paperless client like an expert's scope, on top of the user's own
  permissions; memories taken from other documents are not shown, an expert's
  briefing stays out, and the archive map counts the pool only. Findings,
  dossiers, the findings dock and deep dives keep the whole archive. A chip in the chat header and the browser says it is on.
- **Debug mode (admin area).** Adds "Download debug data" to the document
  dialog, for admins only: a zip with the sidecar, the indexed chunks as
  embedded, the thumbnail, the reading hint, title-rename and deadline-review
  records, cross-references and a manifest (versions, outdated or not). Never
  the PDF.
- **Model benchmark** (page Benchmark, shown under Settings > General >
  Modules): the same questions to every model, one chat turn each, scored in
  code — the facts the answer must state (numbers, dates and ids however they
  are written), the documents and pages it must cite, facts it must not state,
  and questions it must decline because the documents do not answer them.
  Results per model id: a catalog of tested models, quality against speed,
  a heat map of where they differ, and every answer with what was checked.
  Each user runs on their own archive, frozen at their first run so later
  uploads change nothing; a frozen document that disappears invalidates the
  results. A run uses the archive tools only (no memory, notes, web, email or
  calendar) and does not give way to a chat, since answers are timed. The
  admin installs a shipped English test set (12 invented documents, one a
  scan, 32 tests) and writes tests for everyone; a user writes their own, or
  starts one from a chat answer ("Use as benchmark test").
- **Hidden test documents**: documents with the admin's test tag (default
  `_model_test_document_`) are left out of the browser, dashboard, search,
  chat tools, briefings and the proactive worker — only a benchmark run sees
  them.
- **Checked facts in chat answers**: an amount, date or id (IBAN, invoice
  number …) that appears in a document the answer cites gets a small green
  check — however it is written there (spaces, dots or commas, case, date
  format). A tap opens the page with the fact marked. No model involved.
- **Word documents** next to every PDF: deep research reports, research notes,
  findings, and the chat's answer and conversation downloads.
- **Conversations get a fitting title**: after the first and the third answer
  the chat model names the conversation; a title you set with "Rename" stays.
- **Keyword suggestions when saving a memory**: the field is now called
  "Keywords" (they are the memory's own, not Paperless tags) and offers the
  keywords your memories already use, those found in the text first.
- **Folders for pinned conversations**: new, rename, delete, fold; "Move to a
  folder …" in a conversation's menu pins it into one.
- **Switch the expert in "Edit conversation"**: the open conversation moves to
  another expert in place.
- **Slow local model, explained**: the dashboard shows when a model in memory
  runs partly on the CPU, and the chat says so once in a turn. The log has a
  `[chat-timing]` line per request: prompt size, time to the first token,
  tokens per second.
- **Admin area** (`/admin`, for the Paperless users named in the new
  `ADMIN_USERS` in `.env`). It manages the embedding models and their indexes:
  - add a model (e.g. `Qwen/Qwen3-Embedding-0.6B`), running on the server or
    behind an OpenAI-compatible `/v1/embeddings` endpoint (Ollama, TEI, vLLM);
  - build its index from the chunks already stored — no vision model, no
    re-ingest, and the documents, notes and memory keep working meanwhile;
  - compare two indexes by semantic search: which documents each finds per
    question, the query-embedding and vector-search times, distances. One
    model in RAM at a time, the active one loaded again afterwards;
  - make one active for every user (it is brought up to date first), keep the
    other dormant or delete it. The active index cannot be deleted;
  - move an index between remote and local embedding only after a check that
    both give the same vectors;
  - distance thresholds per model (archive hint, similar fact, memory hint);
  - deleting an index also deletes that model's downloaded files on the
    server (a remote endpoint is not touched).

## [0.20.0] — 2026-11-08

### Added

- **Help in the header**: the "?" next to your name opens the module overview
  on every page (it used to be a fold on the dashboard), now with Findings,
  Note vault, Deep research and Experts.
- **Default expert**: "Use as default expert" on an expert's profile. New
  chats, and a dossier's chat without an expert of its own, start with it.
- **Quick actions bar switch** in the chat's tool settings; off stays off,
  on every device.
- **"Use experts" switch** (Settings > AI): off, every chat is the Universal
  expert, and the expert picker and the Experts menu item are gone. Your
  experts stay saved.
- **Open questions in a dossier can be worked on**: tick one off as answered
  (and open it again), remove one that does not belong, add your own, or
  "Ask the chat" — the question lands in the chat input. A rescan never
  brings back what you ticked or removed.
- **Experts: "Never these"** — every access dimension (correspondents, types,
  tags) can exclude as well as narrow. The pickers are dialogs with search and
  "Done", and the back gesture closes them on a phone.
- **Dossiers: Rescan** rebuilds a dossier from all its documents — its own,
  the ones you added, and those of its findings — keeping your insights and
  research. A notice says when documents are waiting for it.
- **Dossiers: add documents by hand**, and **file a finding into a dossier**
  (also from the "Not in a dossier" list).
- **Save to dossier: the whole conversation**, condensed, with the sources of
  every answer.
- **Findings search** also finds findings and dossiers by the names of their
  documents, and lists those documents.
- **"Continue in the full chat"** in the findings chat dock opens the same
  conversation in the chat.

- **Findings are an inbox**: Open, Relevant, Done, Dismissed — instead of
  eight statuses that mixed notification, research and your decision.
  "Relevant" takes a finding out of the inbox; a deadline reminder brings it
  back. Whether a message went out and whether a research runs or ran are
  small icons on the card. The status filter shows each status's icon, "All"
  on top. "Later" is gone.
- **Topic colours**: give a topic a colour and its cards get that outline
  and a pale tint.
- **Overview chart** on the findings page: a treemap, one tile per topic — its
  size the number of findings, a red outline where action is recommended (high
  or critical urgency, or a deadline within a week). Tap a tile to filter the
  list to that topic.
- **Dashboard system status** shows the Paperless-ngx version; SearXNG,
  Whisper, the proactive worker, email and calendar are folded under
  "Optional services" with a count of how many answer.
- **A finding is a timeline**, newest first: research results, your own
  notes ("Add a note") and the original finding, each dated — two summaries
  that disagree now read as then and now.
- **"Research again"** on a researched finding runs a second research later
  on; its result goes on top, the first one stays.
- **The PDF button on a finding** makes a PDF of the whole finding,
  including the condensed research; the full report stays a link in its
  entry.
- **Chatting with a local model wakes the GPU host.** If it is off, the chat
  sends the Wake-on-LAN packet, says so ("waking it up… 40 s") and answers
  once the host is up — no refused connection, no trip to the dashboard. A
  host woken this way goes back to sleep after 10 idle minutes
  (`OLLAMA_CHAT_IDLE_SHUTDOWN_MINUTES`); the dashboard button keeps the
  normal idle time.
- **A finished deep research is searchable at once.** Its note is embedded
  right after it is written, so the next chat question does not start by
  indexing a long report.
- **What the GPU host is doing, on the dashboard.** Under "Ollama": generating
  or idle (and for what — chat, ingest, deep research, proactive — for how
  long), which model is in memory with its VRAM and when it unloads, and the
  speed of the last generation in tokens per second. Ollama itself does not
  say whether it is generating; the app and the worker log their own requests.
- **Research reports live in your vault**, in `PaperlessBrain Research/`
  (`RESEARCH_SUBFOLDER`): every finished AI deep research run — started there,
  from the chat, or by "Interesting" on a finding — is a Markdown note. It
  stays when the run is deleted, the chat finds it like any note, and a
  researched finding (and its topic's dossier) links it Obsidian-style. On
  the findings page "Full report" opens it as a PDF, made on demand — no
  switch to the deep-research page. Runs finished before this get their note
  the next time AI deep research is opened, or the finding is.
- **Findings: sort and group.** Sort by relevance, urgency, deadline or date;
  group by topic, by status, or by topic and then status — headlines to
  scroll past, nothing to open or close. Each status has an icon, a coloured
  edge marks what presses (high urgency, a deadline within a week), and a
  line on top counts open, waiting, pressing and researched findings. The
  choice is remembered.
- **Quiet hours, per user** (Settings > Proactive, default 22:00–07:00).
  Reminders and insights found at night are sent when they end.
- **"Analyse the archive now"**: choose how many documents to analyse right
  away instead of waiting for the night window.
- **Language of findings** is its own setting, so findings can be German while
  the app is English. Findings no longer slip into the document's language.
- **"Not relevant"** on a finding closes just that one; "Never again" still
  mutes the whole topic.
  Deadlines have it too, next to "Done" and "Wrongly detected"; it stops the
  reminders.
- **"Restore"** on a dismissed or done finding opens it again, without a new
  message. A topic muted with "Never again" is unmuted.
- **"Chat about this"** on a finding starts a new conversation with the
  finding as context and its documents pinned; "Back to finding" returns.
  The document dialog on a finding page has the pin button too.
- **Notifications in the app itself (Web Push).** Settings > Proactive > "Turn
  on for this device" — on Android, on an iPhone with the app on the home
  screen, and in desktop browsers, also while the app is closed. End-to-end
  encrypted; tapping a notification opens the finding, where you answer. Pick
  it per user next to (or instead of) email, for deadline
  reminders and insights. Two extra push-only notices, each with its own
  switch: a sync that imported or removed documents, and a finished Werkbank
  run. Operator: generate keys once with `python -m proactive.notify.webpush`.

### Changed

- **The findings chat follows the selection**: picking another dossier or
  finding moves the chat there. Only while you are typing or an answer is
  running does it stay put and offer "Talk about the selection".
- **Dossier chat expert** is chosen from a list with the experts' icons, and
  takes effect in the open chat at once.
- The findings chat starts with the dossier's own default expert, else the
  Universal one — not the expert last picked in the chat module. Picking an
  expert in a dossier's chat makes it that dossier's default.
- The middle of the findings page stays centred between the navigator and the
  chat column, however wide the chat is dragged.
- **Anthropic SDK 2.x** (API version 2026-10-21) and NiceGUI 3.19 (upload
  path-escape fix, select chips no longer swallow the first click). An
  Anthropic service with its own base URL still gets the key as `X-Api-Key`.
  A dev venv needs `pip install -U -e .`.
- **Findings on a computer: the chat is a column on the right**, always
  there and as wide as you drag it; maximize gives it the whole page next to
  the navigator. The empty bar above it is gone. On a phone it stays below.
- Navigation order: Dashboard, Chat, Findings, Note vault, Deep research,
  Experts, Browser.
- Findings on a phone: a slim segmented switch; the chat opens under the item
  instead of replacing it. Search results appear under the search field, so
  typing no longer jumps to another view. Every binder tab and every inbox
  bucket has a counter. "Mission control" is just "Findings" again.
- A dossier gets every new document of its topic, not only those the model
  flagged as continuing the matter.
- An expert's briefing studies every document up to 1 500 (it sampled above
  400, so a 515-document expert said "300 documents"), and the Briefing tab
  says how many it sees and studies.
- The chat about a dossier sees its saved insights first.

### Fixed

- Chat history: a hovered conversation was white on black.
- A dossier's chat expert was not used when you came back to the dossier.
- A dossier's open questions showed one character per line when the model
  sent the list as text; such lists are read properly now, and dossiers
  already broken that way show no questions until their next rescan.
- On a phone the chat's expert and model pickers share the row's free width
  instead of sitting small behind an empty gap.
- The findings chat dock has no extra row on a phone: maximize and back sit
  next to the expert and model pickers, which stay on screen however low the
  dock is dragged.
- The Documents tab of a dossier shows full names on two lines, and the
  button to take out a document you added is no longer cut off the screen.
- **The findings chat dock maximizes in place** instead of jumping to the
  chat module, so a half-typed message and a running answer survive and the
  bottom switch still leads back. Not maximized it is a compact chat — input,
  expert, model — without drawers, quick actions or tool switches.
- The chat header fits on a phone (the "Chat" title gives way; the delete
  button was cut off), and the expert chooser shows each expert's icon.
- The access pickers no longer lag: ticking and searching happen in the
  browser, and only the result is sent when the list closes.
- A briefing no longer fails with "finish_reason=length" on a thinking model:
  more room for the answer, and a batch that still runs out is read in halves.
- A hand-added document can be taken out of a dossier again.
- A finding opened from a dossier goes back to the dossier; "Open dossier" and
  the "Ask" buttons are gone, the move button has a label, "Relook" is now
  "Rescan", and the save-to-dossier preview no longer offers the two ways to
  make one once it is shown ("Start over" instead).
- **The app on a phone reconnects at once after switching apps.** It checks
  its connection the moment it is visible again (or the network returns):
  a socket that is down reconnects immediately instead of after a growing
  back-off, and one the phone kept but that no longer reaches the server is
  replaced within 1.5 s instead of waiting for the heartbeat to run out.
- "Fit into dossier" failed with a bare "ValueError" when a local model
  answered as text instead of calling the tool: it retries, then takes the
  text answer (checked the same way), and a real failure says why.

- **The idle shutdown no longer turns off a PC someone is using.** It checks
  for an active, non-idle desktop session on the machine first and leaves it
  on if there is one; and a PC that is on again after a shutdown (switched
  back on by hand) is left alone instead of being shut down a second time.
- **A research on a German finding is written in German** (brief, subtask
  questions and report), not English.
- **PDF tables size their columns by content**: the subtask table's
  question column is no longer squeezed to a quarter of the page.
- Your notes on a finding are handed to its next research.
- **A research result says what it does not know.** "Open points" lists
  the gaps and the assumptions behind a comparison (before or after tax,
  fixed or variable, a teaser rate) above the recommendation, and the result
  no longer claims what you did or intend.
- **A research may quote the binding document it found** (the signed contract
  behind an offer), if you can read it in Paperless; that document then
  belongs to the finding.
- **A site's home page is no longer a source**, and source links are stored
  without tracking parameters.
- **A research started again after deleting the old one no longer stays on
  "Research running"** after it has finished.
- **Deep research reports are shorter and say what they rest on.** A report
  started from a finding answered four generic questions (switch, cancel,
  renegotiate, claim) with a section of law each, and listed sources that had
  only been mentioned in the request. Now: the run is asked the finding's own
  question and to work out the numbers; the report opens with the answer;
  header, assignment, subtasks and sources are written by code (no more fact
  markers on the brief, no second, wrong source list, no header lines flagged
  as "unsupported"); a conclusion built on the model's own knowledge is
  named in the self-reflection along with its premise; the contradiction
  check runs once instead of twice; the note is named after the report's
  title; a site's home page is never a finding's source.
- **The research result now alerts the phone.** It was sent under the
  finding's own title and tag, so the phone swapped the old notification for
  it without a sound. It reads "Research done: …" now.
- **The GPU host no longer wakes up in the evening.** The worker wakes it only
  inside a sweep window, or for something you asked for in the last 30
  minutes ("Analyse now", "Interesting"). A new document outside the window
  waits until the host is on anyway.
- **A host the worker woke is really shut down.** A failed shutdown (ssh
  refused, a prompt, a timeout) counted as done, and the PC stayed on until
  morning. Now it is checked a few minutes later and retried; every decision
  is logged as `[watchdog]`.
- **Push for "push and email" users.** Choosing both channels sent email
  only. Push now goes out with high urgency (delivered at once, not at the
  phone's next maintenance window), and the settings show per device what the
  push service answered to the last message.
- **What was found at night is one message in the morning**, most urgent
  first, not twenty within two minutes.
- **One finding per sender and matter.** Twelve invoices announcing the same
  price change are one finding listing twelve documents, sent once; findings
  split up before are merged once.
- **Topics are spelled as words** ("Kfz-Versicherung", "Orthopädie"), not
  as lowercase keys. New findings keep the label the model wrote; older ones
  are capitalised (umlauts written as "ae" stay so).
- **"Interesting" research is visible right away and gives way to chat.** The
  run appears in AI deep research as running (it showed a start button, which
  would have started it twice), the finding shows "Research running" with a
  link to it, and the research pauses between steps while someone chats.
  The result goes on top of the finding under "Research result" with a link
  to the full report; the page updates by itself. Deleting the run afterwards
  keeps the result in the finding.
- **A chat no longer starts with syncing what the worker wrote overnight.**
  Once its batch is done and nobody is chatting, the worker has the app
  commit and index its findings, so the first question of the day starts
  right away.
- **A finding could not be answered before it was sent** — new findings had
  no buttons. They now have all of them.
- **Insights no longer suggest options whose deadline passed years ago** (a
  one-month special termination right from 2023). Triage judges from today and
  proposes what still applies, e.g. comparing offers before the next renewal.
- **Document links on a finding open the PaperlessBrain document dialog**, not
  Paperless-ngx.
- **A chat no longer waits behind the proactive worker**: while the app uses
  the model, the worker starts no new job.
- **Old documents were analysed as "new" in the daytime.** Paperless ignores
  the `id__gt` filter the worker asked for, so every five minutes it got the
  oldest documents back and analysed them outside the night window (and the
  night sweep would never have passed its first document). Ids are filtered in
  the worker now.
- **Push notifications show the logo in the status bar**, not a white square:
  Android uses only the transparency of that small icon, so it gets a
  transparent mark of its own.
- **The dashboard's document counter no longer looks behind.** Documents
  carrying the no-ingest tag (the inbox) are not counted on the Paperless
  side either, so a finished sync reads "523 / 523", not "523 / 533".
- **A host woken at night goes back to sleep sooner.** When the proactive
  worker woke the GPU host and no one used it, it shuts down after 5 idle
  minutes (`PROACTIVE_IDLE_SHUTDOWN_MINUTES`), not 30. Using the app hands it
  back to the normal idle time.
- **Email link codes are rate-limited.** "Send code" mails any address typed
  in; per user it now sends 3 in the first hour, then 1 an hour, and starts
  over 24 hours after the first.
- **Tags are readable in light mode.** Chips kept the dark theme's light text
  on a pale tint; each theme now has its own lightness, the tag's hue is kept.
- **The proactive worker starts in Docker.** It ran the installed copy of the
  code, which lacks the translations, and crashed on import; it now runs from
  `/app` like the app (`python -m proactive.worker`).

### Removed

- **"Save to Paperless" for AI deep research reports.** The report is a note
  in your vault now (see Added); a model's research does not belong in the
  document archive. Download as Markdown or PDF stays.
- **The old deep-research engine (Werkbank v1).** It had been switched off
  since 0.11.0; its code is gone now. Old v1 tasks in `data/papersage.db`
  (`agent_tasks`, `agent_subtasks`) are no longer read — the tables are left
  in place, nothing deletes them.
- **Upgrade shims from the development builds between 0.11.0 and 0.20.0**
  (findings merges, retitling, dossier layout and question repairs, the
  pre-release `proactive.db` steps). A `proactive.db` from a build older than
  quiet hours refuses to open with a clear message; move it aside.

## [0.11.0] — 2026-10-23

### Added

- **A calmer, more professional look.** Light mode is now the default, on a
  soft paper grey instead of glaring white; dark mode is graphite instead of
  blue-grey. One steel-blue accent replaces the violet everywhere, used for
  your own messages, the reference numbers, the active tab and the primary
  buttons. Marked passages on a page are a yellow highlighter. The font is
  Inter, shipped with the app.
- **New logo:** a brain folded from paper. "PaperlessBrain" is
  written as one word. The browser tab and the installed app get the new
  icon (an installed app may need a while to pick it up, or a reinstall).
- **Light or dark is chosen per device**, not per account: dark on the
  desktop and light on the phone is now possible. A device that was never
  set keeps the choice you had before.
- **Choose what the chat opens with** (Settings > General): your last
  conversation — also the latest one from another device — or a new one.

- **Pages open full screen with their own pinch zoom.** Tap a page in the
  Source tab, or the thumbnail in a document's details on a phone: every page
  opens in a viewer that zooms by pinching, double tap, Ctrl+wheel or the
  +/- buttons; Back closes it. The app itself no longer zooms — pinching the
  whole interface stuttered even on fast phones. On a phone the document
  details show their tabs as icons, the open one with its name, so all of
  them fit.

- **A running sync can be stopped.** A stop button appears next to the sync
  button while a sync runs. The document being read is finished first, so
  nothing is left half-ingested; the optional steps after it (deadline
  review, text push, renaming) are skipped, the index is still rebuilt.

- **Every fact in an answer shows where it comes from.** A small number after a
  sentence names its source; two facts from two places get two numbers. Tap one
  and the results panel switches to a new "Source" tab: the whole PDF to scroll
  through, opened at the cited page with the passage marked on it and quoted
  above it. A box under the answer lists its sources by document title, each
  cited page tappable. On a phone the panel slides in — you tapped on purpose.
  Filled-in forms work too: there the value ("22.03.2026") is marked even
  though the PDF stores it far away from its label ("Datum:"). Saved as PDF, the numbers
  stay and the source list is printed below the answer.
  When a sentence is about a picture (an X-ray, a chart), the picture is
  marked rather than a stray line of text; a page number such as
  "Seite 5 von 5" is never taken for the source.
- **Stamps, seals and signatures count as pictures.** The vision model lists
  them with their position, the text of the imprint and — when a printed name
  next to it says so — whose signature it is, so the chat can show them.
  The text of a letterhead or footer — address, phone, bank details, opening
  hours — is now explicitly kept; the new model had started leaving it out.
  This changes the reading prompt for every document (version 0.6): the next
  sync with re-ingest reads the whole archive again. Set a limit in the sync
  dialog to try it on a few documents first.
- **A "Pictures" tab in the document view** lists every picture the reading
  found — photos, charts, drawings, stamps, signatures — with a thumbnail cut
  from its page, the page number and the description. A click opens it full
  size.
- **Formulas stay formulas.** The vision model now writes mathematical formulas
  as LaTeX, so the chat can read them and shows them typeset — also in its own
  answers. Only documents with something formula-like on a page are read again
  after the update (16 of 524 on the reference archive), not the whole archive.

### Fixed

- Code in answers (tool names, file names) is readable in light mode.
- The full-screen page viewer's zoom, page and close controls are readable in
  light mode (they were dark grey on the black backdrop).
- The voice memo's "Upload audio file" area follows the theme instead of
  staying black in light mode.
- **No more empty answer bubbles.** A local thinking model could end its turn
  with everything said in its reasoning and no answer text — seen with a
  message ending in a stray backtick. The chat now asks it once for the answer
  itself; if it still says nothing, the bubble says so instead of staying
  empty.

- **One number, one source.** A number cited behind several sentences marked a
  different passage depending on which of them you tapped. Now every tap on
  that number marks all passages it stands for, the tapped sentence's one
  strongest.
- **Documents the assistant read show up under "Results".** Only a search
  filled the list; a document opened by its details, a table, a page or a
  picture did not. It now joins the list on top, and the documents section
  opens while web results fold away.
- **Lists right under a bold heading line render as lists**, not as one run-on
  paragraph.

- **A document opened from an answer shows the matching passage.** Clicking
  "#241" in an answer opened the document without the passages the search had
  found, so nothing was marked; and where something was marked, the dialog
  started on the summary tab. It now opens on the full text, scrolled to the
  first marked passage.
- **Links to other websites open in a new tab**, so a click in an answer no
  longer leaves the chat.

## [0.10.1] — 2026-10-19

**Correct what the vision model misread.**

### Added

- **Tell the vision model what it misread.** The re-ingest dialog in the
  document details has a hint field: "the blood pressure is handwritten, the
  second value reads 210/80, not 210/180". The hint goes into the prompt of
  every page of that document and stays with it, so later re-ingests — by hand
  or after a prompt update — keep the correction. Clear the field to remove it.

## [0.10.0] — 2026-10-18

**Pictures in chat, and AI models grouped by service.**

### Added

- **See it, not just read about it.** Ask the chat to show something — "show
  me the lasagna recipe", "what does the X-ray look like", "show me page 3" —
  and the picture appears in the answer: one cropped photo, or the whole page.
  It fits a phone screen, a tap opens it full size, and it is still there after
  a reload. A new chat tool, `show_document_image`, does this without a model
  call; access is checked against your own Paperless permissions on every
  request. Pictures in an answer you save as PDF are embedded in the PDF.

- **Ingestion records the pictures on every page.** Photos, illustrations,
  charts, maps, X-rays and drawings get a description, what they belong to, and
  where they are on the page. On born-digital PDFs the position comes straight
  from the PDF; on scans from the vision model, checked in code before it is
  stored. Logos, barcodes, QR codes, stamps and signatures are left out.
  Search finds the descriptions, and search results, document details and page
  text list each document's pictures.

### Changed

- **AI models are grouped by service.** Settings > AI models now has one entry
  per service — "Ollama local", "OpenRouter", "Claude" — holding the address,
  the key and the concurrency lane once, with any number of models below it.
  Every model dropdown (chat, document processing, memo cleanup, memory
  maintenance, deep research) shows the models grouped under their service.
  Existing models are grouped by address automatically and keep their names, so
  every model you had chosen stays chosen; the services get a suggested name
  from their address until you name them. Settings exports carry the new
  structure, and exports from older versions still import.
- **A pasted endpoint is cut back to the base URL.** Entering
  `https://openrouter.ai/api/v1/chat/completions` as base URL doubled the path
  and every request failed with a bare "404 Not Found"; the endpoint part is now
  removed on save.
- **Picture descriptions moved out of the page text.** They used to be written
  inline as "[Image description: …]" — a marker the model translated in German
  documents, so it could not be relied on. They now live in their own field.
  The page text that the opt-in text write-back pushes into Paperless no longer
  contains them.
- **Extraction prompt version 0.3 — without re-ingesting the archive.** New
  documents get their pictures right away. Of the existing ones, only those
  whose old extraction mentions a picture count as outdated and are
  re-ingested by the next sync (on the reference archive: 9 of 523 documents,
  75 pages, about 20 minutes on a local model). Every other document would come
  out of a re-ingest unchanged, so it is left alone; a whole page can still be
  shown for any of them.

### Fixed

- **Document details listed every page as "page ?".** The chat model now sees
  real page numbers in the page summaries.

## [0.9.4] — 2026-10-17

**Documents named the way you want.**

### Added

- **Rename documents after AI analysis** (Settings > Documents). Build a
  document title from a template — `{year}_{month}_{day}_{doc_type}_{description}_{correspondent}`
  by default — with a live example. The ingestion model supplies only the
  description (and the type, when Paperless has none); date and correspondent
  come from Paperless. Off by default, and turning it on explains what it
  needs: Paperless-ngx renames the file itself only with
  `PAPERLESS_FILENAME_FORMAT={{ title }}` in its `docker-compose.env`.
  Each sync renames only the documents it just ingested.

- **Rename existing documents, with a dry run first.** A button next to the
  template names up to 20 documents and shows old → new before anything
  changes; "Rename all" then works through the rest on the server, with
  progress and a stop button. Every document is renamed once — a title you
  edit afterwards stays — and the old titles are kept in
  `data/title_renames.json`.

### Changed

- **Pillow 13.** Pillow versions the old range still allowed carry about 40
  published security advisories, many in the image and PDF parsers ingestion
  feeds scans into.
- **Dependency floors raised to the current releases**, among them NiceGUI
  3.18, crawl4ai 0.9.5, anthropic 1.15 and FastAPI 0.143.

### Fixed

- **Re-ingest asks first.** The refresh button in the document dialog
  deleted a document's extraction and search index and ran every page
  through the vision model again on a single click. It now asks, and says
  that it can take a few minutes.

## [0.9.3] — 2026-10-15

**Same quality in both languages, same settings on every device.**

### Fixed

- **Settings now follow your login, not your browser.** They used to be stored
  per browser, so the desktop and the phone each had their own copy, and a
  browser left unused for two weeks started over empty. Most visibly, the
  Paperless-ngx write-back switch kept "un-ticking" itself — and a sync wrote
  text back only when started from a browser that had it ticked. Language,
  theme, write-back, voice-memo options, chat model, pinned documents and
  hidden deadlines are now stored once per user. Existing values are taken
  over the first time you open the app. The login and the chat open in a tab
  stay per browser.

- **English questions about a German archive find what they should.** The
  model was never told which language the documents are in, so it searched
  with English words, and every literal match — tag, correspondent and
  document-type names, exact text — came back empty. The archive language
  (Settings > Processing) is now named in the chat's search rules and in
  deep research.

- **An unknown tag, correspondent or document type lists the real ones.**
  "Tag 'tax return' does not exist" left the model nothing to correct with.
  The answer now lists the names that do exist, so it can pick
  "Steuererklärung" and search again.

- **Deep research rejected correct German totals.** "Summe 1.240 €" was read as
  1.24, so a correct calculated fact was thrown out while the same fact in
  English passed.

- **Tool output the model reads is English throughout.** German fragments
  ("Suchtext zu kurz", "Zeitraum", "Dokument #…") pulled English answers
  toward German.

- **Four German UI texts showed their sentence twice.**

## [0.9.2] — 2026-10-06

First published release of the 0.9.1 changes — `v0.9.1` was bumped but never
tagged, so no image was built for it. No code changes beyond 0.9.1.

## [0.9.1] — 2026-10-06

### Added

- **See what other users share.** A brain fact marked `common: true` was
  already readable by everyone's chat, but the note explorer only showed your
  own vault. The tree now ends in a read-only **Shared by others** section,
  one folder per owner. Nothing is copied: the fact stays in its creator's
  vault and only they can change it.

- **A `common` switch on every brain fact.** Sharing no longer means typing
  the property in by hand. On a regular note, where `common` has no effect, the
  properties panel now says so.

## [0.9.0] — 2026-09-10

**"Say what to change."**

Dictation could only ever add. A memo you spoke last week is easy to extend and
awkward to correct: fixing a name, dropping a paragraph or changing an amount
meant opening the text and typing it yourself. The words you speak can now be
an *instruction about* the text instead of more of it — and telling those two
apart is the model's first job, not yours.

### Added

- **A microphone in the note editor.** Hold it, say what should change, and the
  revision comes back as a proposal: a diff of what moved and an editable
  field. Nothing is written to the note until you accept it. The frontmatter
  never reaches the model and never comes back from it, so `pbrain_id` and the
  properties keep exactly one editor.

- **The same thing in the memo dialog, with no new button.** A second dictation
  already merged into the draft; now it can also carry out an instruction.
  "Und noch Kaffee kaufen, und streich den letzten Absatz" is one breath and
  both things happen.

- **Thinking effort per model** (`low` … `max`) for Anthropic's own API, which
  replaced token budgets. Turning thinking down beats turning it off: without
  it the model occasionally writes a tool call as plain text and the tool never
  runs.

### Changed

- **Both dictation dialogs ignore a backdrop tap.** They hold a transcript you
  already waited for and possibly edited by hand, and a stray tap next to the
  card discarded it with no undo. Leaving is deliberate now.

- **Similarity is shown as a distance, not a percentage.** Neighbour distances
  land between 0.002 and 0.09, so as a percentage every hit rounded to "99%"
  and the gap that separates the real relatives from the tail vanished.

- **The record buttons are neutral at rest**, as the theme always said they
  should be. They carried Quasar's default purple, and the amber that marks a
  live microphone is 12% alpha — it tinted the purple instead of replacing it.

- **Dependencies updated, and every range now has an upper bound.** Embeddings
  were compared bit-for-bit across the `sentence-transformers` major bump
  before it shipped: identical, so no reindex.

### Fixed

- **Every Anthropic call failed in the container while the tests passed
  locally.** The dependency range was open, the dev machine resolved SDK 0.117
  and the image resolved 1.4.0, and 1.x removed a parameter the code still
  sent. Sampling parameters are gone from the current models server-side too,
  so they are no longer sent at all. Extended thinking had gone stale the same
  way: first-party Anthropic now gets `adaptive`, while Anthropic-compatible
  endpoints keep the token budget they actually implement.

- **A model that says it edited your text and did not.** It hands the note
  straight back with a summary claiming a change; nothing updates, and the
  confirmation reads as success. Both paths now measure the result against what
  they sent instead of believing the summary, retry once where it is cheap, and
  otherwise say plainly that nothing changed.

- **"Max. output tokens" did nothing on the Anthropic backend.** The value
  never reached it — the ceiling was hardcoded — so the field promising
  "0 = default 16384" quietly capped answers at 12,000.

- **Settings fields that cannot apply are greyed out.** The thinking budget and
  the effort setting are mutually exclusive depending on the base URL; both
  stayed editable, so it was possible to pick one that did nothing.

## [0.8.1] — 2026-09-07

**"Show me documents like this one."**

Search answers a question you can phrase. The question you often cannot phrase
is *what belongs with this* — the other years of the same statement, the same
form from a different sender, the correspondence around a contract. Naming what
makes a document distinctive is the hard part, and you would have to do it
before you could search for it.

So the document itself asks the question now. Its stored embeddings are the
query, compared against the same vectors every other document was indexed with.

### Added

- **"Similar documents" on every document** — in the browser, on the dashboard
  and in the document dialog. The result is a normal card list: open, pin, carry
  on from there.

- **A neighbour is ranked by its single best passage, not by an average.** A
  fifteen-page contract and a one-page invoice about the same matter overlap in
  one paragraph; averaging over the whole document would bury that under fourteen
  unrelated pages. Each hit shows the passage that made it similar.

- **The assistant can do it too** (`find_similar_documents`), in chat and in a
  research run. It is deliberately worded apart from `search` in the tool
  descriptions: for a described content the model should still search, and for a
  shared reference number look that number up. Similarity is a measurement, not
  a fact in the documents.

- **"Not indexed" and "nothing similar" are different answers.** A document with
  no embeddings was never asked; reporting that as "no similar documents found"
  would be a claim about the archive that nobody checked. The chat tool, the
  Werkbank tool classifier and the dialog each say which of the two happened.

### Fixed

- **Underscores in filenames no longer eat half the name.** `markdown2` predates
  CommonMark and still reads an underscore inside a word as emphasis, so
  `26_08_26_Heizkostenabrechnung_Weisshoferstr59` arrived as italic fragments
  with the underscores swallowed — and the mangled name is the one you read as
  real. Document names, model ids and paths are full of them. Now escaped in
  chat, in the vault note preview, in Werkbank reports and in generated PDFs;
  code spans, fenced blocks and link targets are left alone, and a deliberate
  `_italic_` still works.

- **Obsidian task lines render as checkboxes** in the note preview instead of
  bullets with literal `[x]` brackets.

## [0.8.0] — 2026-08-19

**Deep research, rebuilt: facts with sources instead of prose.**

The old research module answered in paragraphs, and a paragraph cannot be
checked — a plausible one and a correct one look the same. A run now produces
facts, each carrying its source, its trust level and, where it quotes, the
verbatim text. Deterministic code verifies every quote against what the tool
actually returned, recomputes every calculation, and drops what does not hold up
before any model sees it. What it could not find is stated as a gap instead of
being filled in.

### Added

- **A research run appears in the list the moment you start it.** Formulating
  the assignment takes the better part of a minute, and it used to happen inside
  an open dialog: leaving the page threw the request away. The run is now there
  immediately, marked *briefing*, and waits for you with its brief when you come
  back.

- **Reports download as PDF**, next to the markdown export and "save to
  Paperless" — the same rendering, just not filed in the archive.

- **Deep research is rebuilt from the ground up (Werkbank v2).** The old module
  answered in prose, and prose cannot be checked — a plausible paragraph and a
  correct one look the same. A run now produces *facts*: each one carries its
  source, its trust level and, where it is a quotation, the verbatim text it was
  taken from. Deterministic code — not a second model — verifies every quote
  against what the tool actually returned, recomputes every calculation, and
  throws out what does not hold up. What was thrown out never reaches the report.

- **"I did not find this" is now something a run can say.** Gaps are a
  first-class part of the result, and a subtask that cannot answer its question
  says so instead of filling the space. Every report ends with a generated block
  naming what is missing, what rests on a single source and what contradicts
  what — written by code, so it cannot be talked around.

- **A run starts with an assignment you confirm.** The brief shows the goal, the
  acceptance criteria the finished report is measured against, and every
  assumption the model had to make. Wrong assumptions here are the cheapest thing
  in the world to fix and the most expensive to discover afterwards — this is the
  failure where a run answers the wrong question perfectly.

- **Every sentence in a report can be interrogated.** The markers in the text are
  clickable and open the fact behind them: claim, source, trust level, quotation,
  and any fact it contradicts.

- **Reports leave the module.** Download as markdown, or file into Paperless as a
  PDF — on a button, never automatically.

- **Role prompts are editable** under Settings > AI deep research, with a token
  limit per role and a reset to the shipped text. An override changes what a role
  is *asked*; it cannot change what is *verified* — those checks live in code.

- **The logo goes home.** The PaperlessBrain logo and wordmark are a real link
  to the dashboard, so middle-click opens it in a new tab and "copy link
  address" works — which a click handler on a `<div>` looks identical to and
  supports none of.

- **Dictated punctuation becomes punctuation.** Saying "Komma", "Doppelpunkt",
  "neue Zeile" (or comma, colon, new line …) writes the mark instead of the
  word, in memos and in conversation mode. Only when it is meant as punctuation:
  "ein Punkt auf der Liste" stays a sentence about a point.

### Fixed

- **A research run can write about the mail it found.** A subtask is two calls —
  work the tools, then report facts against the schema — and everything the tools
  returned was dropped in between: the reporting call saw only a list of source
  names and the model's own notes. So a fact could be no better than that
  paraphrase, and a verbatim quote no better than a memory of one. Faced with 299
  e-mail hits and no text, the agent correctly refused to invent and reported
  nothing. The retrieved text now goes back into that call, as labelled excerpts
  within a fixed budget, with failed calls named but empty.

- **Mail searches are minutes faster.** A page of results was fetched one message
  at a time — fifty results, fifty round trips — and `detail=full` downloaded
  every attachment in every message to keep at most 40 000 characters of text. A
  page is now one request, full bodies stop at 256 KB, and a research run surveys
  with headers before pulling bodies for the few threads that answer the question.

- **A tool that could not run no longer proves anything.** "IMAP not configured",
  "the search host refused this request" and "no e-mails found" are three
  different sentences and used to reach a report as one: an absence. A call now
  records whether it *ran and found nothing* — which is evidence — or *never
  ran*, which is not. A failed call carries no result count, no trust and nothing
  quotable, and any gap behind it is reported as an unavailable source instead of
  a finding.

- **A German quote in the answer no longer costs a subtask everything it found.**
  `(als „M.Milbich", Bauleiter)` closed the JSON string early, and three attempts
  in a row were discarded with a schema error — after twelve tool calls that had
  found exactly the document that was asked for. The repair now asks the parser
  where it stopped instead of guessing from punctuation.

- **A German quote in a tool *call* no longer searches for nothing.** Unparseable
  arguments were replaced with an empty object, so the tool ran with no query at
  all and answered "nothing found" — with no trace of why. They are repaired the
  same way, and what cannot be repaired is refused out loud.

- **An answer cut off at the token limit says so.** A review that asked for one
  fact per e-mail across 155 of them produced an answer too long to deliver,
  three times, and the subtask was reported as unanswered. The retry now asks for
  fewer, aggregated facts, and reviews no longer demand an entry per item of a
  long list.

- **Search hits are counted where they exist and nowhere else.** Mail and
  calendar searches never reported a count, so an honest negative finding ("I ran
  this query, nothing came back") could not be verified and was thrown out — while
  a fetched web page was credited with 95 "hits" counted off its own navigation
  menu. Counts now come only from searches, and from the pagination total rather
  than the page size.

- **German text is no longer underlined as misspelt.** The browser spellchecks
  with its English dictionary; it is now switched off for every input in the app,
  not only the chat box.

- **Deleting a run asks first.** It sits next to the button that opens the run,
  and a finished run is half an hour of model time plus a report that cannot be
  reproduced. A running one is stopped before it is deleted, so it cannot write
  its next result after the row is gone and reappear in the list.

- **A dialog no longer closes itself a few seconds after opening.** The run
  list refreshes on a timer while research is under way, and anything built
  inside it — the board, a fact, the brief you were reading — was deleted along
  with it. Dialogs now live outside that list, and the refresh holds while one
  is open.

- **Research fetches through a real browser.** Journal pages, registries and
  anything behind a cookie banner returned a few hundred characters of "please
  enable JavaScript", which then had to be treated as the article. A run now
  loads pages in headless Chromium first, and a page that still cannot be read
  says so plainly instead of passing a banner off as content.

- **One set of agents instead of two.** The four v1 archetypes (retriever,
  researcher, secretary, writer) sat in the same table the new registry reads, so
  a run could be planned around an agent that has no prompt of its own and none
  of the evidence rules — the exact failure the rebuild removes. The shipped
  agents now come from one file, and an untouched v1 archetype is cleared away on
  first use. One you rewrote yourself is kept as your own.

- **A research run no longer reads a stale index.** It syncs the vault before it
  retrieves anything, so a note written minutes earlier is visible to the run
  started to act on it.

- **A run survives the tab that started it, and a restart.** Progress comes from
  storage rather than from the page, so closing the tab aborts nothing; after a
  restart an interrupted run is offered for resumption rather than silently
  restarted — each subtask costs model calls.

- **A second recording continues the memo instead of being stapled to it.** In
  the review dialog the rewrite only ever saw the new fragment, so it tidied it
  in isolation: a second heading for the same subject, a second table with the
  same columns, facts separated from the ones they belong with. The model now
  gets the memo as it stands — including your own edits to it — and returns the
  merged whole. Every failure path keeps both halves; the earlier one has
  already been reviewed and must not be lost to a model timeout.

- **Lists render without needing a heading above them.** markdown2 wants a blank
  line before a list, so "Einkauf:" followed directly by "- Milch" came out as
  one paragraph — and a `# title` at the top happened to supply that blank line,
  which is why adding one "fixed" it. The preview now enables `cuddled-lists`,
  and `break-on-newline` so a single newline is the line break the editor shows.

- **The tree shows enough of a filename to identify it.** Wider on the desktop
  (330 px) and on the phone (up to 88 vw), one step smaller in type, tighter
  rows and indentation — and the selected note wraps to its full name instead of
  ellipsising, since that is the one whose identity matters.

### Changed

- **Properties start collapsed.** They are mostly machine-managed, and the note
  is what you opened the page for. (0.7.0 had them expanded.)

- **Memo filenames are `YY-MM-DD Topic.md`**, without the clock. The name is read
  in a narrow sidebar, where every character spent on a timestamp is one the
  topic does not get; the exact time is still in the note's `created` property,
  and two memos on one day are still separated by a suffix.

- **README: the Note vault no longer compares itself to Obsidian.** Obsidian is
  the better editor and stays the recommended way to work with a large vault —
  the point of the built-in one is that you no longer need it *installed* to fix
  a typo from a phone.

## [0.7.2] — 2026-08-15

**Dictation in chat sends itself.**

With the transcription service selected as the chat microphone, you already
wait for the round trip — and then the text sat in the input waiting for you to
press send, which is a second wait for nothing. The transcript now goes straight
to the model.

That changes what the button is, so the button changed with it: press once to
record, press again to stop. Hold-to-talk cannot survive auto-send — a finger
sliding off the button would fire half a sentence at the model, and there is no
unsend.

### Changed

- **Whisper dictation submits on its own.** Only for the transcription service:
  browser dictation writes along while you speak, where "done" is not a moment
  the browser can identify, so it still leaves the text for you to send.

- **Click to record, click again to stop** — for the transcription service. The
  microphone shows a stop icon while it records.

- **The send button steps aside for the whole cycle**, recording and the
  transcription wait alike, leaving the microphone as the only control: a send
  press there can only post the half-written text the transcript is about to
  replace. It stays put in one case — while an answer is streaming that same
  button stops the stream, and taking that away would leave a running turn with
  no way out.

- Dictating while an answer is still streaming puts the transcript in the input
  instead of dropping it.

The chat microphone still inserts your words unchanged. The AI rewrite belongs
to memos and stays there — it is a second model round trip on top of the slower
half, and it has no business in a message you are composing as your own.

## [0.7.1] — 2026-08-15

**A reminder in the wrong role broke every tool call on one model.**

Two features from the last releases nudge the model after a tool has run: the
tool-use guard, which asks again when a personal question came back with no
lookup, and the answer-language reminder, which re-asserts the language right
where the German document summary would otherwise win. Both were sent as a
`system` message appended to the end of the conversation.

Ollama's OpenAI-compatible endpoint answers that with
`500 system message must be at the beginning` — but only for some models. A
model with no chat template of its own is rendered by a built-in renderer
selected by architecture, and the newer ones validate message order where the
older ones accept anything. So the same request, on the same server and the same
Ollama version, worked with one model and failed with the next. The chat itself
looked healthy right up to the moment a tool ran.

### Fixed

- **Tool calls no longer 500 on models with a strict message renderer.** The
  tool-use guard and the answer-language reminder are sent as `user` messages;
  a mid-conversation `system` message is not portable and never was. Verified
  against five local models, which now all accept the request that previously
  failed on one of them.

- **A rejected request reports the server's reason.** `raise_for_status()` gives
  status and URL and drops the body, which is where the endpoint says *why* —
  bad message order, unknown model, context overflow. The error now carries that
  message through, for both `{"error": {"message": …}}` and `{"error": "…"}`
  bodies.

## [0.7.0] — 2026-08-14

**Notes editable without Obsidian — and an answer in the language you asked
in.**

The Memory page could edit exactly two things: agent-curated facts and manual
deadlines. Everything else in the vault — to-do notes, memos, logs — was
reachable only through a shell on the server or an Obsidian client mounted over
WebDAV. Neither is something you can hand to a person with a phone.

So the module became a note editor: folder tree on the left, the note on the
right, frontmatter as typed properties above it. It is now called the **Note
vault**, because it stopped being only the agent's memory the moment it could
edit every note in the folder. This does not replace Obsidian — Obsidian is
still the better editor for a large vault — it means you no longer need it
installed to fix a typo from your phone. Both work on the same directory at the
same time, which is load-bearing: it is why an untouched property is written
back byte for byte rather than re-serialized, and why two clients editing the
same note merge instead of overwriting.

The other half of this release is a language bug worth describing honestly: an
English question about a German invoice came back in German. The rule said "do
not switch language because of a document" — but never said what to *do* with
the German summary the model had just read, and repeating what you read is the
path of least resistance. Saying "translate it" was still not enough, because
the rule sat in the system prompt while the German text sat immediately before
the answer. It is now re-asserted after the tool results, in the language you
actually typed in rather than the one the UI is set to.

### Added

- **Note explorer and editor at `/brain`.** Create, rename, move and delete
  notes and folders; edit any `.md` in a CodeMirror markdown editor with a
  rendered-preview toggle. Attachments (PDFs, images) are visible in the tree
  and can be opened read-only via `GET /api/vault/file`; there is no upload.
  `.gitignore`, `*.conflict.md`, `*.tmp` and dot-directories stay hidden.

- **Reading is the default, and the editor shows only the note.** A note opens
  rendered; the pencil switches to source. The `---` block is no longer in the
  editor at all — it is the properties panel's job, and two editable copies of
  the same bytes drift apart. The panel is expanded by default, since it now
  holds the half of the note the editor does not show.

- **Renamed: "Memory" → "Note vault"** (de: "Notizspeicher"), with a notes icon
  instead of the head. The module stopped being only the agent's memory the
  moment it could edit every note in the vault. The dashboard's module overview
  says so too.

- **The tree behaves per device.** On a desktop a click selects *and* opens —
  both panes are on screen, so there is nothing to protect. On a phone the tree
  is a drawer, and a tap that opened the note would close the drawer over the
  toolbar it was aiming for; so there the first tap only selects (outlined in
  the accent colour, with a "Selected: …" line, and the create dialogs naming
  the target folder), and any later tap on that same node opens it — no time
  limit, because Quasar reports a tap on the selected node as "unselect", which
  is exactly the signal needed. A phone also lands on the tree instead of an
  empty canvas.

- **Properties panel.** Frontmatter as typed rows: `pbrain_id` shown but never
  editable (and never *minted* here — the indexer assigns it, and a second
  identity path is the one thing this subsystem must not grow), `dont_ingest` a
  switch outside the brain folder, `tags` a chip input that shows you the
  sanitised value it stored, everything else free-form, plus add/remove and an
  "Edit YAML" escape hatch for nested maps and block scalars the row UI cannot
  represent. `pbrain_id` is hidden from that YAML too and restored verbatim
  afterwards: change it and the old index entry is orphaned while the note
  re-embeds as a stranger — the escape hatch is for properties, not identity.

- **Deferred indexing, visibly.** Autosave writes the file and stops there: no
  commit, no embedding. The dirty working tree *is* the pending queue, drained
  by the `sync_user()` that already runs at the start of every chat turn — so an
  edit is indexed before the retrieval that needs it, and a session of edits
  costs one commit instead of one per keystroke. A muted dot marks notes that
  are written but not yet indexed, and "Index now" runs the sync on demand.

### Changed

- **The fact and deadline cards are gone.** They were a second editor for a
  subset of the same files. Sharing a fact is now the `common:` property, a
  manual deadline is `kind: deadline` + `due:` — both read back into Chroma by
  sync exactly as before, so the chat tools and the dashboard are unaffected.
  `VaultBrainWriter.set_common()` went with the UI that was its only caller.

- **`vault/frontmatter.write()` is no longer the only writer.** It re-dumps the
  whole YAML block, which is fine when an agent builds the dict and destructive
  when a human owns the file: comments, key order and `2026-08-14T10:00:00`
  versus `2026-08-14 10:00:00` do not survive it. With autosave that meant
  *opening* a note would rewrite it. The new `vault/note_text.py` splits a note
  losslessly and rewrites only the keys that changed, so a save with no edits
  produces identical bytes.

### Fixed

- **An English question about a German document gets an English answer.** Two
  fixes, because the first was not enough on its own:
  - The rule told the model not to switch language because of a document, but
    never said what to do with the German summary it had just read — and
    repeating what you read is the path of least resistance. The directive now
    orders the content **translated**, names summaries and extracted fields
    explicitly, and exempts proper names, document titles and quotations.
    Werkbank roles share the directive and get it too.
  - That still lost to position: the rule sits in the system prompt, thousands
    of tokens away, while a long German document summary lands immediately
    before the model answers. So the answer language is now **re-asserted right
    after the tool results**, the same recency fix the tool-use guard already
    used. And the language is taken from **what the user typed**, not the UI
    setting — `detect_language()` reads the message, falling back to the UI
    language when it is too short to tell (a bare `#42` must not flip it).

- **The assistant no longer offers to edit notes it cannot edit.** It has always
  been able to write only its own memory — the user's notes are read-only to it
  — but nothing said so, so it would helpfully propose "shall I add that to your
  note?" and then have no way to do it. `vault_search` now states it is
  read-only and forbids the offer, `create_note` says it comments on a
  *Paperless document* rather than a note, and the memory tools say the memory
  is the agent's own. The `vault` and `memory` prompt blocks draw the same line,
  and `tests/test_tool_store_boundaries.py` fails if a future tool blurs it.

- **The voice memo's Memo/Conversation switch reads as a switch again.** Both
  halves were filled: the `color=purple` prop paints the *unselected* segments,
  and in Quasar's own Material purple rather than the brand one, so the control
  showed two clashing colours and no clear active state. The inactive half is
  now outlined only, and the active one takes the accent from the theme token
  (by rebinding `--q-primary` on the container, instead of an `!important` duel
  with Quasar's `.bg-primary`).

- **The download button on a document card works behind a reverse proxy.** It
  sent the browser straight at `PAPERLESS_URL` — which is how *the server*
  reaches Paperless, an internal address the browser either cannot resolve or
  has no session for, so an outside user got "unauthorized". The card now
  fetches server-side through the user's own session client and hands the bytes
  to the browser, keeping the filename Paperless reports. (The PDF button in the
  document dialog was always fine: it serves the app-relative `/pdftmp/…`.)

- **A Werkbank run now syncs the vault before it starts.** Workers reach for
  `vault_search` and `brain_search`, but nothing triggered a sync on that path —
  a run read whatever the last chat turn happened to index, so a note written
  minutes earlier was invisible to the task started to act on it.
  `orchestrator.run_task()` syncs once per run, before the split, and a failing
  sync is logged rather than taking the task down.

- **Editing in two places at once no longer loses either side.** Saves compare a
  sha256 of the file under the per-user lock; on mismatch a three-way merge runs
  first, so sync writing `pbrain_id` into a note you are typing in is invisible
  rather than alarming, and only a genuine overlap raises the conflict banner
  (with a diff, and reload / overwrite / save-as-copy). An external delete is
  caught too, and a note moved in Obsidian can be followed by its `pbrain_id`.
  The same lock closes a narrower hole: a write landing inside sync's
  `git add -A` … `commit` window used to be committed without ever being
  embedded, and stayed invisible to search until the file changed again.

## [0.6.0] — 2026-08-13

**Search that finds the mail, memory that knows where it lives, and a model
that admits what it does not know.**

The email tool could not find a German word. Not "found it late" — never, for
any query containing an umlaut, since the feature shipped. The cause turned out
to be smaller than any theory about Gmail's index: `imaplib` encodes string
command arguments as ASCII, so the query raised `UnicodeEncodeError` *inside the
library* and the surrounding `except` reported it as "no emails found". The
query never reached the server at all.

Vault and brain retrieval now embed where a note lives, not only what it says. A
chunk reading "change the brake pads" is ambiguous alone and unambiguous under
`To-Dos/Car.md`, so the folder and heading breadcrumb go into the vector — in
one short line, because a long header would drown out the chunk it is meant to
disambiguate.

And a model asked "what did I buy?" that answers without calling a tool did not
remember anything; it invented it. Models can now be marked per entry as unable
to use tools at all, or as required to reach for one when the question is about
the user's own data.

### Added

- **Standing chat instructions.** Settings > AI > Chat instructions is a
  per-user text box appended to every chat system prompt — for describing your
  archive (what is in it, your correspondents, how your reference numbers look)
  and how you want answers written. Capped at 2000 characters with a live
  counter, because the assembled prompt is already ~3k tokens and a local model
  has to fit the conversation into what is left.

  Deliberately additive only: the per-tool-group blocks stay in code, since they
  are calling contracts and a renamed tool there stops being called with no
  error to explain why. The block is also subordinated to the ground rules
  rather than merely appended — later prompt text outweighs earlier text, so an
  unframed user block would quietly outrank the rules that stop the assistant
  inventing document IDs, amounts and dates.

- **Per-model tool flags.** "OpenAI-compatible" describes the wire format, not
  the behaviour behind it. Each model in Settings > AI models now carries
  *Model can use tools* (off = never offered any, shown as a "no tools" badge)
  and *Require a tool for personal questions*. The second one drives a guard
  that inspects the question, never the answer: a question about the user's own
  mail, invoices or calendar is unanswerable from model weights by construction,
  so the turn is retried once with `tool_choice: required`. At most one forced
  retry per turn — a model that refuses costs one extra request, not a loop.

- **Context-aware embedding for vault and brain.** `vault/context.py` prepends a
  one-line header — `[To-Dos] Car › Brakes` — to every chunk before embedding,
  and puts folder, filename and title into metadata where they can be filtered
  and cited without touching the vector. The same schema for both collections,
  or a distance from `brain` stops being comparable to a distance from `vault`.
  Brain writes by the agent build the identical header, so a fact written now
  and the same fact re-embedded by a later reindex land in the same place.

- **Reindex on embedding-schema change.** `EMBEDDING_SCHEMA_VERSION` is recorded
  per user and compared on sync; a mismatch forces one full rebuild, then marks
  itself current so it does not run again. Also available as a manual button
  with per-file progress.

- **Preview images on web results.** SearXNG only passes `img_src` through when
  the answering engine supplies one, which is why cards were sometimes all
  illustrated and sometimes none. The top results now get their `og:image`
  fetched in parallel; every card ends with a picture or the same placeholder,
  never a gap.

- **`scripts/imap_debug.py`** — runs one search against a real account with the
  IMAP traffic visible. The email path has no other way to be checked end to
  end: credentials are encrypted per user, the server is remote, and the
  interesting failures are invisible from the outside.

### Changed

- **The response language follows the user, not the interface.** The old
  directive said "always respond in *X*, regardless of…", which conflated two
  different rules. Keeping a German invoice from dragging the reply into German
  is right; overriding the language the *user* writes in is not — a German
  question in an English interface is the normal case here. Models that follow
  instructions literally obeyed the old wording and answered German questions in
  English, while looser ones ignored it and did the sensible thing. The
  instruction was at fault, not the models. Documents still get no vote.

- **Voice memo audio is never written to disk.** Failed recordings used to be
  parked under `data/memo_failed/` and the path named in the error. It was meant
  to make a failure recoverable; in practice it accumulated the user's voice in
  a folder nobody looks at and put a filesystem path in front of the one person
  who could not use it. The audio is dropped and the notice says what went wrong.

- **"Max. tool calls" is now "Max. model rounds".** It always capped agentic loop
  iterations, and one iteration can fire several tool calls in parallel, so 40
  meant 40 model round-trips and potentially far more calls. The chat badge shows
  both: `search · 3/40 · 7 calls`.

- **Gmail accounts are detected by capability, not hostname.** `X-GM-EXT-1` in
  CAPABILITY rather than "does the host contain 'gmail'", so custom-domain
  Google Workspace accounts get Google's own index too.

### Fixed

- **Email search found nothing for any query containing an umlaut.** `imaplib`
  encodes str command arguments as ASCII (`IMAP4._encoding`), so the query
  raised `UnicodeEncodeError` inside the library on all three paths — X-GM-RAW,
  `SEARCH CHARSET UTF-8` and the ASCII fallback — and the surrounding `except`
  made it indistinguishable from an empty result. Criteria are now built as text
  and handed to `search()` as bytes with `CHARSET UTF-8`.

  Two further faults surfaced on the first live run and are fixed as well: Gmail
  answers `OK` to 8-bit inside quotes and then matches nothing, so non-ASCII is
  sent as an IMAP literal — the only form RFC 3501 defines for it; and results
  came back oldest-first, so a search for a recent order returned mail from 2011.

- **Folder names with umlauts could not be selected.** IMAP carries them in
  modified UTF-7, so `Bestellvorgänge` arrives as `Bestellvorg&AOQ-nge`. Names
  are decoded at the tool boundary and re-encoded before `SELECT`: the model
  never sees the encoded form and never has to produce it.

- **Mail bodies lost the words that were being searched for.** Payloads are now
  decoded through quoted-printable/base64 (`Drehmomentschl=C3=BCssel` matched
  nothing), and HTML bodies are flattened keeping `<img alt>` text and link
  slugs — shop mails carry the full product name there long after the visible
  subject has been truncated.

- **Whisper's invented transcripts are discarded.** A short recording of silence
  came back as a fluent, structured slab of memorised broadcast boilerplate —
  the stock-phrase list cannot catch those, since they are long and never the
  same twice. The guard is arithmetic instead: speech has a maximum rate, so a
  recording only holds so many characters. Both constants are slack (12 kbps
  assumed against the 24–64 browsers write; 25 chars/s against fast speech at
  ~20), so a real 30-second memo comes out about four times under budget while
  the 1200-character transcript from under two seconds of audio was ten times
  over it.

- **A mis-tapped memo button reads as "nothing was recognised", not an error.**
  Recordings too small to hold speech never reach the transcription service, and
  a service failure on a few seconds of audio reports the plain message rather
  than the raw 500 — the two are indistinguishable from where the user sits and
  the remedy is the same. A failure on a longer recording keeps the real error.

- **The memo dialog kept its old text after saving.** NiceGUI sends nothing when
  an assigned value equals its Python-side copy, and the reset that runs on close
  had already set it to `""` while the browser still showed the transcript — so
  the reset on reopen was a silent no-op. Reproduced and fixed against the real
  dialog under Playwright.

- **Tool calls went missing from the thinking log.** The label was written onto
  the last existing entry, so several tool calls in one iteration overwrote each
  other and only the last survived; a tool call arriving before any thinking text
  was dropped entirely. The trace dialog had them all along, which is what made
  the two disagree.

- **Chat settings reset themselves on "New chat".** Tool group toggles and the
  iteration cap were reset to defaults while the settings panel kept rendering
  the user's values — so the next conversation silently ran with 16 rounds and
  the default tool set no matter what was on screen.

## [0.5.0] — 2026-08-10

**Voice memos get a voice of their own, and the phone gets its screen back.**

Dictation is no longer wired to assumptions. The language you speak is now a
setting rather than a guess derived from the interface language — an English UI
with German dictation is the normal case, not an edge case — and it drives both
the transcription service and the browser's own recogniser. Which of those two
engines the chat microphone uses is likewise a preference: one recognises far
better, the other writes along while you speak, and no server can decide that
for you.

The mobile pass was measured, not eyeballed. Wide markdown tables now scroll
inside their bubble instead of dragging the conversation off-screen; long model
names truncate instead of walking out of their card; settings are grouped into
seven collapsible sections instead of fifteen equally distant cards. Each of
those had a cause that reading the CSS did not reveal — a Quasar scroll area
that sizes itself to its widest child, a flex minimum that outranks a maximum, a
column that sizes labels to their own content — so the fixes were verified by
rendering the real pages at 390px and measuring them.

### Added

- **The mic in chat can use either engine.** Settings > Voice memos now offers
  *Transcription service* (Whisper, default) or *Browser dictation* (Web Speech
  API) for the chat input's microphone. Whisper recognises far better but says
  nothing until the round trip returns; Web Speech writes along while you speak.
  Which trade-off is right is a preference, not something the server can decide.
  Whichever engine a browser cannot provide falls back to the other one.

- **Dictation language is its own setting.** The language you speak is not the
  language you read the app in — an English interface with German dictation is a
  normal combination, so it cannot be derived from the UI language. One setting
  drives both engines: it is sent to the transcription service (overriding
  `WHISPER_LANGUAGE` per user) and it sets the browser's recognition language,
  which otherwise defaulted to English and dropped every German word.

### Changed

- **A PWA switched away from no longer reloads on return.** `reconnect_timeout`
  goes from 30 s to 5 min, so a suspended phone tab reattaches to its existing
  session instead of being rebuilt from scratch — the half-typed message, the
  open document and the streaming answer survive. NiceGUI derives the socket
  keep-alive from that same number, which would have pushed pings past nginx's
  `proxy_read_timeout`; `_keep_pings_short()` in `main.py` pins them at 25 s/20 s
  so the two settings stay independent.
- **The memo status line names the phase it is in.** Recording, transcription
  and the AI cleanup are three different waits; the line said "Transcribing …"
  through the last two of them. The rewrite is now its own route
  (`POST /api/memo/rewrite`), so the dialog flips to "AI is tidying it up …" the
  moment the transcript is back. A failed rewrite keeps the raw transcript
  rather than losing the recording.
- **Settings are grouped into collapsible sections** (General, AI, Documents,
  Search & memory, Voice memos, Connections, Backup). Fifteen cards in one
  column put everything equally far away.

### Fixed

- The chat microphone's Web Speech recognition was pinned to `de-DE`. It now
  follows the dictation-language setting (see above) rather than either a
  hardcoded locale or the interface language.
- **Wide markdown tables scroll inside the chat bubble** instead of stretching it
  off-screen. Two independent causes, both fixed:
  - Quasar's `.q-scrollarea__content` is absolutely positioned with
    `min-width: 100%`, so the message list's content box grew to the max-content
    width of the widest thing in the conversation. Every bubble's `max-width: 85%`
    then resolved against *that*, and the list scrolled sideways rather than the
    table scrolling inside its bubble — which is why nothing appeared to overflow
    the screen. `.chat-messages-scroll .q-scrollarea__content` is now capped, the
    same fix the results panel already had. Measured at 390px: content box
    892px → 388px, bubble 704px → 275px.
  - A flex item's automatic `min-width: auto` is its content width, and min-width
    beats max-width, so the bubble's cap lost against a `max-content` table. The
    bubbles and `.chat-md` now carry `min-width: 0`.
- **Chat bubbles use more of a phone screen.** Below 768px the message list's
  gutters go 16px → 8px, the bubble cap 85% → 92%, and the bubble's own side
  padding 14px → 10px. Measured at 390px, an assistant bubble's content width
  goes 276px → 293px and the list itself 358px → 356px of usable width with far
  less waste around it. Both bubbles keep a visible offset, so left-aligned
  assistant and right-aligned user still read at a glance. Desktop is unchanged.
- **Table columns are no longer sized by their heading.** Inside a bubble the table
  is laid out at min-content, and `.chat-md`'s `overflow-wrap: anywhere` made a
  cell's minimum one character — so a narrow heading like "Ort" rendered
  "Karlsruhe" as stacked pairs of letters. Cells now wrap at word boundaries with
  a `6rem` floor. Measured at 390px on a five-column table: 4rem still broke
  "1.240,00 EUR" over two lines, 6rem put every value on one line for 509px of
  scroll, and 8rem only widened the scroll. Long prose in a cell still wraps.
- **Long model names no longer walk out of their settings card.** The labels had
  `text-overflow: ellipsis` all along, but `ui.column()` sets
  `align-items: flex-start`, which sizes a child label to its own content — there
  was no width to truncate against. Adding `w-full` is what makes the ellipsis
  work. Measured on the real page at 390px: the AI models card held 442px of
  content in 278px of card; now 236px in 236px.
- **Long strings no longer widen settings cards on a phone.** Vault paths, model
  ids and URLs in hints have no spaces, so a browser treats each as one
  unbreakable word; they now wrap or ellipsise.

## [0.4.0] — 2026-08-09

**Voice memos.** Hold the microphone button in the header, speak, and the
recording is transcribed, tidied into structured Markdown, shown to you for
review, and filed into your vault as one Markdown file per memo — searchable in
chat like any other note.

The organising decision: **the button is the routing decision.** Memo capture
never goes through tool selection. There is no `create_memo` tool and no trigger
phrase, because `remember_fact`, `create_deadline` and "note to myself" are
near-synonymous at the language level — anything in `TOOL_DEFINITIONS` competing
with them would misroute a memo into the brain, or a deadline into a note.
Pressing the button is what tells the app which one you meant.

Transcription is **bring-your-own-endpoint**, the same principle as the chat
model registry: no bundled speech model, no new runtime dependency, no hardcoded
provider. Point `WHISPER_URL` at anything with an OpenAI-compatible
`/v1/audio/transcriptions` endpoint. An empty URL hides the feature everywhere
rather than failing at the first press.

### Added

- **Voice memos** (`services/transcription.py`, `services/memo_service.py`,
  `vault/memo_writer.py`, `app_ui/memo_dialog.py`, `app_ui/memo_routes.py`).
  One memo = one file in `MEMO_SUBFOLDER`, named `YYYY-MM-DD HHMM Topic.md`.
  Deliberately not an append-only journal: `vault/sync.py` re-embeds *every*
  chunk of a changed file, so appending would re-embed the whole history on
  every memo. Memos are vault notes, not brain facts — chunked, in the `vault`
  collection, found by `vault_search`.
- **Conversation mode.** A Memo/Conversation switch in the dialog turns a
  recorded dialog into speaker turns:

  ```markdown
  **Speaker 1:** The quote lands at 14,200 including the worktop.

  **Speaker 2:** And the deadline?
  ```

  The labels come from the transcription service, never from a model — the app
  asks for `response_format=verbose_json` and reads the per-segment `speaker`
  field, because speaker labels do not exist in the flat `text` field. Asking an
  LLM to attribute turns it was not given is fabrication, so the rewrite prompts
  forbid it. A service without a diarizer returns no such field and you get an
  ordinary transcript, no error. Diarization is unsupervised: speakers are
  numbered (renumbered by who speaks first, since the diarizer numbers by
  clustering order and a transcript opening at "Speaker 3" reads like a bug),
  never named. A single detected speaker drops the labels entirely.
- **Audio file upload.** The dialog accepts an existing recording — wav, m4a,
  mp3, ogg, flac — for memos made on a phone's own voice recorder. It shares one
  code path with the recorder (`transcribe_payload`), so the size cap and the
  silence guard cannot be skipped by either entry point.
- **Swipe to lock.** Drag the record button up 48 px while holding and the
  recording continues with your thumb off the button; the next tap stops it. The
  pointer is captured for the gesture — without that it leaves the button a few
  pixels into the swipe and the move events stop arriving.
- **Typed memos.** The dialog works with no microphone at all, which keeps the
  whole path usable without HTTPS (browsers block `getUserMedia` outside a
  secure context).
- **Extended thinking on the Anthropic backend.** `ClaudeChatBackend` never sent
  a `thinking` parameter, so reasoning was never *requested* — the UI only
  rendered thinking a model emitted unprompted. Claude therefore never thought,
  and a hybrid model like MiniMax M2 only sometimes did. Now a per-model
  three-state setting with a token budget; enabling it pins temperature to 1, as
  the API requires.
- `CONVERSATION_MAX_UPLOAD_MB` (200) and `CONVERSATION_MAX_SECONDS` (3600) — a
  meeting is not a memo, and the memo caps would cut it off mid-sentence.
- Voice-memo settings section, a dedicated **memo cleanup model** (a short,
  strictly formatted job — a small local model is usually enough, even if you
  chat with Claude), and both carried by the settings export/import.
- 30 tests across transcription, turn assembly, the shared upload helper, the
  memo writer and the silence guard.

### Changed

- **The chat mic uses Whisper when configured**, falling back to the Web Speech
  API. Noticeably better on German dictation, at the cost of no live preview
  while you talk. It inserts the **raw** transcript — you are composing your own
  message, and running it through the memo rewrite would put words in your mouth.
- Documents dialog and dashboard read `a.get("deadline") or "—"` rather than a
  dict default.

### Fixed

- **Whisper hallucinates on silence.** It does not return an empty string for
  non-speech — it returns a confident stock phrase ("Vielen Dank für's
  Zuschauen!"). An accidental press would otherwise file a completely genuine
  looking memo about nothing. `looks_like_silence()` is the guard; an
  `if not text` check is not sufficient.
- **Extended thinking dropped the block signature.** `_block_to_dict` did not
  preserve `signature` on thinking blocks, which the API verifies when one is
  replayed alongside `tool_use` — this would have failed the second iteration of
  every agentic loop once thinking was enabled.
- **A dateless action rendered as "None".** `.get("deadline", "—")` never fired
  its default because `action_dedupe` writes an explicit `None`.
- **The memo dialog's status line stuck on "Transcribing …".** The recorder
  script writes the label straight into the DOM, so Python's copy of the prop
  never changed and assigning the same value back produced no update. The label
  is now owned by one side only.
- **A long conversation pushed Save and Discard off-screen.** The card had no
  height ceiling, so an autogrow textarea grew it past the viewport. Capped at
  `88dvh` with the transcript as the only scrolling child — `dvh` because on
  mobile `vh` ignores the browser's collapsing toolbar, which is exactly where
  the buttons went missing.
- **A memo could fail because of the *brain* folder.** `create_memo` called
  `ensure_user_dirs()`, which creates a directory a memo does not need. Vault
  directory creation is also no longer fooled by a bind-mounted or FUSE-backed
  mount, where an existing directory can answer `EPERM` instead of `EEXIST` and
  `exists()` can report `False` when the mount refuses the `stat`. A genuine
  failure now names the mount instead of surfacing a bare errno.

## [0.3.0] — 2026-08-03

A visual discipline pass over the whole UI, plus three fixes that landed after
`v0.2.0` and had not yet shipped in an image.

The organising rule, now recorded as an invariant in `CLAUDE.md`: **colour
encodes state, not identity.** Tag chips are the single exception — their hue
comes from Paperless, the user assigned it, and it is what makes tags groupable
across documents at a glance.

### Fixed

- **Sync log went blank mid-run.** The log was appended straight to the dialog
  column, so a websocket drop — routine on a document that takes twelve minutes
  — swallowed every later line. The page froze on whatever it had received and
  looked like a hung sync while the task ran to completion server-side.
- **A slow Paperless could abort a running sync.** The metadata map refresh ran
  on httpx's 5 s default timeout, which a Paperless busy with its own consumer
  exceeds. The resulting `ReadTimeout` propagated into the caller. It now has a
  30 s timeout and serves the previous maps when a refresh fails.
- **Buttons and checkboxes rendered blue.** Quasar's `primary` was never set, so
  it stayed the stock blue, and `ui.button` defaults to `color='primary'`. The
  rule `.bg-primary{…!important}` then beat the `bg-purple-700` classes the
  pages set — twenty buttons read purple in the source and rendered blue on
  screen. `primary` is now the brand purple.
- **Sentence case never rendered.** Quasar ships `text-transform: uppercase` on
  `.q-btn` and `.q-tab`, so editing a label string had no visible effect.
  Overridden once, globally.
- **Deadline list buried everything actionable.** Upcoming deadlines were sorted
  descending from the furthest future date, putting a 2064 pension date above
  anything due this month.
- **"Show all" crashed the deadline table.** The button lives inside the
  container its own handler clears, so the follow-up `ui.run_javascript` could
  not resolve the client through the deleted slot.
- **Relevance was reported inverted.** The figure shown was a raw ChromaDB
  cosine *distance* — lower is better — displayed under a "Relevance" heading
  and sorted ascending, so a correctly ordered list read as least-relevant
  first. It is now converted to a percentage and hidden by default.
- **Unreadable text on filled buttons.** Light-purple labels on the accent
  background measured 3.2:1, below WCAG AA. Now white.
- **Progress ring read as complete at 98 %.** `stroke-linecap="round"` added
  8 px of cap against a ~5 px gap.

### Changed

- **Tag chips** keep their Paperless hue but are clamped to a fixed perceptual
  lightness in OKLCh, so no tag can outshout another. Cards show at most four,
  sorted alphabetically so the visible set is stable across renders, with the
  remainder behind a muted `+N` that expands on click.
- **`Actions` is now `Action required`**, moved out of the tag row onto its own
  line with warning semantics. A noun did not say what was being asserted, and
  system state does not belong among the user's own tags.
- **Icons are monochrome.** Nav, card actions, dashboard footers and section
  headers all inherit the neutral text ramp. The only coloured icons left encode
  state: sync-running, no-model-configured, task done, and the pinned marker.
- **Purple means two things**, the active selection and the user's own input.
  Neutralised elsewhere: document ID links, model and backend select borders,
  calendar deadline fills, relevance badges, and the per-user identity hue that
  used to colour document owners.
- **The active nav item is marked** with the accent plus an underline, so the
  state survives a greyscale screenshot and colour-blind viewing.
- **A document card opens from its body**, which retired the preview icon. Three
  icons per card across eight cards is a lot of competing targets.
- **Suggestion chips** use icons from the app's own set instead of emoji, read
  in sentence case, and fade at the scroll edges rather than clipping a chip
  mid-glyph.
- **Deadlines** list upcoming first, nearest first, then overdue most-recently
  missed first. The overdue counter click-throughs to a filtered worklist.
- **The calendar** marks a deadline with a dot under the date instead of a
  saturated fill.
- **The sync status card** drops the progress ring — `461 / 467` and
  `98 % indexed` already sat beside it — and its labels are sentence case
  (`Paperless-ngx`, `Brain vault`) with monochrome sync, log, vault and dream
  icons.

### Added

- `SHOW_RELEVANCE_SCORES` — debug flag, off by default, surfaces retrieval
  scores on result cards and in the detail dialog.
- `app_ui/tag_style.py` — the single path for rendering a tag chip, with the
  Paperless colour map cached for 15 minutes, primed at startup and invalidated
  on manual sync.
- Unit tests for the colour clamp and the relevance direction.
- A UI visual discipline section in `CLAUDE.md`, plus the two task documents the
  pass was worked from under `docs/`.

### Documentation

- Install instructions no longer require cloning the repository.

## [0.2.0] — 2026-08-02

First semantically versioned release. See the
[release notes](https://github.com/vailsen/paperless-brain/releases/tag/v0.2.0).

[Unreleased]: https://github.com/vailsen/paperless-brain/compare/v0.20.0...HEAD
[0.20.0]: https://github.com/vailsen/paperless-brain/compare/v0.11.0...v0.20.0
[0.11.0]: https://github.com/vailsen/paperless-brain/compare/v0.10.1...v0.11.0
[0.10.1]: https://github.com/vailsen/paperless-brain/compare/v0.10.0...v0.10.1
[0.10.0]: https://github.com/vailsen/paperless-brain/compare/v0.9.4...v0.10.0
[0.9.4]: https://github.com/vailsen/paperless-brain/compare/v0.9.3...v0.9.4
[0.9.3]: https://github.com/vailsen/paperless-brain/compare/v0.9.2...v0.9.3
[0.9.2]: https://github.com/vailsen/paperless-brain/compare/v0.9.0...v0.9.2
[0.9.0]: https://github.com/vailsen/paperless-brain/compare/v0.8.1...v0.9.0
[0.8.1]: https://github.com/vailsen/paperless-brain/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/vailsen/paperless-brain/compare/v0.7.2...v0.8.0
[0.7.2]: https://github.com/vailsen/paperless-brain/compare/v0.7.1...v0.7.2
[0.7.1]: https://github.com/vailsen/paperless-brain/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/vailsen/paperless-brain/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/vailsen/paperless-brain/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/vailsen/paperless-brain/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/vailsen/paperless-brain/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/vailsen/paperless-brain/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/vailsen/paperless-brain/releases/tag/v0.2.0
