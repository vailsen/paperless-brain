---
paths:
  - "services/custom_fields.py"
  - "services/field_rules.py"
  - "pipelines/field_fill.py"
  - "app_ui/field_*.py"
  - "services/source_tag.py"
  - "app_ui/source_tag_settings.py"
  - "services/doc_debug.py"
  - "app_ui/doc_debug_routes.py"
---

# Custom fields, field rules, source tag, debug mode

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
