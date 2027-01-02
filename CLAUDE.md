# CLAUDE.md

**PaperlessBrain** — AI frontend for [Paperless-ngx](https://docs.paperless-ngx.com/), NiceGUI 4.x + FastAPI.
Users chat with their document archive via Claude or OpenAI-compatible/Ollama models (agentic tool loop).

Subsystem rules live in `.claude/rules/*.md` and load automatically when you touch matching files.
Read the relevant one before changing a subsystem (table at the end).

## Running

```bash
python main.py                                  # dev, http://0.0.0.0:8080
git tag vX.Y.Z && git push origin main --tags   # release: CI publishes latest / lean / version
```

Every merge to `main` (and a manual "Run workflow" on any branch) publishes `:dev`, never `:latest`.
A systemd timer on the dev server (`paperlessbrain-autodeploy`, every 2 min) pulls it, restarts both
containers, prunes images, and waits up to 3 h for a running Werkbank run. No Watchtower.
Deployment target: LXC (`.deploy.env`), path `DEPLOY_REMOTE_DIR`, systemd `paperlessbrain`, Python 3.14.

## Dependencies

`pyproject.toml` is the single source (direct deps, range pins; version from `config/version.py`).

```bash
pip install -e ".[crawl,i18n]"                                                          # GPU dev
pip install --extra-index-url https://download.pytorch.org/whl/cpu -e ".[crawl,i18n]"  # CPU
playwright install chromium                     # only with [crawl]
docker build [--build-arg LEAN=1] -t paperless-brain .   # LEAN = no crawl4ai/chromium
```

`[crawl]` = crawl4ai + headless Chromium (else trafilatura only); `[i18n]` = pybabel.

## Configuration

`.env`, loaded by `config/settings.py` (pydantic-settings).

- Required: `APP_PATH` (trailing slash), `PAPERLESS_URL`, `PAPERLESS_SUPERUSER_TOKEN`,
  `IGNORE_INBOX_TAG_AT_SYNC`, `EMBEDDING_MODEL` (seeds admin model list on first start only),
  `CHROMA_PATH`, `CHROMA_COLLECTION`, `EXTRACTION_SIDECAR_PATH`, `THUMB_PATH`, `STORAGE_SECRET`.
  Optional: `ADMIN_USERS` (never settable in UI), `SMTP_*`, `OLLAMA_SERVER` / `OLLAMA_INGEST_MODEL` (ingestion only; UI setting wins).
- **What stays in `.env`**: anything needed before login, secrets, access to other machines, file
  layout, addresses of services. Exception: where Docling, Whisper and SearXNG run (`services/service_setup.py`,
  admin area, keys sealed); `DOCLING_*` / `WHISPER_*` / `SEARXNG_HOST` only seed it. The proactive
  settings (`config/proactive.py` `ADMIN_FIELDS`) work the same way. Global administered settings live in `/admin`
  (`app_ui/global_settings.py`), never in per-user Settings.
- **No provider API key in `.env`.** Models are per user (Settings > AI Models,
  `services/model_registry.py`): services (backend `anthropic` / `openai_compatible`, base URL, key)
  with models below. `get_models()` is the flat view everything reads. A model is referenced by its
  **display name** (unique across services; rename re-points choices). Every model dropdown goes
  through `app_ui/model_picker.model_select`.
- **Every Anthropic client comes from `services/anthropic_client.async_client`** (custom base URL →
  key in `X-Api-Key`). No sampling parameters on the Anthropic path.

## Architecture

1. **Ingest** (`pipelines/ingest.py`, run via dashboard card → `pipelines/ingest_job.py`): PDF → Docling
   per page, vision model where needed (profile-dependent) → JSON sidecar + Chroma chunks.
2. **Sidecar** (`services/sidecar_service.py`): `{EXTRACTION_SIDECAR_PATH}/{doc_id}.json` — summary,
   page texts, actions, cross-refs, tables, pictures. Re-ingest decided by `PROMPT_VERSION` (`is_outdated`).
3. **Cross-ref index** (`services/cross_ref_index.py`): identifiers → document ids, built from sidecars.
4. **Chat** (`services/chat_service.py`): agentic loop, `MAX_ITERATIONS=16`, last round without tools.
   Backends `ClaudeChatBackend` / `OllamaChatBackend` emit the same `ChatEvent` stream. Tools in
   `TOOL_DEFINITIONS` (Claude format, converted by `_to_ollama_tools()`).
5. **Memory**: Markdown files in the user's vault are the source of truth; Chroma (`brain`, `vault`
   collections) is only the index (`.claude/rules/vault.md`).

