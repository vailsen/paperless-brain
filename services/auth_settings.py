"""Which sign-in methods this server offers.

- API token: always — it is how a user signs up, and the way back in after
  losing every other method.
- Passkey: always offered; the browser decides whether it can (HTTPS or
  localhost only).
- Email code: when the system mailbox is configured (`services.mailer`).
- Approve on another device: always; it needs a signed-in, remembered device.
- Paperless password: only when an admin switched it on in /admin (global
  `werkbank_settings` key `login_password`, off by default).

The password switch lives in /admin, not `.env`, although it matters before
anyone signs in: token sign-up always works, so an admin can always get in to
flip it, and an operator who cannot edit `.env` can still choose.
"""

from __future__ import annotations

PASSWORD_KEY = "login_password"


def password_enabled() -> bool:
    from werkbank import settings_store

    return settings_store.get(PASSWORD_KEY) == "1"


def set_password_enabled(on: bool) -> None:
    from werkbank import settings_store

    settings_store.set_value(PASSWORD_KEY, "1" if on else "")


def email_codes_available() -> bool:
    from services import mailer

    try:
        return mailer.available()
    except Exception:  # noqa: BLE001 — a broken proactive config must not break sign-in
        return False
