# services/session_auth.py
"""The signed-in session, and sealing small secrets at rest.

The browser's NiceGUI storage (``app.storage.user``, plaintext JSON under
``.nicegui/``) holds a session id and the username; the session record and the
user's Paperless token live in `services.auth_store` (token sealed, session id
only as a hash). Before the passwordless sign-in the browser storage held the
sealed token itself; such a browser is converted on its first request
(`_migrate_legacy`), so the update signs nobody out.

All access to the session token goes through get_session_token() — never read
the browser storage directly. Sign-in goes through `sign_in()` with a session
from `auth_store.new_session()`.

`seal` / `open_sealed` (AES-256-GCM, key from STORAGE_SECRET) also seal other
small secrets at rest (the embedding registry's remote keys). Threat model
honesty: STORAGE_SECRET lives in .env on the same host, so this does not defend
against an attacker with full filesystem access — only against partial leaks
(a copied or backed-up directory alone is useless) and casual reads.
"""

from __future__ import annotations

import asyncio
import base64
import os
from datetime import timedelta

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from nicegui import app as ng_app

from config.settings import settings
from services import auth_store

_TOKEN_KEY_INFO = b"papersage:session-token:v1"
_STORE_KEY = "paperless_token_enc"
_LEGACY_KEY = "paperless_token"

_key_cache: bytes | None = None


def _key() -> bytes:
    global _key_cache
    if _key_cache is None:
        _key_cache = HKDF(
            algorithm=hashes.SHA256(), length=32, salt=None, info=_TOKEN_KEY_INFO
        ).derive(settings.storage_secret.encode())
    return _key_cache


def seal(plaintext: str) -> str:
    """Encrypt a string for at-rest storage. Returns urlsafe base64."""
    nonce = os.urandom(12)
    ct = AESGCM(_key()).encrypt(nonce, plaintext.encode("utf-8"), _TOKEN_KEY_INFO)
    return base64.urlsafe_b64encode(nonce + ct).decode("ascii")


def open_sealed(sealed: str) -> str:
    """Decrypt a seal()ed string. Raises ValueError on tampering/key change."""
    try:
        blob = base64.urlsafe_b64decode(sealed.encode("ascii"))
        nonce, ct = blob[:12], blob[12:]
        return AESGCM(_key()).decrypt(nonce, ct, _TOKEN_KEY_INFO).decode("utf-8")
    except (InvalidTag, ValueError, TypeError) as exc:
        raise ValueError("sealed token invalid or STORAGE_SECRET changed") from exc


# ── Sessions (require browser/request context) ───────────────────────────────
#
# Since the passwordless sign-in (docs/passwordless-login-plan.md) the browser
# storage holds a session id and the username; the token lives once per user in
# `services.auth_store`. `get_session_token()` keeps its signature: every caller
# — pages, API routes, chat tools — is unchanged.

_SID_KEY = "pb_session"
_USER_KEY = "paperless_user"

#: How often the stored token is asked again whether Paperless still accepts it.
_RECHECK = timedelta(minutes=15)
_checking: set[str] = set()
_check_tasks: set[asyncio.Task] = set()


def _browser():
    return ng_app.storage.user


def _drop(store) -> None:
    """This browser's session is over (expired, signed out elsewhere, unknown)."""
    for key in (_SID_KEY, _STORE_KEY, _LEGACY_KEY, _USER_KEY):
        store.pop(key, None)


def sign_in(username: str, sid: str) -> None:
    """Bind this browser to session `sid` of `username` (from `auth_store.new_session`)."""
    store = _browser()
    store[_SID_KEY] = sid
    store[_USER_KEY] = username
    store.pop(_STORE_KEY, None)
    store.pop(_LEGACY_KEY, None)


def current() -> tuple[str, str, dict | None]:
    """(username, session id, session record or None) of this browser."""
    try:
        store = _browser()
    except Exception:  # noqa: BLE001 — no request context
        return "", "", None
    user = str(store.get(_USER_KEY) or "")
    sid = str(store.get(_SID_KEY) or "")
    if not (user and sid):
        return user, sid, None
    return user, sid, auth_store.session(user, sid)


def state() -> str:
    """"none" (signed out), "ok", or "needs_token" — signed in, but Paperless no
    longer accepts the stored token (it was regenerated): only pasting the new
    one helps. The login page reads this."""
    user, _sid, rec = current()
    if rec is None:
        return "none"
    if rec.get("needs_token") or not auth_store.token_of(user):
        return "needs_token"
    return "ok"


def _migrate_legacy(store) -> str:
    """A browser still signed in from the password era holds the sealed token
    itself. Turn it into a session record once — nobody is signed out by the
    update. A token that differs from the user's stored one is dropped (signed
    out): it is the old one, or someone else's."""
    sealed = store.get(_STORE_KEY, "")
    legacy = store.get(_LEGACY_KEY, "")
    user = str(store.get(_USER_KEY) or "")
    token = ""
    if sealed:
        try:
            token = open_sealed(sealed)
        except ValueError:
            token = ""
    elif legacy:
        token = legacy
    if not (token and user):
        _drop(store)
        return ""
    rec = auth_store.load(user)
    if rec and auth_store.token_of(user) != token:
        _drop(store)
        return ""
    if not rec:
        auth_store.store_token(user, token)
    sid = auth_store.new_session(user, remember=True, method="password")
    sign_in(user, sid)
    return token


def get_session_token() -> str:
    """Return the session's Paperless token, or "" if not signed in.

    "" also for a session whose token Paperless rejected — every page then sends
    the user to /login, which asks for the new token."""
    store = _browser()
    sid = store.get(_SID_KEY, "")
    user = str(store.get(_USER_KEY) or "")
    if not sid:
        if store.get(_STORE_KEY) or store.get(_LEGACY_KEY):
            return _migrate_legacy(store)
        return ""
    rec = auth_store.session(user, sid) if user else None
    if rec is None:
        _drop(store)
        return ""
    if rec.get("needs_token"):
        return ""
    token = auth_store.token_of(user)
    if not token:
        return ""
    auth_store.touch(user, sid)
    _maybe_recheck(user, token)
    return token


def _maybe_recheck(user: str, token: str) -> None:
    """Ask Paperless now and then whether the token still works — a token
    regenerated in Paperless must end every session, not only new sign-ins."""
    rec = auth_store.load(user) or {}
    checked = auth_store.parse(rec.get("token_checked"))
    if checked and auth_store.now() - checked < _RECHECK:
        return
    if user in _checking:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _checking.add(user)
    task = loop.create_task(_recheck(user, token))
    _check_tasks.add(task)
    task.add_done_callback(_check_tasks.discard)


async def _recheck(user: str, token: str) -> None:
    from services.paperless import AUTH_INVALID, who_is

    try:
        name, reason = await asyncio.to_thread(who_is, settings.paperless_url, token)
        if name:
            auth_store.mark_token_checked(user, True)
        elif reason == AUTH_INVALID:
            auth_store.mark_token_checked(user, False)
    except Exception:  # noqa: BLE001 — a check never breaks a request
        pass
    finally:
        _checking.discard(user)


def clear_session() -> None:
    """Sign out this browser: its session record ends too."""
    store = _browser()
    user = str(store.get(_USER_KEY) or "")
    sid = str(store.get(_SID_KEY) or "")
    if user and sid:
        auth_store.end_session(user, auth_store.hash_secret(sid))
    for key in (_SID_KEY, _STORE_KEY, _LEGACY_KEY, _USER_KEY):
        store.pop(key, None)
