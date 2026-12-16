# app_ui/pages/dashboard.py
import asyncio
import logging
import calendar
import hashlib
import html as _html
import json
import os
import re
import time
from datetime import date, datetime

import httpx
from nicegui import ui

from services.session_auth import get_session_token
from services.user_prefs import bind_user, get_pref, set_pref

from app_ui.cluster_dialog import create_cluster_dialog
from app_ui.document_dialog import create_document_dialog
from app_ui.similar_dialog import create_similar_dialog
from app_ui.layout import page_layout, require_auth
from app_ui.tag_style import invalidate_tag_colors, refresh_tag_colors
from config.extraction_rules import PROMPT_VERSION
from config.settings import settings
from i18n import get_translator
from models.result_document import DocumentResult
from pipelines.delete import delete_document
from pipelines.ingest import ingest_document
from pipelines.paperless_db_sync import check_sync_state
from services import paperless_links
from services import sync_state
from services.clients import (
    chroma,
    cross_ref_index,
    get_session_paperless,
    paperless,
    sidecar_service,
    thumbnail_service,
)
from services.credential_store import load_credentials

# ── module-level sync state (persists across page navigations) ───────────────

_SYNC_LOG: list[str] = []
# Bumped on every sync start. Connected pages compare it against what they last
# painted, so they drop the previous run's lines instead of appending to them.
_SYNC_RUN: list[int] = [0]


class _SyncStopped(Exception):
    """The user stopped the sync; skips the optional steps after ingest."""

# ── helpers ──────────────────────────────────────────────────────────────────


def _month_html(year: int, month: int, day_data: dict[int, list[dict]]) -> str:
    """Render calendar month. day_data: {day: [{description, paperless_id}, ...]}

    Runs at render time, inside the page: weekday labels and the tooltip's
    "more" line follow the user's language (issue #112)."""
    _ = get_translator()
    cal = calendar.monthcalendar(year, month)
    today = date.today()
    dow = [_("Mon"), _("Tue"), _("Wed"), _("Thu"), _("Fri"), _("Sat"), _("Sun")]
    header = "".join(
        f'<th style="width:32px;padding:4px 0;font-size:.7rem;color:var(--c-text-muted);">{_html.escape(d)}</th>'
        for d in dow
    )
    rows = []
    for week in cal:
        cells = []
        for day in week:
            if day == 0:
                cells.append("<td></td>")
                continue
            is_today = year == today.year and month == today.month and day == today.day
            actions = day_data.get(day, [])
            is_dl = bool(actions)

            # A deadline is marked with a dot under the date, not a saturated
            # fill. Five solid purple squares across three months drew more
            # attention than the deadline table underneath them.
            if is_today:
                bg = "background:var(--c-border);color:var(--c-text);font-weight:600;"
            elif is_dl:
                bg = "color:var(--c-text);font-weight:600;"
            else:
                bg = "color:var(--c-text-muted);"

            extra = ""
            if is_dl:
                # tooltip: concatenate action descriptions
                tooltip_lines = []
                for a in actions[:5]:
                    desc = a.get("description") or ""
                    if len(desc) > 60:
                        desc = desc[:57] + "…"
                    tooltip_lines.append(desc)
                if len(actions) > 5:
                    tooltip_lines.append(_("… +{n} more").format(n=len(actions) - 5))
                tooltip = _html.escape("\n".join(tooltip_lines))

                # first doc id for click handler
                first_id = actions[0].get("paperless_id")
                cursor = "cursor:pointer;"
                onclick = (
                    f' onclick="window.__openDocById({first_id})"' if first_id else ""
                )
                extra = f' title="{tooltip}"{onclick}'
                bg += cursor

            style = (
                "width:32px;height:30px;text-align:center;font-size:.75rem;"
                f"border-radius:6px;position:relative;{bg}"
            )
            dot = '<span class="cal-dot"></span>' if is_dl else ""
            cells.append(f'<td style="{style}"{extra}>{day}{dot}</td>')
        rows.append(f"<tr>{''.join(cells)}</tr>")
    return (
        '<table style="border-collapse:collapse;width:100%;">'
        f"<thead><tr>{header}</tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table>"
    )


#: The dashboard's last service answers, per user (the Ollama row is the user's
#: own model host): shown at once on the next visit, then refreshed.
_STATUS_CACHE: dict[str, dict] = {}


def _load_actions() -> list[dict]:
    index_path = settings.app_path / settings.extraction_sidecar_path / "index.json"
    try:
        with open(index_path) as f:
            return json.load(f).get("actions", [])
    except (OSError, json.JSONDecodeError):
        return []


def _last_sync_label() -> str:
    index_path = settings.app_path / settings.extraction_sidecar_path / "index.json"
    try:
        mtime = os.path.getmtime(index_path)
        return datetime.fromtimestamp(mtime).strftime("%d.%m.%Y %H:%M")
    except OSError:
        return "—"


def _parse_date(s: str | None) -> date | None:
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def _local_ollama_urls(username: str = "", token: str = "") -> list[str]:
    """Distinct base URLs of the user's local-lane models, in registry order.

    `lane` marks the concurrency lane, not the machine — it says "runs on my own
    GPU", not "runs on THIS host". So several local models may well point at
    different boxes, and the registry order is just the user's sort order in
    Settings. Callers that need one specific machine have to handle >1 entry.
    """
    if not (username and token):
        return []
    urls: list[str] = []
    try:
        from services.model_registry import get_models

        for mdl in get_models(username, token):
            if mdl.get("lane") != "local" or not mdl.get("base_url"):
                continue
            url = mdl["base_url"].rstrip("/")
            if url.endswith("/v1"):
                url = url[:-3]
            if url not in urls:
                urls.append(url)
    except Exception:
        pass
    return urls


def _resolve_ollama_server(username: str = "", token: str = "") -> str:
    """Return Ollama base URL: settings → first local-lane model → empty.

    Good enough for the reachability probe (any local host answering means the
    GPU is up).
    """
    if settings.ollama_server:
        return settings.ollama_server
    urls = _local_ollama_urls(username, token)
    return urls[0] if urls else ""


async def _fetch_paperless_count() -> int | None:
    """Documents the sync would index: all of Paperless minus those carrying the
    no-ingest tag (the same rule as ``check_sync_state``). Counting the inbox too
    made a finished sync read "523 / 533", as if it were behind."""
    from werkbank.settings_store import get_no_ingest_tag

    base = settings.paperless_url.rstrip("/")
    try:
        async with httpx.AsyncClient(
            headers={"Authorization": f"Token {settings.paperless_superuser_token}"},
            timeout=5,
        ) as client:
            resp = await client.get(f"{base}/api/documents/?page_size=1")
            resp.raise_for_status()
            total = resp.json().get("count", 0)
            tag = get_no_ingest_tag()
            if not tag:
                return total
            resp = await client.get(f"{base}/api/tags/", params={"name__iexact": tag})
            resp.raise_for_status()
            skipped = sum(
                t.get("document_count", 0)
                for t in resp.json().get("results", [])
                if t.get("name") == tag
            )
            return max(total - skipped, 0)
    except Exception:
        return None


async def _inference_status(username: str = "", token: str = "") -> tuple[bool, str, str] | None:
    """Status of the local inference endpoint for the dashboard row:
    `(reachable, state, info)`.

    The endpoint may be one engine (Ollama, llama.cpp, vLLM, …) or a proxy that
    routes to several (wol-llm-proxy: Ollama and Basalt on one port). Behind a
    proxy (`/proxy/status` answers) its view counts — asleep / waking / up /
    shutting down, and which engines are up; a sleeping host is not an error,
    it wakes on the next request. A plain server is asked the OpenAI-compatible
    `/v1/models` every engine serves (`_probe_endpoint`). None = no local
    endpoint configured."""
    srv = _resolve_ollama_server(username, token)
    if not srv:
        return None
    from services import model_host

    st = await model_host.proxy_status(srv)
    if st is None:
        info = await _probe_endpoint(srv)
        return (info is not None, "up" if info is not None else "offline", info or "")
    host = st.get("host")
    if host == "up":
        engines = [n for n, v in (st.get("services") or {}).items() if v == "up" and _is_engine(n)]
        return (True, "up", ", ".join(engines))
    state = {"asleep": "asleep", "waking": "waking", "shutting_down": "shutting down"}.get(host, str(host))
    return (True, state, "")


#: Upstreams of a proxy that serve speech, not text models (wol-llm-proxy:
#: speaches, qwen3-tts) — not shown as inference engines.
_SPEECH_MARKERS = ("speach", "speech", "tts", "whisper", "stt")


def _is_engine(name: str) -> bool:
    return not any(m in name.lower() for m in _SPEECH_MARKERS)


