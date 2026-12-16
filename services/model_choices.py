"""A user's model for background jobs: memory maintenance (`dream_model`, also
the deadline review after a sync) and memo cleanup (`memo_model`).

They are per-user preferences (`services/user_prefs.py`, the server's store),
not credentials: they used to sit in the credential file, which is encrypted
with the user's Paperless token — a regenerated token lost them, and a job
without the token could not read them. The first read with the token moves a
stored value over and drops the credential copy, so there is one owner.
"""

from __future__ import annotations

import logging

from services.user_prefs import pref_of, set_pref_of

log = logging.getLogger(__name__)

KEYS = ("dream_model", "memo_model")


def get(username: str, key: str, token: str = "") -> str:
    """`username`'s model for `key` ("" = none chosen)."""
    if key not in KEYS or not username:
        return ""
    value = pref_of(username, key)
    if value is not None:
        return str(value or "")
    if not token:
        return ""
    try:
        from services.credential_store import load_credentials, save_credentials

        creds = load_credentials(username, token)
        if key not in creds:
            return ""
        value = str(creds.pop(key) or "")
        set_pref_of(username, key, value)
        save_credentials(username, token, creds)
        return value
    except Exception:  # noqa: BLE001 — a broken credential file must not stop the job
        log.warning("model choice %s of %s not migrated", key, username, exc_info=True)
        return ""


def set(username: str, key: str, value: str) -> None:  # noqa: A001 — mirrors get
    if key in KEYS and username:
        set_pref_of(username, key, value or "")


def rename(username: str, old: str, new: str) -> None:
    """Point the choices at a renamed model."""
    for key in KEYS:
        if pref_of(username, key) == old:
            set_pref_of(username, key, new)
