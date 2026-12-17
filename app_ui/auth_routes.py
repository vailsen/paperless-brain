"""The passkey ceremonies' JSON routes (`services/auth_passkeys.py`).

The browser calls `navigator.credentials.create/get` between an "options" and
a "verify" request. Same-origin only (the Origin check, as for push), JSON
bodies only. Signing in binds this browser to the new session right here — the
routes run in NiceGUI's request context, so `app.storage.user` is the
browser's own storage.
"""

from __future__ import annotations

import logging
from urllib.parse import urlparse

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from nicegui import app as ng_app

from services import auth_flow, auth_passkeys, session_auth
from services.auth_passkeys import PasskeyError

log = logging.getLogger("auth")

LOGIN_OPTIONS = "/api/auth/passkey/login/options"
LOGIN_VERIFY = "/api/auth/passkey/login/verify"
REGISTER_OPTIONS = "/api/auth/passkey/register/options"
REGISTER_VERIFY = "/api/auth/passkey/register/verify"
REMEMBER_KEY = "pb_login_remember"


def _same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return True  # some browsers omit it on same-origin POSTs; JSON still preflights
    return urlparse(origin).netloc == request.headers.get("host", "")


def _rp(request: Request) -> tuple[str, list[str]]:
    return auth_passkeys.relying_party(request.url.scheme, request.headers.get("host", ""))


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


async def _body(request: Request) -> dict | None:
    if not _same_origin(request) or "application/json" not in request.headers.get("content-type", ""):
        return None
    try:
        data = await request.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _json(text: str) -> Response:
    return Response(text, media_type="application/json", headers={"Cache-Control": "no-store"})


def _err(code: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"ok": False, "error": code}, status_code=status,
                        headers={"Cache-Control": "no-store"})


@ng_app.post(LOGIN_OPTIONS)
async def passkey_login_options(request: Request) -> Response:
    if await _body(request) is None:
        return _err("bad_request")
    rp_id, _origins = _rp(request)
    if not rp_id:
        return _err("bad_request")
    return _json(auth_passkeys.authentication_options(ng_app.storage.user, rp_id))


@ng_app.post(LOGIN_VERIFY)
async def passkey_login_verify(request: Request) -> JSONResponse:
    data = await _body(request)
    if data is None or not isinstance(data.get("credential"), dict):
        return _err("bad_request")
    rp_id, origins = _rp(request)
    try:
        username, cred_id = auth_passkeys.verify_authentication(
            ng_app.storage.user, data["credential"], rp_id, origins)
    except PasskeyError as exc:
        log.info("passkey sign-in refused: %s", exc)
        return _err(exc.code, 401)
    res = await auth_flow.finish(
        # The login page's "Stay signed in" box, kept in this browser's storage.
        username, method="passkey", remember=bool(ng_app.storage.user.get(REMEMBER_KEY, False)),
        user_agent=request.headers.get("user-agent", ""), ip=client_ip(request), passkey_id=cred_id,
    )
    session_auth.sign_in(username, res.sid)
    return JSONResponse({"ok": True, "needs_token": res.needs_token},
                        headers={"Cache-Control": "no-store"})


@ng_app.post(REGISTER_OPTIONS)
async def passkey_register_options(request: Request) -> Response:
    if await _body(request) is None:
        return _err("bad_request")
    if session_auth.state() != "ok":
        return _err("not_signed_in", 401)
    user, _sid, _rec = session_auth.current()
    rp_id, _origins = _rp(request)
    try:
        return _json(auth_passkeys.registration_options(ng_app.storage.user, user, rp_id))
    except PasskeyError as exc:
        return _err(exc.code)


@ng_app.post(REGISTER_VERIFY)
async def passkey_register_verify(request: Request) -> JSONResponse:
    data = await _body(request)
    if data is None or not isinstance(data.get("credential"), dict):
        return _err("bad_request")
    if session_auth.state() != "ok":
        return _err("not_signed_in", 401)
    user, _sid, _rec = session_auth.current()
    rp_id, origins = _rp(request)
    from services.device_names import describe

    name = str(data.get("name") or "").strip() or describe(request.headers.get("user-agent", ""))
    try:
        entry = auth_passkeys.verify_registration(
            ng_app.storage.user, user, data["credential"], rp_id, origins, name)
    except PasskeyError as exc:
        log.info("passkey registration refused for %s: %s", user, exc)
        return _err(exc.code)
    log.info("%s added a passkey (%s)", user, entry["name"])
    return JSONResponse({"ok": True, "name": entry["name"]}, headers={"Cache-Control": "no-store"})
