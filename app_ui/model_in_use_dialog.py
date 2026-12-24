"""Asks before a chat loads a second model on a host someone else is using."""

from __future__ import annotations

from nicegui import ui


async def ask(_, wanted: str, active: str, stay: str) -> str | None:
    """"stay", "switch", or None when dismissed. `stay` is the model offered
    instead ("" = the user has none to offer: only cancel or go on)."""
    with ui.dialog() as dlg, ui.card().style("background:var(--c-surface); width:440px; max-width:94vw;"):
        ui.label(_("Another model is in use")).classes("text-base font-semibold").style("color:var(--c-text)")
        ui.label(_("Someone else is chatting with {active} on the same model host.").format(
            active=active)).classes("text-sm").style("color:var(--c-text); overflow-wrap:anywhere")
        ui.label(_("If {wanted} does not fit into its memory as well, the host has to swap the two "
                   "models again and again: long loading times before the answers, for both of you.").format(
            wanted=wanted)).classes("text-sm").style("color:var(--c-text-2); overflow-wrap:anywhere")
        if stay:
            ui.label(_("Would you rather use {model}?").format(model=stay)).classes("text-sm").style(
                "color:var(--c-text); overflow-wrap:anywhere")
        with ui.row().classes("w-full justify-end gap-2 mt-2"):
            ui.button(_("Use {model} anyway").format(model=wanted), color=None,
                      on_click=lambda: dlg.submit("switch")).props("flat no-caps").classes("mw-switch")
            if stay:
                ui.button(_("Use {model}").format(model=stay), on_click=lambda: dlg.submit("stay")).props(
                    "unelevated no-caps color=primary").classes("mw-stay")
            else:
                ui.button(_("Cancel"), on_click=lambda: dlg.submit(None)).props(
                    "unelevated no-caps color=primary")
    try:
        return await dlg
    finally:
        dlg.delete()
