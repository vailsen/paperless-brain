# Inbox triage: suggestions before reading

Status: **built (2026-12-28), phases 0–4.** Agreed in discussion the same day. What the code must
keep: `.claude/rules/inbox.md`. The Paperless facts it rests on: "API facts" at the end.

## Why

New documents arrive with the no-ingest tag (`werkbank.settings_store.get_no_ingest_tag()`,
here "To-Do"), and PaperlessBrain does not read them (`ingest_job.candidates` skips them).
The user files them by hand in Paperless: correspondent, type, tags, date, custom fields, then
removes the tag. paperless-gpt and paperless-ai do this filing with an LLM. Paperless' own
suggestions (matching rules + a classifier trained on the user's filing) are good for recurring
senders, but they can never propose something new, are weak on a first document, and pick the
first date in the text.

PaperlessBrain can do better than both, because it has Docling, the user's archive in
Chroma, field rules and code checks. The **inbox** lists the documents waiting with the
no-ingest tag. Each one gets a short analysis, and the user sees one card of suggestions per
field. "Accept" writes the fields, removes the tag and starts the reading.

## Decisions (do not re-litigate)

- **Short analysis, never a full reading ahead.** Docling on pages 1–2, one text-only LLM call,
  the number check on the lines that hold a found value. About half of all incoming documents
  get deleted, so reading them in full ahead of time would waste GPU time and waiting time.
  (Variant B, "read in full but store later", was considered and **rejected**.)
- **Docling for the triage always runs in the app on this server's CPU**, whatever
  `DOCLING_URL` says (the ingestion keeps using docling-serve on the GPU host). Two pages fit
  `LOCAL_RUN_MAX`, and nothing wakes the GPU host for the text.
- **The triage's Docling result is not reused by the ingestion.** The ingestion reads afresh:
  it uses another reader (docling-serve, possibly another version), its runs split pages
  differently, and days can pass before "Accept" (with `HYBRID_VERSION` or the profile changed
  meanwhile). Saving two pages is seconds.
- **The analysis runs for the user who opens the inbox, with that user's token.** It never
  uses the superuser token and never runs in a background process with a grant. The sync does
  nothing for the inbox.
- **The inbox lists only documents the user may change** (owner, no owner, or a change right).
  A document they can only read is not listed.
- **Rights are Paperless', without exception.** Pb offers only what Paperless would allow (to
  spare the user an error), but Paperless decides. Every read and write goes through the
  user's token.
- **The LLM runs on every analysis**, with the **admin's ingestion model**
  (`build_vision_client(username, token)`, as `ingest_job.start` does), never the chat model.
  The triage is part of reading a document. The number check uses the same client.
- **The LLM does not see Paperless' suggestions.** Agreement between sources only means
  something when the opinions are independent.
- **The title is not part of the triage.** It is set at ingestion by the title template
  (`pipelines/title_rename.py`), which takes correspondent and date from Paperless' metadata.
  That is why "Accept" writes the fields *before* the reading starts.
- **No cross-references in the triage.** They come from the model's reading during ingestion.
- **Custom fields come from the user's field rules, filled in the dialog for review.** The LLM
  never fills a custom field.
- **Storage paths: only picking an existing one, never creating one.** A storage path is a
  template, not a name a model should invent. The row shows only when the instance has storage
  paths at all.

## Flow

```
user opens /inbox
 └─ list: documents with the no-ingest tag the user may change (newest first)
     └─ per document, one after the other (a process-level task per user, the page polls):
         1. Docling, local, pages 1–2                       server CPU, seconds
         2. code sources: Paperless /suggestions/, archive neighbours (Chroma)
         3. field rules on the Docling text and the PDF text layer
         4. LLM call (text only)                            ingestion model
         5. number check on the lines of found values       ingestion model, thinking off
         6. merge + code checks → the card
 user: accept / edit / reject per field, owner + permissions, then "Accept"
 └─ create new objects (on click only) → one PATCH on the document → no-ingest tag off
    → field-rule record → reading (ingest_job)
```

Steps 1–3 need no model, so the card can show their results first and the AI column fills in
afterwards. Opening the inbox is a user request, so steps 4–5 may wake a sleeping host.

## Sources and merging

