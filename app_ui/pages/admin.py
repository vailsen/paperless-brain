"""/admin — settings that apply to every user, for the names in `ADMIN_USERS`.

For now: the embedding models and their indexes (`services/embedding_registry`,
`services/embedding_index`). Build a second index from the stored chunks,
compare the two by semantic search (documents and timings — no LLM), make one
active, delete the other or keep it dormant.
"""

from __future__ import annotations

import asyncio
import logging
import statistics

from nicegui import app as ng_app, ui

from app_ui.layout import page_layout, require_auth
from i18n import N_, get_translator
from services import embedding_index as ei
from services import embedding_registry as reg
from services import embeddings as emb
from services.admin import is_admin
from werkbank import settings_store as ws

log = logging.getLogger(__name__)

_CSS = """<style>
.adm-wrap { max-width: 980px; margin: 0 auto; width: 100%; }
.adm-ellipsis { overflow:hidden; white-space:nowrap; text-overflow:ellipsis; }
.adm-mono { font-family: monospace; overflow-wrap:anywhere; word-break:break-all; }
.adm-card { background: var(--c-surface); border: 1px solid var(--c-border); border-radius: 10px; }
.adm-badge { font-size: 11px; padding: 1px 6px; border-radius: 6px; white-space: nowrap;
             color: var(--c-text-2); border: 1px solid var(--c-border); }
.adm-badge.is-active { color: var(--c-accent-text); border-color: var(--c-accent-border);
                       background: var(--c-accent-soft); }
.adm-warn { color: var(--c-warn); background: var(--c-warn-bg); border-radius: 6px; }
.adm-use.q-btn-group { border: 1px solid var(--c-border); border-radius: 6px; }
.adm-next { background: var(--c-bg); border: 1px solid var(--c-border); border-radius: 6px; }
.adm-cmp { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; width: 100%; }
@media (max-width: 767px) { .adm-cmp { grid-template-columns: 1fr; } }
.adm-doc { width: 100%; display: grid; grid-template-columns: 22px 1fr auto; gap: 6px; align-items: baseline;
           font-size: 13px; padding: 2px 0; min-width: 0; }
.adm-doc .t { overflow:hidden; white-space:nowrap; text-overflow:ellipsis; min-width:0;
              color: var(--c-text); }
.adm-doc .d { font-family: monospace; font-size: 12px; color: var(--c-text-muted); }
.adm-doc.only .t { font-weight: 600; }
.adm-num { font-family: monospace; color: var(--c-text-muted); font-size: 12px; text-align: right; }
</style>"""


def _fmt_s(secs: float) -> str:
    secs = int(max(secs, 0))
    if secs < 90:
        return f"{secs} s"
    if secs < 5400:
        return f"{round(secs / 60)} min"
    return f"{secs / 3600:.1f} h"


#: The admin area's groups, in menu order: key, icon, title, subtitle (the
#: titles are translated at render). Each section of the page is built in
#: its old order and moved into its group (`_mark`), as Settings shows one
#: group at a time (`app_ui/pages/settings.py`).
_GROUPS = [
    ("search", "hub", N_("Search & index"), N_("Embedding models, search, comparing indexes")),
    ("reading", "auto_stories", N_("Document reading"),
     N_("Processing new documents, Docling, ingestion profiles, re-ingest, filed PDFs")),
    ("voice", "mic", N_("Voice"), N_("Speech recognition for voice memos and dictation")),
    ("ai", "smart_toy", N_("AI"), N_("Web search, deep research and the model benchmark")),
    ("proactive", "notifications_active", N_("Proactive"),
     N_("Deadline reminders and insights, the night's work, the background worker")),
    ("signin", "key", N_("Sign-in"), N_("How users sign in")),
    ("system", "settings", N_("System"), N_("Debug mode")),
]

_ADMIN_CSS = """
.pb-set.is-admin{grid-template-columns:minmax(220px,1fr) minmax(0,980px) minmax(0,1fr)}
.pb-set.is-admin .pb-set-main{max-width:980px}
@media (max-width:767px){.pb-set.is-admin{grid-template-columns:minmax(0,1fr)}}
"""


