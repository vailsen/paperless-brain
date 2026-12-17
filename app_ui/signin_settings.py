"""Settings > Sign-in: passkeys, the email address for codes, sessions, and the
review after a token change (docs/passwordless-login-plan.md).

Saving follows the settings' rule: removing or signing out acts at once (with a
confirmation where it cannot be undone); the email address is a small flow of
its own (send code → enter code).
"""

from __future__ import annotations

from nicegui import ui

from app_ui.passkey_js import PASSKEY_JS
from i18n import get_translator
from services import auth_codes, auth_store, session_auth
from services.auth_settings import email_codes_available
from services.device_names import describe

_CSS = """
<style>
.pb-pk-only{display:none!important}
body.pb-pk-yes .pb-pk-only{display:flex!important}
body.pb-pk-yes .pb-pk-none{display:none!important}
.pb-signin-row{display:flex;align-items:center;gap:10px;width:100%;padding:8px 0;
  border-bottom:1px solid var(--c-border);min-width:0}
.pb-signin-row:last-child{border-bottom:0}
.pb-signin-row .main{flex:1;min-width:0}
.pb-signin-row .t{font-size:.875rem;color:var(--c-text);overflow-wrap:anywhere}
.pb-signin-row .s{font-size:.75rem;color:var(--c-text-muted);overflow-wrap:anywhere}
</style>
<script>
document.addEventListener('DOMContentLoaded',function(){
  if (window.__pbPasskey && window.__pbPasskey.supported()) document.body.classList.add('pb-pk-yes');
});
</script>
"""


def _date(value: str) -> str:
    t = auth_store.parse(value)
    return t.astimezone().strftime("%Y-%m-%d %H:%M") if t else "—"


def _ip_of_page() -> str:
    try:
        req = ui.context.client.request
        return req.client.host if req.client else ""
    except Exception:  # noqa: BLE001
        return ""


def _hint(text: str) -> None:
    ui.label(text).classes("text-xs mt-2").style("color:var(--c-text-muted)")


def _confirm(_, title: str, text: str, action) -> None:
    with ui.context.client.content, ui.dialog() as dlg, ui.card().classes("p-5 gap-3").style(
            "width:22rem;max-width:calc(100vw - 32px)"):
        ui.label(title).classes("text-base font-semibold").style("color:var(--c-text)")
        ui.label(text).classes("text-sm").style("color:var(--c-text-2)")
        with ui.row().classes("w-full justify-end gap-2"):
            ui.button(_("Cancel"), on_click=dlg.close).props("flat no-caps")

            def _go() -> None:
                dlg.close()
                action()

            ui.button(_("Remove"), on_click=_go).props("no-caps color=negative")
    dlg.open()


