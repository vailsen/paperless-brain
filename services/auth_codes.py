"""Sign-in codes by email, and confirming the address they go to.

- 6 digits from `secrets`; stored only as a salted hash in the user's record.
- **Single use, `CODE_TTL` (5 min), `MAX_ATTEMPTS` (5) wrong tries**, then void.
- Compared with `hmac.compare_digest`.
- Sent only to the user's **confirmed** address — it counts once a code sent to
  it was entered (`start_confirm` / `finish_confirm`).
- Rate-limited per username and per IP. `request_code` answers the same
  whether the user exists, has an address or not, so the form reveals nothing.
- Through the system mailbox (`services.mailer`); without one, nothing here is
  offered.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import time

from services import auth_store, mailer, rate_limit

log = logging.getLogger("auth")

CODE_TTL = 300.0
MAX_ATTEMPTS = 5

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def valid_address(address: str) -> bool:
    return bool(_EMAIL_RE.match((address or "").strip())) and len(address) <= 254


def _new_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def _digest(code: str, salt: str) -> str:
    return hashlib.sha256(f"{salt}:{code}".encode()).hexdigest()


def _entry(code: str, **extra) -> dict:
    salt = secrets.token_hex(16)
    return {"hash": _digest(code, salt), "salt": salt, "expires": time.time() + CODE_TTL,
            "attempts": 0, **extra}


def _check(username: str, field: str, code: str) -> dict | None:
    """Count one attempt at the code in `field`; returns the entry when it
    matched (and removes it), else None."""
    code = re.sub(r"\D", "", code or "")

    def _fn(d: dict):
        e = d.get(field)
        if not e:
            return None
        if time.time() > float(e.get("expires") or 0) or int(e.get("attempts") or 0) >= MAX_ATTEMPTS:
            d.pop(field, None)
            return None
        e["attempts"] = int(e.get("attempts") or 0) + 1
        if len(code) == 6 and hmac.compare_digest(_digest(code, e.get("salt", "")), e.get("hash", "")):
            d.pop(field, None)
            return e
        if e["attempts"] >= MAX_ATTEMPTS:
            d.pop(field, None)
        return None

    if not auth_store.load(username):
        return None
    return auth_store.update(username, _fn)


def _texts(username: str):
    """The user's own language for the mail (no page context here)."""
    from i18n import translator_for
    from services.user_prefs import pref_of

    return translator_for(pref_of(username, "language", "en") or "en")


async def _send(to: str, subject: str, body: str) -> bool:
    try:
        await mailer.send_message(mailer.plain(to, subject, body))
        return True
    except Exception:  # noqa: BLE001
        log.warning("could not send a sign-in mail", exc_info=True)
        return False


# ── Sign-in codes ────────────────────────────────────────────────────────────


async def request_code(username_typed: str, *, ip: str = "") -> str:
    """Send a sign-in code if the user has a confirmed address. Returns the
    canonical username the code is for ("" when nothing was sent) — the caller
    must not tell the user which case it was."""
    typed = (username_typed or "").strip()
    if not typed or not mailer.available():
        return ""
    if not rate_limit.allow(f"code:ip:{ip or '-'}", 10, 900):
        return ""
    if not rate_limit.allow(f"code:user:{typed.casefold()}", 3, 900):
        return ""
    rec = auth_store.load(typed)
    if not rec:
        return ""
    username = rec.get("username") or typed
    address = auth_store.email(username)
    if not address:
        return ""
    code = _new_code()
    auth_store.update(username, lambda d: d.__setitem__("email_code", _entry(code)))
    _ = _texts(username)
    await _send(
        address,
        _("Your PaperlessBrain sign-in code: {code}").format(code=code),
        _("Your sign-in code is {code}.\n\nIt works once, for 5 minutes. If you did not try to "
          "sign in, ignore this message — nobody can sign in without the code.").format(code=code),
    )
    return username


def verify_code(username_typed: str, code: str) -> str:
    """The canonical username when `code` is right, else ""."""
    rec = auth_store.load((username_typed or "").strip())
    if not rec:
        return ""
    username = rec.get("username") or username_typed
    if not auth_store.email(username):
        return ""
    return username if _check(username, "email_code", code) else ""


# ── Confirming an address ────────────────────────────────────────────────────


async def start_confirm(username: str, address: str, *, ip: str = "") -> bool:
    """Send a confirmation code to `address`. False: invalid or rate-limited."""
    address = (address or "").strip()
    if not valid_address(address) or not mailer.available():
        return False
    if not rate_limit.allow(f"confirm:user:{username.casefold()}", 5, 3600):
        return False
    if not rate_limit.allow(f"confirm:ip:{ip or '-'}", 10, 3600):
        return False
    code = _new_code()
    auth_store.update(username, lambda d: d.__setitem__("email_pending", _entry(code, address=address)))
    _ = _texts(username)
    return await _send(
        address,
        _("Confirm your email address for PaperlessBrain"),
        _("Your confirmation code is {code}.\n\nEnter it in PaperlessBrain (Settings → Sign-in) "
          "within 5 minutes. Sign-in codes will then come to this address.").format(code=code),
    )


def finish_confirm(username: str, code: str) -> str:
    """The confirmed address when `code` is right (now stored), else ""."""
    e = _check(username, "email_pending", code)
    if not e or not e.get("address"):
        return ""
    auth_store.set_email(username, e["address"])
    return e["address"]
