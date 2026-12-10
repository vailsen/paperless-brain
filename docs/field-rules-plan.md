# Custom fields and field rules — plan

Status: built (2026-12-10), Phases 0–5. What differs from the plan below:

- **Phase 0 found** that `bulk_edit modify_custom_fields` runs as a background
  task (its result is not readable right after), so writes are read-merge-PATCH
  with an `expect` check (`PaperlessClient.update_custom_fields`, raising
  `FieldConflict`). `custom_field_query` works (`exact`, `icontains`,
  `exists`, no `iexact`), but the app filters in memory over the catalogue, where
  values compare in every spelling.
- **Field values are not in the cross-reference index** yet: `search_exact`'s
  `text`, the browser's quick filter and the quick switcher read field values
  directly, which covers finding a document by its value; linking documents by
  a hand-typed field value is left for later.
- **Fields on browser cards** (opt-in) are not built; the document dialog shows them.
- **Pattern chips are shown, not edited**: the slots are inferred from the
  examples (add an example to widen a slot) and an expert regex replaces them.
- **"Make a field rule"** sits in the browser's reference filter (a Library
  group's name opens the browser filtered to it, so it is one tap from there too).
- Between two slots of the same kind (two digit runs) something must stand —
  else "2026" matched as "202" + "6".

Two parts, in this order:

1. **Custom fields become part of the app.** Today PaperlessBrain neither reads nor
   shows nor searches Paperless custom fields — `LIST_FIELDS` leaves them out,
   `PaperlessDocument` has no slot for them, no tool prints them. Whatever a user
   typed into a field in Paperless is invisible to the chat and the browser. This
   is worth doing on its own, rules or not.
2. **Field rules** fill custom fields from what ingestion already extracted, in
   code, per user. The motivating case is a test report number ("VS 2026/111",
   "VS2026/111", "VS26/111", "VS 2026/111-E") — but nothing in the mechanism knows
   about test reports. An order number, a customer number, a contract number, a
   serial number, an inspection date are the same rule with other inputs.

## Principles

- **Universal by construction.** No rule, nothing happens. A rule is configuration
  of one user, like the glossary or the source tag; the code holds no domain
  knowledge. Every Paperless field type is handled by type, not by name.
- **No model.** Values come from the sidecar (the extraction that already ran) and
  are chosen by code. No `PROMPT_VERSION` step, no re-ingest, a rescan of the whole
  archive costs seconds per thousand documents. ("What needs no model is a button,
  not a tool.")
- **No value beats a wrong value.** When code cannot tell which of several matches
  is the document's own, the field stays empty and the preview says why — the same
  rule the citations follow.
- **A value the user set is never touched.** Not overwritten, not cleared, not
  "corrected". A value the user removed is not written again.
- **Only existing custom fields.** A rule targets a field that already exists in
  Paperless and that the user's token can see. Creating a field stays in Paperless:
  a field is global (every user sees it) and needs its own permission there; a
  per-user rule creating global objects is the wrong direction.
- **The user's token writes.** Never the superuser's: it would write into documents
  the rule's owner cannot even see (the reason `title_rename` takes the user's
  client).

### About the "read-only on Paperless" rule

That invariant belongs to the **proactive system** (worker, findings, sweeps): it
never writes to Paperless. Field rules are not proactive — they run in the app,
started by the user (saving a rule, a sync, a rescan), like AI titles and the text
write-back. The worker is not involved. CLAUDE.md gets one line making this
explicit, so nobody reads the proactive invariant as forbidding this feature or,
the other way round, moves field rules into the worker.

---

## Part 1 — custom fields everywhere

### Reading

- `PaperlessClient`: the custom field definitions (`GET /api/custom_fields/`: id,
  name, `data_type`, `extra_data` — select options, currency) join the name maps
  (`_fetch_maps`, same TTL, same per-token cache — field permissions are per user
  in Paperless). `custom_fields` joins `LIST_FIELDS`.