Singletons in `services/clients.py` (import time): `PaperlessClient`, document/brain `ChromaClient`s
(`ActiveCollection`, follow the active embedding model), `BrainService`, `SidecarService`,
`CrossRefIndex`, `ThumbnailService`, `OllamaVisionClient`.

## Cross-cutting invariants

- **Access**: every user-facing document path goes through the user's token and
  `expert_scope.scoped_client` / `get_session_paperless()` (expert scope + source tag + hidden test docs),
  never a bare `PaperlessClient(token)` or the superuser. Out of scope answers like "no such document".
  Sidecars, render caches and Chroma have no access control — check with Paperless first.
- **Chroma never embeds**: every write/query passes vectors through `ChromaClient`. Never call
  `collection.add/upsert/query` with text alone (silent MiniLM fallback).
- **Hard facts are checked in code, never by a model** (citations, fact checks, benchmark scoring,
  Werkbank D1–D9, `numbers_supported`). A model's claim (box, number, page) is validated before use.
- **Background chat turns have no UI slot**: inside `do_send` and anything it calls, create UI only
  inside `with messages_container:` and run JS via an element's `client.run_javascript`.
- **Every model request** is wrapped in `inference_activity.track(base_url, model)` and merges
  `model_host.headers()` for local hosts. Local read timeouts cover `model_host.READ_TIMEOUT_S`.
- **No power management** in the app (no WoL, shutdown, SSH) — a wake-on-request proxy does it.
- **What needs no model is a button, not a tool.** Each rule lives in one place (tool description vs.
  prompt); `tests/test_chat_slim_prompt.py` guards prompt size.
- **The proactive worker never imports `services.clients`** and is read-only on Paperless.
  Switched off (Admin > Proactive, `config/proactive.py`; `PROACTIVE_ENABLED` only seeds it) means nothing proactive runs or registers.
- **NiceGUI**: DOM ids via `element.html_id`; use `@ui.refreshable` for dynamic content
  (`QTabPanels`/`element.clear()` silently fail); dialogs that outlive a re-render are children of the page.
- Do not add APScheduler, Celery, arq, Redis, n8n, LiteLLM, GitPython.

## Localization

gettext; the English source string is the `msgid` (no `locales/en/`). German catalog:
`locales/de/LC_MESSAGES/messages.po`. Language is a per-user pref (`get_pref("language")`).

- **No global `_`** — call `i18n.get_translator()` per page/handler (single async worker; a global
  translator leaks one user's language into others). Never cache `_` at module level.
- `_("{n} items").format(n=n)`, never `_(f"…")`. Module-level constants use `N_()`, translated at render.
- Don't wrap logs, keys, identifiers, proper nouns. Language change = `set_pref` + `ui.navigate.reload()`.
- Workflow: `pybabel extract -F babel.cfg -o locales/messages.pot .` →
  `pybabel update -i locales/messages.pot -d locales` → translate (no empty/fuzzy `msgstr`) →
  `pybabel compile -d locales`. New language: add to `SUPPORTED_LANGUAGES`, `pybabel init -l xx`.

## Subsystem rules (`.claude/rules/`)

| File | Covers | Longer docs |
|---|---|---|
| `search.md` | search_exact, visibility, exact ranking, chunk header, cross-refs | `docs/hybrid-search-eval-results.md` |
| `chat.md` | chat UI, history drawer, PWA, edit, trace view, uploads, prompt layout | |
| `citations.md` | reference numbers, passages, fact checks, web/email sources | |
| `ingestion.md` | hybrid reading, pictures, titles, glossary, hints, formulas | `docs/hybrid-ingestion-plan.md`, `docs/image-retrieval-plan.md` |
| `signin.md` | passwordless sign-in, sessions, passkeys, credential store | `docs/passwordless-login-plan.md` |
| `inbox.md` | inbox: suggestions before reading, accept | `docs/inbox-triage-plan.md` |
| `model-host.md` | sleeping GPU host, GPU yield, compute status | `docs/operations.md` |
| `benchmark.md` | model benchmark | |
| `embedding-admin.md` | embedding models and indexes | `docs/embedding-models.md` |
| `experts.md` | experts, skills, briefings | `docs/experts.md` |
| `field-rules.md` | custom fields, field rules, source tag, debug mode | `docs/field-rules-plan.md` |
| `findings.md` | findings workspace, dossiers, settings layout | `docs/findings-workspace.md` |
| `proactive.md` | proactive worker invariants | `docs/proactive-architecture.md` |
| `werkbank.md` | KI-Werkbank v2 | `docs/werkbank-architecture.md` |
| `vault.md` | vault memory, note editor, voice memos, research notes | `docs/vault-architecture.md` |
| `ui-visual.md` | colour, accent, tags, phone layout, zoom | `docs/ui-polish-tasks.md` |
