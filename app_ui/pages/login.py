# app_ui/pages/login.py
"""Sign-in without the Paperless password (docs/passwordless-login-plan.md).

Views, one at a time in one card:

- **start** — "Sign in with passkey" (no username), a username for "Email me a
  code" / "Approve on another device", and the API token (with its warning) and,
  when an admin allows it, the password as links.
- **token** — paste the API token; Paperless says whose it is ("You are …").
  First sign-up and the way back in after losing every other method.
- **code**, **approve**, **password** — the other methods.
- **needs_token** — signed in, but Paperless rejected the stored token (it was
  regenerated): paste the new one.
- **after** (`/login?step=after`, signed in) — what to do once: review what was
  set up under an older token, offer a passkey for this device, point a new
  user at the other ways to sign in. Skipped when there is nothing to show.

"Stay signed in on this device" (default on) decides a remembered session
(90 days without use) or a short one (12 hours) that cannot approve others.
"""

from nicegui import app as ng_app
from nicegui import ui

from app_ui.auth_routes import REMEMBER_KEY
from app_ui.brand import head_html, wordmark_html
from app_ui.passkey_js import PASSKEY_JS
from app_ui.theme import apply_theme
from config.settings import settings
from i18n import get_translator
from services import auth_approvals, auth_codes, auth_flow, auth_store, session_auth
from services.auth_settings import email_codes_available, password_enabled
from services.paperless import is_placeholder_url
from services.user_prefs import get_pref, set_pref

#: Per-user pref: offer a passkey after a sign-in by other means (default on).
PASSKEY_OFFER_PREF = "passkey_offer"

_LOGIN_LOGO_HTML = (
    '<div style="display:flex;justify-content:center;">' + wordmark_html(1.45, 36, bg="var(--c-bg)") + '</div>'
)

#: Set at sign-in for the "after" step: what storing the token did ("new" …).
_AFTER_KEY = "pb_login_after"

_CSS = """
<style>
html,body{background:var(--c-bg-deep);}
.pb-pk-only{display:none!important}
body.pb-pk-yes .pb-pk-only{display:flex!important}
body.pb-pk-yes .pb-pk-none{display:none!important}
.pb-login-link{color:var(--c-text-muted);font-size:.8rem;cursor:pointer;text-decoration:underline;
  text-underline-offset:2px;background:none;border:0;padding:0}
.pb-login-link:hover{color:var(--c-text)}
.pb-login-number{font-size:3rem;font-weight:700;letter-spacing:.1em;color:var(--c-text);text-align:center}
.pb-login-or{display:flex;align-items:center;gap:8px;color:var(--c-text-muted);font-size:.75rem;width:100%}
.pb-login-or::before,.pb-login-or::after{content:"";flex:1;border-top:1px solid var(--c-border)}
.pb-login-alt{min-height:40px}
</style>
<script>
document.addEventListener('DOMContentLoaded',function(){
  if (window.__pbPasskey && window.__pbPasskey.supported()) document.body.classList.add('pb-pk-yes');
});
</script>
"""


def _request_info() -> tuple[str, str]:
    """(User-Agent, client IP) of this page's request."""
    try:
        req = ui.context.client.request
        return req.headers.get("user-agent", ""), (req.client.host if req.client else "")
    except Exception:  # noqa: BLE001
        return "", ""


def _reason_text(_, reason: str) -> str:
    return {
        auth_flow.AUTH_NOT_CONFIGURED: _(
            "PaperlessBrain is not configured: set PAPERLESS_URL in .env "
            "to your Paperless-ngx address and restart."
        ),
        auth_flow.AUTH_UNREACHABLE: _(
            "Cannot reach Paperless-ngx at {url} — check the address, the "
            "network and whether Paperless is running."
        ).format(url=settings.paperless_url),
        auth_flow.AUTH_SERVER_ERROR: _(
            "Paperless-ngx answered with an error. Check its logs and that "
            "{url} is really a Paperless instance."
        ).format(url=settings.paperless_url),
        auth_flow.RATE_LIMITED: _("Too many attempts. Wait a few minutes and try again."),
        auth_flow.DISABLED: _("Signing in with the password is turned off."),
        auth_flow.WRONG_USER: _("This token belongs to another Paperless user."),
    }.get(reason, "")


