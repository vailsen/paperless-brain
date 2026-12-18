"""The dashboard's ingestion card and the ingest dialog
(docs/hybrid-ingestion-plan.md, "Ingestion control").

The card says what waits — new documents, outdated ones — and what runs; its
buttons open the dialog, where the user ticks what is read and with which
profile, and sees how long it will take. The run itself is
`pipelines.ingest_job`; this only draws it. Everything listed is the user's own
view of Paperless.
"""

from __future__ import annotations

import asyncio

from nicegui import ui

_THUMB_SLOT = r"""
<q-td :props="props" style="width:56px">
  <img :src="props.row.thumb" loading="lazy" alt=""
       style="height:58px;width:44px;object-fit:cover;border-radius:4px;border:1px solid var(--c-border);display:block"
       onerror="this.style.visibility='hidden'"/>
</q-td>
"""


_PROFILE_SLOT = r"""
<q-td :props="props" style="min-width:9rem">
  <q-select dense borderless options-dense emit-value map-options
            :options="props.row.profile_opts" :model-value="props.row.profile"
            @update:model-value="v => $parent.$emit('pb_profile', {id: props.row.id, profile: v})" />
</q-td>
"""


def _profile_names(_) -> dict[str, str]:
    from services import ingest_profiles as ip

    shipped = {"hybrid": _("Hybrid"), "vision": _("Vision only")}
    return {p.id: (shipped.get(p.id, p.name) if p.builtin else p.name) for p in ip.all_profiles()}


