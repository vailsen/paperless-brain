---
paths:
  - "pipelines/**"
  - "services/page_images.py"
  - "services/picture_context.py"
  - "services/vision.py"
  - "services/docling_reader.py"
  - "services/number_check.py"
  - "services/line_check.py"
  - "services/scan_quality.py"
  - "services/text_layer.py"
  - "services/table_text.py"
  - "services/script_drift.py"
  - "services/action_dedupe.py"
  - "services/sidecar_service.py"
  - "services/ingest_*.py"
  - "services/glossary.py"
  - "services/doc_image_service.py"
  - "app_ui/ingest_*.py"
  - "app_ui/chat_images.py"
  - "app_ui/doc_image_routes.py"
  - "app_ui/glossary_dialog.py"
  - "app_ui/document_dialog.py"
  - "app_ui/title_rename_settings.py"
  - "app_ui/reingest_settings.py"
  - "app_ui/markdown_extras.py"
  - "config/prompts*.py"
---

# Ingestion, pictures, glossary, formulas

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
  records the profile it was read with (`ingest_profile`). **New installs start with Hybrid**;
  an archive that was read before keeps its profile and its admin is asked once, on the dashboard
  (`settle_default` at app start, `switch_notice`; decided 2026-12-29: Docling may land on this
  server's CPU, so never switched silently). A profile is not part of
  `PROMPT_VERSION`: switching it re-ingests nothing.
- **Ingestion lives in the dashboard's documents card** (`app_ui/ingest_control.py`, run
  `pipelines/ingest_job.py`; "reading" is the UI's word for ingestion, 2026-12-18), not an
  unlabelled sync icon: the lines "Document inbox" and "Reading queue" with their counts and a button
  each, then "Reading run" and **"Overview", always there** — the dialog opens any time,
  with a one-line state (read / new / outdated / hybrid / vision only / rescan recommended).
  Tabs New (all ticked) / Outdated (none ticked) / **Read** (every document already read: how —
  version, Hybrid with pages by vision or Vision only, profile, outdated, rescan — and when, the
  sidecar's date; tickable with the grant, so **any** read document can be read again, not only
  outdated ones), a filter over title, correspondent and that line (tick "This page" — the
  table's page as sorted, Quasar's `computedRows` — or "All n", every row it lets through on
  every page; hidden rows keep their tick), thumbnails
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
- **The model loads while Docling works** (`ingest_job._run` → `vision.warm_up`, a task at the
  run's start): one tiny request (OpenAI-compatible: `max_tokens: 1`; Ollama: thinking off; a
  cloud model: none), tracked like every request, never fatal; the log says when the model was
  ready. A sleeping host wakes with it.
- **Docling may read ahead** (admin switch "Docling reads ahead", `werkbank_settings.docling_ahead`,
  default off; only with a remote Docling): `hybrid_read.DoclingAhead` converts a document's runs in
  the background — the next document's start once this one's are done (`after`, one document at
  a time at docling-serve), at most `AHEAD_MAX_RUNS` held. `read(ahead=)` takes them; a run it
  lacks (cancelled, failed ahead) it converts itself, a failed conversion still routes to vision.
  Off by default because the code cannot tell whether Docling shares the model's card (memory).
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
- **Titles are links** (`data-pb-open`, `ingest_control._OPEN_DOC_JS` → `ingestion_card(open_doc=)`):
  the overview's tables and the run view's documents open the document dialog on top. The
  overview has an **ID** column and a **Reading history** tab (`ingest_stats.history`, every
  recorded reading, failed ones too, of documents the user can see — the stats file holds ids
  only, the tab keeps those in the user's catalogue). From `WIDE_FROM` *begun* documents the run
  view's time axis grows per begun document (a 100-document run starts narrow). The document rows
  scroll in their own box (`pb-rv-follow`, both ways — never the dialog; the log folds below it),
  which follows the newest: the axis' right end and the last begun row
  (`_FOLLOW_NEWEST_JS`), each way let go when the user scrolls away, taken up again once the
  newest is back in view. Name and info stay sticky.
- **Crossed-out text is `~~…~~`** (`PROMPT_VERSION` 0.9, `_never` step: which old page has a
  strike cannot be told). Vision prompt: copy it where it stands, then its replacement; never a
  value in tables, actions, references or the summary. The document reading prompt says the
  same (no `DOCUMENT_PROMPT_VERSION` bump: only new readings carry `~~`). `label_refs` drops
  struck values in code; the document dialog shows them as `<s>`, `MD_EXTRAS` has `strike`.
  Docling's OCR cannot see a strike — only vision pages carry it.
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

- **Docling ships with the app; the admin picks where it runs** (`services/service_setup.py`, Admin >
  Document reading). Remote (docling-serve): every page goes there. Off: every page goes to vision.
  On this server: in the app on the CPU, its models downloaded when picked, one run at a time, at most `LOCAL_RUN_MAX` pages and holding `pdfium_lock` (pdfium is not thread-safe). The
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
  label, then every value — so "Kennz.: KA-AB 123" lost its pairing. Inside a `key_value_area` /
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
- **A chart's tick labels are dropped, a page in glyph codes goes to vision** (`HYBRID_VERSION`
  4, #993): inside a picture Docling classes as a chart, a text that is one plain number, has
  no letter or digit, or is at most two characters (ticks, markers, RapidOCR's "七 中 日" for
  plotted symbols) is deleted (`docling_reader.prune_chart_labels`) and never restored from the
  layer; axis titles, legend, dates and values with units stay; a drawing's numbers stay
  (dimensions). A page whose characters mostly have no Unicode mapping
  (`text_layer.unmapped_share` > `UNMAPPED_MAX`: a Type 3 font without ToUnicode, measuring
  software's charts — Docling read "0121341 567 910111213" with parse score 1.0) goes to vision
  and gives no spelling reference. 3 → 4 is scoped (`sidecar_service._hybrid_outdated`): only
  sidecars with a chart on a Docling page; a glyph-code page cannot be told from its text.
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

### Long documents

`pipelines/doc_reading.py` (`plan`, `outline`), admin setting "Read in full up to (pages)"
(`werkbank_settings.full_read_pages`, default 30; 1 page = 2 500 characters, 0 = no limit).

- **Measured in text, not sheets.** Above the limit the document reading sees only the beginning
  (60 % of the limit, at least page 1) and the end (15 %, at least the last page). Docling, vision
  and embedding still cover every page — only the summary/actions/references reading is cut.
- **Actions and references the page pass found between them are dropped**; the form's
  "label: value" identifiers of every page still join in code (`cross_ref_index.complete`).
- **The summary of a long document** comes from the excerpt's page summaries plus the headings of
  all pages (`outline_text`, evenly spread when too many); the sidecar keeps `excerpt` and
  `outline`, and the chat's document details show the outline instead of every page summary.
- **Re-ingest** is scoped: a hybrid sidecar is outdated when `plan(...).long` disagrees with its
  `excerpt` (`sidecar_service._read_as_excerpt`) — changing the limit re-reads only documents
  that cross it. No prompt version bump.