| Source | Gives | Notes |
|---|---|---|
| Current values | what Paperless already set at consume (matching rules) | always shown as "current" |
| Paperless `GET /api/documents/{id}/suggestions/` *(verify shape)* | correspondents, tags, document_types, storage_paths, dates (ids / dates) | only existing objects; strong for recurring senders |
| Archive neighbours | correspondent / type / tags / storage path of the k nearest *read* documents | embed the Docling text through `ChromaClient` (query instruction as usual), only the user's `visible_ids`, metadata of the hits fetched from Paperless as the user; a weighted vote |
| LLM | correspondent, type, tags, date: an existing name or "new: …", with one reason each | prompt has the Docling text (capped) and the user's visible correspondents / types / tags / storage paths by name |
| Field rules | custom field values | see *Custom fields* |

**Merging is code, per field.** For each value: the sources that name it, shown as badges
(Paperless · Archive · AI · Rule).
- **Preselected** = at least two independent sources agree, or a single-valued field where only
  one source has an opinion and the code checks pass. Anything else is shown but not ticked.
- **Tags** are a set. The document's current tags stay ticked (except the no-ingest tag, which
  goes on "Accept"). Proposed tags are ticked by the rule above.
- An **LLM name is mapped to an existing object** by exact normalised name (case, spaces,
  punctuation). Without an exact match it is **"new"**. A similar existing object (normalised
  containment / token overlap) is offered as an alternative ("similar: Telekom Deutschland
  GmbH") and is **never** merged silently.
- **Code checks** (same spirit as `fact_check` / `numbers_supported`):
  - The **date** must occur in the Docling text, in any format (reuse `fact_check`'s date
    matching). If it does not, it is shown without a tick and with a note.
  - A **new correspondent's name** must occur in the Docling text (normalised). If not, it is
    dropped. New types and tags are categories and need not be in the text.
  - An id or name the LLM gives that is not on the user's list and not marked "new" is dropped.
- **What the user rejected for a document is kept** (per user and document) and not proposed
  again when that document is analysed again.

## Fields

- **Correspondent, document type, storage path**: a single value. Choices are current,
  suggestions, any existing one (`model_select`-like picker, searchable), or new (not for a
  storage path).
- **Tags**: a set. Add from suggestions or any existing tag, or new.
- **Date** (`created`): current, suggestions, or hand entry.
- **Custom fields**: see below.
- **Owner and permissions of the document**: see below.
- No title.

## New objects (correspondent, type, tag)

- Marked **"new"**, with similar existing objects as alternatives. Created **only on
  "Accept"**, never while analysing. A new name proposed for two documents of one batch is
  created once.
- Offered only when Paperless says the user may add that kind of object (permissions from
  `/api/ui_settings/` *(verify field and names)*, the endpoint `paperless.who_is` already reads).
- **Owner and permissions of a new object**, asked on creation:
  - owner: me (preselected; Paperless' default) / no owner (every user sees it — the
    "everyone shares the same tags" case) / another user;
  - view and change rights for users and groups, like Paperless' own permissions dialog.
    Users and groups are offered only when the token may list them (`/api/users/`,
    `/api/groups/`); otherwise only "me" and "no owner";
  - **☐ Remember these settings**: a user pref (`services/user_prefs`), one setting for every
    kind of new object.
- Created with matching **"Auto"** set explicitly (`matching_algorithm` = 6 *(verify the
  constant and the API default)*), so Paperless' classifier learns the new object from the
  user's filing.
- Payload: `POST /api/{correspondents|document_types|tags}/` with `owner` and `set_permissions`
  *(verify both on create, and owner `null` for a non-superuser)*. If Paperless refuses, show
  its message and leave the card as it was.

## Owner and permissions of the document

- A section on the card: owner, view / change for users and groups. It is preselected with the
  document's current state, or with the remembered setting when "Remember" was ticked.
- **☐ Remember these settings**: its own pref, separate from the one for new objects ("new
  tags belong to nobody" and "my documents are shared with the family group" are different
  habits).
- Editable only when Paperless allows it, as far as known only for the owner (or a superuser),
  and for a document without an owner *(verify)*. Otherwise it is shown read-only.
- **Warn before "Accept"** when the change takes the user's own view right away: the reading
  runs as the user (`readable_ids` at start) and would then skip the document. If only the
  change right goes, the document leaves the inbox and is still read.

## Custom fields

- Run the user's **active field rules** (`pipelines/field_fill.rules(user)`, engine
  `services/field_rules.py`) on a minimal sidecar built from the Docling result:
  `{"pages": [{"page_text": <markdown>, "tables": [...]}, ...]}` for pages 1–2
  (`docling_reader.page_markdown` / `page_tables`). Rules with an area read the PDF text layer
  directly, as they do today (`citations.pdf_words`, `AREA_MAX_PAGES`), on whatever page they
  name.