def ingestion_card(_, username: str, token: str) -> None:
    """The card: counts, the two buttons, the running run, its log."""
    from pipelines import ingest_job, reingest
    from services.clients import get_session_paperless

    granted = reingest.granted(username)
    st: dict = {"cands": None, "loading": False, "seq": -1, "finished": -1}

    # ── log dialog ──
    with ui.dialog() as log_dlg, ui.card().style(
        "width:min(760px,95vw);max-width:95vw;background:var(--c-bg);"
        "border:1px solid var(--c-border);padding:16px;"
    ):
        with ui.row().classes("items-center justify-between w-full mb-2"):
            ui.label(_("Ingestion log")).classes("text-gray-100 font-semibold")
            ui.button(icon="close", on_click=log_dlg.close).props("flat round dense").classes("text-gray-400")
        log_scroll = ui.scroll_area().style("height:400px;width:100%;max-width:100%;overflow-x:hidden;")
        with log_scroll:
            log_col = ui.column().classes("gap-0 p-1 w-full").style("max-width:100%;")

    with ui.element("div").classes("dash-card w-full").style("padding:14px 18px;"):
        with ui.row().classes("w-full items-center gap-3").style("flex-wrap:wrap;"):
            ui.icon("input").style("color:var(--c-text-2)")
            with ui.column().classes("gap-0").style("flex:1 1 240px; min-width:0;"):
                ui.label(_("Ingestion")).classes("text-sm font-semibold").style("color:var(--c-text)")
                status = ui.label(_("Checking Paperless…")).classes("text-xs").style("color:var(--c-text-muted)")
            new_btn = ui.button(_("Ingest new documents"), icon="add_circle_outline").props(
                "unelevated dense no-caps color=primary")
            old_btn = ui.button(_("Update outdated"), icon="update").props("outline dense no-caps")
            old_btn.set_visibility(False)
            stop_btn = ui.button(_("Stop"), icon="stop").props("flat dense no-caps")
            stop_btn.set_visibility(False)
            ui.button(icon="article", on_click=log_dlg.open).props("flat round dense").classes(
                "card-action-btn").tooltip(_("Ingestion log"))
        progress = ui.linear_progress(value=0, show_value=False).props("rounded color=primary").classes("mt-2")
        progress.set_visibility(False)
        run_line = ui.label("").classes("text-xs mt-1").style("color:var(--c-text-2)")
        run_line.set_visibility(False)

    def _paint_counts() -> None:
        c = st["cands"]
        if c is None:
            return
        n_new, n_old = len(c["new"]), len(c["outdated"])
        new_btn.set_text(_("Ingest new documents ({n})").format(n=n_new))
        new_btn.set_enabled(n_new > 0)
        old_btn.set_text(_("Update outdated ({n})").format(n=n_old))
        old_btn.set_visibility(granted and n_old > 0)
        if n_new == 0 and n_old == 0:
            status.set_text(_("Everything you can see is ingested."))
        elif granted:
            status.set_text(_("{new} new · {old} read with an older version").format(new=n_new, old=n_old))
        else:
            status.set_text(_("{new} new documents waiting").format(new=n_new))

    async def _load() -> None:
        if st["loading"]:
            return
        st["loading"] = True
        try:
            st["cands"] = await ingest_job.candidates(get_session_paperless())
        except Exception:  # noqa: BLE001
            if not status.is_deleted:
                status.set_text(_("Paperless did not answer."))
            return
        finally:
            st["loading"] = False
        if not status.is_deleted:
            _paint_counts()

    def _poll() -> None:
        from services import ingest_stats

        if status.is_deleted:
            return
        j = ingest_job.state(username)
        if j["mine"] and j["seq"] != st["seq"]:
            log_col.clear()
            with log_col:
                for line in j["log"][-400:]:
                    ui.label(line).classes("text-xs font-mono text-gray-300 leading-5 w-full").style(
                        "white-space:pre-wrap; word-break:break-word;")
            st["seq"] = j["seq"]
            log_scroll.scroll_to(percent=1.0)
        running = j["running"] and j["mine"]
        stop_btn.set_visibility(running)
        stop_btn.set_enabled(running and not j.get("stop"))
        new_btn.set_enabled(not j["busy"] and bool(st["cands"] and st["cands"]["new"]))
        old_btn.set_enabled(not j["busy"])
        progress.set_visibility(running)
        run_line.set_visibility(j["busy"])
        if running:
            total = j["total"] or 1
            progress.set_value(j["done"] / total)
            cur = (f"#{j['current']} {j['current_title']}".strip() if j["current"]
                   else _("finishing (review, titles, index)…"))
            left = (_("about {t} left").format(t=ingest_stats.format_duration(j["eta"], _))
                    if j["eta"] and j["current"] else "")
            run_line.set_text(" · ".join(x for x in (
                _("{done} of {total}").format(done=j["done"], total=j["total"]), cur, left,
                _("{n} failed").format(n=j["failed"]) if j["failed"] else "") if x))
        elif j["busy"]:
            run_line.set_text(_("Another user's ingestion is running."))
        if j["finished"] != st["finished"]:
            if st["finished"] != -1:
                asyncio.ensure_future(_load())
            st["finished"] = j["finished"]

    def _stop() -> None:
        if ingest_job.request_stop(username):
            stop_btn.disable()
            ui.notify(_("Stopping after the current document…"), type="info")

    stop_btn.on_click(_stop)
    new_btn.on_click(lambda: open_ingest_dialog(_, username, token, st, "new", _load))
    old_btn.on_click(lambda: open_ingest_dialog(_, username, token, st, "outdated", _load))
    ui.timer(1.0, _poll)
    ui.timer(0.2, _load, once=True)


