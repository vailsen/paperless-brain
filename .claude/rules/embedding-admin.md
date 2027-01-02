---
paths:
  - "services/embedding_*.py"
  - "services/embeddings.py"
  - "services/vector_index.py"
  - "services/admin.py"
  - "app_ui/pages/admin.py"
---

# Embedding models and indexes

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
- **A model that runs here is downloaded when it is added** (`embeddings.install`, background, shown
  on its card), not first when its index is built.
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
