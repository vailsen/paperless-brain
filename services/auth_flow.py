"""Sign-in steps shared by the login page and the passkey routes.

Every method ends in `finish()`: the user is known, the stored token is checked
with Paperless, a session record is made. The caller binds the browser to it
(`session_auth.sign_in`) — in a page handler or an API route alike.

Nothing here builds UI text: failures are reason codes the caller translates.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from config.settings import settings
from services import auth_store, rate_limit
from services.paperless import (
    AUTH_INVALID,
    AUTH_NOT_CONFIGURED,
    AUTH_SERVER_ERROR,
    AUTH_UNREACHABLE,
    authenticate,
    who_is,
)

log = logging.getLogger("auth")

#: Reason codes beyond the Paperless ones.
RATE_LIMITED = "rate_limited"
DISABLED = "disabled"
WRONG_USER = "wrong_user"

__all__ = [
    "AUTH_INVALID", "AUTH_NOT_CONFIGURED", "AUTH_SERVER_ERROR", "AUTH_UNREACHABLE",
    "RATE_LIMITED", "DISABLED", "WRONG_USER", "Result", "check_token", "with_token",
    "with_password", "finish", "replace_token",
]


@dataclass
class Result:
    ok: bool
    username: str = ""
    sid: str = ""
    reason: str = ""
    #: "new" | "same" | "changed" — what storing the token did.
    stored: str = ""
    #: The session is signed in but Paperless rejected the stored token.
    needs_token: bool = False


def _limit(kind: str, ip: str, user: str = "") -> bool:
    """Per-IP and (when known) per-user limits for an attempt of `kind`."""
    if not rate_limit.allow(f"{kind}:ip:{ip or '-'}", 20, 600):
        return False
    if user and not rate_limit.allow(f"{kind}:user:{user.casefold()}", 10, 600):
        return False
    return True


async def check_token(token: str, *, ip: str = "") -> tuple[str | None, str]:
    """Who the token belongs to: (canonical username, "") or (None, reason)."""
    if not _limit("token", ip):
        return None, RATE_LIMITED
    name, reason = await asyncio.to_thread(who_is, settings.paperless_url, token)
    if not name:
        return None, reason
    return auth_store.canonical(name), ""


def _grant_refresh(username: str, token: str) -> None:
    try:
        from services.background_access import refresh_on_login

        refresh_on_login(username, token)
    except Exception:  # noqa: BLE001
        log.warning("could not refresh the background grant of %s", username, exc_info=True)


def _new_session(username: str, *, remember: bool, method: str, user_agent: str, ip: str,
                 passkey_id: str = "", needs_token: bool = False) -> str:
    return auth_store.new_session(
        username, remember=remember, method=method, user_agent=user_agent, ip=ip,
        passkey_id=passkey_id, needs_token=needs_token,
    )


async def with_token(token: str, *, remember: bool, user_agent: str = "", ip: str = "",
                     expect_user: str = "") -> Result:
    """Sign up or sign in by pasting the API token. `expect_user`: the user the
    page already showed ("You are …"), so a token swapped in between is refused."""
    token = (token or "").strip()
    name, reason = await check_token(token, ip=ip)
    if not name:
        return Result(False, reason=reason)
    if expect_user and name.casefold() != expect_user.casefold():
        return Result(False, reason=WRONG_USER)
    stored = auth_store.store_token(name, token)
    sid = _new_session(name, remember=remember, method="token", user_agent=user_agent, ip=ip)
    _grant_refresh(name, token)
    log.info("%s signed in with the API token (%s)", name, stored)
    return Result(True, username=name, sid=sid, stored=stored)


async def with_password(username: str, password: str, *, remember: bool, user_agent: str = "",
                        ip: str = "") -> Result:
    """The old way, only while an admin allows it: the password buys the token."""
    from services.auth_settings import password_enabled

    if not password_enabled():
        return Result(False, reason=DISABLED)
    if not _limit("password", ip, username):
        return Result(False, reason=RATE_LIMITED)
    token, reason = await asyncio.to_thread(authenticate, settings.paperless_url, username, password)
    if not token:
        return Result(False, reason=reason)
    name, reason = await asyncio.to_thread(who_is, settings.paperless_url, token)
    # The typed name is what older installs keyed everything by; the token's
    # owner decides only when Paperless answers.
    name = auth_store.canonical(name or username)
    stored = auth_store.store_token(name, token)
    sid = _new_session(name, remember=remember, method="password", user_agent=user_agent, ip=ip)
    _grant_refresh(name, token)
    log.info("%s signed in with the password (%s)", name, stored)
    return Result(True, username=name, sid=sid, stored=stored)


async def finish(username: str, *, method: str, remember: bool, user_agent: str = "", ip: str = "",
                 passkey_id: str = "") -> Result:
    """The user proved who they are (passkey, email code, another device).
    Check the stored token with Paperless; a rejected one makes a session that
    can only paste the new token."""
    token = auth_store.token_of(username)
    needs_token = not token
    if token:
        name, reason = await asyncio.to_thread(who_is, settings.paperless_url, token)
        if not name and reason == AUTH_INVALID:
            auth_store.mark_token_checked(username, False)
            needs_token = True
        elif name:
            auth_store.mark_token_checked(username, True)
        # Paperless unreachable: sign in anyway; every page says so on its own.
    sid = _new_session(username, remember=remember, method=method, user_agent=user_agent, ip=ip,
                       passkey_id=passkey_id, needs_token=needs_token)
    if token and not needs_token:
        _grant_refresh(username, token)
    log.info("%s signed in with %s%s", username, method, " (token rejected)" if needs_token else "")
    return Result(True, username=username, sid=sid, needs_token=needs_token)


async def replace_token(username: str, sid: str, token: str, *, ip: str = "") -> Result:
    """A signed-in session pastes the user's new token (the old one was
    regenerated in Paperless). It must be the same user's."""
    token = (token or "").strip()
    name, reason = await check_token(token, ip=ip)
    if not name:
        return Result(False, reason=reason)
    if name.casefold() != username.casefold():
        return Result(False, reason=WRONG_USER)
    stored = auth_store.store_token(username, token, keep_sid=sid)
    _grant_refresh(username, token)
    log.info("%s pasted a new API token (%s)", username, stored)
    return Result(True, username=username, sid=sid, stored=stored)
