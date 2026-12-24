---
paths:
  - "services/chroma.py"
  - "services/chunking.py"
  - "services/cross_ref_index.py"
  - "services/embeddings.py"
  - "pipelines/rechunk.py"
  - "pipelines/search.py"
  - "app_ui/doc_facets.py"
  - "app_ui/doc_library.py"
  - "services/chat_service.py"
  - "eval/**"
---

# Search, chunks, cross-references

### Data flow

1. **Sync** (`pipelines/paperless_db_sync.py`): compares Paperless-ngx doc list against ChromaDB; calls `ingest_document` for new docs, `delete_document` for removed ones.
2. **Ingest** (`pipelines/ingest.py`): downloads PDF → reads it per the active profile — *Hybrid*: Docling per page, the vision model only where needed (see *Hybrid ingestion*); *Vision only*: every page as an image to the vision model → stores extracted JSON sidecar + ChromaDB embeddings. Started from the dashboard's Document reading card (`pipelines/ingest_job.py`).
3. **Sidecar** (`services/sidecar_service.py`): per-document JSON files at `{EXTRACTION_SIDECAR_PATH}/{doc_id}.json` — contain full summary, page texts, actions/deadlines, cross-references, tables.
4. **Cross-ref index** (`services/cross_ref_index.py`): built from all sidecars at startup; maps invoice numbers / file references to document IDs for the `get_related_documents` tool. **An identifier links on its value alone** (`links_by_value`: a digit in it, ≥ 5 characters mixed, ≥ 6 digits only; no date, statute or amount — five digits alone is a postcode) — the label is whatever the form printed ("Typ" here, "SAP-Nr." there). Names, words and short numbers still need the same normalised label. A value naming two identifiers ("D 042.2205 (31932300)") is indexed as both (`expand`). **The form's own "label: value" identifiers join the model's** (`cross_ref_index.complete`, at ingest and when the index is built, so older sidecars too): "Gehäuse: D 044.0101", never sender data (phone, IBAN, tax, register, postcode — they would relate every letter of a company), measured values (a unit, thousands grouping, a decimal) or a field of several values. **Sender data is never indexed, the model's refs included** (`is_sender_data`, in `complete`): an IBAN (checksum), creditor/VAT id, HRB, phone, address or postcode+town, web or mail address (a "label: value" line split at "https:") by value shape, or a sender-only label (IBAN, BIC, USt, Register, Gläubiger, Tel, Sitz, Adresse …) — the owner's own IBAN linked 114 documents. "Steuernummer" and "Kontonummer" are not sender-only labels (a tax case's, a building-society contract's own number). Field rules still see them (`complete(…, sender=True)`). Norms and legal acts (ISO/DIN/EN/ECE, "Richtlinie (EU) …") and company names (legal form) link only under the same label; "Nr." before a number is not part of the key. **Noise is never indexed** (`is_noise`, also dropped at ingest): a Markdown heading ("## 2 Internet-Zugang"), a duration ("1 Monat"), a measurement ("35 mm²/s" — the same viscosity on two reports), a part of the document ("Diagramm 3", "KW48/26"), a page counter ("00001 von 00004"), a count ("1 patch") or a dated stamp (dots, slashes or ISO); nor a value every page prints with its own count (`varies_by_page`: a form number per sheet, ≥ 3 variants on different pages), and one value under two labels is one reference. A report number's century is dropped in the key ("VS 2026/199" = "VS 26/199", `_normalise`), and a series with one prefix ("VS 25/147, /158, 26/16") is one reference each (`expand`). The chat's Library drawer groups by reference too (`doc_library.reference_nodes`, only the listed documents' references); the browser filters by one (facet `reference`, address key `r`, the compact key). A Library group's name opens the browser filtered to it (`group_url`); its filter matches a row by its group's name too (`_FILTER_JS`), or a group found by name had no rows to unfold.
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
