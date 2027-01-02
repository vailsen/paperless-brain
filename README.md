<p align="center">
  <img src="app_ui/static/icon-v3-512.png" alt="PaperlessBrain logo — a brain folded from paper" width="120">
</p>

<h1 align="center">PaperlessBrain</h1>

<p align="center"><b>The brain for your <a href="https://docs.paperless-ngx.com/">Paperless-ngx</a> archive.</b><br>
It reads your documents, charts and drawings included, and answers with the page to prove it.<br>
Runs on your own GPU or any cloud model. Installable on phone and desktop.</p>

<p align="center">
  <a href="https://github.com/vailsen/paperless-brain/releases"><img alt="Latest release" src="https://img.shields.io/github/v/release/vailsen/paperless-brain?color=3563d9"></a>
  <a href="https://github.com/vailsen/paperless-brain/pkgs/container/paperless-brain"><img alt="Docker image on GHCR" src="https://img.shields.io/badge/docker-ghcr.io-3563d9?logo=docker&logoColor=white"></a>
  <a href="https://docs.paperless-ngx.com/"><img alt="For Paperless-ngx" src="https://img.shields.io/badge/for-Paperless--ngx-3563d9"></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-3563d9?logo=python&logoColor=white">
  <a href="https://nicegui.io/"><img alt="Built with NiceGUI" src="https://img.shields.io/badge/built%20with-NiceGUI-3563d9"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-3563d9"></a>
</p>

<p align="center">
  <img src="docs/screenshots/chat-030.png" alt="A chat answer about an electricity price change: checked amounts carry a green tick, and the source letter is open beside it with the passage highlighted" width="900">
</p>

> **Status.** A personal homelab project, shared as-is. Rough edges, no
> full-time maintainer. Issues and PRs get answered when I have time, and good
> work gets merged.