@ui.page("/admin")
async def admin_page(s: str = ""):
    if not require_auth():
        return
    page_layout()
    _ = get_translator()
    ui.add_head_html(_CSS)
    user: str = ng_app.storage.user.get("paperless_user", "")
    if not is_admin(user):
        with ui.column().classes("adm-wrap p-4"):
            ui.label(_("Admins only")).classes("text-lg font-semibold text-gray-100")
            ui.label(_("The admin area is open to the users named in ADMIN_USERS on the server.")).classes(
                "text-sm text-gray-400")
        return

    state_label = {
        "none": _("No index"),
        "building": _("Building"),
        "paused": _("Incomplete"),
        "ready": _("Ready"),
    }
    # Progress counts chunks, not documents: a document is several chunks.
    role_label = {"documents": _("Document chunks"), "brain": _("Memory facts"), "vault": _("Note chunks"),
                  "rechunk": _("Documents rebuilt")}
    _cmp_pref: dict = {}

    # The layout of Settings: a menu on the left, one group at a time.
    from app_ui.pages.settings import _SETTINGS_CSS

    ui.add_css(_SETTINGS_CSS)
    ui.add_css(_ADMIN_CSS)
    with ui.element("div").classes("pb-set is-admin"):
        nav = ui.element("nav").classes("pb-set-nav")
        with nav:
            ui.label(_("Admin")).classes("pb-set-title")
            ui.label(_("Settings for every user. Admins are named in ADMIN_USERS on the server.")).classes(
                "pb-set-rule")
        with ui.element("div").classes("pb-set-scroll"):
            main = ui.element("div").classes("pb-set-main")
    groups: dict[str, ui.element] = {}
    items: dict[str, ui.element] = {}

    def _show(key: str) -> None:
        for k, sec in groups.items():
            sec.set_visibility(k == key)
            items[k].classes(add="is-active") if k == key else items[k].classes(remove="is-active")
        ui.run_javascript(
            f"history.replaceState(null,'','/admin?s={key}');"
            "var sc=document.querySelector('.pb-set-scroll');if(sc)sc.scrollTop=0;"
            "setTimeout(function(){var a=document.querySelector('.pb-set-item.is-active');"
            "if(a)a.scrollIntoView({inline:'center',block:'nearest'});},50)")

    for key, icon, title, sub in _GROUPS:
        with nav:
            item = ui.element("div").classes("pb-set-item")
            item.on("click", lambda _e, k=key: _show(k))
            with item:
                ui.icon(icon)
                ui.label(_(title)).classes("t")
        items[key] = item
        with main:
            with ui.element("section").classes("pb-set-sec") as sec:
                with ui.column().classes("pb-set-head gap-0"):
                    ui.label(_(title)).classes("h")
                    ui.label(_(sub)).classes("s")
                body = ui.column().classes("w-full gap-3 mt-2")
        groups[key] = sec
        groups[key].body = body   # type: ignore[attr-defined]

    # Every section is built below in one column, as before; `_mark(group)`
    # says which group the elements from here on belong to, and they are
    # moved there at the end.
    marks: list[tuple[str, int]] = []
    stage = ui.column().classes("adm-wrap p-3 gap-3")

    def _mark(group: str) -> None:
        marks.append((group, len(stage.default_slot.children)))

    with stage:
        _mark("search")

        # ── Embedding models ─────────────────────────────────────────────────
        with ui.row().classes("w-full items-center justify-between no-wrap mt-2"):
            with ui.row().classes("items-center gap-3 no-wrap min-w-0"):
                ui.icon("hub", size="sm").classes("text-gray-400")
                with ui.column().classes("gap-0 min-w-0"):
                    ui.label(_("Embedding models")).classes("text-base font-semibold text-gray-100")
                    ui.label(_("Search reads the active model's index, for every user")).classes(
                        "text-xs text-gray-500")
            ui.button(_("Model"), icon="add", on_click=lambda: _model_dialog(None)).props(
                "unelevated dark dense").classes("bg-primary text-white flex-shrink-0")

        counts: dict[str, dict] = {}
        _refs: dict = {}

        async def _load_counts() -> None:
            for m in reg.models():
                if m.get("index") != "none":
                    counts[m["id"]] = await ei.counts(m)
            try:
                counts.setdefault(reg.active_id(), {})["outdated"] = await ei.outdated_chunks()
            except Exception:  # noqa: BLE001 — the hint is optional
                pass
            model_list.refresh()
            if "compare_box" in _refs:  # a finished build makes a second index to compare
                _refs["compare_box"].refresh()

        def _menu(entries) -> None:
            with ui.button(icon="more_vert", color=None).props("flat dense round").classes(
                    "flex-shrink-0").style("color:var(--c-text-2)"):
                with ui.menu().props("auto-close"):
                    for icon, label, handler, enabled in entries:
                        with ui.menu_item(on_click=handler).props("" if enabled else "disable").classes(
                                "items-center gap-3"):
                            ui.icon(icon, size="xs").style("color:var(--c-text-2)")
                            ui.label(label)

        _progress_views: list = []

        def _step(text: str, buttons: list, warn: bool = False) -> None:
            """What to do next with this model: one sentence, one or two buttons."""
            with ui.column().classes("w-full gap-1 mt-1 px-2 py-2 rounded " + ("adm-warn" if warn else "adm-next")):
                ui.label(text).classes("w-full text-xs" + ("" if warn else " text-gray-300"))
                with ui.row().classes("gap-2"):
                    for i, (label, icon, handler) in enumerate(buttons):
                        b = ui.button(label, icon=icon, on_click=handler, color=None).props(
                            "dense no-caps " + ("unelevated" if i == 0 else "flat"))
                        if i == 0:
                            b.classes("bg-primary text-white px-2")
                        else:
                            b.style("color:var(--c-text-2)")

        def _next_step(m: dict, busy: bool) -> None:
            """The index's next step. Where it embeds is not a step: that is the
            switch on the card, reversible at any time."""
            mid, idx, use = m["id"], m.get("index", "none"), m.get("use", "local")
            remote = reg.has_remote(m)
            if busy:
                return
            par = m.get("parity") or {}
            if (use == "remote" and par and not reg.parity_ok(m)
                    and par.get("endpoint") == f"{m['remote_url']}|{m['remote_model']}"):
                _step(_("This server's copy gives different vectors (cosine {mean}), so this index cannot "
                        "embed here. Rebuild it on this server if search should not depend on the "
                        "endpoint.").format(mean=par.get("mean")),
                      [(_("Rebuild on this server"), "dns", lambda: _rebuild_here(mid))], warn=True)
            if idx == "none":
                where = _("on the remote endpoint") if use == "remote" else _("on this server")
                text = _("Next: build the index {where}. Search keeps using the active index meanwhile.").format(
                    where=where)
                if not remote:
                    text += " " + _("To build on a GPU instead, add its endpoint under Edit.")
                _step(text, [(_("Build index"), "construction", lambda: _start(mid, "build"))])
            elif idx in ("paused", "building"):
                _step(_("The build stopped before the end. It continues where it stopped."),
                      [(_("Continue building"), "construction", lambda: _start(mid, "build"))])
            else:
                text = _("Ready. Next: compare it with the active index, set its distance thresholds from the "
                         "distances you see, then make it active.")
                if use == "remote":
                    text += " " + _("It embeds remotely: once active, every search asks the endpoint — while "
                                    "it is off, search finds nothing. Switch to this server above at any time.")
                _step(text, [(_("Compare"), "compare_arrows", lambda: _goto_compare(mid)),
                             (_("Distance thresholds"), "tune", lambda: _thresholds_dialog(reg.get(mid))),
                             (_("Make active"), "check_circle", lambda: _confirm_activate(reg.get(mid)))])

        async def _choose_use(mid: str, use: str) -> None:
            """Where the model embeds. Before a build that is free; with an index,
            both ways must give the same vectors, so the check runs first."""
            m = reg.get(mid)
            if m is None or use == m.get("use", "local"):
                return
            if m.get("index") == "none" or reg.parity_ok(m):
                reg.set_use(mid, use)
                if use == "local":
                    emb.install(m["name"])
                model_list.refresh()
                return
            n = ui.notification(_("Checking that this server and the endpoint give the same vectors — the first "
                                  "time this downloads the model here (about 1–2 GB) …"), spinner=True,
                                timeout=None, multi_line=True)
            try:
                await ei.parity(mid)
            except Exception as exc:  # noqa: BLE001
                ui.notify(str(exc), type="warning", multi_line=True)
                model_list.refresh()
                return
            finally:
                n.dismiss()
            m = reg.get(mid)
            if reg.parity_ok(m):
                reg.set_use(mid, use)
                ui.notify(_("Same vectors both ways — switched."), type="positive")
            else:
                ui.notify(_("Different vectors (cosine {mean}) — it stays as it was.").format(
                    mean=(m.get("parity") or {}).get("mean")), type="warning")
            model_list.refresh()

        async def _rebuild_here(mid: str) -> None:
            try:
                await ei.rebuild_here(mid)
            except Exception as exc:  # noqa: BLE001
                ui.notify(str(exc), type="warning")
            _was["job"] = True
            counts.pop(mid, None)
            model_list.refresh()

        def _goto_compare(mid: str) -> None:
            _cmp_pref["b"] = mid
            compare_box.refresh()
            ui.run_javascript("document.querySelector('.adm-compare')?.scrollIntoView({behavior:'smooth'})")

        installing = {"on": False}  # a model is being downloaded: redraw every 2 s

        @ui.refreshable
        def model_list() -> None:
            _progress_views.clear()
            installing["on"] = False
            active = reg.active_id()
            job = ei.current_job()
            loaded = emb.loaded_models()
            for m in sorted(reg.models(), key=lambda x: x["id"] != active):
                mid, is_active = m["id"], m["id"] == active
                idx = m.get("index", "none")
                running = job is not None and job.model_id == mid
                p = m.get("progress") or {}
                with ui.column().classes("w-full adm-card px-3 py-2 gap-1"):
                    with ui.row().classes("w-full items-start gap-2 no-wrap"):
                        with ui.column().classes("flex-1 gap-0 min-w-0"):
                            ui.label(m["name"]).classes("w-full text-sm font-semibold text-gray-100 adm-ellipsis")
                            with ui.row().classes("items-center gap-1 mt-0.5"):
                                if is_active:
                                    ui.label(_("Active")).classes("adm-badge is-active")
                                elif idx == "ready" and m.get("was_active"):
                                    ui.label(_("Dormant")).classes("adm-badge").tooltip(
                                        _("Was active; not updated until it is active again"))
                                else:
                                    ui.label(state_label.get(idx, idx)).classes("adm-badge")
                                if not reg.has_remote(m):
                                    ui.label(_("on this server")).classes("adm-badge")
                                if m["name"] in loaded:
                                    ui.label(_("in RAM")).classes("adm-badge")
                        _menu([
                            ("edit", _("Edit"), lambda x=m: _model_dialog(x), True),
                            ("construction",
                             _("Continue building") if idx == "paused" else
                             (_("Catch up") if idx == "ready" else _("Build index")),
                             lambda x=mid: _start(x, "build"), not is_active and job is None),
                            ("stop_circle", _("Stop"), lambda: (ei.stop(), model_list.refresh()), running),
                            ("view_agenda", _("Rebuild document chunks"), lambda: _confirm_rechunk(),
                             is_active and job is None),
                            ("check_circle", _("Make active"), lambda x=m: _confirm_activate(x),
                             not is_active and job is None and idx in ("ready", "paused")),
                            ("tune", _("Distance thresholds"), lambda x=m: _thresholds_dialog(x), True),
                            ("delete_sweep", _("Delete index"), lambda x=m: _confirm_delete_index(x),
                             not is_active and idx != "none" and not running),
                            ("delete", _("Remove model"), lambda x=mid: _remove(x),
                             not is_active and idx == "none"),
                        ])
                    if reg.has_remote(m):
                        with ui.row().classes("w-full items-center gap-2 mt-1"):
                            ui.label(_("Embeds on")).classes("text-xs text-gray-400")
                            ui.toggle({"local": _("This server"), "remote": _("Remote endpoint")},
                                      value=m.get("use", "local"),
                                      on_change=lambda e, x=mid: _choose_use(x, e.value)).props(
                                "dense no-caps unelevated toggle-color=primary" + (" disable" if running else "")
                            ).classes("adm-use")
                        ui.label(f"{m['remote_url']} · {m['remote_model']}").classes(
                            "w-full text-xs text-gray-500 adm-mono")
                    if m.get("use", "local") == "local":
                        st = emb.install_status(m["name"])
                        if st["state"] in ("running", "failed"):
                            from app_ui.service_settings import install_line

                            installing["on"] |= install_line(
                                _, st, lambda x=m["name"]: (emb.install(x), model_list.refresh()),
                                gb=_("{n} GB so far").format(n=f"{st['gb']:.1f}"))
                    c = counts.get(mid)
                    if c and idx != "none":
                        ui.label(_("{docs} documents ({dc} chunks) · {notes} notes ({nc} chunks) · {facts} memory facts").format(
                            docs=c.get("docs", 0), dc=c.get("doc_chunks", 0), notes=c.get("notes", 0),
                            nc=c.get("note_chunks", 0), facts=c.get("facts", 0))).classes(
                            "text-xs text-gray-500")
                    if running or (idx in ("building", "paused") and p.get("total")):
                        # Only this part redraws while a job runs — redrawing the
                        # whole list closed an open menu every two seconds.
                        @ui.refreshable
                        def progress(model_id=mid, show_stop=running) -> None:
                            q = (reg.get(model_id) or {}).get("progress") or {}
                            done, total = int(q.get("done") or 0), int(q.get("total") or 0)
                            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                                ui.label(_("{part}: {done} of {total} · {n} embedded").format(
                                    part=role_label.get(q.get("role", ""), q.get("role", "")), done=done,
                                    total=total, n=q.get("embedded", 0)) if q.get("role") else
                                    _("Starting … (a remote host may need to wake up first)")).classes(
                                    "flex-1 min-w-0 text-xs text-gray-400")
                                if show_stop:
                                    ui.button(_("Stop"), icon="stop_circle", color=None,
                                              on_click=lambda: (ei.stop(), ui.notify(_("Stops after this batch.")))
                                              ).props("flat dense no-caps").classes("text-xs").style(
                                        "color:var(--c-text-2)")
                            ui.linear_progress(value=(done / total) if total else 0, show_value=False).props(
                                "color=primary size=4px rounded")

                        progress()
                        if running:
                            _progress_views.append(progress)
                    elif idx == "ready" and not is_active and m.get("synced_at"):
                        ui.label(_("Caught up with the active index: {when}").format(
                            when=m["synced_at"][:16].replace("T", " "))).classes("text-xs text-gray-500")
                    if p.get("finished") and not running and p.get("seconds") is not None:
                        ui.label(_("Last run: {n} embedded in {t}").format(
                            n=p.get("embedded", 0), t=_fmt_s(p["seconds"]))).classes("text-xs text-gray-500")
                    if p.get("error"):
                        ui.label(p["error"]).classes("w-full text-xs px-2 py-1 adm-warn adm-mono")
                    par = m.get("parity") or {}
                    if reg.has_remote(m) and par:
                        same = reg.parity_ok(m)
                        ui.label(_("Local against remote: cosine {mean} (lowest {min}) — {verdict}").format(
                            mean=par.get("mean"), min=par.get("min"),
                            verdict=_("the same model") if same else _("not the same vectors"))).classes(
                            "text-xs " + ("text-gray-500" if same else "px-2 py-1 adm-warn"))
                    if is_active and m.get("use") == "remote":
                        ui.label(_("Every search asks this endpoint; while it is off, search finds nothing.")).classes(
                            "text-xs text-gray-500")
                    th, own = reg.thresholds(m), reg.own_thresholds(m)
                    ui.label(_("Distances: memory hint ≤ {mh} (× {mw}) · archive hint ≤ {ah} · similar fact ≤ {fd}").format(
                        mh=f"{th['memory_hint']:.2f}", mw=f"{th['memory_window']:.1f}",
                        ah=f"{th['archive_hint']:.2f}", fd=f"{th['fact_duplicate']:.2f}")
                        + ("" if own else " — " + _("defaults"))).classes("text-xs text-gray-500")
                    if not is_active and not running:
                        _next_step(m, job is not None)
                    if is_active and not running and (c or {}).get("outdated"):
                        _step(_("{n} documents have chunks of an older version (no title and summary in "
                                "their header, or cut off by the model's window). Rebuilding them needs no "
                                "vision model.").format(n=c["outdated"]),
                              [(_("Rebuild document chunks"), "view_agenda", lambda: _confirm_rechunk())],
                              warn=False)

        model_list()
        def _tick() -> None:
            if ei.current_job():
                for view in list(_progress_views):
                    view.refresh()

        refresh_timer = ui.timer(2.0, _tick)
        ui.timer(0.1, _load_counts, once=True)
        ui.timer(2.0, lambda: model_list.refresh() if installing["on"] else None)

        def _was_running_then_done() -> None:
            # One more refresh (and fresh counts) when a job ends.
            if ei.current_job() is None and refresh_timer.active and _was["job"]:
                _was["job"] = False
                asyncio.ensure_future(_load_counts())
            elif ei.current_job():
                _was["job"] = True

        _was = {"job": bool(ei.current_job())}
        ui.timer(2.0, _was_running_then_done)

        # ── Actions ──────────────────────────────────────────────────────────

        def _start(mid: str, kind: str) -> None:
            try:
                ei.start(mid, kind)
            except Exception as exc:  # noqa: BLE001
                ui.notify(str(exc), type="warning")
                return
            _was["job"] = True
            model_list.refresh()

        def _confirm_rechunk() -> None:
            n = (counts.get(reg.active_id()) or {}).get("outdated")
            with ui.dialog() as dlg, ui.card().classes("bg-gray-900").style("width:min(92vw,460px)"):
                ui.label(_("Rebuild document chunks?")).classes("text-base font-semibold text-gray-100")
                ui.label(_(
                    "Cuts every outdated document into chunks again from its stored extraction, with "
                    "title and summary in the header and within the model's window, and embeds them "
                    "with the active model. No vision model. Search keeps working meanwhile; a stop or "
                    "a restart keeps what is done, and the next run continues.")
                    + ("" if n is None else " " + _("{n} documents.").format(n=n))).classes(
                    "text-sm text-gray-400")
                with ui.row().classes("w-full justify-end gap-2 mt-2"):
                    ui.button(_("Cancel"), on_click=dlg.close).props("flat dense")

                    def _go() -> None:
                        dlg.close()
                        try:
                            ei.start_rechunk()
                        except Exception as exc:  # noqa: BLE001
                            ui.notify(str(exc), type="warning")
                            return
                        _was["job"] = True
                        model_list.refresh()

                    ui.button(_("Rebuild"), on_click=_go).props("unelevated dense color=primary")
            dlg.open()

        def _confirm_activate(m: dict) -> None:
            with ui.dialog() as dlg, ui.card().classes("bg-gray-900").style("width:min(92vw,460px)"):
                ui.label(_("Make \"{name}\" active?").format(name=m["name"])).classes(
                    "text-base font-semibold text-gray-100")
                ui.label(_(
                    "Its index is first brought up to date with the active one, then every search of "
                    "every user reads it. The current index stays as it is, dormant: it is no longer "
                    "updated until it is made active again.")).classes("text-sm text-gray-400")
                with ui.row().classes("w-full justify-end gap-2 mt-3"):
                    ui.button(_("Cancel"), on_click=dlg.close).props("flat dense")

                    def _go() -> None:
                        dlg.close()
                        _start(m["id"], "activate")

                    ui.button(_("Make active"), on_click=_go).props("unelevated dense color=primary")
            dlg.open()

        def _confirm_delete_index(m: dict) -> None:
            with ui.dialog() as dlg, ui.card().classes("bg-gray-900").style("width:min(92vw,460px)"):
                ui.label(_("Delete the index of \"{name}\"?").format(name=m["name"])).classes(
                    "text-base font-semibold text-gray-100")
                ui.label(_(
                    "Its vectors for documents, notes and memory are deleted, and the model's files on "
                    "this server — a remote endpoint is not touched. The documents, notes and "
                    "extractions themselves stay; the index can be built again from the active one.")).classes(
                    "text-sm text-gray-400")
                with ui.row().classes("w-full justify-end gap-2 mt-3"):
                    ui.button(_("Cancel"), on_click=dlg.close).props("flat dense")

                    async def _go() -> None:
                        dlg.close()
                        try:
                            freed = await ei.delete_index(m["id"])
                            if freed:
                                ui.notify(_("Index deleted, and the model's files on this server ({gb} GB).").format(
                                    gb=f"{freed / 1e9:.1f}"), type="info")
                        except Exception as exc:  # noqa: BLE001
                            ui.notify(str(exc), type="warning")
                        counts.pop(m["id"], None)
                        model_list.refresh()
                        compare_box.refresh()

                    ui.button(_("Delete"), on_click=_go).props("unelevated dense color=red")
            dlg.open()

        async def _remove(mid: str) -> None:
            try:
                freed = await ei.remove_model(mid)
                if freed:
                    ui.notify(_("Model removed, and its files on this server ({gb} GB).").format(
                        gb=f"{freed / 1e9:.1f}"), type="info")
            except ValueError as exc:
                ui.notify(str(exc), type="warning")
            model_list.refresh()
            compare_box.refresh()

        def _model_dialog(edit: dict | None) -> None:
            with ui.dialog().props("persistent") as dlg, ui.card().classes("bg-gray-900").style(
                    "width:min(94vw,520px)"):
                ui.label(_("Edit embedding model") if edit else _("Add embedding model")).classes(
                    "text-base font-semibold text-gray-100")
                f_name = ui.input(_("Model (Hugging Face id)"), placeholder="Qwen/Qwen3-Embedding-0.6B").props(
                    "outlined dark dense").classes("w-full mt-2")
                if edit:
                    f_name.set_value(edit["name"])
                    f_name.props("readonly")
                ui.label(_("Runs on this server with sentence-transformers and is downloaded automatically. "
                           "The index belongs to the model, so the id cannot change.")).classes(
                    "text-xs text-gray-500")
                f_prompt = ui.textarea(_("Query instruction")).props("outlined dark dense autogrow").classes(
                    "w-full mt-2")
                f_prompt.set_value(edit["query_prompt"] if edit else "")
                ui.label(_("Put before every search query, never before stored text. Empty = filled in "
                           "for known models (e5-instruct, Qwen3-Embedding).")).classes("text-xs text-gray-500")
                ui.label(_("Remote endpoint (optional)")).classes("text-sm text-gray-300 mt-3")
                f_url = ui.input(_("Base URL"), placeholder="http://192.168.1.50:11434").props(
                    "outlined dark dense").classes("w-full")
                f_rmodel = ui.input(_("Model name there"), placeholder="qwen3-embedding:0.6b").props(
                    "outlined dark dense").classes("w-full mt-2")
                f_key = ui.input(_("API key"), password=True, password_toggle_button=True).props(
                    "outlined dark dense").classes("w-full mt-2")
                if edit:
                    f_url.set_value(edit.get("remote_url", ""))
                    f_rmodel.set_value(edit.get("remote_model", ""))
                    if edit.get("remote_key"):
                        f_key.props(f'placeholder="{_("stored — empty keeps it")}"')
                ui.label(_("Any OpenAI-compatible /v1/embeddings (Ollama, TEI, vLLM). The same model "
                           "remotely, e.g. to build a large index on a GPU and search it on this "
                           "server afterwards.")).classes("text-xs text-gray-500")

                def _save() -> None:
                    prompt = (f_prompt.value or "").strip("\n")
                    try:
                        if edit:
                            reg.edit_model(edit["id"], query_prompt=prompt or emb.default_query_prompt(edit["name"]),
                                           remote_url=f_url.value or "", remote_model=f_rmodel.value or "",
                                           api_key=(f_key.value or None))
                        else:
                            name = (f_name.value or "").strip()
                            added = reg.add_model(name, query_prompt=prompt or None, remote_url=f_url.value or "",
                                                  remote_model=f_rmodel.value or "", api_key=f_key.value or "")
                            if not reg.has_remote(added):
                                emb.install(name)
                    except ValueError as exc:
                        ui.notify(_("This model is already in the list.") if str(exc) == "model exists"
                                  else str(exc), type="warning")
                        return
                    dlg.close()
                    model_list.refresh()
                    compare_box.refresh()

                with ui.row().classes("w-full justify-end gap-2 mt-4"):
                    ui.button(_("Cancel"), on_click=dlg.close).props("flat dark").classes("text-gray-400")
                    ui.button(_("Save"), on_click=_save).props("unelevated dark").classes("bg-primary text-white")
            dlg.open()

        def _thresholds_dialog(m: dict) -> None:
            th, own = reg.thresholds(m), reg.own_thresholds(m)
            with ui.dialog() as dlg, ui.card().classes("bg-gray-900").style("width:min(94vw,500px)"):
                ui.label(_("Distance thresholds — {name}").format(name=m["name"])).classes(
                    "w-full text-base font-semibold text-gray-100 adm-ellipsis")
                ui.label(_("All values are distances, as the tool log prints them: 0 = identical, lower = "
                           "closer. Each model spreads distances differently — the comparison below shows "
                           "this model's. Values marked \"default\" are the ones every install ran with.")).classes(
                    "text-xs text-gray-500")

                def field(key: str, label: str, step: float, fmt: str, lo: float, hi: float):
                    lab = label + ("" if key in own else " · " + _("default"))
                    return ui.number(lab, value=th[key], min=lo, max=hi, step=step, format=fmt).props(
                        "outlined dark dense").classes("w-full mt-2")

                f_mh = field("memory_hint", _("Memory and note hints: max. distance"), 0.01, "%.2f", 0.0, 2.0)
                f_mw = field("memory_window", _("… and at most this factor above the best hint (≥ 1)"),
                             0.1, "%.1f", 1.0, 3.0)
                hint = _("Hints from memory and notes shown next to search results.")
                old = ws.get(ws.BRAIN_HINT_THRESHOLD)
                if old:
                    try:
                        hint += " " + _("The old setting \"similarity {sim}\" is the distance {dist}.").format(
                            sim=f"{float(old):.2f}", dist=f"{1 - float(old):.2f}")
                    except ValueError:
                        pass
                ui.label(hint).classes("text-xs text-gray-500")
                f_ah = field("archive_hint", _("Archive hint on web search: max. distance"), 0.01, "%.2f", 0.0, 2.0)
                f_fd = field("fact_duplicate", _("\"A very similar fact exists\": max. distance"), 0.01,
                             "%.2f", 0.0, 2.0)

                def _save() -> None:
                    try:
                        vals = {"memory_hint": float(f_mh.value), "memory_window": max(1.0, float(f_mw.value)),
                                "archive_hint": float(f_ah.value), "fact_duplicate": float(f_fd.value)}
                    except (TypeError, ValueError):
                        ui.notify(_("Enter a number in every field."), type="warning")
                        return
                    # Store only what differs from the default, so a later default change still applies.
                    base = reg.thresholds({**m, "thresholds": {}})
                    reg.set_thresholds(m["id"], {k: v for k, v in vals.items()
                                                 if k in own or abs(v - base[k]) > 1e-9})
                    dlg.close()
                    model_list.refresh()

                def _reset() -> None:
                    reg.set_thresholds(m["id"], {})
                    dlg.close()
                    model_list.refresh()

                with ui.row().classes("w-full justify-between gap-2 mt-4"):
                    ui.button(_("Reset to defaults"), on_click=_reset).props("flat dark no-caps").classes(
                        "text-gray-400")
                    with ui.row().classes("gap-2"):
                        ui.button(_("Cancel"), on_click=dlg.close).props("flat dark").classes("text-gray-400")
                        ui.button(_("Save"), on_click=_save).props("unelevated dark").classes(
                            "bg-primary text-white")
            dlg.open()

        # ── Search (every user) ──────────────────────────────────────────────

        ui.separator().classes("mt-2")
        with ui.row().classes("items-center gap-3 no-wrap"):
            ui.icon("search", size="sm").classes("text-gray-400")
            with ui.column().classes("gap-0 min-w-0"):
                ui.label(_("Search settings")).classes("text-base font-semibold text-gray-100")
                ui.label(_("For every user. The distance thresholds belong to each model, above.")).classes(
                    "text-xs text-gray-500")
        with ui.row().classes("w-full items-center gap-2"):
            f_max = ui.number(_("Max. search results"), value=ws.get_search_max_results(), min=1, max=100,
                              step=1, format="%d").props("outlined dark dense").classes("w-48")

            def _save_max() -> None:
                try:
                    ws.set_value(ws.SEARCH_MAX_RESULTS, str(max(1, min(100, int(float(f_max.value))))))
                    ui.notify(_("Saved."), type="positive")
                except (TypeError, ValueError):
                    ui.notify(_("Enter a number."), type="warning")

            ui.button(_("Save"), on_click=_save_max).props("unelevated dark dense").classes("bg-primary text-white")

        # ── Sign-in: the password switch ─────────────────────────────────────
        _mark("signin")
        _signin_section(_)

        # ── Settings for every user (were in each user's Settings) ───────────
        from app_ui import global_settings as gs
        from services.session_auth import get_session_token

        _mark("reading")
        _global_section(lambda: gs.ingestion_section(user, get_session_token() or "", editable=True))

        # ── Docling and Whisper: here, elsewhere or off ──────────────────────
        from app_ui import service_settings as svc

        _global_section(lambda: svc.docling_section(_))
        _mark("voice")
        _global_section(lambda: svc.whisper_section(_))
        _mark("reading")

        # ── Ingestion profiles ───────────────────────────────────────────────
        _ingest_section(_)

        # ── Re-ingest: which users may (never their documents) ───────────────
        from app_ui.reingest_settings import grants_section

        grants_section(_)

        # ── Filed PDFs' defaults ─────────────────────────────────────────────
        _global_section(lambda: gs.pdf_defaults_section(editable=True))

        # ── Deep research roles, model benchmark (every user) ───────────────
        _mark("ai")
        _global_section(lambda: svc.searxng_section(_))
        _global_section(lambda: gs.research_section(editable=True))
        _benchmark_section(_)

        # ── The proactive worker's queue (only while it is on) ──────────────
        from app_ui.worker_admin import worker_section

        _mark("proactive")
        from app_ui.proactive_admin import proactive_section

        _global_section(lambda: proactive_section(_, user, get_session_token() or ""))
        worker_section(_)
        _mark("system")

        # ── Debug mode ───────────────────────────────────────────────────────
        _debug_section(_)

        # ── Comparison ───────────────────────────────────────────────────────
        _mark("search")

        ui.separator().classes("mt-2")
        with ui.row().classes("items-center gap-3 no-wrap"):
            ui.icon("compare_arrows", size="sm").classes("text-gray-400")
            with ui.column().classes("gap-0 min-w-0"):
                ui.label(_("Compare indexes")).classes("text-base font-semibold text-gray-100")
                ui.label(_("Semantic search only, no language model: which documents each index finds, "
                           "and how fast. One model after the other, each alone in RAM.")).classes(
                    "text-xs text-gray-500")

        ui.element("div").classes("adm-compare")

        @ui.refreshable
        def compare_box() -> None:
            opts = {m["id"]: m["name"] for m in reg.models() if m.get("index") != "none"}
            if len(opts) < 2:
                ui.label(_("Two models with an index are needed. Add a model and build its index.")).classes(
                    "text-xs text-gray-500")
                return
            ids = list(opts)
            active = reg.active_id()
            a = active if active in opts else ids[0]
            pref = _cmp_pref.get("b")
            b = pref if pref in opts and pref != a else next(x for x in ids if x != a)
            with ui.row().classes("w-full gap-2"):
                f_a = ui.select(opts, value=a, label="A").props("outlined dark dense").classes("flex-1 min-w-[200px]")
                f_b = ui.select(opts, value=b, label="B").props("outlined dark dense").classes("flex-1 min-w-[200px]")
            f_q = ui.textarea(_("Questions, one per line")).props("outlined dark dense autogrow").classes("w-full")
            with ui.row().classes("w-full items-center gap-2"):
                f_n = ui.number(_("Documents per question"), value=10, min=3, max=30, step=1,
                                format="%d").props("outlined dark dense").classes("w-48")
                btn = ui.button(_("Compare"), icon="play_arrow").props("unelevated dark").classes(
                    "bg-primary text-white")

            async def _run() -> None:
                qs = [q.strip() for q in (f_q.value or "").splitlines() if q.strip()]
                if not qs or f_a.value == f_b.value:
                    ui.notify(_("Enter questions and pick two different models."), type="warning")
                    return
                btn.props("loading")
                results.clear()
                with results:
                    ui.label(_("Running — loading a model can take a minute …")).classes("text-xs text-gray-500")
                try:
                    runs = await ei.compare([f_a.value, f_b.value], qs, int(f_n.value or 10))
                    await _render(runs, f_a.value, f_b.value, opts)
                except Exception as exc:  # noqa: BLE001
                    log.warning("comparison failed", exc_info=True)
                    results.clear()
                    with results:
                        ui.label(str(exc)).classes("text-xs px-2 py-1 adm-warn adm-mono")
                finally:
                    btn.props(remove="loading")
                    model_list.refresh()

            btn.on_click(_run)

        compare_box()
        _refs["compare_box"] = compare_box
        results = ui.column().classes("w-full gap-2")

        async def _titles(ids: set[int]) -> dict[int, str]:
            from services.clients import get_session_paperless

            if not ids:
                return {}
            try:
                docs = await get_session_paperless().list_documents(ids=sorted(ids))
            except Exception:  # noqa: BLE001
                log.warning("titles for the comparison", exc_info=True)
                return {}
            return {d.id: d.title for d in docs}

        async def _render(runs: dict, a: str, b: str, names: dict) -> None:
            results.clear()
            if a not in runs or b not in runs:
                with results:
                    ui.label(_("One of the two indexes could not be searched.")).classes("text-xs adm-warn px-2 py-1")
                return
            ra, rb = runs[a], runs[b]
            all_ids = {d["id"] for r in (ra, rb) for q in r["questions"] for d in q["docs"]}
            titles = await _titles(all_ids)

            def med(vals):
                return statistics.median(vals) if vals else 0

            with results:
                # Summary
                with ui.element("div").classes("adm-cmp"):
                    for letter, mid, r in (("A", a, ra), ("B", b, rb)):
                        firsts = [q["docs"][0]["distance"] for q in r["questions"] if q["docs"]]
                        lasts = [q["docs"][-1]["distance"] for q in r["questions"] if q["docs"]]
                        with ui.column().classes("adm-card px-3 py-2 gap-0 min-w-0"):
                            ui.label(f"{letter} · {names.get(mid, mid)}").classes(
                                "w-full text-sm font-semibold text-gray-100 adm-ellipsis")
                            ui.label(_("Load {s} s · query embedding {e} ms · vector search {v} ms (median)").format(
                                s=r["load_s"], e=round(med([q["embed_ms"] for q in r["questions"]])),
                                v=round(med([q["search_ms"] for q in r["questions"]]), 1))).classes(
                                "text-xs text-gray-400")
                            ui.label(_("Distance of the best document {f}, of the last {l} (median) · {n} chunks").format(
                                f=round(med(firsts), 3), l=round(med(lasts), 3), n=r["chunks"])).classes(
                                "text-xs text-gray-500")
                ov = [ei.overlap(qa["docs"], qb["docs"]) for qa, qb in zip(ra["questions"], rb["questions"])]
                ui.label(_("Same documents in both lists, on average: {pct} %").format(
                    pct=round(100 * sum(ov) / max(1, len(ov))))).classes("text-sm text-gray-300")
                if any(not titles.get(i) for i in all_ids):
                    ui.label(_("Documents you cannot see in Paperless are shown by number only.")).classes(
                        "text-xs text-gray-500")

                for qa, qb in zip(ra["questions"], rb["questions"]):
                    with ui.column().classes("w-full adm-card px-3 py-2 gap-1"):
                        ui.label(qa["q"]).classes("w-full text-sm font-semibold text-gray-100")
                        rank_a = {d["id"]: i for i, d in enumerate(qa["docs"])}
                        rank_b = {d["id"]: i for i, d in enumerate(qb["docs"])}
                        with ui.element("div").classes("adm-cmp"):
                            for letter, q, other in (("A", qa, rank_b), ("B", qb, rank_a)):
                                with ui.column().classes("gap-0 min-w-0"):
                                    ui.label(letter + " · " + _("{e} ms + {v} ms").format(
                                        e=q["embed_ms"], v=q["search_ms"])).classes("text-xs text-gray-500")
                                    for i, d in enumerate(q["docs"]):
                                        only = d["id"] not in other
                                        move = "" if only else other[d["id"]] - i
                                        title = titles.get(d["id"]) or _("Document #{id}").format(id=d["id"])
                                        with ui.element("div").classes("adm-doc" + (" only" if only else "")):
                                            ui.label(str(i + 1)).classes("adm-num")
                                            lab = ui.label(f"{title} · p. {d['page']}").classes("t")
                                            lab.tooltip(d.get("snippet", ""))
                                            note = _("only here") if only else (
                                                "" if move == 0 else (f"↑{move}" if move > 0 else f"↓{-move}"))
                                            ui.label(f"{d['distance']:.3f} {note}".strip()).classes("d")

    # Into the groups: each run of elements after a mark, in build order.
    children = list(stage.default_slot.children)
    bounds = [i for _g, i in marks[1:]] + [len(children)]
    for (group, start), end in zip(marks, bounds):
        for el in children[start:end]:
            el.move(groups[group].body)
    for key in groups:
        # A group starts with its first section's heading, not a rule.
        first = groups[key].body.default_slot.children[:1]
        if first and isinstance(first[0], ui.separator):
            first[0].delete()
    stage.delete()
    _show(s if s in groups else _GROUPS[0][0])