def open_ingest_dialog(_, username: str, token: str, st: dict, tab: str, reload) -> None:
    """Pick what is read: tab "new" (all ticked) and "outdated" (none ticked,
    with the re-ingest grant), a profile per document, the time it takes."""
    from pipelines import ingest_job, reingest
    from services import ingest_profiles as ip
    from services import ingest_stats
    from services.clients import get_session_paperless

    cands = st.get("cands") or {"new": [], "outdated": []}
    granted = reingest.granted(username)
    names = _profile_names(_)
    active = ip.active_id()
    modes = {p.id: p.mode for p in ip.all_profiles()}
    # Per document: its profile (the active one until changed).
    chosen: dict[int, str] = {}
    sel: dict[str, set[int]] = {"new": {r["id"] for r in cands["new"]}, "outdated": set()}
    view = {"tab": tab if (tab == "new" or granted) else "new"}

    opts = [{"label": v, "value": k} for k, v in names.items()]

    def _rows(kind: str) -> list[dict]:
        out = []
        for r in cands[kind]:
            pid = chosen.get(r["id"], active)
            out.append({
                **r,
                "thumb": f"/api/doc-thumb/{r['id']}" if kind == "new" else f"/thumbnails/{r['id']}.jpg",
                "pages_txt": str(r.get("pages") or "–"),
                "profile": pid,
                "profile_txt": names.get(pid, pid),
                "profile_opts": opts,
                "read_txt": (f"v{r.get('version', '?')} · {r.get('profile_name') or '–'}"
                             + (" · Hybrid" if r.get("extractor") == "hybrid" else "")) if kind == "outdated" else "",
            })
        return out

    with ui.dialog().props("maximized-mobile") as dlg, ui.card().style(
        "width:min(980px,96vw);max-width:96vw;height:min(820px,92dvh);background:var(--c-surface);"
        "display:flex;flex-direction:column;padding:16px;gap:8px;"
    ):
        with ui.row().classes("w-full items-center no-wrap"):
            ui.label(_("Ingest documents")).classes("text-base font-semibold text-gray-100")
            ui.element("div").style("flex:1")
            ui.button(icon="close", on_click=dlg.close).props("flat round dense").classes("text-gray-400")
        tabs = {"new": _("New ({n})").format(n=len(cands["new"]))}
        if granted:
            tabs["outdated"] = _("Outdated ({n})").format(n=len(cands["outdated"]))
        toggle = ui.toggle(tabs, value=view["tab"]).props("dense no-caps")
        hint = ui.label("").classes("text-xs").style("color:var(--c-text-muted)")

        with ui.row().classes("w-full items-center gap-2").style("flex-wrap:wrap"):
            prof_sel = ui.select(names, value=active, label=_("Profile for the ticked documents")).props(
                "outlined dark dense options-dense").classes("w-72")
            ui.button(_("Apply"), icon="done_all",
                      on_click=lambda: _apply_profile()).props("flat dense no-caps")
            ui.element("div").style("flex:1")
            ui.button(_("All"), on_click=lambda: _select(True)).props("flat dense no-caps")
            ui.button(_("None"), on_click=lambda: _select(False)).props("flat dense no-caps")

        columns = [
            {"name": "thumb", "label": "", "field": "thumb", "align": "left"},
            {"name": "title", "label": _("Title"), "field": "title", "align": "left", "sortable": True,
             "style": "white-space:normal;min-width:10rem"},
            # Narrow screens: title, pages, version and profile only (gt-xs).
            {"name": "correspondent", "label": _("Correspondent"), "field": "correspondent",
             "align": "left", "sortable": True, "classes": "gt-xs", "headerClasses": "gt-xs"},
            {"name": "created", "label": _("Date"), "field": "created", "align": "left", "sortable": True,
             "classes": "gt-xs", "headerClasses": "gt-xs"},
            {"name": "pages", "label": _("Pages"), "field": "pages", "align": "right", "sortable": True},
            {"name": "read", "label": _("Read with"), "field": "read_txt", "align": "left", "sortable": True},
            {"name": "profile", "label": _("Profile"), "field": "profile_txt", "align": "left", "sortable": True},
        ]
        table = ui.table(columns=columns, rows=[], row_key="id", selection="multiple",
                         pagination={"rowsPerPage": 50, "sortBy": "created", "descending": True}).props(
            "dense flat dark").classes("w-full").style("flex:1 1 auto;min-height:0;overflow:auto;")
        table.add_slot("body-cell-thumb", _THUMB_SLOT)
        table.add_slot("body-cell-profile", _PROFILE_SLOT)

        with ui.row().classes("w-full items-center gap-2 no-wrap"):
            est = ui.label("").classes("text-sm").style("color:var(--c-text-2);flex:1;min-width:0")
            ui.button(_("Cancel"), on_click=dlg.close).props("flat dense no-caps")
            go = ui.button(_("Start"), icon="play_arrow").props("unelevated dense no-caps color=primary")

    def _items() -> list[ingest_job.Item]:
        out = []
        for kind in ("new", "outdated"):
            by = {r["id"]: r for r in cands[kind]}
            for i in sorted(sel[kind], key=lambda x: -x):
                r = by.get(i)
                if r:
                    out.append(ingest_job.Item(i, chosen.get(i, active), redo=(kind == "outdated"),
                                               pages=r.get("pages"), title=r.get("title", "")))
        return out

    def _paint_estimate() -> None:
        items = _items()
        n_new, n_old = len(sel["new"]), len(sel["outdated"])
        if not items:
            est.set_text(_("Nothing ticked."))
            go.disable()
            return
        secs, learned = ingest_stats.estimate([(i.pages, i.profile_id, modes.get(i.profile_id, "vision"))
                                               for i in items])
        what = _("{new} new, {old} outdated").format(new=n_new, old=n_old) if n_old else \
            _("{n} documents").format(n=n_new)  # TODO i18n-plural
        dur = ingest_stats.format_duration(secs, _)
        est.set_text(_("{what} · about {t}").format(what=what, t=dur) if learned else
                     _("{what} · roughly {t} (learned from your next runs)").format(what=what, t=dur))
        go.enable()

    def _show() -> None:
        kind = view["tab"]
        rows = _rows(kind)
        table.rows = rows
        table.columns = [c for c in columns if kind == "outdated" or c["name"] != "read"]
        table.selected = [r for r in rows if r["id"] in sel[kind]]
        table.update()
        hint.set_text(
            _("Documents you can see that are not in the index yet. Unticked ones stay new for a later run.")
            if kind == "new" else
            _("Documents read with an older version of the reading. Each is removed from the index and "
              "read again."))
        _paint_estimate()

    def _on_select(_e=None) -> None:
        sel[view["tab"]] = {int(r["id"]) for r in table.selected}
        _paint_estimate()

    def _select(on: bool) -> None:
        kind = view["tab"]
        sel[kind] = {r["id"] for r in cands[kind]} if on else set()
        _show()

    def _apply_profile() -> None:
        kind = view["tab"]
        for i in sel[kind]:
            chosen[i] = prof_sel.value or active
        _show()

    def _row_profile(e) -> None:
        a = e.args or {}
        try:
            chosen[int(a["id"])] = str(a["profile"])
        except (KeyError, TypeError, ValueError):
            return
        _show()

    def _tab(e) -> None:
        view["tab"] = e.value
        _show()

    async def _go() -> None:
        items = _items()
        if not items:
            return
        go.props("loading")
        # New or recoloured tags show up with new documents: drop the colour cache.
        from app_ui.tag_style import invalidate_tag_colors, refresh_tag_colors

        invalidate_tag_colors()
        asyncio.ensure_future(refresh_tag_colors())
        why = await ingest_job.start(items, username, token, get_session_paperless())
        go.props(remove="loading")
        if why == "running":
            ui.notify(_("An ingestion is already running. Try again when it is done."), type="warning")
            return
        if why == "denied":
            ui.notify(_("Re-ingesting is not switched on for you."), type="warning")
            return
        if why == "empty":
            ui.notify(_("None of these documents can be opened by you."), type="warning")
            return
        dlg.close()
        ui.notify(_("Ingestion started — it runs in the background; you may leave this page."),
                  type="positive")

    table.on_select(_on_select)
    table.on("pb_profile", _row_profile)
    toggle.on_value_change(_tab)
    go.on_click(_go)
    _show()
    dlg.open()
