# Configuration

Every `.env` key, and the model registry behind them. The
[README](../README.md) has the short version needed to get running.

## AI models & providers

Models are added **per user** in *Settings > AI Models* — base URL, API key,
model id. There are two backend types, `anthropic` and `openai_compatible`, and
both take a **custom base URL**, so anything speaking either protocol works:

- **Local** — Ollama, vLLM, llama.cpp, LM Studio, TGI
- **Direct cloud** — Anthropic, OpenAI, MiniMax, or any provider with a
  compatible endpoint
- **AI gateways / LLM routers** — OpenRouter, Requesty, LiteLLM, Portkey,
  Cloudflare AI Gateway and similar. Point `openai_compatible` at the gateway's
  endpoint (e.g. `https://openrouter.ai/api/v1` or
  `https://router.requesty.ai/v1`), use the gateway key, and set the model id in
  whatever `provider/model` form that gateway expects.

There are no hardcoded provider integrations and no API key belongs in `.env` —
every key lives with its model in the registry. The same registry serves chat,
deep research and vision ingestion, so a gateway model can do all three.

Each model also carries its own temperature, output-token cap and **thinking
mode**. Thinking defaults to *Auto*, which means the request says nothing about
it and the model decides: Claude then never thinks, and a reasoning model like
MiniMax only sometimes does. Set it to ON (with a token budget) to get reasoning
on every turn. Sampling settings such as temperature apply to
OpenAI-compatible models only; the `anthropic` backend leaves them to the model.

## Configuration (`.env` reference)

Copy `.env.example` to `.env` (the short list of keys most installs need);
`.env.example.full` is the annotated reference with every key and its default.
Keys without a default are **required**. Keys
marked *UI* can also be changed in the app, by an admin under *Admin* (the app
value wins; the env value is only the initial fallback).

