import asyncio
import os

# Session storage (.nicegui/) and credentials must not be group/world-readable.
# Must run before any import that creates files or directories.
os.umask(0o077)

from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from nicegui import app, core, ui

import app_ui.pages.admin  # noqa: F401
import app_ui.pages.brain  # noqa: F401
import app_ui.pages.browser  # noqa: F401
import app_ui.pages.chat  # noqa: F401
import app_ui.pages.dashboard  # noqa: F401
import app_ui.pages.experts  # noqa: F401
import app_ui.pages.inbox  # noqa: F401  — registers /inbox
import app_ui.pages.login  # noqa: F401
import app_ui.pages.settings  # noqa: F401
import app_ui.auth_routes  # noqa: F401  — passkey ceremonies (/api/auth/passkey/…)
import app_ui.memo_routes  # noqa: F401  — registers POST /api/memo/transcribe
import app_ui.vault_routes  # noqa: F401  — registers GET /api/vault/file
import app_ui.doc_image_routes  # noqa: F401  — GET /api/doc-image, /api/doc-words, /api/doc-download
import app_ui.research_routes  # noqa: F401  — registers GET /api/research/pdf (research notes as PDF)
import app_ui.doc_debug_routes  # noqa: F401  — GET /api/admin/doc-debug (debug mode, admins)
import werkbank.v2.ui.page  # noqa: F401  — registers /werkbank
import app_ui.pages.benchmark  # noqa: F401  — registers /benchmark
from proactive.app import register as _register_proactive
from app_ui.brand import ICON_VERSION
from app_ui.tag_style import refresh_tag_colors
from config.settings import settings
from config.version import __version__
from services.clients import cross_ref_index
from services.embedding_registry import invalidate as invalidate_embedding_registry
from werkbank.repository import init_db as _werkbank_init_db
from werkbank.v2.store import reset_stale_runs as _werkbank_reset_runs
from config.logfile import install as _install_logfile

# stdout, stderr and log records also into data/logs/app.log: the container's
# own log goes with it on every deploy.
_install_logfile("app", settings.app_path / "data")

core.sio.eio.max_http_buffer_size = 16 * 1024 * 1024  # 16 MB for HTTP polling fallback
# NiceGUI 3.x derives ping_interval/ping_timeout from reconnect_timeout at startup.
# We do not want that coupling — see `_keep_pings_short()` below, which pins the
# keep-alive to 25s/20s (safe under nginx proxy_read_timeout) regardless.


def _check_vault_root() -> None:
    """Warn loudly if VAULT_ROOT is unusable.

    The common misconfiguration is setting VAULT_ROOT to a *host* path under
    Docker: that directory does not exist inside the container, so vault and
    memory features silently do nothing. Failing quietly here is the worst
    outcome — the app looks healthy and the user loses their notes' indexing
    without ever seeing an error.
    """
    root = settings.vault_root
    if not root.exists():
        print(
            f"[startup] WARNING: VAULT_ROOT does not exist: {root}\n"
            f"          Vault and memory features will not work.\n"
            f"          In Docker, VAULT_ROOT is the path INSIDE the container "
            f"(default /mnt/vaults); set the host location on the left-hand side "
            f"of the volume mapping in docker-compose.yml.",
            flush=True,
        )
        return
    if not os.access(root, os.W_OK):
        print(
            f"[startup] WARNING: VAULT_ROOT is not writable: {root}\n"
            f"          Memory writes will fail. Check ownership and permissions.",
            flush=True,
        )


@app.on_startup
def _keep_pings_short() -> None:
    """Decouple the socket keep-alive from `reconnect_timeout`.

    NiceGUI derives `ping_interval = 0.8 * reconnect_timeout` at startup, so
    raising the reconnect window to survive a backgrounded PWA would also push
    the keep-alive past nginx's `proxy_read_timeout` and have the proxy cut
    every idle socket. The two settings answer different questions — how often
    to prove the socket is alive, and how long to hold a client's UI after it
    goes quiet — so this pins the first and leaves the second long.

    Registered as a startup handler on purpose: NiceGUI assigns its derived
    values before it invokes these, so anything set at import time is lost.
    """
    core.sio.eio.ping_interval = 25
    core.sio.eio.ping_timeout = 20


