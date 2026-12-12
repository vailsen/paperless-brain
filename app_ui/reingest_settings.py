"""Re-ingest: in Settings > Documents for a user the admin granted it to — which
of their documents were read with which prompt version and profile, and reading
chosen ones again (`pipelines/reingest.py`); in the admin area, who may."""

from __future__ import annotations

from nicegui import ui


def reingest_section(_, username: str) -> None:
    """The body of the Settings card (its header is the page's)."""
    from config.extraction_rules import PROMPT_VERSION
    from pipelines import reingest
    from services import ingest_profiles as ip
    from services.clients import get_session_paperless
    from services.session_auth import get_session_token

    if not reingest.granted(username):
        ui.label(_("Reading your documents again — with another profile, or after a misread — is switched "
                   "on per user by the admin, for a while. Ask your admin to give you this function; it "
                   "shows here once they did.")).classes("text-sm text-gray-400")
        return
    until = reingest.grants().get(username, "")
    ui.label(_("Which prompt version and profile each of your documents was read with. Pick documents and "
               "read them again with a profile of your choice — the vision model reads every page again. "
               "New documents are always read with the admin's profile.")).classes("text-xs text-gray-500")
    if until:
        ui.label(_("Available until {t}.").format(t=until.replace("T", " "))).classes("text-xs text-gray-500")

    def _pname(pid: str, stored: str = "") -> str:
        if pid == reingest.BEFORE_PROFILES:
            return _("Before profiles")
        p = ip.get_profile(pid)
        if p and p.builtin:
            return {"default": _("Default"), "thorough": _("Thorough")}.get(p.id, p.name)
        return p.name if p else (stored or pid)

    st: dict = {"rows": [], "titles": {}, "ids": set(), "version": "", "profile": "", "outdated": False, "q": ""}

    summary = ui.label("…").classes("text-xs text-gray-300")
    with ui.row().classes("w-full items-center gap-2"):
        f_version = ui.select({"": _("All versions")}, value="", label=_("Prompt version")).props(
            "outlined dark dense").classes("w-44")
        f_profile = ui.select({"": _("All profiles")}, value="", label=_("Read with")).props(
            "outlined dark dense").classes("w-52")
        f_out = ui.switch(_("Outdated only")).props("dark dense")
        f_q = ui.input(_("Filter (number or title)")).props("outlined dark dense clearable").classes("w-56")

    columns = [
        {"name": "id", "label": "#", "field": "id", "sortable": True, "align": "left"},
        {"name": "title", "label": _("Title"), "field": "title", "sortable": True, "align": "left",
         "classes": "adm-ellipsis", "style": "max-width: 320px"},
        {"name": "version", "label": _("Version"), "field": "vlabel", "sortable": True, "align": "left"},
        {"name": "profile", "label": _("Profile"), "field": "plabel", "sortable": True, "align": "left"},
        {"name": "pages", "label": _("Pages"), "field": "pages", "sortable": True},
        {"name": "pictures", "label": _("Pictures"), "field": "pictures", "sortable": True},
    ]
    with ui.element("div").classes("w-full").style("overflow-x:auto"):
        table = ui.table(columns=columns, rows=[], row_key="id", selection="multiple",
                         pagination={"rowsPerPage": 15, "sortBy": "id", "descending": True}).props(
            "dense flat dark").classes("w-full adm-card")

    with ui.row().classes("w-full items-center gap-2"):
        sel_all = ui.button(on_click=lambda: _select_shown()).props("flat dark dense no-caps")
        ui.button(_("Clear selection"), on_click=lambda: _set_selected([])).props("flat dark dense no-caps")
    with ui.row().classes("w-full items-center gap-2"):
        r_profile = ui.select({p.id: _pname(p.id) for p in ip.all_profiles()}, value=ip.active_id(),
                              label=_("Read again with")).props("outlined dark dense").classes("w-56")
        go = ui.button(on_click=lambda: _confirm()).props("unelevated dark dense no-caps").classes(
            "bg-primary text-white")

    with ui.column().classes("w-full gap-1") as prog_box:
        prog_lbl = ui.label("").classes("text-xs text-gray-300")
        prog_bar = ui.linear_progress(value=0, show_value=False).props("rounded color=primary")
        stop_btn = ui.button(_("Stop after this document"), icon="stop",
                             on_click=lambda: reingest.request_stop(username)).props("flat dark dense no-caps")
        log_box = ui.column().classes("w-full gap-0 adm-card px-2 py-1").style(
            "max-height: 180px; overflow-y: auto")
    prog_box.set_visibility(False)

    def _shown() -> list[dict]:
        q = (st["q"] or "").strip().casefold()
        out = []
        for r in st["rows"]:
            if st["version"] and r["version"] != st["version"]:
                continue
            if st["profile"] and r["profile"] != st["profile"]:
                continue
            if st["outdated"] and not r["outdated"]:
                continue
            if q and q.lstrip("#") != str(r["id"]) and q not in r["title"].casefold():
                continue
            out.append(r)
        return out

    def _set_selected(rows: list[dict]) -> None:
        table.selected = rows
        table.update()
        _buttons()

    def _select_shown() -> None:
        _set_selected(_shown())

    def _buttons() -> None:
        n = len(table.selected)
        sel_all.set_text(_("Select all shown ({n})").format(n=len(_shown())))
        go.set_text(_("Re-ingest {n} document(s)").format(n=n))  # TODO i18n-plural
        go.set_enabled(n > 0 and not reingest.job(username)["busy"])

    def _apply() -> None:
        st.update(version=f_version.value or "", profile=f_profile.value or "",
                  outdated=bool(f_out.value), q=f_q.value or "")
        table.rows = _shown()
        table.update()
        _buttons()

    for el in (f_version, f_profile, f_out, f_q):
        el.on_value_change(lambda _e: _apply())
    table.on("selection", lambda _e: _buttons())

    def _load() -> None:
        rows = reingest.overview(PROMPT_VERSION, st["ids"])
        for r in rows:
            r["title"] = st["titles"].get(r["id"], "")
            r["vlabel"] = r["version"] + ("  ⚠" if r["outdated"] else "")
            r["plabel"] = _pname(r["profile"], r["profile_name"])
        st["rows"] = rows
        vers: dict[str, int] = {}
        profs: dict[str, int] = {}
        for r in rows:
            vers[r["version"]] = vers.get(r["version"], 0) + 1
            profs[r["profile"]] = profs.get(r["profile"], 0) + 1
        f_version.set_options({"": _("All versions"), **{
            v: f"v{v} ({n})" + (" · " + _("current") if v == PROMPT_VERSION else "")
            for v, n in sorted(vers.items(), reverse=True)}}, value=st["version"] if st["version"] in vers else "")
        names = {pid: _pname(pid, next((r["profile_name"] for r in rows if r["profile"] == pid), ""))
                 for pid in profs}
        f_profile.set_options({"": _("All profiles"), **{pid: f"{names[pid]} ({n})" for pid, n in profs.items()}},
                              value=st["profile"] if st["profile"] in profs else "")
        n_out = sum(1 for r in rows if r["outdated"])
        summary.set_text(_("{n} of your documents read · current prompt version v{v} · {o} outdated "
                           "(a sync re-reads those on its own)").format(n=len(rows), v=PROMPT_VERSION, o=n_out))
        keep = {r["id"] for r in table.selected}
        table.selected = [r for r in rows if r["id"] in keep]
        _apply()

    async def _load_docs() -> None:
        # Only what the user can open in Paperless: sidecars carry no access.
        try:
            docs = await get_session_paperless().list_catalogue()
        except Exception:  # noqa: BLE001
            summary.set_text(_("Paperless did not answer. Reload the page to try again."))
            return
        st["titles"] = {d.id: d.title or "" for d in docs}
        st["ids"] = set(st["titles"])
        _load()

    def _confirm() -> None:
        ids = sorted((int(r["id"]) for r in table.selected), reverse=True)
        if not ids:
            return
        pname = _pname(r_profile.value or ip.active_id())
        with ui.dialog() as dlg, ui.card().style("background:var(--c-surface); width:min(460px,92vw)"):
            ui.label(_("Re-ingest {n} document(s)?").format(n=len(ids))).classes(  # TODO i18n-plural
                "text-base font-semibold text-gray-100")
            ui.label(_("Each is removed from the index and read again by the ingestion model with the profile "
                       "\"{p}\". That is one vision call per page and can take a long time; no sync can start until "
                       "it is done. It runs in the background — you may leave this page; a restart stops it."
                       ).format(p=pname)).classes("text-xs text-gray-400")

            async def _go() -> None:
                dlg.close()
                why = await reingest.start(ids, r_profile.value or ip.active_id(), username,
                                           get_session_token() or "", get_session_paperless())
                if why == "denied":
                    ui.notify(_("Re-ingesting is no longer switched on for you."), type="warning")
                elif why == "empty":
                    ui.notify(_("None of these documents can be opened by you."), type="warning")
                elif why == "sync":
                    ui.notify(_("A sync is running. Try again when it is done."), type="warning")
                elif why == "running":
                    ui.notify(_("A re-ingest is already running. Try again when it is done."), type="info")
                else:
                    _set_selected([])
                    _poll()

            with ui.row().classes("justify-end gap-2 w-full mt-2"):
                ui.button(_("Cancel"), on_click=dlg.close).props("flat dark dense")
                ui.button(_("Re-ingest"), icon="replay", on_click=_go).props(
                    "unelevated dark dense no-caps").classes("bg-primary text-white")
        dlg.open()

    seen = {"finished": reingest.job(username)["finished"], "lines": -1}
    busy_lbl = ui.label(_("Another re-ingest is running on the server; yours can start when it is done.")).classes(
        "text-xs text-gray-500")

    def _poll() -> None:
        j = reingest.job(username)
        busy_lbl.set_visibility(j["busy"] and not j["mine"])
        prog_box.set_visibility(j["running"] or bool(j["log"]))
        if j["running"]:
            cur = f" · #{j['current']}" if j["current"] else ""
            prog_lbl.set_text(_("Re-ingesting with \"{p}\": {d} of {n} done, {f} failed{cur}").format(
                p=j["profile"], d=j["done"], n=j["total"], f=j["failed"], cur=cur))
        elif j["log"]:
            prog_lbl.set_text(_("Last re-ingest: {d} of {n} done, {f} failed").format(
                d=j["done"], n=j["total"], f=j["failed"]))
        prog_bar.set_value(j["done"] / j["total"] if j["total"] else 0)
        stop_btn.set_visibility(j["running"])
        lines = j["log"]
        if j["seq"] != seen["lines"]:
            log_box.clear()
            with log_box:
                for line in lines[-40:]:
                    ui.label(line).classes("text-xs font-mono text-gray-400 w-full").style(
                        "white-space:pre-wrap; word-break:break-word")
            seen["lines"] = j["seq"]
        if j["finished"] != seen["finished"]:
            seen["finished"] = j["finished"]
            _load()
        _buttons()

    ui.timer(1.5, _poll)
    summary.set_text(_("Loading your documents …"))
    _poll()
    ui.timer(0.1, _load_docs, once=True)