| Key | Required | Default | Description |
|---|---|---|---|
| `APP_PATH` | ✅ | — | Absolute path to the app root, with trailing slash. In Docker: `/app/` |
| `PAPERLESS_URL` | ✅ | — | Base URL of your Paperless-ngx instance |
| `PAPERLESS_PUBLIC_URL` | | `PAPERLESS_URL` | Address of Paperless as the browser reaches it (header button, "open in Paperless" links). Set it when `PAPERLESS_URL` is an internal address |
| `PAPERLESS_SUPERUSER_TOKEN` | ✅ | — | API token of a Paperless superuser (used for sync; chat requests use each user's own session token) |
| `ADMIN_USERS` | | empty | Paperless usernames, comma-separated, that get the admin area (document reading, embedding models, sign-in). Only settable here. **Empty = no admin area** |
| `IGNORE_INBOX_TAG_AT_SYNC` | | `Inbox` | *UI* — documents carrying this tag are not read. They wait in the [document inbox](#document-reading) until you accept them there or remove the tag in Paperless |
| `EMBEDDING_MODEL` | ✅ | — | Sentence-transformers model id; ships tuned for `intfloat/multilingual-e5-large-instruct` |
| `CHROMA_PATH` | ✅ | — | ChromaDB directory, relative to `APP_PATH` (keep under `data/`) |
| `CHROMA_COLLECTION` | ✅ | — | Collection name for document embeddings |
| `EXTRACTION_SIDECAR_PATH` | ✅ | — | Directory for per-document JSON extraction sidecars |
| `THUMB_PATH` | ✅ | — | Directory for thumbnails |
| `CHROMA_MAX_RESULTS` | | `20` | *UI (Admin > Search)* — max search results per query |
| `BRAIN_HINT_SIMILARITY_THRESHOLD` | | `0.70` | Default only — memory hints are a per-model *distance* in Admin > embedding model > Distance thresholds (0.70 similarity = 0.30 distance) |
| `BRAIN_HINT_WINDOW_FACTOR` | | `1.5` | Default only — per model in the admin area |
| `OLLAMA_SERVER` | | empty | *UI* — Ollama base URL for vision ingestion; the operator's local model host. Not needed when the model that reads documents runs there. A host that sleeps: point this at a wake-on-request proxy (see [Operations](operations.md#sleeping-gpu-host)) |
| `OLLAMA_INGEST_MODEL` | | empty | *UI* — vision model used to read documents |
| `DOCLING_URL`, `DOCLING_API_KEY` | | empty | *UI (Admin > Document reading)*. Taken over once at the first start, then ignored and safe to delete. Without `ADMIN_USERS` they stay in charge |
| `EXTRACTION_PROFILE` | | `en` | *UI* — extraction-rule profile: `en`, `de` or `pl` (see [Extraction rules](#extraction-rules)) |
| `ARCHIVE_LANGUAGE` | | `en` | *UI* — language of AI-generated summaries (archive-level — sidecars are shared by all users) |
| `TZ` | | system | IANA timezone for timestamps on generated documents |
| `AI_GENERATED_TAG_NAME` | | `AI-generated` | *UI* — tag applied to documents the app creates in Paperless |
| `AI_GENERATED_CORRESPONDENT` | | `PaperlessBrain AI` | *UI* — correspondent for AI-generated documents |
| `AI_GENERATED_DOC_TYPE` | | `Information` | *UI* — document type for AI-generated documents |
| `SEARXNG_HOST` | | `http://localhost:8888` | *UI (Admin > AI)*, same rule as `DOCLING_*`: taken over once, then ignored |
| `PROACTIVE_ENABLED`, `PROACTIVE_SWEEP_WINDOWS`, `PROACTIVE_DEADLINE_OFFSETS_DAYS`, `PROACTIVE_DAILY_RUN_TIME`, `PROACTIVE_MODEL_DEFAULT`, `PROACTIVE_CLOUD_ALLOWED` | | off | *UI (Admin > Proactive)*, same rule as `DOCLING_*`. See [Proactive system](proactive.md) |
| `VAULT_ROOT` | | `/mnt/vaults` | Root directory holding one vault subfolder per user. **In Docker this is the path inside the container — leave it at `/mnt/vaults` and set the host location on the left side of the volume mapping.** |
| `BRAIN_SUBFOLDER` | | `PaperlessBrain Memory` | Vault subfolder reserved for agent-curated memory (names a real folder — change only on a fresh install) |
| `MEMO_SUBFOLDER` | | `PaperlessBrain Memos` | Vault subfolder holding one file per voice memo (names a real folder — change only on a fresh install) |
| `VAULT_SYNC_COOLDOWN_S` | | `3` | Min seconds between vault sync runs per user |
| `WHISPER_URL`, `WHISPER_API_KEY`, `WHISPER_MODEL`, `WHISPER_LANGUAGE` | | empty | *UI (Admin > Voice)*, same rule as `DOCLING_*`. See [Voice memos](voice-memos.md) |
| `MEMO_MAX_UPLOAD_MB` | | `25` | Upload cap for a single recording |
| `MEMO_MAX_SECONDS` | | `300` | Hard stop for a recording, so a stuck press cannot record forever |
| `STORAGE_SECRET` | ✅ | — | Secret encrypting server-side sessions — generate with `python -c "import secrets; print(secrets.token_hex(32))"` |
| `HOST` / `PORT` | | `0.0.0.0` / `8080` | Bind address and port |

## Document reading

How a document is read is set for everyone under **Admin > Document reading**, as a
profile:

| Profile | How it reads |
|---|---|
| **Hybrid** (new installs) | [Docling](https://github.com/docling-project/docling) takes text and tables from the PDF, or reads scans with OCR. Pages it cannot read well, charts, drawings and photos go to the vision model. Numbers read by OCR are checked by a second reading |
| **Vision only** | every page goes through the vision model, as in versions before 0.30 |

Copy a profile to change its thresholds. An archive read before 0.30 keeps its
profile until an admin answers the notice on the dashboard.

**Where Docling runs** is set in *Admin > Document reading*: on this server (inside the
app, on the CPU; the models are downloaded automatically), remote, or off (the vision
model then reads every page). On a small server, a docling-serve on a stronger
machine is worth it. Behind [wol-llm-proxy](https://github.com/vailsen/wol-llm-proxy)
that machine may sleep.

**The way of a document.** With the inbox tag it waits in the **document inbox**
(dashboard), where you get suggestions for correspondent, type, tags, date and custom
fields. Once accepted, or without the tag, it is in the **reading queue**. You start
the reading on the dashboard, and **Reading run** shows what happens.

**Reading documents again.** Nothing is read again on its own. An admin allows it
per user (*Admin > Document reading > Re-ingest for users*); that user then opens
**Overview** on the dashboard, tab "Read", and ticks documents. Scans, drawings and
technical reports gain the most.

**Glossary** (dashboard): names and technical terms from your archive, which help the
model to spell them correctly.

## Extraction rules

Ingestion prompts are keyed to your Paperless **document type** names. Because
those names are whatever *you* called them, the rules ship as selectable
profiles in `config/extraction_rules/`:

| `EXTRACTION_PROFILE` | Contents |
|---|---|
| `en` (default) | ~13 common international types — Invoice, Receipt, Contract, Bank Statement, Payslip, Insurance Policy, Tax Assessment, Notice, Certificate, Letter, Report, Rental Agreement |
| `de` | ~46 types for the German legal/administrative domain |
| `pl` | types for the Polish legal/administrative domain |

Any document type without its own entry falls through to `_default`, which still
produces usable extraction — it just lacks type-specific guidance. **Nothing
breaks if your types don't match**; the results are simply more generic.

To tailor it, edit the profile module and add entries keyed by your exact
Paperless document-type name:

```python
# config/extraction_rules/en.py
RULES["Warranty"] = {
    "prompt": BASE_INSTRUCTIONS + """
Document type: Warranty certificate.
Pay particular attention to:
- Product, serial number and purchase date
- Warranty period and expiry date
- What is covered and what voids the warranty
""",
}
```

To add a whole profile, drop `<code>.py` next to the others exporting a `RULES`
dict and add the code to `AVAILABLE_PROFILES` in `__init__.py`. It then appears
in the profile selector automatically.

The profile follows **the names of your Paperless document types**, not the
language of the documents. An English invoice filed as `Rechnung` still matches
the `de` rules — so a mixed-language archive needs no special handling.

`ARCHIVE_LANGUAGE` separately controls the language of generated summaries;
extracted page text always keeps the document's original language, whatever it
is. Both are set in **Admin > Document reading**, with the `.env` values as
fallback.

## Custom fields and field rules

PaperlessBrain reads Paperless custom fields (the document dialog, the browser's
filters and quick filter, Ctrl/Cmd+K, the chat's `search_exact` and document
details). **Field rules** (Settings > Documents) fill a field from what the
analysis found, per user, in code — see `docs/field-rules-plan.md`.

- A rule only targets a field that already exists in Paperless and that your
  user can see (Paperless has permissions per custom field). Create fields in
  Paperless-ngx; one rule per field.
- Values are written with your own Paperless token. A write changes the
  document's `modified` date and can trigger a Paperless workflow with the
  trigger "Document updated".
- Tested against Paperless-ngx 2.x (API `custom_fields` on documents,
  `/api/custom_fields/`). A select field needs its options in Paperless; a
  value with no matching option is reported, never added.
- After each sync, the rules of other users run only if they granted background
  access (Settings > Proactive); otherwise at their next sync or "Rescan".

## Languages (i18n)

UI ships in **English, German and Polish** (Polish is maintained by the community,
new texts may appear in English first); each user picks their language in Settings
(chat answers follow it automatically). Adding a language:

1. Add the code to `SUPPORTED_LANGUAGES` in `i18n.py` (e.g. `"fr": "Français"`).
2. `pybabel init -i locales/messages.pot -d locales -l fr`
3. Translate `locales/fr/LC_MESSAGES/messages.po`.
4. `pybabel compile -d locales`
