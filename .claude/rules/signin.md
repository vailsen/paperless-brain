---
paths:
  - "services/auth_*.py"
  - "services/session_auth.py"
  - "services/mailer.py"
  - "services/credential_store.py"
  - "app_ui/pages/login.py"
  - "app_ui/signin_*.py"
  - "app_ui/auth_routes.py"
  - "app_ui/passkey_js.py"
  - "tests/e2e/**"
---

# Sign-in and credentials

### Sign-in (passwordless)

`docs/passwordless-login-plan.md`. Code: `services/auth_store.py` (the user record),
`services/session_auth.py` (the browser's session), `services/auth_flow.py` (sign-in steps),
`auth_passkeys.py`, `auth_codes.py`, `auth_approvals.py`, `auth_settings.py`, `mailer.py`;
pages `app_ui/pages/login.py`, `app_ui/signin_settings.py` (Settings > Sign-in),
`app_ui/signin_requests.py`, routes `app_ui/auth_routes.py`.

- **The Paperless password is not how a user signs in.** Sign-up is pasting the API token;
  Paperless names its user (`paperless.who_is` → `/api/ui_settings/`). Then a passkey, an email
  code, or approving on another device. The token always works again (recovery). Password
  sign-in only while an admin switched it on in /admin (`auth_settings.password_enabled`, off
  by default) — in /admin, not `.env`, by decision: token sign-up always works, so an admin can
  always get in to change it.
- **The token is stored once per user, sealed** (`data/auth/<user>.json`, AES-GCM from
  `STORAGE_SECRET`, username bound in). The browser storage holds a session id and the
  username; the record holds the id only as a hash. **`get_session_token()` keeps its
  signature** — every caller is unchanged. A browser from the password era (sealed token in
  its storage) is converted on its first request, never signed out by the update.
- **Sessions:** "Stay signed in" (off by default, remembered per browser) = 90 days without
  use (the session cookie's `max_age` in `main.py` matches); off = 12 hours and it cannot
  approve other devices.
- **The login card asks nothing up front**: passkey, then "Email me a code" / "Approve on
  another device" (one column, equal buttons) — the username only after one is chosen. The
  password (when allowed) and the token sit behind "Can't use any of these?". The token also has a
  visible "First time here?" link: a new user has no other way in.
- **A passkey is offered after another sign-in only on a remembered device and while the
  user's pref `passkey_offer` is on** ("Don't ask again" turns it off; Settings > Sign-in
  turns it back on). The stored token is
  asked again every 15 min (`_maybe_recheck`); rejected → every session sends the user to
  /login, which asks for the new token.
- **Generations:** a different token bumps `generation`. Old sessions end; passkeys and the
  email address of an older generation sign nobody in until kept in the review (the session
  pasting the new token keeps itself and the passkey it used). Default of the review: remove.
- **Passkeys** are verified by `webauthn` (Duo Labs) — never hand-rolled checks. RP id and
  origin come from the request (Host, forwarded scheme); discoverable credentials; the user
  handle is random, never the username. A challenge is per browser, single use, 120 s.
  Browsers refuse an IP address as RP id, so `__pbPasskey.supported()` needs a host name.
- **Email codes:** hashed, single use, 5 min, 5 tries; only to an address confirmed with a
  code; `request_code` answers the same for any username. SMTP is `services/mailer.py`,
  shared with proactive email, read from the same `SMTP_*` keys whether proactive is on or not.
- **Approve on another device:** in memory, 2 min, number matching (three numbers, one right;
  a wrong pick denies). Only *trusted* (remembered) sessions are asked; a request for nobody
  looks the same. Push via the worker's `push_event` where proactive push is set up.
- End-to-end check with a virtual authenticator: `tests/e2e/signin_server.py` +
  `tests/e2e/signin_e2e.mjs` (needs a browser; not run by pytest).

### Credential store

IMAP and CalDAV credentials per user stored via `services/credential_store.py`, encrypted with the user's session token. Chat tools load them at call time.