def _signin_section(_) -> None:
    """Signing in with the Paperless password — off by default
    (docs/passwordless-login-plan.md). Here, not in `.env`: token sign-up always
    works, so an admin can always get in to change it."""
    from services.auth_settings import email_codes_available, password_enabled, set_password_enabled

    ui.separator().classes("mt-2")
    with ui.row().classes("items-center gap-3 no-wrap"):
        ui.icon("key", size="sm").classes("text-gray-400")
        with ui.column().classes("gap-0 min-w-0"):
            ui.label(_("Sign-in")).classes("text-base font-semibold text-gray-100")
            ui.label(_("How users sign in, for every user")).classes("text-xs text-gray-500")

    def _toggle(e) -> None:
        set_password_enabled(bool(e.value))
        ui.notify(_("Saved."), type="positive")

    ui.switch(_("Allow signing in with the Paperless password"), value=password_enabled(),
              on_change=_toggle).props("dark")
    ui.label(_("Off: users sign in with a passkey, an email code, another signed-in device or their API "
               "token — the password never crosses the network. On: for an install on plain http at "
               "home, where browsers offer no passkeys. On a network that inspects HTTPS (a company "
               "proxy) the password can be read; keep it off when the app is reachable from outside.")
             ).classes("text-xs text-gray-500")
    ui.label(_("Email codes: {state}").format(
        state=_("available (system mailbox set up)") if email_codes_available()
        else _("not available — set SMTP_* in .env"))).classes("text-xs text-gray-500")


