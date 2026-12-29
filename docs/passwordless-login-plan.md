# Passwordless sign-in — plan

Status: built (2026-12-17), Phases 0–5. What differs from the plan below:

- **Phase 0:** `/api/ui_settings/` answers `{"user": {"username": …}}` for the token's user
  (paperless-ngx `UiSettingsView`) — `services/paperless.who_is`.
- **Sessions of an older token are not part of the review**: they simply end. The review
  lists passkeys and the email address; leaving the review page without pressing its
  button settles it the same way (unticked = removed).
- **Passkeys need a host name**, not only HTTPS: browsers refuse an IP address (even
  `127.0.0.1`) as a passkey's domain. The login page offers passkeys only where they can
  work; elsewhere it says why.
- **The username keeps the spelling this app already has** (`auth_store.canonical`): an
  existing record, else stored preferences — a user who typed their name in another case
  on the old login page keeps their data.
- **Push for a sign-in request** goes through the worker's `push_event` job, so it needs
  proactive with push set up; open pages show the request without it.
- The stored token is asked again every 15 minutes while it is used; a rejected one sends
  every session to the "paste the new token" page.
- **After trying it (2026-12-17):** "Stay signed in" is off by default; the login card asks
  for the username only after "Email me a code" or "Approve on another device" is chosen; the
  API token and the password sit behind "Can't use any of these?" (since 0.30.1 the token also has a
  visible "First time here?" link); a passkey is offered after
  another sign-in only on a remembered device, with "Don't ask again" (pref `passkey_offer`,
  switch in Settings → Sign-in).
- End-to-end check: `tests/e2e/signin_server.py` + `tests/e2e/signin_e2e.mjs` (Chromium,
  virtual authenticator) — 22 steps, all passing.

## Why

Today the login page takes the **Paperless password** and trades it for the
user's API token (`services/paperless.authenticate` → `/api/token/`). Exposed to
the internet, that is the weakest point of the app:

- The password is long-lived, often reused, and opens **Paperless itself**, not
  only PaperlessBrain.
- On a network with **TLS inspection** (a company proxy, a hotel or school
  network with its own root certificate) whoever inspects reads it in clear text.
  A second factor (TOTP) does not help with that: the password is still sent.

PaperlessBrain never needed the password — it needs the user's **API token**,
which Paperless hands out unchanged until it is regenerated. So the token is
taken once, kept sealed on the server, and every later sign-in proves who the
user is with something that cannot be replayed.

## Decisions

- **The API token is how a user signs up.** Pasted once (Paperless → My profile →
  API token); the username comes from Paperless, never typed.
- **The password login is gone by default.** A switch in /admin brings it back
  (off by default) — for homelab installs on plain `http://` where passkeys cannot
  work.