@core.sio.on("pb_alive")
async def _pb_alive(_sid: str, *_args) -> bool:
    """The round trip a page coming back from the background asks for
    (`app_ui/layout.SOCKET_REVIVE_JS`): an answer proves its socket still
    reaches the server; no answer within 1.5 s and the page reconnects."""
    return True


_client_log_times: list[float] = []


@app.post("/api/pb-client-log")
async def _pb_client_log(request: Request) -> Response:
    """Why a page reloaded (`app_ui/layout.SOCKET_REVIVE_JS`): NiceGUI's own
    reason, or Android having discarded the page in the background. Log only —
    bounded in size and rate, since it needs no session."""
    import json as _json
    import time as _time

    now = _time.monotonic()
    _client_log_times[:] = [t for t in _client_log_times if now - t < 60]
    if len(_client_log_times) >= 30:
        return Response(status_code=204)
    _client_log_times.append(now)
    try:
        data = _json.loads((await request.body())[:1000] or b"{}")
    except ValueError:
        return Response(status_code=204)
    clean = {k: str(data.get(k, ""))[:200].replace("\n", " ") for k in ("kind", "reason", "path", "hidden_ms")}
    print(f"[revive] {clean['kind']}: {clean['reason']} path={clean['path']} "
          f"hidden_ms={clean['hidden_ms']}", flush=True)
    return Response(status_code=204)


@app.on_startup
async def _start_watchdog() -> None:
    _check_vault_root()
    _werkbank_init_db()
    # Docling and Whisper: settings from .env move to the admin area once, and
    # what is set to run on this server gets its model.
    from config.proactive import adopt_env as _adopt_proactive
    from services import docling_reader as _docling
    from services import service_setup as _service_setup
    from services import whisper_local as _whisper

    _service_setup.adopt_env()
    _adopt_proactive()
    if _docling.use() == "local":
        _docling.install()
    _voice = _service_setup.get(_service_setup.WHISPER)
    if _voice["use"] == "local":
        _whisper.install(_voice["local_model"])
    # New installs read with Hybrid; an existing archive asks its admin once.
    from services import ingest_profiles as _ingest_profiles
    from services.clients import sidecar_service as _sidecars

    _ingest_profiles.settle_default(_sidecars.any_read())
    # A run interrupted by a restart is resumable, never auto-resumed:
    # each subtask costs model calls, so restarting one is the user's call.
    _werkbank_reset_runs()
    # Same for a model benchmark run: stopped, continued only by the user.
    from services.benchmark.store import reset_stale_runs as _bench_reset_runs

    _bench_reset_runs()
    # Embedding indexes: an interrupted build is paused, never resumed on its
    # own; the active model is loaded off the event loop (Chroma used to load
    # it at import — now nothing does until the first search otherwise).
    from services import embedding_index as _emb_index

    invalidate_embedding_registry()  # read after init_db created the table
    _emb_index.startup()
    asyncio.get_running_loop().run_in_executor(None, _emb_index._warm_active)
    # Chunks below the current HEADER_VERSION are rebuilt from the sidecars
    # (no vision model) — a chunking change reaches every document on its own.
    asyncio.create_task(_emb_index.auto_rechunk())
    from config.deprecations import warn_removed_settings_once

    warn_removed_settings_once()
    # Card renderers read the tag colour map synchronously, so it has to be warm
    # before the first page renders — otherwise every chip briefly shows its
    # fallback hue and then jumps.
    asyncio.create_task(refresh_tag_colors())
    cross_ref_index.build(str(settings.app_path / settings.extraction_sidecar_path))


# Findings page, reaction endpoint, internal API — only while the proactive system is on.
_register_proactive()

app.add_static_files("/thumbnails", str(settings.app_path / settings.thumb_path))
app.add_static_files("/static", str(settings.app_path / "app_ui" / "static"))