async def _probe_endpoint(srv: str) -> str | None:
    """Reachability of a plain inference server: "" or a short info (Ollama's
    version, else the number of models `/v1/models` lists), None when it does
    not answer."""
    try:
        m = re.search(r"^(https?)://([^:/]+)(?::(\d+))?", srv)
        if not m:
            return None
        host = m.group(2)
        port = int(m.group(3) or (443 if m.group(1) == "https" else 80))
        # asyncio.open_connection respects wait_for cancellation even on DROP firewalls;
        # httpx's connect timeout does not reliably fire against silent packet drops.
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout=2.0
        )
        writer.close()
        await writer.wait_closed()
        root = srv.rstrip("/")
        if root.endswith("/v1"):
            root = root[:-3]
        async with httpx.AsyncClient(timeout=3) as client:
            try:
                resp = await client.get(f"{root}/api/version")
                if resp.status_code == 200 and isinstance(resp.json(), dict) and resp.json().get("version"):
                    return f"Ollama {resp.json()['version']}"
            except (httpx.HTTPError, ValueError):
                pass
            resp = await client.get(f"{root}/v1/models")
            resp.raise_for_status()
            return ""
    except Exception:
        return None


async def _safe_chroma_count() -> int | None:
    try:

        def _count() -> int:
            results = chroma.collection.get(
                where={"chunk_index": {"$eq": 0}}, include=[]
            )
            return len(results["ids"])

        return await asyncio.wait_for(asyncio.to_thread(_count), timeout=10.0)
    except Exception:
        return None


# ── page ─────────────────────────────────────────────────────────────────────