def _head() -> None:
    ui.add_head_html(
        '<meta name="viewport" content="width=device-width, initial-scale=1.0, user-scalable=yes">'
        # Logged-out users land here first — Chrome evaluates installability on
        # the current page, so the manifest + SW must be present on login too.
        + head_html()
        + "<script>if('serviceWorker' in navigator){window.addEventListener('load',"
        "function(){navigator.serviceWorker.register('/sw.js').catch(function(){});});}</script>"
        + '<script>(function(){var m=document.querySelector(\'meta[name="viewport"]\');'
        'var c=\'width=device-width,initial-scale=1.0,user-scalable=yes\';'
        'if(m){m.content=c;}else{m=document.createElement(\'meta\');m.name=\'viewport\';'
        'm.content=c;document.head.appendChild(m);}})();</script>'
        + PASSKEY_JS
        + _CSS
    )


def _card():
    outer = ui.column().classes("absolute inset-0 items-center justify-center bg-gray-950 p-4")
    with outer:
        card = (
            ui.card()
            .classes("bg-gray-900 border border-gray-700 rounded-2xl p-8 gap-4")
            .style("box-shadow:0 8px 40px rgba(0,0,0,.6);width:22rem;max-width:100%")
        )
    with card:
        ui.html(_LOGIN_LOGO_HTML, sanitize=False).classes("w-full mb-1")
    return card


def _muted(text: str, classes: str = "") -> ui.label:
    return ui.label(text).classes(f"text-xs leading-snug w-full {classes}").style("color:var(--c-text-muted)")


def _error_label() -> ui.label:
    return ui.label("").classes("text-red-400 text-xs hidden leading-snug break-words w-full")


def _show_error(label: ui.label, text: str) -> None:
    label.set_text(text)
    label.classes(remove="hidden")


def _link(text: str, on_click) -> None:
    ui.button(text, on_click=on_click).props("flat dense no-caps size=sm").classes("pb-login-link")


@ui.page("/login")
async def login_page(step: str = "") -> None:
    _ = get_translator()
    apply_theme()
    _head()

    state = session_auth.state()
    if state == "ok":
        if step == "after":
            _after_view(_)
            return
        from app_ui.layout import take_login_target

        ui.navigate.to(take_login_target())
        return
    if state == "needs_token":
        _needs_token_view(_)
        return
    _sign_in_view(_)


# ── Signed out ───────────────────────────────────────────────────────────────