- **"Will be found when the document is read"**: shown for a rule whose value may be on a page
  the triage did not read (a page rule beyond 2, "last" or "every" without an area). It is
  never shown as "empty". An ambiguous match shows both values, neither one ticked.
- Values found in **OCR text** (scan pages) go through `number_check` together with the LLM
  step: the lines that hold a found value, read again by the vision model with thinking off.
  The checked value is the one shown.
- `use_title` rules: the title is not set yet, so the current title is what they see.
- **Ownership follows `field_fill` exactly.**
  - A value **accepted unchanged** is recorded as the rule's fill (`fills`), so a later rule
    run (`catch_up_after_sync` after the reading, with the full sidecar) may still correct it.
  - A value the **user edited** is a hand value and is never touched by a rule again.
  - A rule's value the user **removed** is recorded as `cleared`, so the rule never writes it
    again.
  - Add one function in `field_fill` that writes these records under its lock (`_update`);
    the triage never edits the file directly.
- A rule's `rename` is not applied in the triage; the rename happens after the reading, as
  today.

## Accept

One button per card, "Accept & read", plus "Leave" (nothing happens). Order:

1. Re-read the document (as the user). If `modified` changed since the analysis, nothing is
   written and the card is reloaded.
2. Create the new objects (see above). If a later step fails, they stay; they are ordinary
   objects, and the card then shows them as existing.
3. **One PATCH** on the document: correspondent, document_type, storage_path, created, tags
   (current − no-ingest tag − removed + accepted), custom_fields, owner, set_permissions.
   - Custom fields go through the read-merge-refuse path of `PaperlessClient.update_custom_fields`
     (`FieldConflict`), because Paperless' PATCH replaces the whole list.
   - The tag list is written whole and computed from the list just read.
