---
paths:
  - "pipelines/inbox.py"
  - "services/inbox_*.py"
  - "app_ui/inbox_draft.py"
  - "app_ui/pages/inbox.py"
  - "config/inbox_prompt.py"
---

# Inbox: suggestions before reading

`docs/inbox-triage-plan.md` (decisions, API facts). `services/inbox_triage.py` is the judgement
(pure), `pipelines/inbox.py` analysis and accept, `app_ui/inbox_draft.py` what a card holds.

- **Never a full reading ahead**: Docling on pages 1–2, always in the app (`convert(local=True)`),
  one text request, the number check on lines holding a found value. The ingestion reuses nothing.
- **Everything as the user who opened the page**, with their token: list, sources, writes. No
  superuser, no background grant. Only documents they may change are listed.
- **The model is the ingestion model and is not told what the other sources suggest.**
- **Merging is code.** Preselected = two sources agree, or a lone opinion for an empty field whose
  checks pass. A date and a new correspondent must stand in the text. A similar name is offered, never
  merged. Paperless caches its suggestions for all users: ids the user cannot see are dropped.
- **Opening the page starts nothing.** The user looks, deletes what is not worth it, and presses
  "Start analysis" (`InboxPage.start`), or "Analyse again" on one card. `refresh` / `skip` only keep a
  running queue current.
- **The model answers without thinking** (`text_answer(quick=True)`) and is loaded on that press
  (`warm_model`). Its `specific` type is an extra offer (`Opinion.extra`): never picked, no vote.
- **Delete** goes through `PaperlessClient.delete_document` (checks `modified`), always after a question.
- **Accept asks for owner and permissions** when the card's fold was never opened and nothing is remembered.
- **Custom fields come from field rules only.** Nothing found on the pages read is "later", not
  empty, when the rule looks further; `total_pages` in the short sidecar keeps "last page" right.
  A rule's scope is judged by the card's values.
- **A new type or tag is one word, two at most**: asked in the prompt, enforced by `inbox_triage.is_label`.
- The card shows field rules with a value or a decision; the rest is folded (`Draft.split_rows`).
- **Ownership as in `field_fill`** (`record_filed`): accepted unchanged = the rule's, edited = the
  user's, taken out = `cleared`.
- **Accept**: check `modified` → create new objects (matching Auto, `owner` sent explicitly) → one
  PATCH (`PaperlessClient.file_document`, tags and fields computed from a fresh read) → rule records
  → the reading queue. **Accept never starts a reading**: without the tag the document is "new"
  (`ingest_job.candidates`), an index entry from an earlier reading is dropped (`_queue`), and the user
  starts the run on the dashboard. Fields are written before the reading: the title template needs them.
- The entry is a line in the dashboard's documents card (`ingest_control.ingestion_section`), not the header.
- No title, no new storage path, no cross-references, no automatic mode.
- `data/inbox_triage/text/` is document content: read only after the access check.