def _sign_in_view(_) -> None:
    card = _card()
    ua, ip = _request_info()
    st = {"view": "start", "user": "", "req": None, "token_user": "", "token": "", "purpose": ""}
    store = ng_app.storage.user

    def _go_after(username: str, sid: str, stored: str = "") -> None:
        session_auth.sign_in(username, sid)
        if stored:
            store[_AFTER_KEY] = stored
        ui.navigate.to("/login?step=after")

    def _remember() -> bool:
        # Off by default: a device stays signed in only when its user says so.
        return bool(store.get(REMEMBER_KEY, False))

    with card:
        if is_placeholder_url(settings.paperless_url):
            with ui.column().classes("w-full gap-1 rounded-lg p-3 bg-amber-950 border border-amber-700"):
                ui.label(_("Not configured yet")).classes("text-amber-300 text-sm font-semibold")
                ui.label(_(
                    "PAPERLESS_URL still points at the example address. Set it "
                    "and PAPERLESS_SUPERUSER_TOKEN in your .env, then restart "
                    "the container."
                )).classes("text-amber-200/80 text-xs leading-snug")
                ui.label(settings.paperless_url or "PAPERLESS_URL=").classes(
                    "text-amber-200/60 text-xs font-mono break-all")
        body = ui.column().classes("w-full gap-3")

    def _set(view: str) -> None:
        st["view"] = view
        render.refresh()

    @ui.refreshable
    def render() -> None:
        v = st["view"]
        if v == "start":
            _start()
        elif v == "user":
            _user()
        elif v == "token":
            _token()
        elif v == "code":
            _code()
        elif v == "approve":
            _approve()
        elif v == "password":
            _password()

    # ── start ────────────────────────────────────────────────────────────────
    def _remember_box() -> None:
        ui.checkbox(_("Stay signed in on this device"), value=_remember(),
                    on_change=lambda e: store.__setitem__(REMEMBER_KEY, bool(e.value))).props(
            "dense dark").classes("text-xs").tooltip(
            _("Leave it off on a device that is not yours: the sign-in then ends after 12 hours. "
              "Only a device that stays signed in can approve another device."))

    def _start() -> None:
        ui.label(_("Sign in")).classes("text-gray-300 text-sm text-center w-full")
        _remember_box()
        err = _error_label()

        async def _passkey_done(e) -> None:
            r = e.args if isinstance(e.args, dict) else {}
            if r.get("ok"):
                ui.navigate.to("/login?step=after")
                return
            code = r.get("error", "")
            # "cancelled" is also what the browser says when it holds no passkey for
            # this site; without a message the button would look dead.
            _show_error(err, {
                "cancelled": _("No passkey was used. If this device has none yet, sign in another "
                               "way and add one in Settings → Sign-in."),
                "unknown": _("This passkey is not known here. Sign in another way and add it again."),
                "pending": _("This passkey was set up with an older Paperless token. Sign in another "
                             "way and keep it in the review."),
                "unsupported": _("This browser cannot use passkeys here. Passkeys need HTTPS."),
                "insecure": _("Passkeys need HTTPS (or localhost)."),
            }.get(code, _("Signing in with the passkey did not work. Try again.")))

        with ui.column().classes("w-full gap-2 pb-pk-only"):
            ui.button(_("Sign in with passkey"), icon="key").props("dark no-caps").classes(
                "w-full bg-primary text-white").on(
                "click", _passkey_done,
                js_handler="() => window.__pbPasskey.signIn().then(r => emit(r))")
            with ui.element("div").classes("pb-login-or"):
                ui.label(_("or"))
        ui.run_javascript("window.__pbPasskey && window.__pbPasskey.supported() && window.__pbPasskey.prepare('login')")

        # One column of equal buttons; the username is asked for only after a choice.
        with ui.column().classes("w-full gap-2"):
            if email_codes_available():
                ui.button(_("Email me a code"), icon="mail",
                          on_click=lambda: (st.update(purpose="email"), _set("user"))).props(
                    "outline dark no-caps").classes("w-full pb-login-alt")
            ui.button(_("Approve on another device"), icon="devices",
                      on_click=lambda: (st.update(purpose="approve"), _set("user"))).props(
                "outline dark no-caps").classes("w-full pb-login-alt")

        # A new user has none of the above yet: their first sign-in is the token.
        with ui.column().classes("w-full items-center"):
            _link(_("First time here? Sign in with your Paperless API token"), lambda: _set("token"))

        # The password (when allowed), and the token as the way back in, only on
        # asking: not the obvious choice on a network that inspects HTTPS.
        more = ui.column().classes("w-full items-center gap-1 mt-1")
        with more:
            def _reveal() -> None:
                more.clear()
                with more:
                    _muted(_("Your Paperless API token always works. Avoid it on a network you do "
                             "not trust."), "text-center")
                    _link(_("Sign in with your API token"), lambda: _set("token"))
                    if password_enabled():
                        _link(_("Sign in with your password"), lambda: _set("password"))

            _link(_("Can't use any of these?"), _reveal)

    # ── username, for a code or an approval ──────────────────────────────────
    def _user() -> None:
        purpose = st.get("purpose", "email")
        ui.label(_("Email me a code") if purpose == "email" else _("Approve on another device")).classes(
            "text-gray-300 text-sm text-center w-full")
        user_in = ui.input(_("Paperless username"), value=st["user"]).props(
            "dark outlined dense autocomplete=username autofocus").classes("w-full")
        err = _error_label()

        async def _go() -> None:
            name = (user_in.value or "").strip()
            st["user"] = name
            if not name:
                _show_error(err, _("Enter your Paperless username."))
                return
            if purpose == "email":
                btn.props(add="loading")
                await auth_codes.request_code(name, ip=ip)
                _set("code")
                return
            req = auth_approvals.create(name, user_agent=ua, ip=ip, remember=_remember())
            if req is None:
                _show_error(err, _("Too many attempts. Wait a few minutes and try again."))
                return
            st["req"] = req.id
            _set("approve")

        btn = ui.button(_("Send code") if purpose == "email" else _("Continue"), on_click=_go).props(
            "dark no-caps").classes("w-full bg-primary text-white")
        user_in.on("keydown.enter", _go)
        _link(_("Back"), lambda: _set("start"))

    # ── token ────────────────────────────────────────────────────────────────
    def _token() -> None:
        ui.label(_("Sign in with your API token")).classes("text-gray-300 text-sm text-center w-full")
        if st["token_user"]:
            ui.label(_("You are {name}.").format(name=st["token_user"])).classes(
                "text-gray-100 text-base text-center w-full font-semibold")
            _muted(_("Continue to sign in as this Paperless user."))
            err = _error_label()

            async def _confirm() -> None:
                btn.props(add="loading")
                res = await auth_flow.with_token(st["token"], remember=_remember(), user_agent=ua, ip=ip,
                                                 expect_user=st["token_user"])
                btn.props(remove="loading")
                if res.ok:
                    st["token"] = ""
                    _go_after(res.username, res.sid, res.stored)
                    return
                _show_error(err, _reason_text(_, res.reason) or _("This token is not valid."))

            def _back() -> None:
                st.update(token_user="", token="")
                render.refresh()

            btn = ui.button(_("Continue"), on_click=_confirm).props("dark no-caps").classes(
                "w-full bg-primary text-white")
            _link(_("Back"), _back)
            return

        _muted(_("In Paperless-ngx: your name at the top right → My Profile → API Auth Token. "
                 "Copy it and paste it here."))
        with ui.row().classes("w-full gap-2 no-wrap items-start rounded-lg p-2").style(
                "background:var(--c-warn-bg)"):
            ui.icon("warning", size="xs").style("color:var(--c-warn)")
            ui.label(_("Avoid this on a network you do not trust (a company or hotel network): "
                       "whoever can read the connection could copy the token. Passkeys and "
                       "codes cannot be reused.")).classes("text-xs leading-snug").style("color:var(--c-text)")
        token_in = ui.input(_("API token"), password=True, password_toggle_button=True).props(
            "dark outlined dense autocomplete=off").classes("w-full")
        err = _error_label()

        async def _check() -> None:
            tok = (token_in.value or "").strip()
            if not tok:
                _show_error(err, _("Paste your API token first."))
                return
            btn.props(add="loading")
            name, reason = await auth_flow.check_token(tok, ip=ip)
            btn.props(remove="loading")
            if not name:
                _show_error(err, _reason_text(_, reason) or _("This token is not valid."))
                token_in.set_value("")
                return
            st.update(token_user=name, token=tok)
            render.refresh()

        btn = ui.button(_("Continue"), on_click=_check).props("dark no-caps").classes("w-full bg-primary text-white")
        token_in.on("keydown.enter", _check)
        _link(_("Back"), lambda: _set("start"))

    # ── code ─────────────────────────────────────────────────────────────────
    def _code() -> None:
        ui.label(_("Sign-in code")).classes("text-gray-300 text-sm text-center w-full")
        _muted(_("If {name} has a confirmed email address, a code is on its way. It works once, "
                 "for 5 minutes.").format(name=st["user"]))
        code_in = ui.input(_("Code")).props(
            "dark outlined dense inputmode=numeric autocomplete=one-time-code maxlength=6").classes("w-full")
        err = _error_label()

        async def _verify() -> None:
            name = auth_codes.verify_code(st["user"], code_in.value or "")
            if not name:
                code_in.set_value("")
                _show_error(err, _("That code is not right or has expired."))
                return
            res = await auth_flow.finish(name, method="email", remember=_remember(), user_agent=ua, ip=ip)
            _go_after(res.username, res.sid)

        ui.button(_("Sign in"), icon="login", on_click=_verify).props("dark no-caps").classes(
            "w-full bg-primary text-white")
        code_in.on("keydown.enter", _verify)
        _link(_("Back"), lambda: _set("start"))

    # ── approve on another device ────────────────────────────────────────────
    def _approve() -> None:
        req = auth_approvals.get(st["req"] or "")
        ui.label(_("Approve on another device")).classes("text-gray-300 text-sm text-center w-full")
        if req is None:
            _muted(_("The request has expired."))
            _link(_("Back"), lambda: _set("start"))
            return
        ui.label(f"{req.number:02d}").classes("pb-login-number w-full")
        _muted(_("Open PaperlessBrain on a device where you are signed in (and stayed signed in). "
                 "It asks whether this is you — pick {n} there.").format(n=f"{req.number:02d}"),
               "text-center")
        status = _muted(_("Waiting … (2 minutes)"), "text-center")

        async def _poll() -> None:
            r = auth_approvals.get(st["req"] or "")
            if r is None or r.expired:
                timer.deactivate()
                status.set_text(_("The request has expired. Start again."))
                return
            if r.status == "denied":
                timer.deactivate()
                status.set_text(_("The request was declined."))
                return
            done = auth_approvals.take_approved(r.id)
            if done:
                timer.deactivate()
                res = await auth_flow.finish(done.username, method="device", remember=done.remember,
                                             user_agent=ua, ip=ip)
                _go_after(res.username, res.sid)

        timer = ui.timer(2.0, _poll)
        _link(_("Back"), lambda: (timer.deactivate(), _set("start")))

    # ── password (admin switch) ──────────────────────────────────────────────
    def _password() -> None:
        ui.label(_("Paperless login")).classes("text-gray-300 text-sm text-center w-full")
        if not password_enabled():
            _muted(_("Signing in with the password is turned off."))
            _link(_("Back"), lambda: _set("start"))
            return
        user_in = ui.input(_("Username"), value=st["user"]).props(
            "dark outlined dense autocomplete=username").classes("w-full")
        pw_in = ui.input(_("Password"), password=True, password_toggle_button=True).props(
            "dark outlined dense autocomplete=current-password").classes("w-full")
        err = _error_label()

        async def _do() -> None:
            name = (user_in.value or "").strip()
            if not name or not pw_in.value:
                _show_error(err, _("Please enter username and password."))
                return
            btn.props(add="loading")
            res = await auth_flow.with_password(name, pw_in.value, remember=_remember(), user_agent=ua, ip=ip)
            btn.props(remove="loading")
            if res.ok:
                _go_after(res.username, res.sid, res.stored)
                return
            pw_in.set_value("")
            _show_error(err, _reason_text(_, res.reason) or _("Login failed. Please check your details."))

        btn = ui.button(_("Sign in"), icon="login", on_click=_do).props("dark no-caps").classes(
            "w-full bg-primary text-white")
        pw_in.on("keydown.enter", _do)
        user_in.on("keydown.enter", lambda: pw_in.run_method("focus"))
        _link(_("Back"), lambda: _set("start"))

    with body:
        render()