4. Write the field-rule records (fills / cleared).
5. **Reading**: if no run is going, start `ingest_job.start([Item(...)], username, token,
   client)`. If the same user's run is going, append to it: add `ingest_job.add(items,
   username)`, with `_run` iterating a list that can grow. If another user's run is going, the
   document simply waits under "Read new documents" (the tag is off, so `candidates` lists
   it), and the card says so.
   - The title template, the field-rule catch-up and the rest of `_after` run as for any read
     document.
6. Remove the document's triage records.

**"Accept all that agree"** (batch, phase 3): accepts only cards where every field is
preselected by agreement, no new object is needed and no permission changes. Everything else
stays for review.

## Storage

- `data/inbox_triage/text/<doc_id>.json`: the Docling markdown and tables of pages 1–2 plus the
  document's `modified`. It does not depend on the user, so it is kept once. It is document
  content: it is used only after the user's access check (the same as sidecars), it is invalid
  when `modified` changed, and it is deleted on accept, when the document leaves the inbox or
  when it is deleted in Paperless.
- `data/inbox_triage/<user>.json`: per document, the suggestions (sources, values, reasons,
  checks), the found passages and the user's rejections. Per user, because the suggestions
  depend on what that user can see.
- No SQLite, no Chroma, nothing in the sidecar folder (other scanners read every `.json` there).
- A restart forgets the running analysis queue. The stored results stay.

## Running the analysis

- One process-level task per user (not tied to the page, like `ingest_job`), working through
  the inbox **one document at a time**, newest first. The page polls the store.
  - Local Docling takes every core (`docling_reader._LOCAL_SEM`) and holds `pdfium_lock`, so
    a burst of new scans must not run in parallel with itself.
  - Opening the inbox again shows the stored cards at once and analyses only what is missing
    or outdated.
- `docling_reader.convert` gets a keyword to force the local path (e.g. `local=True`); the
  ingestion's call stays unchanged.
- Steps 4–5 go through the vision client, so `inference_activity.track` and the dashboard see
  them. A failure of the LLM or the number check is never fatal: the card shows the code
  sources and says the AI part failed, with "Try again".
- A first visit with a large backlog (hundreds of documents) is fine: the cards appear one by
  one, newest first, and nothing is analysed beyond the user's stay unless the task is still
  going.

## UI

- **A page `/inbox`**, a module in `app_ui/modules.py` (header, menu, help, start page;
  hideable like any module).
  - Entry from the dashboard: a banner "n documents waiting in the inbox" (like the glossary
    banner) and a line in the "Document reading" card.
  - Hidden when nothing has the no-ingest tag or the tag setting is empty.
- **One card per document.**
  - Left: Paperless' thumbnail (`/api/doc-thumb/{id}`); a tap opens the page viewer
    (`__pbViewer`).
  - Right: the fields, each with its current value, the suggestion, source badges and the
    "new" / "similar" hints. Then custom fields, then permissions.
  - Phone: stacked, thumbnail on top.
  - A suggestion's reason and the passage it was found in unfold below the field (passages
    after the access check only).
- UI discipline as everywhere: neutral colours (the badges are neutral; only "you must react"
  uses `--c-warn`), sentence case, no emoji, nothing scrolls sideways at 390 px (measure with
  Playwright).
- Every string through `_()`; update the catalogues (`pybabel extract` / `update`, German
  `msgstr`, `compile`).

## Phases

### Phase 0 — Pin the Paperless API

Against the real instance, with a normal user's token and with the superuser's. Store
anonymised responses as test fixtures.
- `GET /api/documents/{id}/suggestions/`: shape.
- Document list/detail: `owner`, `user_can_change`, `permissions` / `full_perms=true`, and how
  to filter "has tag X" efficiently. Remember that Paperless ignores unknown filters, so
  pin the filter with a test.
- `/api/ui_settings/`: where the permission list is and how it names "add tag" etc.
- Creating an object as a normal user: is `owner: null` accepted, is `set_permissions`
  accepted, what is the default `matching_algorithm`, and the constant for "Auto".
- Changing a document's owner/permissions as a non-owner: is it refused, and how?
- `/api/users/`, `/api/groups/` as a normal user: listed, or 403?

Acceptance: a short "API facts" section appended to this file; fixtures in `tests/`.

### Phase 1 — Analysis without a model

- Inbox listing (as the user, only changeable documents, test documents hidden: use the same
  client `field_fill.user_client` uses).
- Local Docling for pages 1–2; the text store.
- Code sources: Paperless suggestions, archive neighbours, field rules.
- Merging, the code checks that need no model, the per-user store, and the analysis task.

Acceptance: unit tests for merging (agreement, tag sets, exact vs similar names, preselection)
and for the minimal sidecar fed to the field rules ("will be found when read" vs "empty").

### Phase 2 — The LLM and the number check

- Prompt (`config/` like the other prompts; English source, answer names in the style of the
  existing ones), JSON parse, mapping names to ids, date and name checks.
- Number check on the lines of found custom-field values.
- Failure handling.

Acceptance: tests with canned model answers: an invented id is dropped, a new correspondent not
in the text is dropped, a date not in the text is not ticked, and a similar name stays an
alternative.

### Phase 3 — Page and accept

- `/inbox` page, cards, pickers, the new-object and permission sections with their two
  "Remember" prefs.
- Accept (order above), `field_fill` records, `ingest_job.add`, and "Accept all that agree".

Acceptance:
- In German and English, the tag is removed and the document is read.
- Its title follows the template with the accepted correspondent and date.
- A rule's value accepted unchanged is corrected by a later rule run; an edited value is not.
- A document changed meanwhile is not written.
- Layout is measured at 390 px.

### Phase 4 — Rules file

`.claude/rules/inbox.md` (paths: the new modules) with the invariants of this plan, and a
one-line pointer wherever the module list lives.

## Not in scope

- Proposing a title.
- Creating storage paths.
- An automatic mode without review. It may come later as an opt-in, for cards where every
  source agrees.
- Anything in the proactive worker: this is an app write path, like field rules and AI titles.
  The worker stays read-only on Paperless.
- Removing other Paperless inbox tags (`is_inbox_tag`) on accept: only the no-ingest tag goes.

## Code anchors

- No-ingest tag: `werkbank/settings_store.get_no_ingest_tag`. New documents for reading:
  `pipelines/ingest_job.candidates`, `start`, `_run`, `_after`.
- Docling: `services/docling_reader.convert`, `page_markdown`, `page_tables`;
  `pipelines/hybrid_read.precheck`.
- Number check: `services/number_check.check_page`, `number_items`, `merge`.
- Model: `services/vision.build_vision_client`, `text_answer`.
- Field rules: `services/field_rules.candidates`, `area_candidates`, `region_filter`;
  `pipelines/field_fill.rules`, `plan_document`, `_update`, `user_client`.
- Paperless: `services/paperless.PaperlessClient` (`update_custom_fields`, `FieldConflict`,
  `get_*_map`, `readable_ids`, `list_catalogue`), `who_is` (`/api/ui_settings/`).
- Archive search: `services/chroma.ChromaClient.query` (`where_pending` visible ids),
  `PaperlessClient.visible_ids`.
- Dashboard banner pattern: `_glossary_banner` in `app_ui/pages/dashboard.py`; module
  registry `app_ui/modules.py`.
- Prefs: `services/user_prefs.get_pref` / `set_pref`.

## API facts (phase 0)

Paperless-ngx 3.6.3, API version 10. *Read* = asked of the real instance with the superuser's
token on 2026-12-28 (reads only). *Source* = `serialisers.py`, `views.py`, `permissions.py`,
`matching.py`, `models.py` of tag v3.6.3. **Not tried on the real instance: a normal user's token,
and any write.** Shapes: `tests/fixtures/inbox_paperless.json`.

- `GET /api/documents/{id}/suggestions/` → `{correspondents, tags, document_types, storage_paths:
  [ids], dates: ["YYYY-MM-DD"]}` (read). It needs the change right, else 403, and is **cached per
  document, not per user**, so an id may be one this user cannot see (source).
- `tags__id__all=<id>` filters; an unknown filter returns everything (read). The client checks
  the tag again.
- `user_can_change` comes in the normal answer, `permissions` only with `full_perms=true`, never
  both (read, source).
- `/api/ui_settings/`: `user {id, username, is_superuser, groups}` and `permissions`, names without
  the app label: `add_tag`, `add_correspondent`, `add_documenttype`, `change_document` (read).
- `matching_algorithm`: 6 = Auto, the default is 1 = "Any word" (source; choices read).
- Creating: an explicit `owner: null` is kept, a missing `owner` becomes the user;
  `set_permissions` is accepted. Name and owner are unique together → 400 (source).
- Owner or permissions of a document: the owner, a superuser, or anyone with the change right
  when it has no owner; otherwise 403 "Insufficient permissions." (source).
- `/api/users/`, `/api/groups/` need `view_user` / `view_group`, else 403 (source).

## Decided while building

- A lone opinion fills only an **empty** field; a value that is set stays unless two sources agree
  on another one. The date is the exception: Paperless always sets one, so a lone, checked
  opinion may replace it.
- A rule's **scope is judged by what the card holds**, not by the document as it arrived: a new
  document has no type yet, and a rule limited to a type would never show.
- "Accept all that agree" wants agreement on correspondent, type and date, and no open tag. A
  field rule's single value does not hold a card back.
- A file Docling cannot open (not a PDF, password) is analysed from Paperless' own text.
- "Leave" takes the card away for this visit.

## After the first use (2026-12-28)

- The ingestion model loads as soon as the page knows a document is waiting (`warm_model`), while
  Docling reads. Measured on the first real document: 55 s for the model's part, most of it loading.
- The filing request runs **without thinking**: about 1 s instead of 5–20 s, and on 11 filed
  documents compared the same number of hits for correspondent, type and date.
- A general existing type ("Information") stays the model's answer; beside it the model may name a
  more exact new one (`specific`). It is offered, never preselected, and is no vote.
- "Analyse again" keeps Docling's text (same file, same text) and what the user turned down.
- Delete moves the document to Paperless' trash, after a question. Offered to superusers, and
  with `delete_document` on one's own or unowned documents (source: `PaperlessObjectPermissions`).
- Accept asks for owner and permissions when the user never opened them on the card; not with
  remembered settings (shown open on the card) or where only the owner may change them. "Accept
  all" says once how many were not looked at.
- Superusers are no choice for a right. They stay a choice as owner.

## After the second round (2026-12-29)

Replaces what is said above about the header, the banner and step 5 of "Accept":

- **Accept starts no reading.** The document joins the reading queue; the user starts the run on
  the dashboard. `ingest_job.add` is gone. A document read before and put back into the inbox
  loses its old index entry on accept, or it would never count as new.
- **The entry is the dashboard's documents card**, beside the reading queue: a line each with the
  number and a button, always there. `/inbox` is not in the header (`Module.place`).
- **"To remove from the index"**: a read document that gets the no-ingest tag again leaves the
  index on the next run, but with nothing new to read no run could be started. The card counts
  such documents and removes them on their own (`ingest_job.remove_leftovers`).

## 0.30.1

- **Opening the inbox starts no analysis.** The user looks first, deletes what is not worth it, and
  presses "Start analysis". The model loads on that press.
- **A new document type or tag is one word, two at most**, in the prompt and checked in code.
- **Tags can be typed**: a field on the card offers the existing ones.
- **Custom fields without a value are folded away.**
- **No separate "Remove" on the dashboard**: "Read" does it, also when nothing new waits.