@ui.page("/")
async def dashboard():
    if not require_auth():
        return
    page_layout()

    _ = get_translator()

    def _month_name(m: int) -> str:
        # Render-time month names (msgid = German). _MONTH_DE is import-time and
        # cannot be wrapped there; these literals are what pybabel extracts.
        return [
            _("January"), _("February"), _("March"), _("April"),
            _("May"), _("June"), _("July"), _("August"),
            _("September"), _("October"), _("November"), _("December"),
        ][m - 1]

    from nicegui import app as ng_app

    _username = ng_app.storage.user.get("paperless_user", "")
    _token = get_session_token()
    _creds = load_credentials(_username, _token) if _username and _token else {}
    # Per-user preference now. The encrypted credential file held a copy too —
    # read once as a fallback for users who hid deadlines before, never written.
    _stored_hidden = get_pref("hidden_actions")
    _hidden_keys: set[str] = set(
        _stored_hidden if _stored_hidden is not None
        else _creds.get("dashboard", {}).get("hidden_actions") or []
    )
    _show_hidden: list[bool] = [False]
    _render_deadline: list = [None]  # forward ref set in _refresh_status

    from app_ui.pages.browser import _render_card

    def _pinned_ids() -> set[int]:
        return set(get_pref("pinned_doc_ids") or [])

    def _on_pin(result: DocumentResult) -> None:
        doc_id = result.document.id
        cache: list[dict] = list(get_pref("pinned_docs_cache") or [])
        if doc_id in _pinned_ids():
            cache = [d for d in cache if d["id"] != doc_id]
            ui.notify(_("#{id} unpinned").format(id=doc_id), timeout=1500)
        else:
            cache.append({"id": doc_id, "title": result.document.title})
            ui.notify(_("#{id} pinned").format(id=doc_id), type="positive", timeout=1500)
        set_pref("pinned_doc_ids", [d["id"] for d in cache])
        set_pref("pinned_docs_cache", cache)

    open_document, _doc_dialog = create_document_dialog(
        pin_fn=lambda r: _on_pin(r),
        get_pin_state_fn=lambda doc_id: doc_id in _pinned_ids(),
        open_cluster_fn=lambda doc_id: open_cluster(doc_id),
        open_similar_fn=lambda doc_id: open_similar(doc_id),
    )

    open_cluster = create_cluster_dialog(
        open_document_fn=open_document,
        pin_fn=lambda r: _on_pin(r),
        get_pinned_ids_fn=_pinned_ids,
        render_card_fn=_render_card,
    )

    open_similar = create_similar_dialog(
        open_document_fn=open_document,
        pin_fn=lambda r: _on_pin(r),
        get_pinned_ids_fn=_pinned_ids,
        render_card_fn=_render_card,
    )

    ui.add_head_html("""<style>
    html, body { overflow: hidden !important; }
    .q-page { min-height: 0 !important; overflow: hidden !important; }
    .dash-card {
        background: var(--c-surface);
        border: 1px solid var(--c-border);
        border-radius: 12px;
        padding: 20px 24px;
        display: flex;
        flex-direction: column;
    }
    .deadline-row td { transition: background .1s; }
    .deadline-row:hover td { background: var(--c-accent-soft) !important; }
    /* Purple is reserved for the user's own input and the active selection.
       A document reference is neither — it is a link, so it looks like one. */
    .doc-link {
        color: var(--c-text-2);
        cursor: pointer;
        text-decoration: underline;
        text-underline-offset: 2px;
        text-decoration-color: var(--c-border-strong);
        font-family: monospace;
    }
    .doc-link:hover { color: var(--c-text); text-decoration-color: currentColor; }
    .cal-dot {
        position: absolute; left: 50%; bottom: 3px; transform: translateX(-50%);
        width: 4px; height: 4px; border-radius: 50%;
        background: var(--c-text-2); pointer-events: none;
    }
    </style>""")

    with ui.element("div").style(
        "height:calc(100dvh - var(--q-header-height,52px)); overflow-y:auto; width:100%;"
    ):
        with ui.column().style(
            "width:100%; max-width:1200px; margin:0 auto; padding:24px 24px 40px; gap:20px;"
        ):
            with ui.row().classes("w-full items-center no-wrap gap-2"):
                ui.label(_("Dashboard")).classes("text-gray-100 text-2xl font-bold")
                ui.element("div").style("flex:1")
                ui.button(_("Glossary"), icon="menu_book", on_click=lambda: _open_glossary()).props(
                    "flat dense no-caps").classes("card-action-btn")

            # Glossary suggestions sit at the top, where they are seen first
            # (app_ui/glossary_dialog.py). The scan runs after the page is up.
            @ui.refreshable
            def _glossary_banner() -> None:
                from services import glossary as _gl

                n = len(_gl.pending(_username)) if _username else 0
                if not n:
                    return
                with ui.element("div").classes("dash-card w-full").style("padding:12px 16px;"):
                    with ui.row().classes("w-full items-center gap-3").style("flex-wrap:wrap;"):
                        ui.icon("menu_book").style("color:var(--c-text-2)")
                        ui.label(_("{n} terms from your documents for your glossary").format(n=n)).classes(  # TODO i18n-plural
                            "text-sm").style("flex:1 1 200px; min-width:0; color:var(--c-text)")
                        ui.button(_("Review"), on_click=lambda: _open_glossary()).props(
                            "unelevated dense no-caps color=primary")

            _glossary_banner()

            # The module overview moved to the "?" in the header (app_ui/help_dialog.py).

            # ── top row: 3 stat cards (equal height via align-items:stretch) ────
            with ui.row().style(
                "width:100%; gap:20px; flex-wrap:wrap; align-items:stretch;"
            ):
                # 1) Sync-Status card
                with (
                    ui.element("div")
                    .classes("dash-card flex-1")
                    .style("min-width:260px;")
                ):
                    with ui.row().classes("items-center gap-4 w-full flex-1"):
                        with ui.column().style("gap:4px; flex:1;"):
                            with ui.row().classes("items-baseline gap-1"):
                                sync_value = ui.label("—").style(
                                    "font-size:1.75rem;font-weight:700;color:var(--c-text);"
                                )
                                ui.label(_("Documents")).classes("text-gray-400 text-sm")
                            sync_sub = ui.label(_("Loading...")).classes(
                                "text-gray-500 text-xs"
                            )
                            last_sync_label_el = ui.label(
                                _("Last sync: {ts}").format(ts=_last_sync_label())
                            ).classes("text-gray-600 text-xs")
                            outdated_label_el = ui.label("").classes("text-amber-400 text-xs")
                            outdated_label_el.set_visibility(False)
                    ui.separator().style("border-color:var(--c-surface); margin-top:12px; margin-bottom:8px;")
                    with ui.column().classes("gap-1 w-full"):
                        with ui.row().classes("items-center justify-between w-full"):
                            ui.label("Paperless-ngx").style(
                                "font-size:.78rem;font-weight:600;"
                                "color:var(--c-text-muted);"
                            )
                            with ui.row().classes("items-center gap-0"):
                                sync_btn = (
                                    ui.button(icon="sync")
                                    .props("flat dense round size=sm")
                                    .classes("footer-icon")
                                    .tooltip(_("Synchronize Paperless now"))
                                )
                                stop_sync_btn = (
                                    ui.button(icon="stop")
                                    .props("flat dense round size=sm")
                                    .classes("footer-icon")
                                    .tooltip(_("Stop the sync after the current document"))
                                )
                                stop_sync_btn.set_visibility(False)
                                log_btn = (
                                    ui.button(icon="info")
                                    .props("flat dense round size=sm")
                                    .classes("footer-icon")
                                    .tooltip(_("Sync log"))
                                )
                        with ui.row().classes("items-center justify-between w-full"):
                            ui.label(_("Brain vault")).style(
                                "font-size:.78rem;font-weight:600;"
                                "color:var(--c-text-muted);"
                            )
                            # The vault syncs on its own (every chat turn and a
                            # background check), so there is no button for it.
                            dream_btn = (
                                ui.button(_("Tidy up memory"), icon="bedtime")
                                .props("flat dense no-caps size=sm")
                                .classes("footer-icon")
                                .style("font-size:.72rem")
                                .tooltip(_("Analyze and clean up memory"))
                            )

                # 2) System-Status card — capture dot/badge refs
                _status_items: list[tuple] = []

                with (
                    ui.element("div")
                    .classes("dash-card flex-1")
                    .style("min-width:200px;")
                ):
                    ui.label(_("System status")).style(
                        "font-size:.78rem;font-weight:600;"
                        "color:var(--c-text-muted);margin-bottom:12px;"
                    )
                    with ui.column().style("gap:8px; flex:1; justify-content:center;"):
                        from services import service_status as _svc

                        _services = [
                            ("Paperless NGX", "paperless"),
                            ("ChromaDB", "chroma"),
                            (_("Local inference"), "inference"),
                        ]
                        # Optional services: only the ones this installation uses,
                        # folded below the core so the card stays a glance.
                        _optional = []
                        if settings.searxng_host:
                            _optional.append((_("SearXNG (web search)"), "searxng"))
                        if settings.whisper_url:
                            _optional.append((_("Whisper (transcription)"), "whisper"))
                        if _svc.worker() is not None:
                            _optional.append((_("Proactive worker"), "worker"))
                        for label_text, key in _services:
                            with ui.row().classes("items-center gap-2"):
                                dot = ui.element("div").style(
                                    "width:8px;height:8px;border-radius:50%;"
                                    "background:var(--c-border);flex-shrink:0;"
                                )
                                _pl_base = paperless_links.public_base() if key == "paperless" else ""
                                if _pl_base:
                                    ui.link(label_text, _pl_base, new_tab=True).classes(
                                        "text-gray-300 text-sm flex-1 no-underline hover:underline"
                                    ).style("color:inherit").tooltip(_("Open Paperless-ngx"))
                                else:
                                    ui.label(label_text).classes(
                                        "text-gray-300 text-sm flex-1"
                                    )
                                badge = ui.label("…").classes("text-gray-500 text-xs")
                                if key == "inference":
                                    from app_ui import inference_timeline

                                    ui.button(
                                        icon="timeline",
                                        on_click=lambda: inference_timeline.open_dialog(_),
                                    ).props("flat round dense size=sm").classes(
                                        "card-action-btn"
                                    ).tooltip(_("Activity of the last two weeks"))
                            _status_items.append((dot, badge, key))
                            if key == "inference":
                                # Generating or idle, what is loaded, last speed —
                                # filled by the compute timer once the endpoint answers.
                                compute_rows: dict = {"rows": []}

                                @ui.refreshable
                                def compute_view() -> None:
                                    for icon, text in compute_rows["rows"]:
                                        with ui.row().classes("items-start gap-1 no-wrap w-full min-w-0"):
                                            ui.icon(icon).style(
                                                "font-size:.9rem;color:var(--c-text-muted);margin-top:1px")
                                            ui.label(text).classes("text-xs min-w-0").style(
                                                "color:var(--c-text-2);overflow-wrap:anywhere")

                                compute_box = ui.column().classes("w-full min-w-0 gap-0").style(
                                    "padding-left:16px;margin-top:-4px;")
                                with compute_box:
                                    compute_view()
                                compute_box.set_visibility(False)
                                from config.proactive import is_enabled as _proactive_on

                                if _proactive_on():
                                    from app_ui import background_pause

                                    with ui.column().classes("w-full min-w-0 gap-0").style(
                                            "padding-left:12px;margin-top:-4px;"):
                                        background_pause.render(_, _username)

                        # Optional services + the user's integrations, folded: one
                        # line says how many answer, a red dot if one does not.
                        with ui.expansion().classes("w-full pb-opt-services").props(
                                "dense dense-toggle header-class=q-px-none") as opt_exp:
                            with opt_exp.add_slot("header"):
                                with ui.row().classes("items-center gap-2 w-full no-wrap"):
                                    opt_dot = ui.element("div").style(
                                        "width:8px;height:8px;border-radius:50%;"
                                        "background:var(--c-border);flex-shrink:0;"
                                    )
                                    ui.label(_("Optional services")).classes("text-gray-300 text-sm flex-1")
                                    opt_badge = ui.label("…").classes("text-gray-500 text-xs")
                            for label_text, key in _optional:
                                with ui.row().classes("items-center gap-2"):
                                    dot = ui.element("div").style(
                                        "width:8px;height:8px;border-radius:50%;"
                                        "background:var(--c-border);flex-shrink:0;"
                                    )
                                    ui.label(label_text).classes("text-gray-300 text-sm flex-1")
                                    badge = ui.label("…").classes("text-gray-500 text-xs")
                                _status_items.append((dot, badge, key))
                            # E-Mail and Calendar config status (filled after cred load)
                            with ui.row().classes("items-center gap-2"):
                                imap_dot = ui.element("div").style(
                                    "width:8px;height:8px;border-radius:50%;"
                                    "background:var(--c-border);flex-shrink:0;"
                                )
                                ui.label(_("Email (IMAP)")).classes(
                                    "text-gray-300 text-sm flex-1"
                                )
                                imap_badge = ui.label("…").classes("text-gray-500 text-xs")
                            with ui.row().classes("items-center gap-2"):
                                cal_dot = ui.element("div").style(
                                    "width:8px;height:8px;border-radius:50%;"
                                    "background:var(--c-border);flex-shrink:0;"
                                )
                                ui.label(_("Calendar")).classes("text-gray-300 text-sm flex-1")
                                cal_badge = ui.label("…").classes("text-gray-500 text-xs")

                # 3) Fristen overview card
                with (
                    ui.element("div")
                    .classes("dash-card flex-1")
                    .style("min-width:200px;")
                ):
                    ui.label(_("Deadlines")).style(
                        "font-size:.78rem;font-weight:600;"
                        "color:var(--c-text-muted);margin-bottom:12px;"
                    )
                    with ui.column().style("gap:4px; flex:1; justify-content:center;"):
                        with ui.row().classes("items-end gap-3"):
                            # A count is not a state to react to — the overdue
                            # line below it is. Neutral keeps the emphasis there.
                            deadline_count_label = ui.label("—").style(
                                "font-size:2.5rem;font-weight:700;color:var(--c-text);"
                            )
                            with ui.column().style("gap:2px;margin-bottom:4px;"):
                                deadline_upcoming_label = ui.label("").classes(
                                    "text-gray-400 text-xs"
                                )
                                deadline_overdue_label = ui.label("").classes(
                                    "text-red-400 text-xs"
                                )

            # ── bottom: calendar + table ─────────────────────────────────────
            with ui.element("div").classes("dash-card").style("width:100%;"):
                with (
                    ui.row()
                    .classes("items-center justify-between w-full")
                    .style("margin-bottom:16px;")
                ):
                    ui.label(_("Calendar & deadlines")).style(
                        "font-size:.78rem;font-weight:600;"
                        "color:var(--c-text-muted);"
                    )
                    with ui.row().classes("items-center gap-1"):
                        btn_prev = ui.button(icon="chevron_left").props(
                            "flat dark dense"
                        )
                        btn_next = ui.button(icon="chevron_right").props(
                            "flat dark dense"
                        )

                calendar_row = ui.row().style(
                    "gap:24px; flex-wrap:wrap; margin-bottom:24px;"
                )
                table_container = ui.element("div").classes(
                    "deadline-table-anchor"
                ).style("width:100%; overflow-y:auto; max-height:55vh;")

            # ── The archive: over time, tidiness, duplicates ──────────────
            archive_box = ui.column().classes("w-full gap-5")


    # ── JS bridge (same pattern as chat.py) ──────────────────────────────────
    _doc_handler = ui.element("div").style("display:none;")

    async def _handle_doc_open(e) -> None:
        try:
            args = e.args
            if isinstance(args, (list, tuple)):
                args = args[0] if args else None
            doc_id = int(args)
            doc = await get_session_paperless().get_document(doc_id)
            await open_document(DocumentResult(document=doc))
        except (TypeError, ValueError, Exception):
            pass

    _doc_handler.on("docOpen", _handle_doc_open)

    # ── Glossary (services/glossary.py) ──
    def _open_glossary() -> None:
        from app_ui.glossary_dialog import open_glossary

        if _username:
            open_glossary(_username, _open_doc_id, on_change=_glossary_banner.refresh)

    async def _glossary_scan() -> None:
        """Suggestions from every document the user can open — the first run
        covers the archive as it is; later ones only when a sidecar changed."""
        from services import glossary as _gl

        if not _username:
            return
        try:
            ids = await get_session_paperless().visible_ids()
            await asyncio.to_thread(_gl.scan, _username, set(ids))
        except Exception:  # noqa: BLE001 — the dashboard never waits on it
            logging.getLogger(__name__).warning("glossary scan failed", exc_info=True)
            return
        _glossary_banner.refresh()

    ui.timer(1.5, _glossary_scan, once=True)

    # ── Archive section (app_ui/dashboard_archive.py) ──
    async def _open_doc_id(doc_id: int) -> None:
        try:
            doc = await get_session_paperless().get_document(int(doc_id))
        except Exception:  # noqa: BLE001 — gone or not readable: nothing to open
            ui.notify(_("No longer in Paperless."), type="warning")
            return
        await open_document(DocumentResult(document=doc))

    async def _load_archive() -> None:
        from app_ui import dashboard_archive as _da
        from pipelines.search import _drop_no_ingest

        ui.add_head_html(_da._CSS)
        pl = get_session_paperless()
        try:
            docs = _drop_no_ingest(await pl.list_catalogue())
        except Exception as exc:  # noqa: BLE001 — Paperless down: the rest of the page stays
            with archive_box:
                ui.label(_("Could not load the document list: {err}").format(err=exc)).classes("text-xs")
            return
        fill = _da.render_archive(archive_box, docs, _open_doc_id, _username, pl)
        await fill()

    ui.timer(0.3, _load_archive, once=True)
    _doc_listener_id = list(_doc_handler._event_listeners.keys())[0]

    ui.add_head_html(f"""<script>
window.__openDocById = function(docId) {{
    if (!window.socket || !window.did_handshake) {{
        setTimeout(function() {{ window.__openDocById(docId); }}, 100);
        return;
    }}
    window.socket.emit('event', {{
        id: {_doc_handler.id},
        client_id: window.clientId,
        listener_id: {json.dumps(_doc_listener_id)},
        args: [String(docId)]
    }});
}};
</script>""")

    # ── JS bridge: hide/unhide action rows ───────────────────────────────────
    _hide_handler = ui.element("div").style("display:none;")

    async def _handle_hide_action(e) -> None:
        try:
            args = e.args
            if isinstance(args, (list, tuple)):
                args = args[0] if args else None
            key = str(args or "")
            if key in _hidden_keys:
                _hidden_keys.discard(key)
            else:
                _hidden_keys.add(key)
            set_pref("hidden_actions", list(_hidden_keys))
            if _render_deadline[0]:
                _render_deadline[0]()
        except Exception:
            pass

    _hide_handler.on("hideAction", _handle_hide_action)
    _hide_listener_id = list(_hide_handler._event_listeners.keys())[0]

    ui.add_head_html(f"""<script>
window.__toggleHideAction = function(key) {{
    if (!window.socket || !window.did_handshake) {{
        setTimeout(function() {{ window.__toggleHideAction(key); }}, 100);
        return;
    }}
    window.socket.emit('event', {{
        id: {_hide_handler.id},
        client_id: window.clientId,
        listener_id: {json.dumps(_hide_listener_id)},
        args: [JSON.stringify(key)]
    }});
}};
</script>""")

    # ── sync log dialog ───────────────────────────────────────────────────────
    with (
        ui.dialog() as log_dialog,
        ui.card().style(
            "width:min(720px,95vw);max-width:95vw;"
            "background:var(--c-bg);border:1px solid var(--c-border);padding:16px;"
        ),
    ):
        with ui.row().classes("items-center justify-between w-full mb-2"):
            ui.label(_("Sync log")).classes("text-gray-100 font-semibold")
            ui.button(icon="close", on_click=log_dialog.close).props(
                "flat round dense"
            ).classes("text-gray-400")
        log_scroll = ui.scroll_area().style("height:380px;width:100%;max-width:100%;overflow-x:hidden;")
        with log_scroll:
            log_column = ui.column().classes("gap-0 p-1 w-full").style("max-width:100%;")

    # The sync task outlives any single client — it keeps appending to _SYNC_LOG
    # while the browser may be gone (tab closed, or the websocket dropped during
    # a document that took twelve minutes). Painting is therefore pull-based:
    # every connected page polls _SYNC_LOG and draws what it has not drawn yet,
    # so a reconnecting page catches up instead of freezing on the last line it
    # happened to receive.
    _painted = {"lines": 0, "run": -1}

    def _paint_log() -> None:
        if _painted["run"] != _SYNC_RUN[0]:
            log_column.clear()
            _painted["lines"] = 0
            _painted["run"] = _SYNC_RUN[0]
        if len(_SYNC_LOG) == _painted["lines"]:
            return
        with log_column:
            for entry in _SYNC_LOG[_painted["lines"]:]:
                ui.label(entry).classes(
                    "text-xs font-mono text-gray-300 leading-5 w-full"
                ).style("white-space:pre-wrap; word-break:break-word;")
        _painted["lines"] = len(_SYNC_LOG)
        log_scroll.scroll_to(percent=1.0)

    ui.timer(1.0, _paint_log)

    def _refresh_outdated() -> None:
        try:
            n = len(sidecar_service.outdated_ids(PROMPT_VERSION))
        except Exception:
            n = 0
        try:
            if n > 0:
                outdated_label_el.set_text(
                    _("⚠ {n} docs with outdated prompt version (current v{v})").format(
                        n=n, v=PROMPT_VERSION
                    )
                )
                outdated_label_el.set_visibility(True)
            else:
                outdated_label_el.set_visibility(False)
        except RuntimeError:
            pass

    async def do_sync(reingest_limit: int | None = None) -> None:
        if sync_state.is_running[0]:
            ui.notify(_("Sync already running…"), type="warning")
            return
        sync_state.is_running[0] = True
        sync_state.stop_requested[0] = False
        stop_sync_btn.set_visibility(True)
        stop_sync_btn.enable()
        _SYNC_LOG.clear()
        _SYNC_RUN[0] += 1
        sync_btn.props("loading")
        # A manual sync is the moment new or recoloured tags show up, so drop
        # the 15-minute colour cache instead of making the user wait it out.
        invalidate_tag_colors()
        asyncio.create_task(refresh_tag_colors())

        def _log(msg: str) -> None:
            # Append only — every connected page picks it up via _paint_log.
            ts = datetime.now().strftime("%H:%M:%S")
            _SYNC_LOG.append(f"[{ts}] {msg}")

        def _notify(msg: str, **kwargs) -> None:
            try:
                ui.notify(msg, **kwargs)
            except RuntimeError:
                pass

        # Built per sync from the signed-in user: a cloud ingestion model needs
        # the API key off that user's registry entry, which is encrypted with
        # their Paperless token and readable only inside their session. Falls
        # back to the .env Ollama client when nothing is configured.
        from services.vision import build_vision_client

        _vision = build_vision_client(_username, _token)
        # A long sync outlives a phone put away: its preferences (text push,
        # titles) are read at the end, when the browser storage may be gone.
        bind_user(_username)

        _log("Sync started…")
        _model = getattr(_vision, "model", "") or "?"
        _base = getattr(_vision, "base_url", "")
        _log(f"Ingestion model: {_model}" + (f" @ {_base}" if _base else ""))
        try:
            state = await check_sync_state(paperless, chroma)
            _log(
                f"Status: {len(state.new_ids)} new · "
                f"{len(state.deleted_ids)} deleted · "
                f"{len(state.current_ids)} current"
            )

            def _stopped() -> bool:
                return sync_state.stop_requested[0]

            batch = state.new_ids
            _ingested: list[int] = []
            for i, doc_id in enumerate(batch, 1):
                if _stopped():
                    break
                _log(f"Ingest #{doc_id} ({i}/{len(batch)})…")
                try:
                    await ingest_document(
                        doc_id,
                        paperless,
                        chroma,
                        _vision,
                        sidecar_service,
                        thumbnail_service,
                        log=_log,
                    )
                    _log(f"  ✓ #{doc_id}")
                    _ingested.append(doc_id)
                    if get_pref("rename_titles", False):
                        # Queued now, not at the end: a sync stopped before its
                        # rename step leaves these to the next one.
                        from pipelines.title_rename import enqueue as _rename_enqueue

                        await _rename_enqueue([doc_id])
                    _notify(_("✓ #{id} imported").format(id=doc_id), type="positive", timeout=2000)
                except Exception as exc:
                    _log(f"  ✗ #{doc_id}: {exc}")
                    _notify(_("✗ #{id} error").format(id=doc_id), type="negative", timeout=3000)
                await asyncio.sleep(0)

            for doc_id in state.deleted_ids:
                _log(f"Deleting #{doc_id}…")
                try:
                    await delete_document(
                        doc_id, chroma, sidecar_service, thumbnail_service
                    )
                    _log(f"  ✓ #{doc_id} deleted")
                    _notify(_("#{id} removed").format(id=doc_id), timeout=2000)
                except Exception as exc:
                    _log(f"  ✗ #{doc_id}: {exc}")
                await asyncio.sleep(0)

            # Re-ingest documents whose sidecar has an old prompt version.
            # Capped at reingest_limit (None = all) — re-ingesting the whole
            # backlog can take very long.
            outdated = [] if _stopped() else sidecar_service.outdated_ids(PROMPT_VERSION)
            if outdated:
                to_redo = outdated if reingest_limit is None else outdated[:reingest_limit]
                _log(
                    f"Outdated: {len(outdated)} · re-ingesting: {len(to_redo)}"
                    + ("" if reingest_limit is None else f" (limit {reingest_limit})")
                )
                for j, doc_id in enumerate(to_redo, 1):
                    if _stopped():
                        break
                    _log(f"Re-ingesting #{doc_id} ({j}/{len(to_redo)})…")
                    try:
                        await delete_document(
                            doc_id, chroma, sidecar_service, thumbnail_service
                        )
                        await ingest_document(
                            doc_id, paperless, chroma, _vision,
                            sidecar_service, thumbnail_service, log=_log,
                        )
                        _log(f"  ✓ #{doc_id}")
                    except Exception as exc:
                        _log(f"  ✗ #{doc_id}: {exc}")
                    await asyncio.sleep(0)

            # Final step: LLM review of all extracted actions/deadlines.
            # Drops content-free entries and cross-document duplicates of the
            # same real deadline before the index is rebuilt. Verdicts persist
            # (action_review.json) — only new actions hit the LLM.
            # Stopped: skip the optional steps below — each is one more model
            # run — but still rebuild the index over what was ingested.
            try:
                if _stopped():
                    raise _SyncStopped
                _review_creds = (
                    load_credentials(_username, _token) if _username and _token else {}
                )
                _review_model = _review_creds.get("dream_model", "")
                if _review_model:
                    from services.action_review import collect_actions, review_actions
                    from werkbank.llm_lane import create_llm as _mk_llm

                    _acts = collect_actions(sidecar_service.extr_path)
                    _log(
                        f"Reviewing deadlines/actions ({len(_acts)} total) "
                        f"with {_review_model}…"
                    )
                    _n_rev, _n_drop = await review_actions(
                        sidecar_service.extr_path,
                        _acts,
                        _mk_llm(_review_model, _username, _token),
                    )
                    _log(f"  ✓ {_n_rev} newly reviewed · {_n_drop} discarded")
                else:
                    _log(
                        "Deadline review skipped (no model configured under "
                        "Settings > Memory maintenance)"
                    )
            except _SyncStopped:
                pass
            except Exception as exc:
                _log(f"  ✗ Deadline review failed: {exc}")

            # Optional final step: write the vision text back into Paperless
            # wherever it differs from the OCR text. Uses the signed-in user's
            # own client — the PATCH needs write permission per document, and
            # the superuser client would edit documents they cannot see.
            if get_pref("push_text_to_paperless", False) and not _stopped():
                try:
                    from pipelines.text_push import push_vision_texts
                    from services.clients import get_session_paperless

                    _n_push, _n_fail = await push_vision_texts(
                        get_session_paperless(), sidecar_service, log=_log
                    )
                    _log(f"  ✓ {_n_push} text(s) pushed · {_n_fail} failed")
                except Exception as exc:
                    _log(f"  ✗ Text push failed: {exc}")

            # Optional: title the documents syncs ingested from the user's
            # template — this one's and those an earlier, stopped sync left in
            # the queue. Only these — the rest of the archive is renamed through
            # the dry run in Settings, never behind the user's back.
            from pipelines.title_rename import queued as _rename_queued

            _to_rename = _rename_queued() if get_pref("rename_titles", False) else []
            if _to_rename and not _stopped():
                try:
                    from pipelines.rechunk import after_rename
                    from pipelines.title_rename import DEFAULT_TEMPLATE, rename_documents
                    from services.clients import get_session_paperless

                    _log(f"Renaming {len(_to_rename)} new document(s)…")
                    _n_ren, _n_fail = await rename_documents(
                        get_session_paperless(),
                        sidecar_service,
                        _vision.describe_for_title,
                        get_pref("rename_title_template", DEFAULT_TEMPLATE) or DEFAULT_TEMPLATE,
                        doc_ids=_to_rename,
                        log=_log,
                        should_stop=_stopped,
                        on_renamed=after_rename,
                    )
                    _log(f"  ✓ {_n_ren} renamed · {_n_fail} failed")
                except Exception as exc:
                    _log(f"  ✗ Renaming failed: {exc}")

            # Field rules: every user with active rules gets the documents this
            # sync read (the syncing user with their own token, the others
            # through their background grant). A background job — no model.
            if not _stopped():
                try:
                    from pipelines.field_fill import catch_up_after_sync, user_client
                    from services.session_auth import get_session_token
                    # `_username` is the page's user (a string). Importing
                    # user_prefs._username here made the name local to the whole
                    # of do_sync, and every sync died at its first line.
                    _tok = get_session_token()
                    await catch_up_after_sync(_username or None, user_client(_tok) if _tok else None)
                except Exception as exc:  # noqa: BLE001
                    _log(f"  ✗ Field rules: {exc}")

            sidecar_service.create_index_file()
            cross_ref_index.rebuild(
                str(settings.app_path / settings.extraction_sidecar_path)
            )
            _log("Index updated")
            _refresh_outdated()
            if _stopped():
                _log("⏹ Sync stopped")
                _notify(_("Sync stopped"), type="warning")
            else:
                _log("✅ Sync complete")
                _notify(_("Sync complete"), type="positive")
                # Push to the user's devices — only when something changed; a
                # sync that found nothing is not news.
                if _ingested or state.deleted_ids:
                    from proactive.notify import enqueue_event

                    # TODO i18n-plural
                    enqueue_event(_username, "sync", "/", _("{new} new, {removed} removed").format(
                        new=len(_ingested), removed=len(state.deleted_ids)))

            new_p = await _fetch_paperless_count()
            new_c = await _safe_chroma_count()
            p_val = new_p or 0
            c_val = new_c or 0
            try:
                last_sync_label_el.set_text(
                    _("Last sync: {ts}").format(ts=_last_sync_label())
                )
                if new_p:
                    pct = int(c_val / p_val * 100) if p_val > 0 else 0
                    sync_value.set_text(f"{c_val} / {p_val}")
                    sync_sub.set_text(_("{pct} % indexed in ChromaDB").format(pct=pct))
            except RuntimeError:
                pass
        except Exception as exc:
            _log(f"❌ Error: {exc}")
            _notify(_("Sync error: {err}").format(err=exc), type="negative")
        finally:
            sync_state.is_running[0] = False
            sync_state.stop_requested[0] = False
            try:
                stop_sync_btn.set_visibility(False)
                sync_btn.props(remove="loading")
            except RuntimeError:
                pass

    # Sync dialog: ask how many outdated docs to re-ingest (empty = all)
    with ui.dialog() as _sync_dlg, ui.card().style(
        "background:var(--c-surface); width:min(400px,92vw);"
    ):
        ui.label(_("Sync")).classes("text-base font-semibold text-gray-100")
        ui.label(
            _(
                "New documents are always ingested. Additionally, outdated documents (old prompt version) are re-ingested — up to how many? Empty = all. Large numbers can take a long time."
            )
        ).classes("text-xs text-gray-400 mt-1")
        _sync_limit_num = (
            ui.number(_("Max. re-ingests (empty = all)"), min=1, step=1, format="%d")
            .props("outlined dark dense")
            .classes("w-full mt-2")
        )
        with ui.row().classes("justify-end gap-2 mt-3 w-full"):
            ui.button(_("Cancel"), on_click=_sync_dlg.close).props(
                "flat dark dense"
            ).classes("text-gray-400")

            async def _start_sync() -> None:
                v = _sync_limit_num.value
                limit = int(v) if v else None
                _sync_dlg.close()
                await do_sync(limit)

            ui.button(_("Start"), icon="sync", on_click=_start_sync).props(
                "unelevated dark"
            ).classes("text-white")

    sync_btn.on_click(_sync_dlg.open)

    def _request_stop() -> None:
        if not sync_state.is_running[0] or sync_state.stop_requested[0]:
            return
        sync_state.stop_requested[0] = True
        _SYNC_LOG.append(
            f"[{datetime.now().strftime('%H:%M:%S')}] Stop requested — finishing the current document…"
        )
        stop_sync_btn.disable()
        ui.notify(_("Stopping after the current document…"), type="info")

    stop_sync_btn.on_click(_request_stop)
    log_btn.on_click(log_dialog.open)

    async def dream_brain() -> None:
        from services.brain_cleanup import apply as _cleanup_apply
        from services.brain_cleanup import run as _cleanup_run
        from services.clients import brain as _brain_svc
        from services.credential_store import load_credentials as _lc
        from werkbank.llm_lane import create_llm as _create_llm

        # Resolve dream model
        _creds = _lc(_username, _token) if _username and _token else {}
        _dream_model_name = _creds.get("dream_model", "")
        if not _dream_model_name:
            ui.notify(
                _("No model configured for dreaming. Please set one in Settings > Memory maintenance."),
                type="warning",
            )
            return

        dream_btn.props(add="loading")
        try:
            facts = await _brain_svc.get_all(_username)
            if not facts:
                ui.notify(_("No memory entries available."), type="info")
                return

            llm = _create_llm(_dream_model_name, _username, _token)
            actions, _llm_raw = await _cleanup_run(facts, llm=llm)
        except Exception as exc:
            _err_text = str(exc)
            with ui.dialog() as _err_dlg:
                with (
                    ui.card()
                    .classes("bg-gray-900")
                    .style("width:min(95vw,640px);max-height:80vh;overflow-y:auto;")
                ):
                    ui.label(_("Error during memory analysis")).classes(
                        "text-base font-semibold text-red-400 mb-2"
                    )
                    ui.label(_err_text).classes(
                        "text-xs text-gray-300 whitespace-pre-wrap font-mono"
                    )
                    ui.button(_("Close"), on_click=_err_dlg.close).props(
                        "flat dark dense"
                    ).classes("text-gray-400 mt-3")
            _err_dlg.open()
            return
        finally:
            dream_btn.props(remove="loading")

        if not actions:
            with ui.dialog() as _clean_dlg:
                with (
                    ui.card()
                    .classes("bg-gray-900")
                    .style("width:min(95vw,560px);max-height:75vh;overflow-y:auto;")
                ):
                    ui.label(_("Memory analysis")).classes(
                        "text-base font-semibold text-gray-100 mb-2"
                    )
                    ui.label(_("No actions suggested.")).classes(
                        "text-sm text-green-400 mb-3"
                    )
                    with ui.expansion(_("LLM response (debug)")).classes(
                        "w-full text-gray-500"
                    ):
                        ui.label(_llm_raw or _("(empty)")).classes(
                            "text-xs text-gray-400 whitespace-pre-wrap font-mono"
                        )
                    ui.button(_("Close"), on_click=_clean_dlg.close).props(
                        "flat dark dense"
                    ).classes("text-gray-400 mt-3")
            _clean_dlg.open()
            return

        # ── Review dialog ─────────────────────────────────────────────────
        with ui.dialog().props("persistent") as _dream_dlg:
            with (
                ui.card()
                .classes("bg-gray-900")
                .style("width:min(95vw,680px);max-height:85vh;overflow-y:auto;")
            ):
                with ui.row().classes("items-center justify-between w-full mb-3"):
                    with ui.column().classes("gap-0"):
                        ui.label(_("Memory cleanup")).classes(
                            "text-base font-semibold text-gray-100"
                        )
                        ui.label(
                            _("{n} actions suggested — deselect to skip").format(n=len(actions))
                        ).classes("text-xs text-gray-500")
                    ui.button(icon="close", on_click=_dream_dlg.close).props(
                        "flat dark dense"
                    ).classes("text-gray-400")

                ui.separator().classes("mb-3")

                _action_checks: list = []
                for a in actions:
                    with (
                        ui.card()
                        .classes("w-full mb-2")
                        .style("background:var(--c-bg);padding:10px;")
                    ):
                        with ui.row().classes("items-start gap-3 w-full"):
                            cb = ui.checkbox(value=True)
                            _action_checks.append((cb, a))
                            with ui.column().classes("flex-1 gap-1 min-w-0"):
                                _action_cfg = {
                                    "delete": (_("🗑 Delete"), "text-red-400"),
                                    "update": (_("✏️ Update"), "text-blue-400"),
                                    "update_tags": (
                                        _("🏷️ Update tags"),
                                        "text-indigo-400",
                                    ),
                                }
                                _alabel, _acolor = _action_cfg.get(
                                    a.action, ("?", "text-gray-400")
                                )
                                with ui.row().classes("items-center gap-2"):
                                    ui.label(_alabel).classes(
                                        f"text-xs font-semibold {_acolor}"
                                    )
                                    ui.label(getattr(a, "fact_idx", "")).classes(
                                        "text-xs font-mono text-gray-600"
                                    )
                                ui.label(a.reason).classes(
                                    "text-xs text-gray-400 italic"
                                )
                                ui.label(
                                    _("Current: {text}").format(
                                        text=f"{a.original_text[:200]}{'…' if len(a.original_text) > 200 else ''}"
                                    )
                                ).classes("text-xs text-gray-300").style(
                                    "word-break:break-word"
                                )
                                if a.action == "update" and a.new_text:
                                    ui.label(_("New: {text}").format(text=a.new_text)).classes(
                                        "text-xs text-green-400"
                                    ).style("word-break:break-word")
                                if a.action == "update_tags":
                                    _old_tags = (
                                        ", ".join(
                                            getattr(a, "original_tags", None) or []
                                        )
                                        or "–"
                                    )
                                    _new_tags = ", ".join(a.new_tags or []) or "–"
                                    ui.label(_("Tags old: {tags}").format(tags=_old_tags)).classes(
                                        "text-xs text-gray-500"
                                    )
                                    ui.label(_("Tags new: {tags}").format(tags=_new_tags)).classes(
                                        "text-xs text-green-400"
                                    )

                async def _apply_selected():
                    for cb, a in _action_checks:
                        a.selected = cb.value
                    selected = [a for _, a in _action_checks if a.selected]
                    if not selected:
                        ui.notify(_("No actions selected."), type="info")
                        _dream_dlg.close()
                        return
                    try:
                        deleted, updated = await _cleanup_apply(
                            selected, brain=_brain_svc
                        )
                        ui.notify(
                            _("Cleanup complete: {d} deleted, {u} updated.").format(
                                d=deleted, u=updated
                            ),
                            type="positive",
                        )
                    except Exception as exc:
                        ui.notify(_("Error: {err}").format(err=exc), type="negative")
                    _dream_dlg.close()

                ui.separator().classes("my-3")
                with ui.row().classes("justify-end gap-2"):
                    ui.button(_("Cancel"), on_click=_dream_dlg.close).props(
                        "flat dark"
                    ).classes("text-gray-400")
                    ui.button(
                        _("Run selected"),
                        icon="auto_fix_high",
                        on_click=_apply_selected,
                    ).props("unelevated dark").classes("bg-indigo-700 text-white")

        _dream_dlg.open()

    dream_btn.on_click(dream_brain)

    # Restore sync state when navigating back to this page
    if sync_state.is_running[0]:
        sync_btn.props(add="loading")
        stop_sync_btn.set_visibility(True)
        if sync_state.stop_requested[0]:
            stop_sync_btn.disable()

        async def _watch_sync_done() -> None:
            if not sync_state.is_running[0]:
                stop_sync_btn.set_visibility(False)
                sync_btn.props(remove="loading")
                _sync_watch_timer.active = False

        _sync_watch_timer = ui.timer(0.5, _watch_sync_done)
    _paint_log()  # draw whatever a still-running or finished sync already logged

    # ── async data load ──────────────────────────────────────────────────────
    # The page goes out first, the numbers follow: the service probes (some wait
    # up to 3–5 s for an answer) run in a timer of their own, beside the
    # deadlines below — the dashboard used to stay blank until the slowest
    # service had answered. Every label starts as "…".
    async def _load_status() -> None:
        from services import service_status as _svc

        def _inference_label(st: tuple | None) -> str:
            if not st or not st[0] or len(st) < 3:
                return _("Offline")
            state, info = st[1], st[2]
            if state == "up":
                return f"{_('Online')} · {info}" if info else _("Online")
            return {"asleep": _("Asleep — wakes on request"), "waking": _("Waking up…"),
                    "shutting down": _("Shutting down…")}.get(state, state)

        # The last answers (`_STATUS_CACHE`) are painted at once, then each row
        # again as soon as its own probe answers — no row waits for another.
        res: dict = dict(_STATUS_CACHE.get(_username) or {})

        def paint() -> None:
            if "paperless_count" in res and "chroma_count" in res:
                paperless_count, chroma_count = res["paperless_count"], res["chroma_count"]
                p = paperless_count or 0
                c = chroma_count or 0
                if paperless_count is not None:
                    pct = int(c / p * 100) if p > 0 else 0
                    sync_value.set_text(f"{c} / {p}")
                    sync_sub.set_text(_("{pct} % indexed in ChromaDB").format(pct=pct))
                else:
                    sync_value.set_text(str(c))
                    sync_sub.set_text(_("Paperless not reachable"))
            worker_st = _svc.worker()
            status_data: dict = {
                "worker": (bool(worker_st and worker_st[0]),
                           (_("Running") if worker_st and worker_st[0] else _("No sign of life"))),
            }
            if "paperless_st" in res:
                pst = res["paperless_st"]
                status_data["paperless"] = (pst[0], pst[1] if pst[0] else _("Offline"))
            for k in ("searxng", "whisper"):
                if k in res:
                    st = res[k]
                    status_data[k] = (bool(st and st[0]), _("Online") if st and st[0] else _("Offline"))
            if "chroma_count" in res:
                cc = res["chroma_count"]
                status_data["chroma"] = (cc is not None, _("{n} docs").format(n=cc) if cc is not None else _("Error"))
            if "inference" in res:
                iv = res["inference"]
                # A sleeping host does not answer now, so its dot is red like an
                # offline one (the label says it wakes on request); waking is amber.
                status_data["inference"] = (bool(iv and iv[0]) and iv[1] not in ("asleep", "shutting down"),
                                            _inference_label(iv))
            inference_waking = bool(res.get("inference") and res["inference"][0] and res["inference"][1] == "waking")
            for dot_el, badge_el, key in _status_items:
                if key not in status_data:
                    continue
                ok, detail = status_data[key]
                colour = "#f59e0b" if key == "inference" and inference_waking else ("#22c55e" if ok else "#ef4444")
                dot_el.style(
                    f"width:8px;height:8px;border-radius:50%;flex-shrink:0;"
                    f"background:{colour};"
                )
                badge_el.set_text(detail)
            _opt_keys = [k for _l, k in _optional]
            if _opt_keys and all(k in status_data for k in _opt_keys):
                up = sum(1 for k in _opt_keys if status_data[k][0])
                opt_badge.set_text(_("{up} of {n} online").format(up=up, n=len(_opt_keys)))
                opt_dot.style(
                    f"width:8px;height:8px;border-radius:50%;flex-shrink:0;"
                    f"background:{'#22c55e' if up == len(_opt_keys) else '#ef4444'};"
                )
            elif not _opt_keys:
                opt_badge.set_text("")

        if res:
            paint()

        async def _probe(key: str, coro) -> None:
            try:
                res[key] = await coro
            except Exception:  # noqa: BLE001 — a probe failing is the same as no answer
                res[key] = None if key != "paperless_st" else (False, "")
            if not sync_value.is_deleted:
                paint()

        await asyncio.gather(
            _probe("paperless_count", _fetch_paperless_count()),
            _probe("chroma_count", _safe_chroma_count()),
            _probe("inference", _inference_status(_username, _token)),
            _probe("paperless_st", _svc.paperless()),
            _probe("searxng", _svc.searxng()),
            _probe("whisper", _svc.whisper()),
        )
        _STATUS_CACHE[_username] = dict(res)
        _refresh_outdated()

        # Compute lines under "Local inference": our own request log (both
        # processes, any engine), Ollama's /api/ps where there is one, and a
        # proxy's engine on the GPU.
        _infer_srv = _resolve_ollama_server(_username, _token)

        async def _refresh_compute() -> None:
            from app_ui.inference_status import lines
            from services import inference_activity, model_host

            if not _infer_srv or compute_box.is_deleted:
                return
            models, proxy = await asyncio.gather(
                inference_activity.loaded_models(_infer_srv), model_host.proxy_status(_infer_srv))
            snap = inference_activity.snapshot(inference_activity.host_of(_infer_srv))
            holder = (proxy or {}).get("gpu_holder") if (proxy or {}).get("host") == "up" else None
            rows = lines(_, models, snap, time.time(), gpu_holder=holder)
            if rows != compute_rows["rows"]:
                compute_rows["rows"] = rows
                compute_view.refresh()
            compute_box.set_visibility(bool(rows))

        if _infer_srv:
            await _refresh_compute()
            ui.timer(5.0, _refresh_compute)

        # E-Mail / Calendar config status (no live test — just check if configured)
        _creds = load_credentials(_username, _token) if _username and _token else {}

        _imap_cfg = _creds.get("imap", {})
        _imap_ok = bool(
            _imap_cfg.get("host")
            and _imap_cfg.get("username")
            and _imap_cfg.get("password")
        )
        imap_dot.style(
            f"width:8px;height:8px;border-radius:50%;flex-shrink:0;"
            f"background:{'#22c55e' if _imap_ok else 'var(--c-border)'};"
        )
        imap_badge.set_text(
            _imap_cfg.get("host", _("Not configured"))
            if _imap_ok
            else _("Not configured")
        )

        _cal_cfg = _creds.get("calendar", {})
        _ical_urls = _cal_cfg.get("ical_urls") or (
            [_cal_cfg["ical_url"]] if _cal_cfg.get("ical_url") else []
        )
        if _ical_urls:
            _cal_ok = True
            _cal_detail = _("iCal ({n} calendars)").format(n=len(_ical_urls))
        elif _cal_cfg.get("url") and _cal_cfg.get("username"):
            _cal_ok, _cal_detail = True, "CalDAV"
        else:
            _cal_ok, _cal_detail = False, _("Not configured")
        cal_dot.style(
            f"width:8px;height:8px;border-radius:50%;flex-shrink:0;"
            f"background:{'#22c55e' if _cal_ok else 'var(--c-border)'};"
        )
        cal_badge.set_text(_cal_detail)

    ui.timer(0.05, _load_status, once=True)
    await ui.context.client.connected()

    # deadlines — filtered to docs accessible by the current user. index.json is
    # built by the superuser sync and holds every owner's actions, so this filter
    # is the only thing standing between the user and other people's document
    # content. It fails closed: no token or an API error hides the deadlines.
    actions = _load_actions()
    # With the proactive system on, an analysed document's deadlines come from
    # its doc_analysis (actionable only; "overdue" only for an open reminder)
    # instead of its sidecar actions — one source per document.
    from proactive.deadlines import dashboard_actions

    actions = dashboard_actions(actions, _username)
    # The user's source tag (Settings > Documents) narrows the deadlines too:
    # the check goes through the pooled client, so a document outside the tag
    # counts as not readable.
    from services import source_tag as _source_tag

    _deadline_pl = _source_tag.session_client()
    if actions:
        if _token:
            from services.sidecar_service import filter_visible_actions

            actions = await filter_visible_actions(actions, _deadline_pl)
        else:
            actions = []

    # Merge the user's manual due-dates (kind=deadline brain notes) — with a
    # source tag, not those taken from a document outside it (as in the chat).
    if _username:
        try:
            from services.clients import brain

            _pool_ids = None
            if _source_tag.current(_username) is not None:
                try:
                    _pool_ids = await _deadline_pl.visible_ids()
                except Exception:  # noqa: BLE001 — fail closed: no sourced deadline
                    _pool_ids = set()
            for _dl in await brain.get_deadlines(_username):
                if _pool_ids is not None and _dl.source_doc_id and int(_dl.source_doc_id) not in _pool_ids:
                    continue
                actions.append({
                    "paperless_id": None,
                    "deadline": _dl.due,
                    "description": _dl.text,
                    "deadline_certain": True,
                    "manual": True,
                })
        except Exception:
            pass

    today = date.today()
    dated = [a for a in actions if _parse_date(a.get("deadline")) is not None]
    dated.sort(key=lambda a: _parse_date(a["deadline"]))
    # Both groups run nearest-to-today first: overdue descending (most recently
    # missed on top), upcoming ascending. The list used to descend from the
    # furthest future date, which put a 2064 pension date above anything
    # actionable this month.
    overdue = list(reversed([a for a in dated if _parse_date(a["deadline"]) < today]))
    future = [a for a in dated if _parse_date(a["deadline"]) >= today]

    deadline_count_label.set_text(str(len(future)))
    deadline_upcoming_label.set_text(_("upcoming"))
    if overdue:
        deadline_overdue_label.set_text(_("{n} overdue").format(n=len(overdue)))
        deadline_overdue_label.style("cursor:pointer;text-decoration:underline;")
        deadline_overdue_label.tooltip(_("Show overdue deadlines only"))
        deadline_overdue_label.on("click", lambda: _set_overdue_filter(True))

    # build per-day action data for calendar
    deadline_by_ym: dict[tuple, dict[int, list[dict]]] = {}
    for a in dated:
        d = _parse_date(a["deadline"])
        if d:
            ym = (d.year, d.month)
            deadline_by_ym.setdefault(ym, {}).setdefault(d.day, []).append(a)

    # calendar rendering (offset-aware, called on nav too)
    _cal_offset = [0]

    def render_calendar() -> None:
        calendar_row.clear()
        with calendar_row:
            for delta in range(3):
                raw_m = today.month + delta + _cal_offset[0]
                y = today.year + (raw_m - 1) // 12
                m = ((raw_m - 1) % 12) + 1
                with ui.element("div").style("flex:1; min-width:220px;"):
                    ui.label(f"{_month_name(m)} {y}").style(
                        "font-size:.8rem;font-weight:600;color:var(--c-text-2);margin-bottom:8px;"
                    )
                    ui.html(
                        _month_html(y, m, deadline_by_ym.get((y, m), {})),
                        sanitize=False,
                    )

    def _nav(delta: int):
        _cal_offset[0] += delta
        render_calendar()

    btn_prev.on_click(lambda: _nav(-3))
    btn_next.on_click(lambda: _nav(3))

    render_calendar()

    # Upcoming first (ascending, nearest first), then overdue (most recently
    # missed first). Overdue outnumbers upcoming by roughly 10:1 in a real
    # archive, so putting it on top pushes every actionable date past the page
    # boundary — the exact failure this ordering pass set out to fix. The
    # overdue block stays reachable below, and the counter above click-throughs
    # straight to it.
    all_rows = future + overdue
    _PAGE_SIZE = 100
    _dl_page = [0]
    # "Overdue only" filter, driven by the counter in the Deadlines card.
    _overdue_only = [False]
    th_style = (
        "font-size:.65rem;color:var(--c-text-muted);text-align:left;"
        "padding:6px 10px;"
    )

    def _action_key(a: dict) -> str:
        raw = f"{a.get('paperless_id', '')}|{a.get('deadline', '')}|{a.get('description', '')}"
        return hashlib.md5(raw.encode()).hexdigest()[:12]

    def _set_overdue_filter(on: bool) -> None:
        _overdue_only[0] = on
        _dl_page[0] = 0
        if on:
            # Scroll only when arriving from the counter above — a red number
            # the user cannot act on is background noise, so it click-throughs
            # to the filtered worklist. Must run BEFORE the re-render, and never
            # on clear: the "Show all" button lives inside table_container, and
            # clearing it deletes the slot this handler is bound to, which makes
            # ui.run_javascript fail to resolve the client.
            ui.run_javascript(
                "document.querySelector('.deadline-table-anchor')"
                "?.scrollIntoView({behavior:'smooth', block:'start'});"
            )
        render_deadline_table()

    def _clear_overdue_filter() -> None:
        _set_overdue_filter(False)

    def render_deadline_table() -> None:
        source_rows = overdue if _overdue_only[0] else all_rows
        visible_rows = [a for a in source_rows if _action_key(a) not in _hidden_keys]
        hidden_count = len(source_rows) - len(visible_rows)
        display_rows = source_rows if _show_hidden[0] else visible_rows

        page = _dl_page[0]
        start = page * _PAGE_SIZE
        end = start + _PAGE_SIZE
        page_rows = display_rows[start:end]
        total_pages = max(1, (len(display_rows) + _PAGE_SIZE - 1) // _PAGE_SIZE)
        if page >= total_pages:
            _dl_page[0] = 0
            page = 0
            start = 0
            end = _PAGE_SIZE
            page_rows = display_rows[:_PAGE_SIZE]

        table_container.clear()
        with table_container:
            if not source_rows:
                ui.label(_("No deadlines found.")).classes("text-gray-500 text-sm p-2")
                return

            # Active "overdue only" filter strip — set by clicking the counter.
            if _overdue_only[0]:
                with (
                    ui.row()
                    .classes("items-center gap-2 px-3 py-1")
                    .style("background:var(--c-warn-bg); border-bottom:1px solid var(--c-surface);")
                ):
                    ui.icon("filter_alt", size="xs").classes("card-action-flag-icon")
                    ui.label(_("Overdue only")).classes("text-xs flex-1").style(
                        "color:var(--c-warn);"
                    )
                    ui.button(_("Show all"), on_click=_clear_overdue_filter).props(
                        "flat dark dense"
                    ).classes("text-xs text-gray-400")

            # hidden-row control strip
            if hidden_count or _show_hidden[0]:
                with (
                    ui.row()
                    .classes("items-center gap-2 px-3 py-1")
                    .style("background:var(--c-surface-2); border-bottom:1px solid var(--c-surface);")
                ):
                    ui.icon("visibility_off", size="xs").classes("text-gray-600")
                    ui.label(_("{n} hidden").format(n=hidden_count)).classes(
                        "text-xs text-gray-600 flex-1"
                    )
                    lbl = _("Show") if not _show_hidden[0] else _("Hide")

                    def _toggle_show() -> None:
                        _show_hidden[0] = not _show_hidden[0]
                        render_deadline_table()

                    ui.button(lbl, on_click=_toggle_show).props(
                        "flat dark dense"
                    ).classes("text-xs text-gray-400")

            rows_html = ""
            # Divider marks where upcoming ends and the overdue block starts.
            future_visible = [
                a
                for a in future
                if _action_key(a) not in _hidden_keys or _show_hidden[0]
            ]
            for i, a in enumerate(page_rows):
                global_i = start + i
                key = _action_key(a)
                is_hidden = key in _hidden_keys
                d = _parse_date(a["deadline"])
                is_past = d and d < today
                is_sep = (
                    not _overdue_only[0]
                    and global_i == len(future_visible)
                    and is_past
                )
                date_str = d.strftime("%d.%m.%Y") if d else "—"
                date_color = (
                    "var(--c-text-muted)" if is_hidden else ("#ef4444" if is_past else "var(--c-text)")
                )
                certain = "●" if a.get("deadline_certain") else "○"
                certain_title = _("Certain") if a.get("deadline_certain") else _("Uncertain")
                desc = a.get("description") or ""
                if len(desc) > 90:
                    desc = desc[:87] + "…"
                doc_id = a.get("paperless_id", "")
                doc_cell = (
                    f'<a class="doc-link" href="#" '
                    f'onclick="event.preventDefault();window.__openDocById({doc_id})">#{doc_id}</a>'
                    if doc_id
                    else "—"
                )
                tr_style = (
                    "border-top:2px solid var(--c-border);"
                    if is_sep
                    else "border-top:1px solid var(--c-surface);"
                )
                hide_icon = "visibility" if is_hidden else "visibility_off"
                hide_title = _("Show again") if is_hidden else _("Hide")
                hide_btn = (
                    f"<button onclick=\"event.stopPropagation();window.__toggleHideAction('{key}')\" "
                    f'title="{hide_title}" '
                    f'style="background:none;border:none;cursor:pointer;padding:2px 4px;'
                    f'pointer-events:auto;line-height:1;vertical-align:middle;">'
                    f'<span class="material-icons" style="font-size:14px;color:var(--c-border-strong);'
                    f'pointer-events:none;">{hide_icon}</span></button>'
                )
                row_opacity = "opacity:.45;" if is_hidden else ""
                rows_html += (
                    f'<tr class="deadline-row" style="{tr_style}{row_opacity}">'
                    f'<td style="padding:7px 10px;font-size:.75rem;color:{date_color};'
                    f'white-space:nowrap;font-family:monospace;">{date_str}</td>'
                    f'<td style="padding:7px 4px;font-size:.7rem;color:var(--c-text-muted);" title="{certain_title}">{certain}</td>'
                    f'<td style="padding:7px 10px;font-size:.75rem;color:var(--c-text-2);">{_html.escape(desc)}</td>'
                    f'<td style="padding:7px 10px;">{doc_cell}</td>'
                    f'<td style="padding:7px 6px;text-align:right;">{hide_btn}</td>'
                    f"</tr>"
                )

            ui.html(
                f'<table style="width:100%;border-collapse:collapse;">'
                f'<thead style="position:sticky;top:0;background:var(--c-surface);z-index:1;">'
                f'<tr style="border-bottom:1px solid var(--c-border);">'
                f'<th style="{th_style}">{_("Date")}</th>'
                f'<th style="padding:6px 4px;width:20px;font-size:.65rem;color:var(--c-text-muted);"></th>'
                f'<th style="{th_style}">{_("Description")}</th>'
                f'<th style="{th_style}">{_("Doc")}</th>'
                f'<th style="width:28px;"></th>'
                f"</tr></thead>"
                f'<tbody style="background:var(--c-bg);">{rows_html}</tbody>'
                f"</table>",
                sanitize=False,
            )

            if total_pages > 1:
                with ui.row().classes(
                    "items-center justify-between px-3 py-2 border-t border-gray-700"
                ):

                    def _go_prev() -> None:
                        _dl_page[0] -= 1
                        render_deadline_table()

                    def _go_next() -> None:
                        _dl_page[0] += 1
                        render_deadline_table()

                    prev_btn = (
                        ui.button(icon="chevron_left")
                        .props("flat dark dense")
                        .classes("text-gray-400")
                    )
                    prev_btn.set_enabled(page > 0)
                    prev_btn.on_click(_go_prev)
                    ui.label(
                        _("Page {page} / {total}  ·  {count} entries").format(
                            page=page + 1, total=total_pages, count=len(display_rows)
                        )
                    ).classes("text-xs text-gray-500")
                    next_btn = (
                        ui.button(icon="chevron_right")
                        .props("flat dark dense")
                        .classes("text-gray-400")
                    )
                    next_btn.set_enabled(page < total_pages - 1)
                    next_btn.on_click(_go_next)

    _render_deadline[0] = render_deadline_table
    render_deadline_table()