# ── Signed in, token rejected ────────────────────────────────────────────────


def _needs_token_view(_) -> None:
    card = _card()
    user, sid, _rec = session_auth.current()
    _ua, ip = _request_info()
    with card:
        ui.label(_("Your Paperless token changed")).classes("text-gray-100 text-base font-semibold w-full")
        _muted(_("Paperless no longer accepts the API token stored for {name} — it was probably "
                 "regenerated. Paste the new one (Paperless → My Profile → API Auth Token).").format(name=user))
        token_in = ui.input(_("New API token"), password=True, password_toggle_button=True).props(
            "dark outlined dense autocomplete=off").classes("w-full")
        err = _error_label()

        async def _save() -> None:
            btn.props(add="loading")
            res = await auth_flow.replace_token(user, sid, token_in.value or "", ip=ip)
            btn.props(remove="loading")
            if res.ok:
                ng_app.storage.user[_AFTER_KEY] = res.stored
                ui.navigate.to("/login?step=after")
                return
            token_in.set_value("")
            _show_error(err, _reason_text(_, res.reason) or _("This token is not valid."))

        btn = ui.button(_("Continue"), on_click=_save).props("dark no-caps").classes("w-full bg-primary text-white")
        token_in.on("keydown.enter", _save)

        def _out() -> None:
            session_auth.clear_session()
            ui.navigate.to("/login")

        _link(_("Sign out"), _out)