- **Sign-in methods:** passkey · email code (only with the system mailbox set up) ·
  approve on another device · API token (always possible, marked "avoid on
  networks you don't trust") · password (admin switch).
- **No recovery codes.** Pasting the token again is the way back in after losing
  every other method — whoever holds the token can read the archive through
  Paperless' API anyway, refusing it would only lock people out.
- **No `.env` change is needed.** Sealing uses `STORAGE_SECRET`; passkeys take
  their domain from the address the app is opened at; email uses the existing
  `SMTP_*` keys; the password switch lives in /admin.
- **Regenerating the token in Paperless is the kill switch** (see *Token change*).

### Exception to the `.env` rule

`CLAUDE.md` keeps "anything needed before anyone logs in" in `.env`. The password
switch is in /admin anyway: token sign-up always works, so an admin can always get
in to flip it — there is no chicken-and-egg — and an operator who cannot edit
`.env` (a deployed server) can still choose. `CLAUDE.md` gets a line saying so.

## What this protects, and what not

| Threat | After this |
|---|---|
| Password read by TLS inspection | Never sent again (unless the admin switch is on) |
| Login secret replayed later | Passkey signatures and codes are single-use |
| Phishing page on a look-alike domain | Passkeys refuse to sign for another domain |
| Leaked API token | Regenerate it in Paperless: every sign-in method set up under the old one stops working until reviewed |
| Someone knowing only a username | Can request a code or an approval, cannot complete one; rate-limited; same answer whether the user exists |
| **Not covered:** an inspected *session* | The inspector sees every page and answer shown, and the session cookie until it expires. "Not my device" gives a short session; the session list signs it out |
| **Not covered:** a managed device's owner | Sees everything on that device. A passkey created there stays there (IT can use it) — name it, remove it when leaving; prefer a code + short session on foreign devices |

## Sign-in flows

### First sign-up (and recovery)

1. Login page → "Sign in with your API token" → paste.
2. The app asks Paperless who that is (one request with the token — the exact
   endpoint is confirmed in Phase 0; `/api/ui_settings/` carries `user.username`).
   Invalid → "This token is not valid". Shows "You are **name**. Continue?"
3. Token stored sealed in the user record (*Data*), session created.
4. **"Create a passkey for this device?"** — only on HTTPS (a secure context);
   on plain `http://` skipped with one line why.
5. **"More ways to sign in"** (skippable, also in Settings later):
   - Email code — only when the system mailbox is configured. The address counts
     only after a code sent to it was entered.
   - A hint: once a second device is signed in with a passkey or "Remember this
     device", **Approve on another device** works.
   - A hint: the API token always works, but avoid it on networks you don't trust.

A user who already has a record and pastes the token again goes through the same
steps — that is recovery. If the token differs from the stored one, see
*Token change*.

### Later sign-ins

Login page, in this order:

1. **Sign in with passkey** — no username needed (discoverable credentials).
2. **Username** field → **Email me a code** / **Approve on another device**.
3. Small link: **Sign in with API token** (with the warning).
4. **Password** — only when the admin switched it on.

Then: **"Remember this device"** (long session) or **"Not my device"** (short
session, cannot approve other devices). After any sign-in without a passkey on a
secure context: "Create a passkey for this device?"

### Email code

- 6 digits from `secrets`, stored as a hash, **single use, 5 minutes, 5 attempts**,
  compared with `hmac.compare_digest`.
- Sent through the system mailbox (`SMTP_*`), only to the user's confirmed address.
- Per-username and per-IP rate limit; the page says "If this account has an email
  address, a code is on its way" either way.

### Approve on another device

1. New device: username → "Approve on another device" → shows a **number** (two
   digits).
2. Every *trusted* session of that user gets the request: a dialog on any open
   page; a push notification where push is set up (proactive on); otherwise it
   waits as a banner on the next page load.
3. The request shows browser, system, IP and time; the user **picks the matching
   number out of three** (number matching — a reflex "yes" does nothing).
4. Expires after 2 minutes; rate-limited per username.

*Trusted* = a session that signed in with a passkey, or chose "Remember this
device". A "Not my device" session cannot approve anything. Any device works, not
only a phone; a phone is practical because push reaches it with the app closed.

### Token change

A passkey only proves *who* the user is; reading anything needs the stored token.

- At every sign-in the stored token is checked with Paperless (one request). A
  401 → "Your Paperless token changed — paste the new one". Open sessions end at
  their next Paperless request that answers 401.
- After the new token is pasted, a **review**: the passkey just used is kept;
  every other passkey, remembered session and the email address is listed with
  created / last used, **set to remove**; the user ticks what stays.
- Why not keep everything: a token is usually regenerated because it leaked, and
  with it someone could have added their own passkey or email. Without the new
  token those are useless — once the user pastes it, they would work again.
- Why not wipe everything: synced passkeys (KeePass, Google, iCloud) would all
  have to be made again, and the passkey just used cannot be an attacker's.
- Unchanged from today: the credential store (IMAP, CalDAV) and the model registry
  are encrypted with the token and are lost on a change; a background grant is
  refreshed by `background_access.refresh_on_login` as now.

## Architecture

### Proven code, used as it is

| Part | Code |
|---|---|
| WebAuthn server side | [`webauthn`](https://github.com/duo-labs/py_webauthn) (Duo Labs, 3.x): parsing, signature, origin, RP id, challenge, sign count. New dependency in `pyproject.toml` (pulls `cbor2`, `pyasn1`, `pyOpenSSL`). |
| WebAuthn browser side | `navigator.credentials.create/get`, no JS library |
| Sealing | `cryptography` AES-256-GCM + HKDF from `STORAGE_SECRET`, own label (as `session_auth`, `background_access`) |
| Email | `smtplib` through the existing system mailbox |
| Session cookie | NiceGUI's signed storage cookie |

### Written here

- `services/auth_store.py` — the user record, one file per user
  (`data/auth/<user>.json`, written atomically under a per-user `flock`):
  sealed token, passkeys, confirmed email, sessions, pending codes/approvals.
- `services/auth_methods.py` (or one module per method) — email codes, WebAuthn
  ceremonies (challenge kept server-side, single use, 2 min), device approval,
  in-memory rate limits.
- `app_ui/pages/login.py` — rebuilt around the flows above.
- `app_ui/auth_routes.py` — JSON routes for the WebAuthn ceremonies
  (`/api/auth/passkey/{register,login}/{options,verify}`), code request/verify,
  approval poll.
- Settings → **Sign-in**: passkeys (name, created, last used, remove), email
  address, sessions (device, last seen, kind, sign out), "sign out everywhere".
- /admin → **Password sign-in** switch (global `werkbank_settings` key).
- SMTP settings and `send_message` move out of `config/proactive.py` /
  `proactive/notify/email.py` into a shared place (same `SMTP_*` keys): login codes
  are not proactive and must work with `PROACTIVE_ENABLED=false`. Proactive email
  uses them from there.

### Data

```json
{
  "username": "alice",
  "token": "<sealed>",
  "token_checked": "2026-12-17T10:00:00Z",
  "email": {"address": "…", "confirmed": "2026-12-17T…"},
  "passkeys": [
    {"id": "<credential id b64url>", "public_key": "<b64url>", "sign_count": 12,
     "name": "Laptop", "transports": ["internal"], "created": "…", "last_used": "…",
     "token_generation": 1}
  ],
  "sessions": [
    {"id": "<random>", "kind": "remember|short", "method": "passkey|email|device|token|password",
     "trusted": true, "created": "…", "last_seen": "…", "expires": "…",
     "user_agent": "…", "ip": "…", "token_generation": 1}
  ],
  "token_generation": 1
}
```

`token_generation` goes up when a different token is stored; anything carrying an
older generation is what the review lists.

### Sessions

`get_session_token()` keeps its signature — every caller stays as it is. Inside,
the browser storage holds a **session id + username** instead of the sealed token;
the token is read from the user record. So:

- a token change reaches every session at once,
- signing out a session (or "everywhere") is removing its record,
- "Not my device" sessions expire after a few hours, remembered ones after 90
  days of no use (`last_seen`).

**Migration:** a browser that still holds a sealed token from the password era
(`paperless_token_enc`) is converted on its first request — user record created
with that token, session record "remember", the stored token dropped from the
browser storage. Nobody signed in is thrown out by the deploy; they see "Create a
passkey for this device?" once.

### Where the domain comes from

The WebAuthn RP id and expected origin come from the request (`Host`, scheme from
the proxy's forwarded headers). A passkey is bound to that hostname: opening the
app under another name does not offer it. Passkeys need a secure context — HTTPS
or `localhost`.

## Phases

1. **Token sign-up and sessions** — user record, session records with migration,
   login by token (with the username from Paperless), password login behind the
   /admin switch (off), token-change detection and review, Settings → Sign-in
   (sessions part). *After this, the password is no longer needed.*
2. **Passkeys** — register after sign-in, sign in without username, several per
   user, rename/remove, last used; offered only on a secure context.
3. **Email codes** — shared SMTP module, confirm address, request/verify code,
   rate limits.
4. **Approve on another device** — requests, number matching, dialog on open
   pages, push where available, trusted sessions only.
5. **Docs** — `CLAUDE.md` section, `docs/configuration.md` / operations (HTTPS for
   passkeys, where to find the token, the admin switch, the reverse-proxy note).

Phase 0, before Phase 1: confirm the Paperless endpoint that names the token's
user, and that `/api/token/` behaviour is not needed anywhere else.

## Tests

- **Real passkeys in tests**: Playwright's Chromium with a **virtual
  authenticator** (CDP `WebAuthn.addVirtualAuthenticator`) — register, sign in,
  and the failures: wrong origin, reused challenge, removed passkey, passkey of a
  revoked token generation, sign count going backwards.
- Unit tests: code expiry, attempts, single use, constant-time compare; rate
  limits; same answer for unknown users; session expiry and sign-out; migration of
  a password-era session; token change → review defaults; a "Not my device"
  session cannot approve.
- `/security-review` on the branch before merge.

## Later, maybe

- **Identity provider mode**: trust a reverse proxy's username header (Authelia,
  Authentik, Pocket ID, Keycloak forward auth), like Paperless'
  `PAPERLESS_ENABLE_HTTP_REMOTE_USER` — fully audited auth for those who run one;
  the token-per-user store stays.
- Cross-device passkey sign-in by QR code needs nothing from the app (the browser
  offers it); only worth documenting.
