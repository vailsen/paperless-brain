"""Per-user preferences — the same on every device the user signs in from.

These used to live in ``app.storage.user``, which NiceGUI keys by a browser
cookie, not by the Paperless login. So every browser had its own copy: a switch
set on the desktop was off on the phone, a browser that stayed away for the
cookie's 14 days started over empty, and the one setting that changes data —
writing AI text back into Paperless — depended on which device started the sync.

They now live in ``app.storage.general`` (NiceGUI's own server-wide store, the
same ``.nicegui`` volume — no new persistence layer) under the Paperless
username. ``app.storage.user`` keeps what genuinely belongs to one browser: the
login and the conversation open in that tab.

Read and written inside a page or request context — the username comes from
the session. Signed out (the login page) there is no user to key by, so the
browser storage is used as before.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any

from nicegui import app

_ROOT = "user_prefs"

# Every key that moved here. A value still sitting in a browser's storage under
# one of these names is adopted the first time that user reads it, so nobody
# loses a setting in the switch; after that the browser copy is dropped, so
# there is only ever one owner.
KEYS = frozenset({
    "language",
    "theme",
    "push_text_to_paperless",
    "voice_memos_enabled",
    "chat_mic_engine",
    "dictation_language",
    "chat_model_name",
    "pinned_doc_ids",
    "pinned_docs_cache",
    "hidden_actions",
    "rename_titles",
    "rename_title_template",
})


# The user a background task works for (a chat turn, a benchmark run). Such a
# task inherits the request of the click that started it, but NiceGUI drops a
# browser's storage once its last page is gone — a phone put away mid-run — and
# app.storage.user then raises. The bound user keeps the per-user preferences
# readable; the per-browser storage is simply skipped.
_bound_user: ContextVar[str] = ContextVar("pb_prefs_user", default="")


def bind_user(username: str) -> Token:
    """Key preferences by ``username`` in this task when no browser storage is
    left (``reset`` the returned token when done, or let the task end)."""
    return _bound_user.set(username or "")


def _browser() -> Any | None:
    """This browser's storage, or None (no request, or NiceGUI unloaded it)."""
    try:
        return app.storage.user
    except Exception:   # noqa: BLE001 — RuntimeError outside a request, AssertionError once pruned
        return None


def _username() -> str:
    browser = _browser()
    if browser is not None:
        try:
            name = str(browser.get("paperless_user") or "")
        except Exception:   # noqa: BLE001
            name = ""
        if name:
            return name
    return _bound_user.get()


def _prefs(username: str) -> dict:
    """The user's preference dict, created on first write."""
    root = app.storage.general.setdefault(_ROOT, {})
    return root.setdefault(username, {})


def _stored(username: str) -> dict:
    """The user's preferences for reading — never creates anything, so a
    page view does not write the server store."""
    return (app.storage.general.get(_ROOT) or {}).get(username) or {}


def pref_of(username: str, key: str, default: Any = None) -> Any:
    """`username`'s stored value for `key`, outside any session (a background
    task); never writes."""
    return _stored(username).get(key, default) if username else default


def set_pref_of(username: str, key: str, value: Any) -> None:
    """Store `key` for `username`, outside any session (a migration, a rename)."""
    if username:
        _prefs(username)[key] = value


def get_pref(key: str, default: Any = None) -> Any:
    """The signed-in user's value for `key`, else `default`."""
    username = _username()
    browser = _browser()
    if not username:
        return browser.get(key, default) if browser is not None else default
    prefs = _stored(username)
    if key in prefs:
        if browser is not None and key in browser:
            browser.pop(key, None)       # a stale per-browser copy — drop it
        return prefs[key]
    if browser is not None and key in browser:
        # First read since preferences became per user: keep what this browser
        # had. Another browser's older value then no longer wins anything.
        value = browser.pop(key)
        _prefs(username)[key] = value
        return value
    return default


def set_pref(key: str, value: Any) -> None:
    """Store `key` for the signed-in user (for this browser when signed out)."""
    username = _username()
    browser = _browser()
    if not username:
        if browser is not None:
            browser[key] = value
        return
    _prefs(username)[key] = value
    if browser is not None:
        browser.pop(key, None)
