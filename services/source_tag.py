"""The user's source tag: only documents carrying it are sources.

A per-user setting (Settings > Documents), meant for showing the app to others
while personal documents sit in the same archive. When set, the chat, the
Werkbank and the document browser see only documents with that tag — on top of
the user's own Paperless permissions and the active expert's scope.

It is laid over the expert scope as a `Scope.required_tags` entry
(`services/expert_scope.py`), so it is enforced where the scope is: in the
Paperless client every document tool goes through, never in the prompt. Out of
the pool looks exactly like "no such document".

Stored as ``{"id": …, "name": …}``: the id is what filters (a rename in
Paperless changes nothing), the name is only for showing it. A tag deleted in
Paperless leaves an empty pool — never the whole archive again.

The dashboard's deadlines follow it too. Not affected, by decision: findings
and dossiers (the proactive system) and a proactive deep dive (`suspended`).
"""

from __future__ import annotations

import contextvars

PREF = "source_tag"

#: Set for work that must not be narrowed — a proactive deep dive runs in the
#: Werkbank, but findings keep the whole archive.
suspended: contextvars.ContextVar[bool] = contextvars.ContextVar("source_tag_suspended", default=False)


def _parse(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    try:
        return {"id": int(value["id"]), "name": str(value.get("name") or "")}
    except (KeyError, TypeError, ValueError):
        return None


def current(username: str | None = None) -> dict | None:
    """``{"id", "name"}`` of the signed-in (or the given) user's source tag, else None."""
    from services import user_prefs

    if suspended.get():
        return None
    if username:
        return _parse(user_prefs._stored(username).get(PREF))
    return _parse(user_prefs.get_pref(PREF))


def tag_id(username: str | None = None) -> int | None:
    tag = current(username)
    return tag["id"] if tag else None


def set_tag(tag_id: int | None, name: str = "") -> None:
    """Store the signed-in user's source tag; None switches it off."""
    from services import user_prefs

    user_prefs.set_pref(PREF, {"id": int(tag_id), "name": name} if tag_id is not None else None)


def apply(scope, username: str | None = None):
    """``scope`` (an expert's, or None) narrowed to the user's source tag.

    None stays None when no tag is set, so an unchanged setup behaves exactly
    as before."""
    from services.expert_scope import Scope

    tid = tag_id(username)
    if tid is None:
        return scope
    return (scope or Scope()).requiring(tid)


def client(token: str, scope=None, username: str | None = None):
    """The user's scoped Paperless client with the source tag applied."""
    from config.settings import settings
    from services.expert_scope import scoped_client

    return scoped_client(settings.paperless_url, token, apply(scope, username))


def is_pooled(scope) -> bool:
    """Whether ``scope`` carries a source tag."""
    return bool(getattr(scope, "required_tags", None))


def session_client():
    """`services.clients.get_session_paperless`, with the source tag applied —
    for the pages the tag narrows (document browser, quick switcher)."""
    from services.clients import get_session_paperless
    from services.session_auth import get_session_token

    try:
        token = get_session_token()
    except RuntimeError:
        token = ""
    return client(token) if token else get_session_paperless()