def passkeys_section(username: str) -> None:
    _ = get_translator()
    ui.add_head_html(PASSKEY_JS + _CSS)

    @ui.refreshable
    def body() -> None:
        _user, _sid, rec = session_auth.current()
        this_pk = (rec or {}).get("passkey_id", "")
        keys = auth_store.passkeys(username)
        if not keys:
            _hint(_("No passkey yet."))
        with ui.column().classes("w-full gap-0"):
            for p in keys:
                with ui.element("div").classes("pb-signin-row"):
                    ui.icon("key", size="sm").style("color:var(--c-text-muted)")
                    with ui.column().classes("main gap-0"):
                        name = p.get("name", "")
                        if p.get("id") == this_pk:
                            name = _("{name} (signed in with it)").format(name=name)
                        ui.label(name).classes("t")
                        ui.label(_("Added {added} · last used {used}").format(
                            added=_date(p.get("created", "")),
                            used=_date(p.get("last_used", "")) if p.get("last_used") else _("never"),
                        )).classes("s")
                    ui.button(icon="edit", on_click=lambda _e, p=p: _rename(p)).props(
                        "flat round dense size=sm").classes("card-action-btn").tooltip(_("Rename"))
                    ui.button(icon="delete", on_click=lambda _e, p=p: _confirm(
                        _, _("Remove this passkey?"),
                        _("“{name}” can then no longer sign you in. The copy in your password manager "
                          "stays there — delete it there too.").format(name=p.get("name", "")),
                        lambda: (auth_store.remove_passkey(username, p["id"]), body.refresh()),
                    )).props("flat round dense size=sm").classes("card-action-btn").tooltip(_("Remove"))

    def _rename(p: dict) -> None:
        with ui.context.client.content, ui.dialog() as dlg, ui.card().classes("p-5 gap-3").style(
                "width:22rem;max-width:calc(100vw - 32px)"):
            ui.label(_("Rename passkey")).classes("text-base font-semibold").style("color:var(--c-text)")
            name_in = ui.input(_("Name"), value=p.get("name", "")).props("outlined dense").classes("w-full")

            def _save() -> None:
                auth_store.rename_passkey(username, p["id"], name_in.value or "")
                dlg.close()
                body.refresh()

            with ui.row().classes("w-full justify-end gap-2"):
                ui.button(_("Cancel"), on_click=dlg.close).props("flat no-caps")
                ui.button(_("Save"), on_click=_save).props("no-caps color=primary")
        dlg.open()

    body()

    async def _added(e) -> None:
        r = e.args if isinstance(e.args, dict) else {}
        if r.get("ok"):
            ui.notify(_("Passkey added."), type="positive")
            body.refresh()
            return
        if r.get("error") == "cancelled":
            return
        ui.notify({"exists": _("This device already has a passkey for you.")}.get(
            r.get("error", ""), _("Creating the passkey did not work. Try again.")), type="warning")

    with ui.row().classes("w-full items-center gap-2 mt-3 pb-pk-only"):
        name_in = ui.input(_("Name (optional)"), placeholder=_("e.g. Laptop, KeePass")).props(
            "outlined dense").classes("flex-1")
        ui.button(_("Add a passkey"), icon="add").props("no-caps color=primary").on(
            "click", _added,
            js_handler=f"() => window.__pbPasskey.register(document.getElementById('{name_in.html_id}')"
                       "?.querySelector('input')?.value || '').then(r => emit(r))")
    with ui.column().classes("w-full gap-0 pb-pk-none"):
        _hint(_("Passkeys need HTTPS and a host name (or localhost). On this address the browser does "
                "not offer them."))
    ui.run_javascript("window.__pbPasskey && window.__pbPasskey.supported() && "
                      "window.__pbPasskey.prepare('register')")
    from app_ui.pages.login import PASSKEY_OFFER_PREF
    from services.user_prefs import get_pref, set_pref

    def _offer(e) -> None:
        set_pref(PASSKEY_OFFER_PREF, bool(e.value))
        ui.notify(_("Saved."), type="positive")

    ui.switch(_("Offer a passkey after signing in another way"),
              value=bool(get_pref(PASSKEY_OFFER_PREF, True)), on_change=_offer).classes("mt-2")
    _hint(_("Asked only on a device that stays signed in. Off: sign in with a code or another "
            "device without being asked; add a passkey here whenever you like."))
    _hint(_("A passkey signs you in with your fingerprint, face or device PIN. It is stored by your "
            "browser or password manager (Google, iCloud, Windows Hello, KeePass …) and synced "
            "where that one syncs. On a device that is not yours, sign in with a code instead."))


def email_section(username: str) -> None:
    _ = get_translator()
    if not email_codes_available():
        _hint(_("The server has no mailbox set up (SMTP_* in .env), so sign-in codes by email are "
                "not available."))
        return
    st = {"sent": False}

    @ui.refreshable
    def body() -> None:
        address = auth_store.email(username)
        if address and not st["sent"] and not st.get("change"):
            with ui.element("div").classes("pb-signin-row"):
                ui.icon("mail", size="sm").style("color:var(--c-text-muted)")
                with ui.column().classes("main gap-0"):
                    ui.label(address).classes("t")
                    ui.label(_("Sign-in codes go to this address.")).classes("s")
                ui.button(icon="delete", on_click=lambda: _confirm(
                    _, _("Remove this address?"), _("Codes can then no longer be sent to it."),
                    lambda: (auth_store.remove_email(username), body.refresh()),
                )).props("flat round dense size=sm").classes("card-action-btn").tooltip(_("Remove"))
            ui.button(_("Use another address"), on_click=lambda: (st.update(sent=False, change=True),
                                                                   body.refresh())).props(
                "flat dense no-caps size=sm")
            return
        if not st["sent"]:
            addr_in = ui.input(_("Email address")).props("outlined dense type=email autocomplete=email").classes(
                "w-full")

            async def _send() -> None:
                ok = await auth_codes.start_confirm(username, addr_in.value or "", ip=_ip_of_page())
                if not ok:
                    ui.notify(_("Could not send a code to this address. Check it, or try again later."),
                              type="warning")
                    return
                st["sent"] = True
                body.refresh()

            ui.button(_("Send confirmation code"), icon="send", on_click=_send).props(
                "no-caps color=primary").classes("mt-2")
            return
        _hint(_("A code is on its way. Enter it here within 5 minutes."))
        code_in = ui.input(_("Code")).props("outlined dense inputmode=numeric maxlength=6").classes("w-full")

        def _verify() -> None:
            address = auth_codes.finish_confirm(username, code_in.value or "")
            if not address:
                ui.notify(_("That code is not right or has expired."), type="warning")
                code_in.set_value("")
                return
            st.update(sent=False, change=False)
            ui.notify(_("Confirmed. Sign-in codes go to {address}.").format(address=address), type="positive")
            body.refresh()

        with ui.row().classes("gap-2 mt-2"):
            ui.button(_("Confirm"), on_click=_verify).props("no-caps color=primary")
            ui.button(_("Cancel"), on_click=lambda: (st.update(sent=False, change=False), body.refresh())).props(
                "flat no-caps")

    body()
    _hint(_("On a device without your passkey you can then sign in with a code sent here. Whoever "
            "reads this mailbox can sign in as you — use an address only you can read."))