# ── After signing in ─────────────────────────────────────────────────────────


def _after_view(_) -> None:
    from app_ui.layout import take_login_target

    store = ng_app.storage.user
    user, _sid, rec = session_auth.current()
    stored = str(store.pop(_AFTER_KEY, "") or "")
    pend = auth_store.pending(user)
    has_pending = bool(pend["passkeys"] or pend["email"])
    # A passkey is offered after signing in another way only on a device that
    # stays signed in (a foreign one should not keep a key), and only while the
    # user has not said "Don't ask again" (Settings → Sign-in turns it back on).
    offer_passkey = (
        (rec or {}).get("method") != "passkey"
        and (rec or {}).get("kind") == "remember"
        and bool(get_pref(PASSKEY_OFFER_PREF, True))
    )
    if not (has_pending or offer_passkey or stored == "new"):
        ui.navigate.to(take_login_target())
        return

    card = _card()
    target = take_login_target()
    review_state = {"apply": None}

    def _continue() -> None:
        # Leaving without pressing the review button still settles it: what
        # is not ticked is removed, as the text says.
        if review_state["apply"]:
            review_state["apply"](navigate=False)
        ui.navigate.to(target)

    with card:
        if has_pending:
            ui.label(_("Your Paperless token changed")).classes("text-gray-100 text-base font-semibold w-full")
            _muted(_("These were set up with the old token. A token is usually replaced because "
                     "it leaked — keep only what you recognise. The rest is removed."))
            keep: dict[str, bool] = {}
            for p in pend["passkeys"]:
                label = _("Passkey “{name}”, added {date}").format(
                    name=p.get("name", ""), date=(p.get("created") or "")[:10])
                ui.checkbox(label, value=False,
                            on_change=lambda e, pid=p["id"]: keep.__setitem__(pid, bool(e.value))).props(
                    "dense dark").classes("text-sm")
            keep_email = {"v": False}
            if pend["email"]:
                ui.checkbox(_("Sign-in codes to {address}").format(address=pend["email"]), value=False,
                            on_change=lambda e: keep_email.__setitem__("v", bool(e.value))).props(
                    "dense dark").classes("text-sm")

            def _apply(navigate: bool = True) -> None:
                review_state["apply"] = None
                auth_store.keep_pending(user, passkey_ids=[k for k, v in keep.items() if v],
                                        keep_email=keep_email["v"])
                review.set_visibility(False)
                if navigate and not offer_passkey and stored != "new":
                    _continue()

            review_state["apply"] = _apply
            review = ui.button(_("Keep the ticked ones"), on_click=lambda: _apply()).props("dark no-caps").classes(
                "w-full bg-primary text-white")
            ui.separator().classes("my-1")

        if stored == "new":
            ui.label(_("Welcome, {name}").format(name=user)).classes("text-gray-100 text-base font-semibold w-full")
            _muted(_("Your API token is stored on this server, sealed. You will not need it again "
                     "unless you lose every other way to sign in."))

        if offer_passkey:
            with ui.column().classes("w-full gap-2 pb-pk-only"):
                ui.label(_("Create a passkey for this device?")).classes("text-gray-100 text-sm font-semibold w-full")
                _muted(_("Next time you sign in with your fingerprint, face or device PIN — nothing "
                         "anyone could copy and reuse. Skip it on a device that is not yours."))
                pk_err = _error_label()

                async def _pk_done(e) -> None:
                    r = e.args if isinstance(e.args, dict) else {}
                    if r.get("ok"):
                        ui.notify(_("Passkey added."), type="positive")
                        _continue()
                        return
                    if r.get("error") == "cancelled":
                        return
                    _show_error(pk_err, {
                        "exists": _("This device already has a passkey for you."),
                    }.get(r.get("error", ""), _("Creating the passkey did not work. Try again in "
                                                "Settings → Sign-in.")))

                ui.button(_("Create passkey"), icon="key").props("dark no-caps").classes(
                    "w-full bg-primary text-white").on(
                    "click", _pk_done, js_handler="() => window.__pbPasskey.register('').then(r => emit(r))")

                def _never() -> None:
                    set_pref(PASSKEY_OFFER_PREF, False)
                    ui.notify(_("Not asked again. Settings → Sign-in turns it back on."), type="info")
                    _continue()

                _link(_("Don't ask again"), _never)
            ui.run_javascript("window.__pbPasskey && window.__pbPasskey.supported() && "
                              "window.__pbPasskey.prepare('register')")
            with ui.column().classes("w-full gap-1 pb-pk-none"):
                _muted(_("Passkeys need HTTPS and a host name (or localhost). On this address the "
                         "browser does not offer them."))

        if stored == "new":
            ui.separator().classes("my-1")
            ui.label(_("More ways to sign in")).classes("text-gray-100 text-sm font-semibold w-full")
            if email_codes_available():
                _muted(_("• Email codes: add your address in Settings → Sign-in."))
            _muted(_("• Approve on another device: once you are signed in on a second device and "
                     "stayed signed in there, a new device can ask it."))
            _muted(_("• Your API token always works, but avoid typing it on networks you do not trust."))

        ui.button(_("Continue"), on_click=_continue).props("flat dark no-caps").classes("w-full")

    # Nothing to offer on plain http and nothing else to show: go on at once.
    if not has_pending and stored != "new":
        async def _skip_if_no_passkeys() -> None:
            ok = await ui.run_javascript(
                "!!(window.__pbPasskey && window.__pbPasskey.supported())", timeout=5)
            if ok is False:
                _continue()

        ui.timer(0.1, _skip_if_no_passkeys, once=True)
