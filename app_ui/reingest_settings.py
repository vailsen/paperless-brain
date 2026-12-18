"""Re-ingest grants, in the admin area: who may read their documents again
(`pipelines/reingest.py`). The re-reading itself is the "Outdated" tab of the
dashboard's reading dialog (`app_ui/ingest_control.py`)."""

from __future__ import annotations

from nicegui import ui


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
            ui.label(_("Who may read their own outdated documents again, with a profile of their choice "
                       "(dashboard > Ingestion > Update outdated). Off for everyone unless switched on here. "
                       "New documents need no grant.")).classes("text-xs text-gray-500")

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