_manifest_path = str(settings.app_path / "app_ui" / "static" / "manifest.json")
_sw_path = str(settings.app_path / "app_ui" / "static" / "sw.js")


@ui.page("/start")
def _start_page() -> RedirectResponse | None:
    """The installed app's entry point and where a login without a target
    leads: the user's start page (Settings > General), else the dashboard."""
    from app_ui.layout import require_auth
    from app_ui.modules import start_target
    from services.user_prefs import get_pref

    if not require_auth():
        return None
    target = start_target(str(get_pref("start_page", "dashboard")), str(get_pref("last_module", "")))
    query = ui.context.client.request.url.query  # `/start?memo=1` keeps its flag
    # A server redirect: no empty page in between.
    return RedirectResponse(target + (f"?{query}" if query else ""), status_code=303)


# Readable addresses for two modules whose routes predate their names. The
# old paths stay for good: they are in notes, links and push messages.
@app.get("/vault")
async def _vault_alias(request: Request) -> RedirectResponse:
    q = request.url.query
    return RedirectResponse("/brain" + (f"?{q}" if q else ""), status_code=307)


@app.get("/research")
async def _research_alias(request: Request) -> RedirectResponse:
    q = request.url.query
    return RedirectResponse("/werkbank" + (f"?{q}" if q else ""), status_code=307)


@app.get("/manifest.json")
async def _serve_manifest(request: Request) -> JSONResponse:
    # Built per request from the static file: the app shortcuts depend on the
    # server's configuration (no memo shortcut without a transcription service)
    # and their names on the browser's language (app_ui/pwa_manifest.py).
    from app_ui.pwa_manifest import build_manifest

    return JSONResponse(
        build_manifest(_manifest_path, request.headers.get("accept-language")),
        media_type="application/manifest+json",
    )


# The service worker must be served from the origin root so its default control
# scope is "/" (a worker at /static/sw.js could only control /static/*). Chrome
# on Android needs an active SW with a fetch handler to offer the WebAPK
# "Install app" flow — without it the app is demoted to a home-screen shortcut.
@app.get("/sw.js")
async def _serve_sw() -> FileResponse:
    return FileResponse(
        _sw_path,
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )


_pdf_cache = str(settings.app_path / "data" / "pdf_cache")
os.makedirs(_pdf_cache, exist_ok=True)
app.add_static_files("/pdftmp", _pdf_cache)

print(f"PaperlessBrain v{__version__}", flush=True)

ui.run(
    host=settings.host,
    title="PaperlessBrain",
    # Without this NiceGUI serves its own default icon at /favicon.ico. Chrome
    # on Android ignores SVG favicons and falls back to that path, which is why
    # only Chrome-mobile showed the generic NiceGUI logo.
    favicon=str(settings.app_path / "app_ui" / "static" / f"icon-{ICON_VERSION}-192.png"),
    storage_secret=settings.storage_secret,
    # The browser's session cookie (NiceGUI's storage id) lives as long as a
    # remembered sign-in may (90 days without use, services/auth_store.py);
    # Starlette's default of 14 days ended it sooner. A "Not my device" sign-in
    # ends on its own after 12 hours — its record says so, not the cookie.
    session_middleware_kwargs={"max_age": 90 * 24 * 3600},
    reload=False,
    port=settings.port,
    proxy_headers=True,
    forwarded_allow_ips="*",
    # How long the server keeps a client's UI alive after its socket goes quiet.
    # A PWA that gets switched away from on a phone is suspended, not closed:
    # the tab is intact, only the websocket dies. At 30s the server had already
    # dropped the client by the time the user came back, and NiceGUI's only
    # answer to a missing client is a full page reload — losing the half-typed
    # message, the open document, the streaming answer. Five minutes covers a
    # normal "check something else and come back". `_keep_pings_short()` keeps
    # the keep-alive independent of this number.
    reconnect_timeout=300,
    # Messages kept for replay after a reconnect. When the page is further
    # behind than this, NiceGUI can only reload it ("outbox rewind failed") —
    # a streaming chat answer or the dashboard's timers fill 1 000 quickly
    # while the phone has the app in the background.
    message_history_length=5000,
)
