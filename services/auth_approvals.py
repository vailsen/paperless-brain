"""Signing in by approving on a device that is already signed in.

The new device asks for `username` and shows a two-digit number. Every
*trusted* session of that user (signed in with "Remember this device") is
offered the request — a dialog on any open page, a push message where push is
set up — with the browser, system, IP and time, and three numbers to pick from.
Only the number the new device shows approves it (number matching: a reflex
"yes" does nothing); a wrong pick denies the request.

Process-local and in memory: requests live `TTL` (2 min), a restart drops them,
and nothing about them is worth keeping. A request for an unknown user, or one
without a trusted session, is made the same way and simply never approved — the
page reveals nothing.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from dataclasses import dataclass, field

from services import auth_store, rate_limit

log = logging.getLogger("auth")

TTL = 120.0


@dataclass
class Request:
    id: str
    username: str          # canonical, or "" for nobody
    typed: str
    number: int
    choices: list[int]
    created: float
    user_agent: str = ""
    ip: str = ""
    remember: bool = True
    status: str = "pending"  # pending | approved | denied
    approved_by: str = ""
    seen_by: set[str] = field(default_factory=set)

    @property
    def expired(self) -> bool:
        return time.time() - self.created > TTL


_requests: dict[str, Request] = {}
_lock = threading.Lock()


def _prune() -> None:
    now = time.time()
    for rid in [r.id for r in _requests.values() if now - r.created > TTL * 3]:
        _requests.pop(rid, None)


def _choices(number: int) -> list[int]:
    out = {number}
    while len(out) < 3:
        out.add(10 + secrets.randbelow(90))
    picks = list(out)
    # Shuffled, so the right one is not always in the same place.
    for i in range(len(picks) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        picks[i], picks[j] = picks[j], picks[i]
    return picks


def trusted_sessions(username: str) -> list[dict]:
    return [s for s in auth_store.live_sessions(username) if s.get("trusted") and not s.get("needs_token")]


def create(username_typed: str, *, user_agent: str = "", ip: str = "", remember: bool = True) -> Request | None:
    """A new request, or None when rate-limited."""
    typed = (username_typed or "").strip()
    if not rate_limit.allow(f"approve:ip:{ip or '-'}", 10, 600):
        return None
    if not rate_limit.allow(f"approve:user:{typed.casefold()}", 5, 600):
        return None
    rec = auth_store.load(typed) if typed else None
    username = (rec or {}).get("username") or ""
    if username and not trusted_sessions(username):
        username = ""
    number = 10 + secrets.randbelow(90)
    req = Request(
        id=secrets.token_urlsafe(16), username=username, typed=typed, number=number,
        choices=_choices(number), created=time.time(), user_agent=user_agent[:300], ip=ip[:64],
        remember=remember,
    )
    with _lock:
        _prune()
        _requests[req.id] = req
    if username:
        _notify(req)
    return req


def get(request_id: str) -> Request | None:
    with _lock:
        return _requests.get(request_id)


def pending_for(username: str) -> list[Request]:
    """Open requests for `username`, newest first."""
    with _lock:
        out = [r for r in _requests.values()
               if r.username and r.username == username and r.status == "pending" and not r.expired]
    return sorted(out, key=lambda r: -r.created)


def answer(request_id: str, username: str, approver_sid: str, picked: int | None) -> str:
    """The trusted device's answer. `picked` None = "That's not me".
    Returns the request's new status ("approved", "denied", "expired", "gone")."""
    s = auth_store.session(username, approver_sid)
    with _lock:
        req = _requests.get(request_id)
        if not req or req.username != username:
            return "gone"
        if req.expired:
            return "expired"
        if req.status != "pending":
            return req.status
        if not s or not s.get("trusted") or s.get("needs_token"):
            return "gone"
        if picked is not None and picked == req.number:
            req.status = "approved"
            req.approved_by = s.get("id_hash", "")
        else:
            req.status = "denied"
    log.info("sign-in request for %s %s", username, req.status)
    return req.status


def take_approved(request_id: str) -> Request | None:
    """For the new device: the request once approved — removed, so it signs in
    exactly once."""
    with _lock:
        req = _requests.get(request_id)
        if req and req.status == "approved" and not req.expired:
            _requests.pop(request_id, None)
            return req
    return None


def _notify(req: Request) -> None:
    """A push message to the user's devices, where push is set up. The dialog
    on open pages does not need it."""
    try:
        from config.proactive import is_enabled, proactive_settings

        if not (is_enabled() and proactive_settings().push_available):
            return
        from i18n import translator_for
        from proactive import jobs
        from proactive.notify import app_link
        from services.device_names import describe
        from services.user_prefs import pref_of

        _ = translator_for(pref_of(req.username, "language", "en") or "en")
        jobs.enqueue(
            "push_event", req.username,
            {"title": _("Sign-in request"),
             "body": _("{device} wants to sign in. Open PaperlessBrain to answer.").format(
                 device=describe(req.user_agent)),
             "url": app_link("/"), "tag": "signin"},
        )
    except Exception:  # noqa: BLE001 — the open pages still show it
        log.warning("could not queue the sign-in push for %s", req.username, exc_info=True)


def reset() -> None:
    """Drop every request (tests)."""
    with _lock:
        _requests.clear()
