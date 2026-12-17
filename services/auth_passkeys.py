"""Passkeys (WebAuthn) — the ceremonies, verified by `webauthn` (Duo Labs).

The library does the cryptography and the checks that matter: signature,
origin, RP id, challenge, user presence, sign count. This module only hands it
the right inputs and keeps the result in the user's record (`auth_store`):

- **The challenge** is made here, kept server-side in the browser's NiceGUI
  storage (bound to that browser), used once, and void after `CHALLENGE_TTL`.
- **The RP id and origin come from the request** (Host, and the scheme the
  reverse proxy forwards) — a passkey belongs to the address the app is opened
  at, without a setting. `PROACTIVE_APP_BASE_URL`, when set, is accepted as an
  origin too.
- **Discoverable credentials** (resident key required): signing in needs no
  username — the browser offers the passkeys it holds for this site. The user
  handle is a random 16 bytes per user (`user_handle`), never the username.
- **A passkey of an older token generation signs nobody in** until the user
  kept it in the review (`auth_store.pending`).
"""

from __future__ import annotations

import json
import secrets
import time
from typing import Any
from urllib.parse import urlsplit

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import parse_authentication_credential_json
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from services import auth_store

CHALLENGE_TTL = 120.0
RP_NAME = "PaperlessBrain"
_STORE_KEY = "pb_webauthn"


class PasskeyError(Exception):
    """A ceremony failed. `code` is for the caller to translate."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code


# ── Relying party ────────────────────────────────────────────────────────────


def relying_party(scheme: str, host: str) -> tuple[str, list[str]]:
    """(RP id, accepted origins) for a request to `scheme://host`."""
    host = (host or "").strip()
    rp_id = (urlsplit(f"//{host}").hostname or "").lower()
    origins = [f"{scheme}://{host}".rstrip("/")]
    try:
        from config.proactive import proactive_settings

        base = (proactive_settings().proactive_app_base_url or "").strip()
        if base:
            parts = urlsplit(base)
            if parts.scheme and parts.netloc and (parts.hostname or "").lower() == rp_id:
                origins.append(f"{parts.scheme}://{parts.netloc}")
    except Exception:  # noqa: BLE001
        pass
    return rp_id, sorted(set(origins))


# ── Challenges (per browser, single use) ─────────────────────────────────────


def _remember_challenge(store: Any, purpose: str, challenge: bytes, user: str = "") -> None:
    store[_STORE_KEY] = {
        "c": auth_store.b64url(challenge),
        "p": purpose,
        "u": user,
        "t": time.time(),
    }


def _take_challenge(store: Any, purpose: str) -> tuple[bytes, str]:
    data = store.pop(_STORE_KEY, None) or {}
    if data.get("p") != purpose or not data.get("c"):
        raise PasskeyError("no_challenge")
    if time.time() - float(data.get("t") or 0) > CHALLENGE_TTL:
        raise PasskeyError("expired")
    return auth_store.from_b64url(data["c"]), str(data.get("u") or "")


# ── Registration ─────────────────────────────────────────────────────────────


def registration_options(store: Any, username: str, rp_id: str) -> str:
    """The `PublicKeyCredentialCreationOptions` as JSON for a signed-in user."""
    rec = auth_store.load(username)
    if not rec:
        raise PasskeyError("no_user")
    exclude = [
        PublicKeyCredentialDescriptor(id=auth_store.from_b64url(p["id"]))
        for p in rec.get("passkeys") or []
    ]
    challenge = secrets.token_bytes(32)
    opts = generate_registration_options(
        rp_id=rp_id,
        rp_name=RP_NAME,
        user_name=rec.get("username") or username,
        user_id=auth_store.from_b64url(rec["user_handle"]),
        user_display_name=rec.get("username") or username,
        challenge=challenge,
        timeout=int(CHALLENGE_TTL * 1000),
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.PREFERRED,
        ),
        exclude_credentials=exclude,
    )
    _remember_challenge(store, "register", challenge, username)
    return options_to_json(opts)


def verify_registration(store: Any, username: str, credential: dict, rp_id: str,
                        origins: list[str], name: str) -> dict:
    """Check the browser's answer and store the passkey. Returns the entry."""
    challenge, for_user = _take_challenge(store, "register")
    if for_user.casefold() != username.casefold():
        raise PasskeyError("no_challenge")
    try:
        v = verify_registration_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=rp_id,
            expected_origin=origins,
        )
    except Exception as exc:  # noqa: BLE001 — the library raises several types
        raise PasskeyError("invalid", str(exc)) from exc
    transports = []
    for t in ((credential.get("response") or {}).get("transports") or []):
        try:
            transports.append(AuthenticatorTransport(t).value)
        except ValueError:
            continue
    entry = {
        "id": auth_store.b64url(v.credential_id),
        "public_key": auth_store.b64url(v.credential_public_key),
        "sign_count": int(v.sign_count),
        "aaguid": str(v.aaguid),
        "transports": transports,
        "name": (name or "").strip()[:60] or "Passkey",
        "created": auth_store.iso(),
        "last_used": "",
        "rp_id": rp_id,
    }
    auth_store.add_passkey(username, entry)
    return entry


# ── Authentication ───────────────────────────────────────────────────────────


def authentication_options(store: Any, rp_id: str) -> str:
    """Options for signing in without a username (discoverable credentials)."""
    challenge = secrets.token_bytes(32)
    opts = generate_authentication_options(
        rp_id=rp_id,
        challenge=challenge,
        timeout=int(CHALLENGE_TTL * 1000),
        allow_credentials=[],
        user_verification=UserVerificationRequirement.PREFERRED,
    )
    _remember_challenge(store, "login", challenge)
    return options_to_json(opts)


def verify_authentication(store: Any, credential: dict, rp_id: str,
                          origins: list[str]) -> tuple[str, str]:
    """Check a sign-in. Returns (username, credential id)."""
    challenge, _ = _take_challenge(store, "login")
    try:
        parsed = parse_authentication_credential_json(json.dumps(credential))
    except Exception as exc:  # noqa: BLE001
        raise PasskeyError("invalid", str(exc)) from exc
    cred_id = auth_store.b64url(parsed.raw_id)
    handle = auth_store.b64url(parsed.response.user_handle) if parsed.response.user_handle else ""
    username = auth_store.user_by_handle(handle) if handle else ""
    if not username:
        raise PasskeyError("unknown")
    rec = auth_store.load(username) or {}
    entry = auth_store.find_passkey(username, cred_id)
    if not entry:
        raise PasskeyError("unknown")
    if int(entry.get("generation") or 0) < int(rec.get("generation") or 1):
        # Set up under a token that was replaced, and not kept in the review.
        raise PasskeyError("pending")
    try:
        v = verify_authentication_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=rp_id,
            expected_origin=origins,
            credential_public_key=auth_store.from_b64url(entry["public_key"]),
            credential_current_sign_count=int(entry.get("sign_count") or 0),
        )
    except Exception as exc:  # noqa: BLE001
        raise PasskeyError("invalid", str(exc)) from exc
    auth_store.passkey_used(username, cred_id, v.new_sign_count)
    return username, cred_id