def sessions_section(username: str) -> None:
    _ = get_translator()

    @ui.refreshable
    def body() -> None:
        _user, sid, _rec = session_auth.current()
        mine = auth_store.hash_secret(sid) if sid else ""
        rows = sorted(auth_store.live_sessions(username), key=lambda s: s.get("last_seen", ""), reverse=True)
        method_names = {
            "passkey": _("passkey"), "email": _("email code"), "device": _("another device"),
            "token": _("API token"), "password": _("password"),
        }
        with ui.column().classes("w-full gap-0"):
            for s in rows:
                with ui.element("div").classes("pb-signin-row"):
                    ui.icon("smartphone" if any(k in s.get("user_agent", "") for k in ("Android", "iPhone"))
                            else "computer", size="sm").style("color:var(--c-text-muted)")
                    with ui.column().classes("main gap-0"):
                        title = describe(s.get("user_agent", ""))
                        if s.get("id_hash") == mine:
                            title = _("{device} — this device").format(device=title)
                        ui.label(title).classes("t")
                        kind = _("stays signed in") if s.get("kind") == "remember" else _("ends after 12 hours")
                        ui.label(_("Signed in {when} with {method} · {kind} · last seen {seen} · IP {ip}").format(
                            when=_date(s.get("created", "")), method=method_names.get(s.get("method", ""), "?"),
                            kind=kind, seen=_date(s.get("last_seen", "")), ip=s.get("ip") or "?",
                        )).classes("s")
                    if s.get("id_hash") != mine:
                        ui.button(icon="logout", on_click=lambda _e, h=s["id_hash"]: (
                            auth_store.end_session(username, h), body.refresh())).props(
                            "flat round dense size=sm").classes("card-action-btn").tooltip(_("Sign out"))
        if len(rows) > 1:
            def _all() -> None:
                n = auth_store.end_other_sessions(username, sid)
                ui.notify(_("Signed out on {n} other devices.").format(n=n), type="positive")  # TODO i18n-plural
                body.refresh()

            ui.button(_("Sign out everywhere else"), icon="logout", on_click=_all).props(
                "flat no-caps").classes("mt-2")

    body()
    _u, _s, rec = session_auth.current()
    if rec and rec.get("trusted"):
        _hint(_("This device stays signed in, so it can approve a sign-in from another device "
                "(“Approve on another device” on the login page)."))
    else:
        _hint(_("This device signed in for a short time only; it cannot approve other devices."))


def review_section(username: str) -> bool:
    """The review after a token change; False when there is nothing to review."""
    _ = get_translator()
    pend = auth_store.pending(username)
    if not (pend["passkeys"] or pend["email"]):
        return False
    _hint(_("Your Paperless token changed. These were set up with the old one and sign nobody in "
            "until you keep them. A token is usually replaced because it leaked — keep only what "
            "you recognise."))
    keep: dict[str, bool] = {}
    for p in pend["passkeys"]:
        ui.checkbox(_("Passkey “{name}”, added {date}").format(
            name=p.get("name", ""), date=(p.get("created") or "")[:10]), value=False,
            on_change=lambda e, pid=p["id"]: keep.__setitem__(pid, bool(e.value))).props("dense")
    keep_email = {"v": False}
    if pend["email"]:
        ui.checkbox(_("Sign-in codes to {address}").format(address=pend["email"]), value=False,
                    on_change=lambda e: keep_email.__setitem__("v", bool(e.value))).props("dense")

    def _apply() -> None:
        auth_store.keep_pending(username, passkey_ids=[k for k, v in keep.items() if v],
                                keep_email=keep_email["v"])
        ui.navigate.reload()

    ui.button(_("Keep the ticked ones, remove the rest"), on_click=_apply).props(
        "no-caps color=primary").classes("mt-2")
    return True
