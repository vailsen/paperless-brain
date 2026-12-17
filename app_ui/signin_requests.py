"""The prompt on a signed-in device when another device asks to sign in
(`services/auth_approvals.py`).

Every page (`layout.page_layout`) watches for requests while this browser's
session is *trusted* (a remembered sign-in). A request shows the device, IP and
time, and three numbers; only the one the new device shows approves it. Each
request is offered once per page.

The dialog is a child of the page (`ui.context.client.content`), so no redraw
of a page part can take it along.
"""

from __future__ import annotations

from datetime import datetime

from nicegui import ui

from i18n import get_translator
from services import auth_approvals, session_auth
from services.device_names import describe

POLL_S = 3.0


def watch(username: str) -> None:
    _user, sid, rec = session_auth.current()
    if not rec or not rec.get("trusted") or rec.get("needs_token") or _user != username:
        return
    _ = get_translator()
    shown: set[str] = set()
    host = ui.context.client.content

    def _check() -> None:
        for req in auth_approvals.pending_for(username):
            if req.id in shown:
                continue
            shown.add(req.id)
            with host:
                _dialog(_, username, sid, req)

    ui.timer(POLL_S, _check)


def _dialog(_, username: str, sid: str, req) -> None:
    when = datetime.fromtimestamp(req.created).strftime("%H:%M")
    with ui.dialog().props("persistent") as dlg, ui.card().classes("p-5 gap-3").style(
            "width:22rem;max-width:calc(100vw - 32px)"):
        with ui.row().classes("items-center gap-2 no-wrap"):
            ui.icon("devices", size="sm").style("color:var(--c-warn)")
            ui.label(_("Sign-in request")).classes("text-base font-semibold").style("color:var(--c-text)")
        ui.label(_("{device} wants to sign in as you.").format(device=describe(req.user_agent))).classes(
            "text-sm").style("color:var(--c-text)")
        ui.label(_("IP {ip} · {time}").format(ip=req.ip or "?", time=when)).classes("text-xs").style(
            "color:var(--c-text-muted)")
        ui.label(_("If it is you, pick the number the other device shows. If not, decline.")).classes(
            "text-xs").style("color:var(--c-text-muted)")

        def _answer(picked: int | None) -> None:
            status = auth_approvals.answer(req.id, username, sid, picked)
            dlg.close()
            if status == "approved":
                ui.notify(_("The other device is signed in."), type="positive")
            elif status == "denied":
                ui.notify(_("Declined. Nobody was signed in."), type="info")
            elif status == "expired":
                ui.notify(_("The request had expired."), type="warning")

        with ui.row().classes("w-full justify-center gap-3"):
            for n in req.choices:
                ui.button(f"{n:02d}", on_click=lambda _e, n=n: _answer(n)).props(
                    "outline no-caps size=lg")
        ui.button(_("That's not me"), icon="block", on_click=lambda: _answer(None)).props(
            "flat no-caps").classes("w-full")

    # The request expires on its own; close a dialog nobody answered.
    ui.timer(auth_approvals.TTL, lambda: dlg.close(), once=True)
    dlg.open()