- `PaperlessDocument.custom_fields`: a list of `FieldValue(field_id, name, type,
  value, display)`. `display` is what a human reads: a select's option label (the
  API gives the option id), a document link as its titles (resolved lazily,
  through the user's client), money as "12,50 EUR", a date in the user's format.
- An empty instance (field attached, value null) is kept as such: "attached but
  empty" is information for the write policy (Part 2).

### Showing

- **Document dialog:** a "Fields" block under the metadata, name → value. Not in
  the tag row (tag row = tags only, see UI discipline). Editing a field from the
  dialog is a later step; showing comes first.
- **Browser card:** at most two fields, muted, below the tags (setting: which
  fields show on cards — default none, so nothing changes for a user who has no
  use for them).
- **Quick switcher (Ctrl/Cmd+K):** a field value finds its document
  ("VS 2026/111" → the report), compared in the compact form
  (`cross_ref_index._normalise`).

### Filtering in the browser

- A facet per field the user's catalogue actually uses (`doc_facets`, facet key
  `f:<field id>`), values by type: string/select → the value; date → year/month
  like `created`; number/money → none (too many values), filterable through the
  quick filter only. Fields with more than ~50 distinct values get the search box
  the tag facet has.
- The quick filter (`Filters.text`) also matches field values.

### Chat tools

- `get_document_details` prints the fields ("Fields: Versuchs-Nr.: VS 2026/111;
  Prüfdatum: 2026-03-04"). Paperless data, so cited like metadata, never as page
  text.
- `search` / `search_exact` results print the fields on the hit's metadata line
  (only non-empty ones, cut at a few).
- `search_exact` gets a parameter `field`: `{name, value}` (value optional = "has
  this field"). Names resolve like correspondents (`_resolve_names`, with the
  existing-names hint on a miss). Filtered in memory over the catalogue
  (same as the browser) unless Phase 0 confirms the server supports
  `custom_field_query`; then that, as a pre-filter.
- `search_exact`'s `text` also matches field values (it already matches the
  cross-references): "VS 26/111" finds the document whose field says
  "VS 2026/111".
- Each tool description gets one clause, no prompt rule (`test_chat_slim_prompt`).

### The cross-reference index