def _global_section(build) -> None:
    """One of the settings every user's Settings shows read-only
    (`app_ui/global_settings.py`): processing of new documents, the defaults
    of filed PDFs, the deep research roles."""
    ui.separator().classes("mt-2")
    with ui.column().classes("w-full gap-0"):
        build()


def _ingest_section(_) -> None:
    """How thoroughly ingestion reads a document (services/ingest_profiles.py):
    the active profile, the shipped two read-only, the admin's own editable."""
    from services import ingest_profiles as ip

    ui.separator().classes("mt-2")
    with ui.row().classes("items-center gap-3 no-wrap"):
        ui.icon("tune", size="sm").classes("text-gray-400")
        with ui.column().classes("gap-0 min-w-0"):
            ui.label(_("Ingestion profile")).classes("text-base font-semibold text-gray-100")
            ui.label(_("How a document is read when it is ingested, for every user. "
                       "Documents already read keep how they were read; the ingest dialog "
                       "starts with the active profile.")).classes("text-xs text-gray-500")

    st = {"edit": ip.active_id()}

    def _name(p) -> str:
        # The shipped names are translated; the admin's own are as typed.
        return {"hybrid": _("Hybrid"), "vision": _("Vision only")}.get(p.id, p.name) if p.builtin else p.name

    @ui.refreshable
    def body() -> None:
        profiles = ip.all_profiles()
        active = ip.active_id()
        opts = {p.id: _name(p) for p in profiles}
        if st["edit"] not in opts:
            st["edit"] = active

        def _activate() -> None:
            ip.set_active(st["edit"])
            ui.notify(_("Ingestion now uses \"{name}\".").format(name=opts[st["edit"]]), type="positive")
            body.refresh()

        # One picker: the profile shown below. Which one ingestion uses is a
        # button on it — two pickers side by side read as two settings.
        labelled = {pid: (_("{name} (active)").format(name=n) if pid == active else n) for pid, n in opts.items()}
        with ui.row().classes("w-full items-center gap-2"):
            ui.select(labelled, value=st["edit"], label=_("Profile"),
                      on_change=lambda e: (st.update(edit=e.value), body.refresh())).props(
                "outlined dark dense").classes("w-64")
            if st["edit"] != active:
                ui.button(_("Use for ingestion"), icon="check", on_click=_activate).props(
                    "unelevated dark dense no-caps").classes("bg-primary text-white")

        p = ip.get_profile(st["edit"]) or ip.active()
        ro = p.builtin
        with ui.column().classes("w-full adm-card p-3 gap-1"):
            with ui.row().classes("items-center gap-2"):
                if ro:
                    name_in = None
                    ui.label(_name(p)).classes("text-sm font-semibold text-gray-100")
                    ui.label(_("shipped, read-only")).classes("adm-badge")
                else:
                    name_in = ui.input(_("Name"), value=p.name).props("outlined dark dense").classes("w-56")
                if p.id == active:
                    ui.label(_("active")).classes("adm-badge is-active")

            def _row(title: str, hint: str, value: bool):
                with ui.column().classes("gap-0 w-full"):
                    sw = ui.switch(title, value=value).props("dark dense")
                    if ro:
                        sw.disable()
                    ui.label(hint).classes("text-xs text-gray-500 pl-10")
                return sw

            mode = ui.toggle({"hybrid": _("Hybrid"), "vision": _("Vision only")}, value=p.mode).props(
                "dense no-caps")
            if ro:
                mode.disable()
            ui.label(_("Hybrid: Docling reads born-digital pages from their text and scans with OCR; "
                       "only hard pages and pictures go to the vision model — several times faster. "
                       "Vision only: every page through the vision model.")).classes("text-xs text-gray-500")

            hyb = ui.column().classes("w-full gap-1 pl-2").style(
                "border-left:2px solid var(--c-border); margin:4px 0;")
            with hyb:
                ui.label(_("Hybrid: when a page goes to the vision model")).classes(
                    "text-xs font-semibold text-gray-300")

                def _num(label: str, value, lo, hi, step, hint: str, fmt: str | None = None):
                    with ui.row().classes("items-center gap-2"):
                        n = ui.number(label, value=value, min=lo, max=hi, step=step,
                                      **({"format": fmt} if fmt else {})).props(
                            "outlined dark dense").classes("w-56")
                        ui.label(hint).classes("text-xs text-gray-500")
                    if ro:
                        n.disable()
                    return n

                scan_min = _num(_("Scan score below"), p.min_scan_score, 0, 100, 1,
                                _("Default: {n}. Good scans score 70–100, bad ones under 40.").format(
                                    n=ip.DEFAULT_MIN_SCAN_SCORE), "%d")
                ocr_min = _num(_("OCR confidence below"), p.min_ocr, 0, 1, 0.01,
                               _("Default: {n}").format(n=ip.DEFAULT_MIN_OCR))
                layout_min = _num(_("Layout score below"), p.min_layout, 0, 1, 0.01,
                                  _("Default: {n}").format(n=ip.DEFAULT_MIN_LAYOUT))
                parse_min = _num(_("Text-layer parse score below"), p.min_parse, 0, 1, 0.01,
                                 _("Default: {n}").format(n=ip.DEFAULT_MIN_PARSE))
                cover_min = _num(_("Share of the text layer kept below"), p.min_cover, 0, 1, 0.05,
                                 _("Default: {n}").format(n=ip.DEFAULT_MIN_COVER))
                check = _row(_("Number check on scans"),
                             _("Every number OCR read is cut out and read again by the vision model in one "
                               "call per page (thinking off): OCR misreads slashes and handwritten digits "
                               "with full confidence."), p.number_check)
                check_items = _num(_("… full page to vision from (number rows)"), p.check_min_items, 1, 1000, 1,
                                   _("Default: {n}").format(n=ip.DEFAULT_CHECK_MIN_ITEMS), "%d")
                check_rate = _num(_("… when this share of them changed"), p.check_max_rate, 0, 1, 0.05,
                                  _("Default: {n} — handwriting changes many rows").format(
                                      n=ip.DEFAULT_CHECK_MAX_RATE))
                figs = _row(_("Describe pictures from their crop"),
                            _("Charts, drawings, photos and stamps Docling finds get a vision look at their "
                              "high-resolution crop. Off: only their caption. Logos, icons and signatures "
                              "never."), p.figure_vision)
                fig_min = _num(_("Pictures from (percent of the page)"), p.figure_min_pct, 0, 100, 0.5,
                               _("Default: {n} %").format(n=f"{ip.DEFAULT_FIGURE_MIN_PCT:g}"))
            hyb.bind_visibility_from(mode, "value", backward=lambda v: v == "hybrid")

            charts = _row(_("Close look at charts, diagrams and drawings"),
                          _("Each is cut out of the page at high resolution and described again: one more "
                            "vision call per picture. Reads axis values and small labels the page view misses."),
                          p.close_look_charts)
            photos = _row(_("Close look at large photos"),
                          _("The same for photos covering at least the share of the page below: markings "
                            "and cracks on a test piece are a few pixels on the page."),
                          p.close_look_photos)
            with ui.row().classes("items-center gap-2 pl-10"):
                pct = ui.number(_("Photos from (percent of the page)"), value=p.photo_min_pct, min=0, max=100,
                                step=0.5).props("outlined dark dense").classes("w-56")
                ui.label(_("Default: {n} %").format(n=f"{ip.DEFAULT_PHOTO_MIN_PCT:g}")).classes(
                    "text-xs text-gray-500")
            context = _row(_("Link pictures to the document"),
                           _("One text-only call per document with pictures: each picture gets a sentence "
                             "saying what it shows in this document (\"test piece 5 at 120 bar\"), shown "
                             "after its description and searchable. Numbers not in the document are dropped."),
                           p.picture_context)
            with ui.row().classes("items-center gap-2"):
                res = ui.number(_("Page resolution (long side, px)"), value=p.page_long_side,
                                min=ip.MIN_LONG_SIDE, max=ip.MAX_LONG_SIDE, step=100, format="%d").props(
                    "outlined dark dense").classes("w-56")
                ui.label(_("Default: {n} px").format(n=ip.DEFAULT_LONG_SIDE)).classes("text-xs text-gray-500")
            ui.label(_("Pages are rendered at this size for the vision model (150–300 dpi). Larger reads "
                       "small print better and takes longer.")).classes("text-xs text-gray-500")
            if ro:
                pct.disable()
                res.disable()

            def _collect(pid: str, name: str):
                def _v(el, default):
                    return default if el.value is None else el.value

                return ip.Profile(
                    id=pid, name=name, mode=mode.value or "vision",
                    min_scan_score=int(_v(scan_min, ip.DEFAULT_MIN_SCAN_SCORE)),
                    min_ocr=float(_v(ocr_min, ip.DEFAULT_MIN_OCR)),
                    min_layout=float(_v(layout_min, ip.DEFAULT_MIN_LAYOUT)),
                    min_parse=float(_v(parse_min, ip.DEFAULT_MIN_PARSE)),
                    min_cover=float(_v(cover_min, ip.DEFAULT_MIN_COVER)),
                    number_check=bool(check.value),
                    check_min_items=int(_v(check_items, ip.DEFAULT_CHECK_MIN_ITEMS)),
                    check_max_rate=float(_v(check_rate, ip.DEFAULT_CHECK_MAX_RATE)),
                    figure_vision=bool(figs.value),
                    figure_min_pct=float(_v(fig_min, ip.DEFAULT_FIGURE_MIN_PCT)),
                    close_look_charts=bool(charts.value), close_look_photos=bool(photos.value),
                    photo_min_pct=float(pct.value if pct.value is not None else ip.DEFAULT_PHOTO_MIN_PCT),
                    picture_context=bool(context.value),
                    page_long_side=int(res.value or ip.DEFAULT_LONG_SIDE),
                )

            def _save() -> None:
                ip.save(_collect(p.id, (name_in.value if name_in else p.name)))
                ui.notify(_("Saved."), type="positive")
                body.refresh()

            def _duplicate() -> None:
                new = ip.save(_collect("", _("Copy of {name}").format(name=_name(p))))
                st["edit"] = new.id
                body.refresh()

            def _delete() -> None:
                ip.delete(p.id)
                st["edit"] = ip.active_id()
                ui.notify(_("Deleted."), type="positive")
                body.refresh()

            with ui.row().classes("gap-2 mt-1"):
                if not ro:
                    ui.button(_("Save"), on_click=_save).props("unelevated dark dense").classes(
                        "bg-primary text-white")
                ui.button(_("Duplicate"), icon="content_copy", on_click=_duplicate).props("flat dark dense")
                if not ro:
                    ui.button(_("Delete"), icon="delete", on_click=_delete).props("flat dark dense")

    body()