**New in 0.30:** [hybrid document reading](#it-reads-the-whole-document) ·
[document inbox](#new-documents-sorted-before-they-are-read) ·
[checked answers](#answers-you-can-check) ·
[findings and dossiers](#findings-the-archive-speaks-up-optional) ·
[a new note editor](#notes-memories-and-memos-in-one-vault) ·
[sign-in without your password](#quick-start-docker).
Updating from 0.20? Read the [upgrade notes](CHANGELOG.md#upgrading-from-020) first.

## What it does

### Answers you can check

Ask in plain language. The assistant searches, reads and cross-references your
documents, and every claim gets a number: tap it and the page opens with the
passage marked. Amounts, dates and reference numbers are compared with the source
**by code, not by a model**. A green tick means the value is really there. Emails,
calendar entries and web pages are cited the same way.

### It reads the whole document

<img src="docs/screenshots/reading-run-030.png" alt="A reading run: for each document, the time spent in Docling, the language model and embedding" width="100%">

Until now a vision model read every page. The new **hybrid** reading is faster and
more careful: [Docling](https://github.com/docling-project/docling) takes text and
tables straight from the PDF or by OCR, and the vision model only gets the pages
and pictures that need eyes. A number check compares OCR digits with a second reading.

Charts, diagrams and photos get a close look of their own, together with what the
document is about. So you can ask for a value that is printed nowhere:

<img src="docs/screenshots/chart-answer-030.png" alt="Asked for a heat pump's efficiency at minus 10 degrees, the chat reads 2.3 off the curve and shows the chart" width="720">

New installs read this way from the start. An existing archive keeps its old
setting until an admin says yes to the notice on the dashboard.

### New documents, sorted before they are read

<img src="docs/screenshots/inbox-030.png" alt="Document inbox: suggested correspondent, type, date and tag for a new scan, each labelled with where it comes from" width="100%">

The inbox suggests correspondent, type, date, tags and custom fields for each new
scan, and says where each idea comes from: Paperless, similar documents in your
archive, or the AI. Accept, correct, or accept everything the sources agree on.
Your own **field rules** can fill custom fields too: draw the area on a page once.

### Findings: the archive speaks up (optional)

<img src="docs/screenshots/findings-030.png" alt="Findings workspace: a dossier about the electricity price with its state and open questions, and the chat docked beside it" width="100%">

A background worker reads new documents while you are away and tells you what
matters: a deadline, a price increase, a contract worth comparing. Related letters
grow into a **dossier** with its current state, timeline and open questions, and
the chat sits right beside it. Reminders arrive by push or email. Off by default.
→ [docs/proactive.md](docs/proactive.md)

### Notes, memories and memos in one vault

<img src="docs/screenshots/vault-030.png" alt="Note vault: folders for notes, memories and memos, and a note with a table, tasks and a link in the live-preview editor" width="100%">

Your Markdown notes sit next to the archive, in a new editor that formats as you
type, with tables, tasks and links between notes. The same folder holds what the
assistant **remembers** about you, your **deadlines** and findings, and your
**voice memos**: speak, check the tidied text, save. Everything is plain files,
searchable in chat, and Obsidian can open the same folder.
→ [docs/vault.md](docs/vault.md) · [docs/voice-memos.md](docs/voice-memos.md)

### And also

- **Browser**: the archive with live filters, and Ctrl+K to jump anywhere.
- **Experts**: assistants limited to one part of the archive, such as "Car" or "Health".
- **Deep research**: multi-step research across your documents and the web, every quote checked.
- **Writing**: letters, emails, PDF and Word, filed back into Paperless.
- **Model benchmark**: find out which model works best on your hardware.
- **Clean-up (opt-in)**: better document titles, and the improved text written back to Paperless.
- **Languages**: English, German, Polish.

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/dashboard-030.png" alt="Dashboard with documents, system status and a deadline calendar"><br><sub><b>Dashboard</b>: inbox, reading queue, deadlines</sub></td>
    <td width="50%"><img src="docs/screenshots/browser-030.png" alt="Document browser with filters for tags, correspondents and types"><br><sub><b>Browser</b>: filters with live counts</sub></td>
  </tr>
  <tr>
    <td colspan="2"><img src="docs/screenshots/mobile-030.png" alt="Three phone screens: chat, dashboard and document inbox" width="100%"><br><sub><b>On the phone</b>: chat, dashboard, inbox</sub></td>
  </tr>
</table>

<sub>All screenshots show an invented archive. The answers, readings and findings are
real output of a local Qwen3.8 27B on one GPU.</sub>

## Quick start (Docker)

```bash
mkdir paperless-brain && cd paperless-brain
BASE=https://raw.githubusercontent.com/Vailsen/paperless-brain/main
curl -O  $BASE/docker-compose.yml
curl -o .env $BASE/.env.example   # fill in: PAPERLESS_URL, PAPERLESS_SUPERUSER_TOKEN, STORAGE_SECRET, ADMIN_USERS (you)
docker compose up -d              # pulls the prebuilt image from GHCR
```

Two files, ~6 KB — nothing to clone. Prefer a fixed tag (`v0.32.0`) over `main`.

**Before the first start**, point the **vault mount** in `docker-compose.yml` at
the directory holding your notes — one subfolder per Paperless user
(`/srv/obsidian/alice` for user `alice` → mount `- /srv/obsidian:/mnt/vaults`).
Left unchanged, the app creates an empty vault and your real notes are never
indexed.

Then open `http://localhost:8080` and sign in with your **Paperless-ngx API
token** (Paperless → My Profile → API Auth Token) — users and permissions come
from Paperless itself. After that, sign in with a passkey (over HTTPS), an
email code or by approving on a device that is already signed in; the password
never crosses the network. An admin can allow the old password sign-in in
/admin, e.g. for a home install on plain http
([docs/passwordless-login-plan.md](docs/passwordless-login-plan.md)).

**First steps** (the dashboard lists them too): add a model in *Settings → AI Models*, choose the one that reads
your documents in *Admin → Document reading* (it needs image input), then press
**Read** on the dashboard.

First boot downloads the embedding model (~2.2 GB) into a Docker volume, so the
container needs internet access once. The default image includes headless
Chromium for JS-heavy pages; `:lean` is ~1 GB smaller and falls back to
trafilatura. To build from source, clone and swap `image:` for `build: .`.

Installing without Docker → [docs/operations.md](docs/operations.md).

## Prerequisites

| You need | Notes |
|---|---|
| Paperless-ngx | any recent version + a superuser API token |
| A vision-capable model | for reading documents: local (can live on another machine) or any cloud vision model |
| An LLM endpoint for chat | Anthropic- or OpenAI-compatible; added per user in Settings |
| SearXNG · IMAP · CalDAV · speech-to-text · docling-serve · wake-on-request proxy | all optional, each enabling one feature |

## Models and your GPU

Any Anthropic- or OpenAI-compatible endpoint works, local or cloud, added per user
in *Settings → AI Models*. No API key belongs in `.env`.

| Local engine | |
|---|---|
| [Ollama](https://ollama.com/) | tested, the simplest start |
| [Basalt](https://github.com/jesdga95/basalt) | tested |
| [Strata](https://github.com/Niko1221/Strata) | should work through its OpenAI-compatible endpoint, not tested yet |
| vLLM, llama.cpp, LM Studio | through their OpenAI-compatible endpoint |

**GPU in a PC that sleeps?** Put
[wol-llm-proxy](https://github.com/vailsen/wol-llm-proxy) in front of it
(recommended for homelabs). It wakes the machine when a request comes in, holds the
request until the model is ready, and shuts the machine down again when idle.
PaperlessBrain shows asleep / waking / up, and its background work only wakes the
machine at night.

Every setting → [docs/configuration.md](docs/configuration.md).

## Architecture

```mermaid
flowchart LR
    P[Paperless-ngx] <-->|REST API| B(PaperlessBrain)
    B -->|text, tables, OCR| K[Docling]
    B <-->|chat, vision, summaries| L["Your models<br/>(local or cloud)"]
    B <--> C[("ChromaDB<br/>+ JSON per document")]
    B <--> V[/"Vault (Markdown + git)"/]
    B <--> S["Optional: SearXNG,<br/>IMAP, CalDAV"]
    W[Background worker] <--> B
```

A document is read once, stored as JSON and embedded for search
(`multilingual-e5`, or another model chosen by the admin). Who may see what is
always decided by Paperless, with each user's own token.

## Documentation

| | |
|---|---|
| [Configuration](docs/configuration.md) | every `.env` key, models, extraction rules, adding a language |
| [Vault & notes](docs/vault.md) | how memory and your notes are stored, the built-in editor, Obsidian alongside it |
| [Voice memos](docs/voice-memos.md) | transcription services, what to expect |
| [Proactive reminders & insights](docs/proactive.md) | the background worker, push/email, what it does and never does |
| [Operations](docs/operations.md) | OCR write-back, sleeping GPU host (proxy contract, migration), security notes, bare-metal install |

## Why I built this

I tried several existing tools in early 2026 and none fit: I wanted high-end
consumer hardware used properly, a more detailed LLM ingestion, an
information-rich vector database and genuinely useful document views. It grew
feature by feature until it felt worth sharing.

My best results so far come from **Qwen3.6-35B-A3B (MTP, Q4)** as the chat model
— Multi-Token Prediction makes it faster than any cloud model I've tried while
staying strong at tool use. Nothing here is tied to a specific model.

## Contributing

Issues and PRs welcome — early alpha from a personal homelab, so expect rough
edges. Please open an issue before large changes. CI runs the test suite on
every PR.

## Acknowledgements

**[NiceGUI](https://nicegui.io/)** is the entire frontend: every page, dialog
and the streaming chat view is plain Python — no JS build step, no separate
frontend service, no API layer to keep in sync. A one-person project keeps a UI
this large maintainable only because that whole category of work is gone. Thank
you, Zauberzeug.

**[Paperless-ngx](https://docs.paperless-ngx.com/)** is the archive this is built
on — it stores the documents, owns users and permissions, and is why this project
can concentrate on reading and reasoning. PaperlessBrain adds to it; it does not
replace it.

Also standing on: [FastAPI](https://fastapi.tiangolo.com/),
[ChromaDB](https://www.trychroma.com/),
[sentence-transformers](https://sbert.net/) with
[intfloat/multilingual-e5-large-instruct](https://huggingface.co/intfloat/multilingual-e5-large-instruct),
[Docling](https://github.com/docling-project/docling),
[Ollama](https://ollama.com/), [pypdfium2](https://github.com/pypdfium2-team/pypdfium2),
[WeasyPrint](https://weasyprint.org/) and [SearXNG](https://searxng.org/).

## License

[MIT](LICENSE) — use it, fork it, ship it, sell it. Attribution is the only
condition. All runtime dependencies are permissively licensed (MIT / BSD /
Apache-2.0).