def grants_section(_) -> None:
    """Admin area: who may re-ingest their documents, and until when. Names
    only — the admin never sees anyone's documents here."""
    from datetime import datetime, timedelta

    from pipelines import reingest

    ui.separator().classes("mt-2")
    with ui.row().classes("items-center gap-3 no-wrap"):
        ui.icon("replay", size="sm").classes("text-gray-400")
        with ui.column().classes("gap-0 min-w-0"):
            ui.label(_("Re-ingest for users")).classes("text-base font-semibold text-gray-100")
            ui.label(_("Who may read their own documents again, with a profile of their choice (Settings > "
                       "Documents). Off for everyone unless switched on here.")).classes("text-xs text-gray-500")

    durations = {"1d": _("for 1 day"), "3d": _("for 3 days"), "7d": _("for 7 days"), "": _("until revoked")}

    @ui.refreshable
    def body() -> None:
        g = reingest.grants()
        with ui.column().classes("w-full adm-card px-3 py-2 gap-1"):
            if not g:
                ui.label(_("Nobody has it now.")).classes("text-xs text-gray-500")
            for user, until in sorted(g.items()):
                with ui.row().classes("w-full items-center gap-2 no-wrap"):
                    ui.label(user).classes("text-sm text-gray-100")
                    ui.label(_("until {t}").format(t=until.replace("T", " ")) if until else _("until revoked")
                             ).classes("text-xs text-gray-500 flex-grow")
                    ui.button(_("Revoke"), icon="block",
                              on_click=lambda u=user: (reingest.revoke(u), body.refresh())).props(
                        "flat dark dense no-caps")
        with ui.row().classes("w-full items-center gap-2"):
            who = ui.select({}, label=_("User"), with_input=True, new_value_mode="add-unique").props(
                "outlined dark dense").classes("w-56")
            how = ui.select(durations, value="1d", label=_("How long")).props("outlined dark dense").classes("w-44")

            def _grant() -> None:
                user = (who.value or "").strip()
                if not user:
                    ui.notify(_("Pick a user."), type="warning")
                    return
                days = int(how.value[:-1]) if how.value else 0
                until = (datetime.now() + timedelta(days=days)).isoformat(timespec="minutes") if days else ""
                reingest.grant(user, until)
                ui.notify(_("{user} may re-ingest their documents now.").format(user=user), type="positive")
                body.refresh()

            ui.button(_("Switch on"), icon="check", on_click=_grant).props(
                "unelevated dark dense no-caps").classes("bg-primary text-white")

        async def _users() -> None:
            try:
                from services.clients import get_session_paperless

                names = sorted(set((await get_session_paperless().list_users()).values()), key=str.casefold)
            except Exception:  # noqa: BLE001 — a name can still be typed
                return
            who.set_options({n: n for n in names if n not in g})

        ui.timer(0.05, _users, once=True)

    body()