Field values become references of their document (label = field name) in
`cross_ref_index.complete`: documents sharing a value link
(`get_related_documents`, the Library's reference groups, facet `r`). For a value
a rule wrote this adds nothing (it came from the references); for a value the user
typed by hand it is new information.

### Not in this part

- **Embeddings / chunk header.** A field value in the chunk header would make
  every write a rechunk and changes every embedding (`HEADER_VERSION` step,
  eval rerun). Identifiers are served better by `search_exact`. Revisit only with
  the eval harness.
- **Expert scope by field.** Possible later (`Scope` dimension), not needed now.

---

## Part 2 — field rules

### A rule

| Part | Meaning |
|---|---|
| **Field** | An existing custom field (picked from the user's visible fields; one rule per field per user) |
| **Pattern** | The shape of a value: built from examples, editable as tokens (below) |
| **Labels** | Words that mark the value as *this* field ("Versuchs-Nr.", "Prüfbericht Nr.", "Test No.") — optional |
| **Not after** | Words that mark a match as a *mention*, not the document's own value ("siehe", "Bezug", "Vorgänger", "replaces") — optional |
| **Label mode** | `required` (only labelled matches count), `preferred` (default: labelled first, then the title, then the document's only value), `off` (pattern only: the title, then the only value) |
| **Takes** | `own` (one value: the document's own) or `all` (every distinct value; string/longtext fields only, joined by ", ") |
| **Canonical form** | How a found value is written (below) |
| **Scope** | Optional: document types / tags / correspondents, with expert-scope semantics (`Scope`, any-of within, AND across). Empty = every document the user can edit |
| **State** | `draft` (never writes) → `active` → `paused` |

Stored per user in `data/field_rules/<user>.json` (rule id, revision, the fields
above). Not in the vault: a rule is app configuration, like the title template.

### The candidates — where values come from

Every source a sidecar has, each candidate carrying where it was found:

1. **`cross_refs`** — the model's labelled identifiers, plus the form's own
   "label: value" pairs `cross_ref_index.complete` adds. Label = the extracted
   label.
2. **Page text** (`pages[i].page_text`) — the pattern is run over every page.
   This is what catches a value the model did not list as a reference, and the
   only source for rules over things that are no identifier (a date after
   "Prüfdatum").
3. **Tables** (`pages[i].tables`) — each cell; label = its column header (or row
   label for a two-column key/value table).
4. **The Paperless title** — label none, but marked `in_title`.

Not the Paperless `content` (it is the text write-back of the same pages, or
Tesseract's, which is worse) and not picture descriptions (a model's words).

A candidate: `(value_raw, value_canonical, source, page, line, label_found,
negated, in_title)`. The same canonical value found five times is one value with
five occurrences.

A document without a sidecar (not ingested yet) is skipped, not judged: the sync
that ingests it applies the rules afterwards.

### Pattern + label — how they combine

The pattern says *what a value looks like*; the label says *that it is this
field's value*. Matching runs the pattern, then looks for a label **next to** each
match:

- **Same line, before the value**: the text between the line's start (or the
  previous value) and the match, at most ~40 characters, holds a label, and only
  separators/colon/"Nr." stand between label and value. "Versuchs-Nr.: VS
  2026/111", "Versuchsnummer VS26/111".
- **Line above**, when it is short (≤ 40 characters) and is only the label — the
  form layout with the label above its box.
- **Table**: the column header (or the key cell of a key/value row) is a label.
- **Cross-ref**: the model's label is a label.

Labels compare forgiving like everything else: case, spaces and separators
ignored, an asterisk for compounds as in the benchmark (`*nummer` = "Versuchsnummer",
"Prüfnummer"). "Not after" words are found the same way; a match next to one is
`negated` — a mention ("siehe VS 2025/147") — and never becomes the own value.

Why both: the pattern alone cannot tell the report's own number from the earlier
reports it cites; the label alone ("Nr.") is on every page. Together they are
precise, and each works alone where the other is enough (label mode).

### Choosing the value (`own`)

In order, first step that gives exactly one distinct canonical value wins:

1. (label mode `required`/`preferred`) Labelled, not negated candidates.
2. (label mode `preferred`/`off`) Not negated candidates that are in the title.
3. (label mode `preferred`/`off`) The only distinct not negated value in the document.

More than one value at a step → **ambiguous**: nothing written, the preview lists
the competitors and where each was found. No value anywhere → **no match**. No step
assumes where on a page or on which page a document prints its own value (an earlier
"first page" step was removed, 2026-12-10: not universal).

`all` writes every distinct not negated value (negated ones too if the user ticks
"include mentions" — e.g. a "Bezug" field that *should* hold the cited reports).

### Building the pattern from examples

The user types examples (or takes them from a reference group — next section).
Code tokenises each: letter runs, digit runs, separators. Aligned slot by slot
across the examples:

| Slot in the examples | Becomes |
|---|---|
| Same letters everywhere ("VS") | literal, case-insensitive |
| Digits, lengths 2 and 4, the 4-digit ones starting 19/20 | **year** (2 or 4 digits; written with 4) |
| Digits of varying length | digits, min–max length of the examples (widened by one each way, user-editable) |
| A separator present in some, absent in others (space) | optional separator |
| A tail only some have ("-E") | optional tail: separator + 1–3 letters |

Shown as token chips the user can edit — `[VS] [space?] [year] [/] [digits 1–4]
[-letters?]` — with the regex underneath for experts (editable, then the chips
show "custom"). Every example must match, live; the preview below shows the
user's own archive at the same time.

Year handling: "VS26/111" is canonicalised as "VS 2026/111" — two digits become
19xx/20xx by the pivot ±50 years from today. The same rule `cross_ref_index`
already applies (`_normalise` drops the century) stays the comparison key, so
both spellings were always one reference; the field gets the canonical one.

### Canonical form

What is written is built from the slots, not copied from the page:

- Literal letters as in the first example ("VS"), separators as in the first
  example (one space after "VS", "/" before the number).
- Year slots with four digits.
- Digits as found (no zero padding unless an example has it — "VS 2026/011").
- A tail as found, upper case: "-E" is part of the value ("VS 2026/111-E" is the
  English version of "VS 2026/111", a distinct document with a distinct value).
- Option "write as found" for rules where the spelling must stay the page's.

For non-string fields the canonical form is a conversion, with the parsers
`fact_check` already has:

| Field type | Value |
|---|---|
| string / longtext / url | canonical text (string is cut-checked against Paperless' 128 characters: longer → skipped and reported, never cut) |
| integer / float | parsed number (both decimal conventions, as `fact_check`) |
| monetary | amount + currency (found, else the field's default currency) |
| date | parsed date (all formats `fact_check` reads) |
| boolean | true when a match exists (a "has a test number" flag) |
| select | the option whose label equals the value (compact compare); no option → skipped and reported, never a new option |
| documentlink | Phase 6 (relations) |

### Writing — and what "set by hand" means

One record per user, `data/field_fills/<user>.json`: document → field →
`{value, rule, rev, at}` for every value a rule wrote, and `{cleared: true}`
tombstones. Not in the sidecar (a re-ingest rewrites it — the reason
`title_renames.json` lives outside too).

Per document and field, comparing Paperless' current value with the record:

| Current value in Paperless | Record | Meaning | Action |
|---|---|---|---|
| empty | none | never set | write the rule's value |
| empty | we wrote X | user removed it | tombstone, never write again |
| equals X | we wrote X | ours | may update to the new value, or clear if the rule finds none |
| anything else | any / none | set by hand (or by another user's rule) | never touched |

So a value is "ours" only while it is exactly what we wrote. The moment the user
edits it in Paperless, it is theirs for good. "Reset" in the field-rule settings
can drop the user's tombstones for one rule (an explicit "fill again what I
removed").

Two users with rules for the same field on a shared document: the first writes,
the second finds a value it did not write — hand-set from its point of view — and
leaves it. No coordination needed.

Write path: Phase 0 decides between `POST /api/documents/bulk_edit/`
(`modify_custom_fields` with values — changes one field without touching the
others) and read-merge-`PATCH` of the document's `custom_fields` (the PATCH
replaces the whole list: re-read immediately before, merge, write). Either way one
document at a time, with the user's client, each write recorded at once so a stop
or restart loses nothing. A write updates Paperless' `modified` and may trigger
the user's Paperless workflows on "document updated" — the settings say so.

### When rules run

- **Saving a rule** (new, changed, activated, resumed) **rescans every document
  the user can edit** within the rule's scope and applies the result per the
  write table. The editor shows the preview live while editing, so Save is the
  decision — no second confirmation. A background job in the app with progress in
  the settings pane; a second save cancels and restarts it.
- **After a sync**, for the documents it ingested (and re-ingested), queued like
  `title_rename.enqueue`: each rule owner's queue is worked with their token —
  the session's when the sync runs in their session, else their
  `background_access` grant, else it waits for their next sync or "Rescan now".
- **Pausing** a rule writes nothing and clears nothing. **Deleting** asks: keep the
  values it wrote (they become ordinary values) or remove those still unchanged
  (the "ours" rows only).
- **"Rescan now"** button per rule and for all rules (e.g. after many re-ingests).

### The preview

A table over the user's documents in scope, grouped by outcome, counts on top:

- **would write** — document, value, where found ("p. 1, after 'Versuchs-Nr.'")
- **would change** — old (ours) → new
- **would clear** — ours, the rule no longer finds it
- **ambiguous** — the competing values and where each was found
- **no match**
- **set by hand** — current value, left alone (and whether the rule would agree,
  so the user sees their own typos)

Clicking a row opens the document dialog on the page with the match marked
(`doc_find`, same as the full-text search). This table is how a user tunes labels
and "not after" words: an ambiguous row usually names the missing negative word.

### Starting a rule from a reference

In the Library's reference groups and the browser's reference facet, "Make a
field rule": opens the rule editor as a **draft** with

- examples = the group's distinct spellings (up to ~10),
- labels = the distinct labels the model gave those references,
- field = empty (the user picks one).

A draft never writes: the user has to pick a field and save, seeing the preview
first. Same path for the most common labels in `cross_refs` across the user's
documents: Phase 6 may suggest rules ("'Versuchs-Nr.' on 143 documents, always
the same shape") the way the glossary suggests terms — code, never a model, only
the user's "Create" makes a rule.

---

## Phases

**Phase 0 — probe the server.** Paperless version; `GET /api/custom_fields/` as a
normal user (permissions); `custom_fields` with `fields=`; whether
`custom_field_query` filters; `bulk_edit modify_custom_fields` with values. Pin
the real responses as test fixtures (the `id__gt` lesson: never trust a filter no
test pins).

**Phase 1 — read and show.** Client + `PaperlessDocument.custom_fields`, document
dialog block, card fields (opt-in), quick switcher, doc debug bundle. Tests: parse
every field type from the fixtures.

**Phase 2 — search.** Browser facets + quick filter, `get_document_details`,
result lines, `search_exact` `field` + `text`, cross-reference index. Tests: a
field value is found in every spelling; out-of-scope documents stay out (expert
scope, source tag).

**Phase 3 — rule engine, pure.** `services/field_rules.py`: pattern from examples,
candidates from a sidecar, label/negation, choosing, canonical form, conversion
per type. No I/O; tested on real sidecar shapes (VS numbers with and without
year/space/tail, a mention after "siehe", a table header label, a form label
above its box, an invoice number, a date, money, a select).

**Phase 4 — writing.** Write path from Phase 0, the fill record, the write table,
tombstones. Tests: every row of the write table; a hand edit between preview and
write is respected (re-read before write).

**Phase 5 — settings UI.** Settings > Documents > "Field rules": list, editor
(field picker, examples → chips, labels, not-after, mode, takes, scope), live
preview, save = rescan job with progress, pause, delete dialog, reset tombstones.
"Make a field rule" in Library and browser. Strings through `_()`, `.po` updated.

**Phase 6 — later.** Sync queue + background grant; rule suggestions from
`cross_refs`; `documentlink` fields filled from references resolved to documents
(the "Bezug" field links the cited reports natively in Paperless); field editing
in the document dialog; expert scope by field; chunk header (with eval).

## Docs to update when built

- CLAUDE.md: a "Custom fields and field rules" section (the principles above in
  short), and the line that field rules are an app write path like titles, not
  proactive.
- `docs/configuration.md`: Paperless version needed, the workflow note.

### Form and year slot (2026-12-10)

- **A year slot only when the examples show both spellings** ("26" and "2026" at the
  same place). One "2026" may be a part number; a guessed year matched "34" and wrote
  "2034". Inner number blocks keep the widths the examples show; only the last number
  block (a running number) grows and shrinks.
- **The editor asks three questions**: which field, what a value looks like (examples as
  chips, the recognised slots, "Written as" with unified / as on the page), how the own
  value is recognised (words before it, prefer / only / pattern enough, not-when-after).
  Several values, scope and the regular expression sit under "More". On a wide screen the
  preview is a column beside the form, with a summary (filled / need a look / by hand /
  without a value).

### Where on the page, and renaming (2026-12-10)

- **Region** (`Rule.region` = `{page: n | 0 any | -1 last, top: %, bottom: %}`): the
  candidates are located on the PDF's text layer of their page (producer text, or the OCR
  layer of a scan's archive PDF), via the rule's own pattern over the words (every
  occurrence) and `fact_check.word_spans` as fallback. Only candidates whose centre lies in
  the band count; then the usual steps decide. Position not found → not taken ("position
  not found"); the title is never a candidate with a region. The PDFs are fetched with the
  user's token through `doc_image_service.fetch_source` (access check + cache), only for
  documents with a candidate on the band's page. Checked on #957: band 0–33 % of page 1
  gives "VS 2026/230"; the cited reports sit at 46 %.
- **Rename** (`Rule.rename`, `rename_template`, `{value}` plus the general placeholders):
  off by default, prefilled with the general template. Planned per document
  (`Plan.title_action`: rename / same / manual) and applied after the value is written.
  The title is the rule's to change only while it is the rule's last title (`titles`),
  the template rename's (`title_renames.json` `done`) or the file name; otherwise
  "title set by hand". `{description}` comes from the template rename's cache, the model
  is asked only on apply when nothing is cached. The new title is recorded in `done`, so
  the template rename never overwrites it.