def _debug_section(_) -> None:
    """The switch that adds "Download debug data" to the document dialog (admins only)."""
    from services import doc_debug

    ui.separator().classes("mt-2")
    with ui.row().classes("items-center gap-3 no-wrap"):
        ui.icon("bug_report", size="sm").classes("text-gray-400")
        with ui.column().classes("gap-0 min-w-0"):
            ui.label(_("Debug mode")).classes("text-base font-semibold text-gray-100")
            ui.label(_("Adds \"Download debug data\" to the document dialog, for admins only: the "
                       "extraction, the indexed chunks, the thumbnail and every record kept about the "
                       "document, as a zip. Never the PDF.")).classes("text-xs text-gray-500")

    def _toggle(e) -> None:
        doc_debug.set_enabled(bool(e.value))
        ui.notify(_("Debug mode on.") if e.value else _("Debug mode off."), type="positive")

    ui.switch(_("Debug mode"), value=doc_debug.enabled(), on_change=_toggle).props("dark dense")


def _benchmark_section(_) -> None:
    """The test tag, the shipped English test set, the tests for everyone."""
    import time
    from app_ui.benchmark_case_dialog import open_case_dialog
    from services import test_docs
    from services.benchmark import store as bstore
    from services.benchmark import testset
    from services.session_auth import get_session_token

    token = get_session_token() or ""
    ui.separator().classes("mt-2")
    with ui.row().classes("items-center gap-3 no-wrap"):
        ui.icon("speed", size="sm").classes("text-gray-400")
        with ui.column().classes("gap-0 min-w-0"):
            ui.label(_("Model benchmark")).classes("text-base font-semibold text-gray-100")
            ui.label(_("Tests for every user (page Benchmark). Documents with the test tag are hidden "
                       "everywhere except in a benchmark run.")).classes("text-xs text-gray-500")
    with ui.row().classes("w-full items-center gap-2"):
        f_tag = ui.input(_("Test document tag"), value=test_docs.tag_name()).props(
            "outlined dark dense").classes("w-72")

        def _save_tag() -> None:
            test_docs.set_tag_name(f_tag.value or "")
            f_tag.set_value(test_docs.tag_name())
            ui.notify(_("Saved."), type="positive")

        ui.button(_("Save"), on_click=_save_tag).props("unelevated dark dense").classes("bg-primary text-white")

    with ui.column().classes("w-full adm-card px-3 py-2 gap-1"):
        ui.label(_("English test set")).classes("text-sm font-semibold text-gray-100")
        ui.label(_("{d} invented documents (one a scan without text) and {c} tests: single facts, tables, "
                   "page 2, arithmetic, look-alikes and questions the documents do not answer.").format(
            d=len(testset.DOCUMENTS), c=len(testset.CASES))).classes("text-xs text-gray-500")
        status_lbl = ui.label("…").classes("text-xs text-gray-300")
        prog = ui.label("").classes("text-xs text-gray-300")
        errs = ui.column().classes("w-full gap-0")

        async def _status() -> None:
            s = await testset.status()
            status_lbl.set_text(_("In Paperless: {i} of {d} documents · read by the vision model: {r} · "
                                  "tests: {c} of {t}").format(i=s["installed"], d=s["documents"], r=s["read"],
                                                              c=s["cases"], t=s["total_cases"]))

        seen = {"finished": testset.job()["finished"]}

        async def _poll() -> None:
            j = testset.job()
            secs = int(time.monotonic() - j["started"]) if j["running"] else 0
            ph = j["phase"] or {}
            if not j["running"]:
                prog.set_text("")
            elif ph.get("kind") == "upload":
                prog.set_text(_("Uploading {i} of {n}: {title}").format(i=ph["i"], n=ph["n"], title=ph["title"]))
            elif ph.get("kind") == "wait":
                prog.set_text(_("Paperless is reading the documents (OCR, after anything else it is importing): "
                  "{done} of {n} ready · {m} min").format(done=ph["done"], n=ph["n"], m=secs // 60))
            else:
                prog.set_text(_("Starting …"))
            btn.set_enabled(not j["running"])
            if j["finished"] != seen["finished"]:
                seen["finished"] = j["finished"]
                errs.clear()
                with errs:
                    for e in j["errors"]:
                        ui.label(e).classes("text-xs adm-warn px-2 py-1 w-full")
                if j["errors"]:
                    ui.notify(_("The install hit problems — see below."), type="warning")
                else:
                    ui.notify(_("Test set installed. The next sync reads the documents."), type="positive")
                await _status()
                cases.refresh()

        def _install() -> None:
            if not testset.start_install():
                ui.notify(_("An install is already running."), type="info")

        btn = ui.button(_("Install or repair"), icon="download", on_click=_install).props(
            "unelevated dark dense no-caps").classes("bg-primary text-white self-start")
        ui.label(_("Uploaded without an owner, so every user can read them, and tagged with the test tag; "
                   "documents already there are not uploaded again. It runs in the background — you may leave "
                   "this page.")).classes("text-xs text-gray-500")
        ui.timer(0.2, _status, once=True)
        ui.timer(1.5, _poll)

    @ui.refreshable
    def cases() -> None:
        items = bstore.list_cases("")
        with ui.row().classes("w-full items-center justify-between"):
            ui.label(_("Tests for everyone ({n})").format(n=len(items))).classes("text-sm font-semibold text-gray-100")
            ui.button(_("New test"), icon="add", on_click=lambda: open_case_dialog(
                None, owner="", token=token, kind="real", admin=True, on_saved=cases.refresh)).props(
                "flat dense no-caps")
        ui.label(_("A test on a real document is shown only to users who can open that document.")).classes(
            "text-xs text-gray-500")
        with ui.column().classes("w-full adm-card gap-0"):
            for c in items:
                with ui.row().classes("w-full items-center gap-2 no-wrap px-3 py-1"):
                    with ui.column().classes("gap-0 min-w-0 flex-1"):
                        ui.label(c["question"]).classes("text-sm w-full adm-ellipsis text-gray-100")
                        meta = [c["kind"], c["category"]] + ([_("not included")] if not c["enabled"] else [])
                        ui.label(" · ".join(m for m in meta if m)).classes("text-xs text-gray-500 w-full")
                    ui.button(icon="edit", color=None, on_click=lambda c=c: open_case_dialog(
                        c, owner="", token=token, kind=c["kind"], admin=True, on_saved=cases.refresh)).props(
                        "flat dense round")

    with ui.expansion(_("Tests for everyone"), icon="quiz").classes("w-full adm-card").props("dense"):
        cases()
