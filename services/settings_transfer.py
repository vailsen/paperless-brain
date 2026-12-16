# services/settings_transfer.py
"""Export / import of the user-scoped settings as a portable JSON string.

Covers exactly what the settings page lets a user change *for themselves*:
language, theme and the Paperless write-back switch (the per-user preferences
in ``services/user_prefs.py``) plus
the encrypted credential blob (LLM services and their models, IMAP, calendar,
sender profile, dream model). Exports written before services existed carry a
flat ``llm_models`` list; it is grouped into services on import.

Deliberately **not** covered: the werkbank settings store. Those keys are global
— they apply to every user of the instance — so moving them around inside a
per-user export string would let one user silently reconfigure everyone else.

Secrets (API keys, passwords, iCal URLs) are replaced by :data:`REDACTED` unless
the caller explicitly asks for them. An import merges rather than replaces: a
redacted field keeps whatever is already stored, so a secret-free export is
still a complete config transfer for everything else.
"""

from __future__ import annotations

import json
from typing import Any

from services.credential_store import load_credentials, save_credentials

APP_ID = "paperless-brain"
SCHEMA_VERSION = 1

#: Placeholder written in place of a secret, and recognised again on import.
REDACTED = "__OMITTED__"

#: Credential keys carried by the export, in the order they are written.
_CRED_KEYS = (
    "llm_providers",
    "imap",
    "calendar",
    "sender_profile",
    "dream_model",
    "memo_model",
)

_VALID_THEMES = ("dark", "light")


# ── Export ────────────────────────────────────────────────────────────────────


def _redact_models(models: list[dict]) -> list[dict]:
    out = []
    for m in models:
        m = dict(m)
        if m.get("api_key"):
            m["api_key"] = REDACTED
        out.append(m)
    return out


def _redact_calendar(cal: dict) -> dict:
    cal = dict(cal)
    if cal.get("password"):
        cal["password"] = REDACTED
    # An iCal URL carries a secret token in the path — the whole URL is a secret.
    if cal.get("ical_urls"):
        cal["ical_urls"] = [REDACTED if u else u for u in cal["ical_urls"]]
    if cal.get("ical_url"):
        cal["ical_url"] = REDACTED
    return cal


def _redact(creds: dict) -> dict:
    out = dict(creds)
    if out.get("llm_providers"):
        # A provider holds the key; its models hold none.
        out["llm_providers"] = _redact_models(out["llm_providers"])
    if out.get("imap", {}).get("password"):
        out["imap"] = {**out["imap"], "password": REDACTED}
    if out.get("calendar"):
        out["calendar"] = _redact_calendar(out["calendar"])
    return out


#: Navigation preferences carried by an export.
NAV_PREFS = ("start_page", "hidden_modules", "chat_on_open")


def build_export(
    username: str,
    token: str,
    *,
    language: str,
    theme: str,
    push_text_to_paperless: bool = False,
    voice_memos_enabled: bool = True,
    include_secrets: bool = False,
    navigation: dict | None = None,
) -> str:
    """Return the settings of ``username`` as an indented JSON string."""
    creds = load_credentials(username, token) if username and token else {}
    if username and token:
        # Migrates a registry that is still the old flat list, so an export
        # always carries services — and only them.
        from services.model_registry import get_providers

        creds["llm_providers"] = get_providers(username, token)
        # Background models live in the user's preferences (services/model_choices.py).
        from services import model_choices

        for key in model_choices.KEYS:
            if value := model_choices.get(username, key, token):
                creds[key] = value
    payload: dict[str, Any] = {
        "_app": APP_ID,
        "_schema": SCHEMA_VERSION,
        "_secrets": bool(include_secrets),
        "language": language,
        "theme": theme,
        "push_text_to_paperless": bool(push_text_to_paperless),
        "voice_memos_enabled": bool(voice_memos_enabled),
    }
    # Start page, hidden modules, what the chat opens with (app_ui/modules.py).
    for k, v in (navigation or {}).items():
        if k in NAV_PREFS:
            payload[k] = v
    for key in _CRED_KEYS:
        if key in creds:
            payload[key] = creds[key]
    if not include_secrets:
        payload.update(_redact({k: payload[k] for k in _CRED_KEYS if k in payload}))
    return json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=False)


def export_contains_secrets(text: str) -> bool:
    """Whether ``text`` was exported with secrets included (best effort)."""
    try:
        return bool(json.loads(text).get("_secrets"))
    except (ValueError, AttributeError):
        return False


# ── Import ────────────────────────────────────────────────────────────────────


class SettingsImportError(ValueError):
    """Raised when the pasted string is not a usable export."""


def parse_export(text: str) -> dict:
    """Validate ``text`` and return the payload. Raises :class:`SettingsImportError`."""
    text = (text or "").strip()
    if not text:
        raise SettingsImportError("Empty input")
    try:
        payload = json.loads(text)
    except ValueError as e:
        raise SettingsImportError(f"Not valid JSON: {e}") from e
    if not isinstance(payload, dict):
        raise SettingsImportError("Expected a JSON object")
    if payload.get("_app") != APP_ID:
        raise SettingsImportError("Not a PaperlessBrain settings export")
    schema = payload.get("_schema")
    if not isinstance(schema, int) or schema > SCHEMA_VERSION:
        raise SettingsImportError(f"Unsupported export version: {schema}")
    return payload


def describe(payload: dict, supported_languages: tuple[str, ...] | list[str]) -> list[str]:
    """Human-readable list of what :func:`apply_import` would change."""
    notes: list[str] = []
    if payload.get("language") in supported_languages:
        notes.append(f"Language: {payload['language']}")
    if payload.get("theme") in _VALID_THEMES:
        notes.append(f"Theme: {payload['theme']}")
    if isinstance(payload.get("push_text_to_paperless"), bool):
        state = "on" if payload["push_text_to_paperless"] else "off"
        notes.append(f"Push AI text to Paperless-ngx: {state}")
    if isinstance(payload.get("voice_memos_enabled"), bool):
        state = "on" if payload["voice_memos_enabled"] else "off"
        notes.append(f"Voice memos: {state}")
    providers = _payload_providers(payload)
    if providers is not None:
        n_models = sum(len(p.get("models") or []) for p in providers)
        notes.append(f"AI models: {n_models} in {len(providers)} service(s)")
    if isinstance(payload.get("imap"), dict):
        notes.append("Email (IMAP)")
    if isinstance(payload.get("calendar"), dict):
        notes.append("Calendar")
    if isinstance(payload.get("sender_profile"), dict):
        notes.append("Sender profile")
    if payload.get("dream_model"):
        notes.append(f"Memory maintenance model: {payload['dream_model']}")
    if payload.get("memo_model"):
        notes.append(f"Memo cleanup model: {payload['memo_model']}")
    return notes


def _payload_providers(payload: dict) -> list | None:
    """The services in an export — converted when it predates them."""
    if isinstance(payload.get("llm_providers"), list):
        return [p for p in payload["llm_providers"] if isinstance(p, dict)]
    if isinstance(payload.get("llm_models"), list):
        from services.model_registry import migrate_flat

        return migrate_flat(payload["llm_models"])
    return None


def _merge_providers(new: list, existing: list) -> list:
    """Carry redacted API keys over from the services already stored.

    Matched by name first, then by backend + base URL: a service renamed on one
    side still finds its key.
    """
    existing = [p for p in existing if isinstance(p, dict)]
    by_name = {p.get("name"): p for p in existing}
    by_addr = {(p.get("backend"), p.get("base_url")): p for p in existing}
    out = []
    for p in new:
        p = dict(p)
        if p.get("api_key") == REDACTED:
            old = by_name.get(p.get("name")) or by_addr.get((p.get("backend"), p.get("base_url"))) or {}
            p["api_key"] = old.get("api_key", "")
        out.append(p)
    return out


def _merge_imap(new: dict, existing: dict) -> dict:
    new = dict(new)
    if new.get("password") == REDACTED:
        new["password"] = existing.get("password", "")
    return new


def _merge_calendar(new: dict, existing: dict) -> dict:
    new = dict(new)
    if new.get("password") == REDACTED:
        new["password"] = existing.get("password", "")
    old_urls = existing.get("ical_urls") or ([existing["ical_url"]] if existing.get("ical_url") else [])
    if isinstance(new.get("ical_urls"), list):
        new["ical_urls"] = [
            (old_urls[i] if i < len(old_urls) else "") if u == REDACTED else u
            for i, u in enumerate(new["ical_urls"])
        ]
        new["ical_urls"] = [u for u in new["ical_urls"] if u]
    if new.get("ical_url") == REDACTED:
        new["ical_url"] = old_urls[0] if old_urls else ""
    return new


def apply_import(
    username: str,
    token: str,
    payload: dict,
    supported_languages: tuple[str, ...] | list[str],
) -> dict[str, str]:
    """Write the credential part of ``payload``.

    Returns the UI preferences the caller must store with ``set_pref``
    (``language`` / ``theme`` / ``push_text_to_paperless``) — this module has no
    session context of its own.
    """
    creds = load_credentials(username, token) if username and token else {}

    providers = _payload_providers(payload)
    if providers is not None:
        current: list = []
        if username and token:
            from services.model_registry import get_providers

            current = get_providers(username, token)
            creds = load_credentials(username, token)
        creds["llm_providers"] = _merge_providers(providers, current)
    if isinstance(payload.get("imap"), dict):
        creds["imap"] = _merge_imap(payload["imap"], creds.get("imap") or {})
    if isinstance(payload.get("calendar"), dict):
        creds["calendar"] = _merge_calendar(payload["calendar"], creds.get("calendar") or {})
    if isinstance(payload.get("sender_profile"), dict):
        creds["sender_profile"] = payload["sender_profile"]
    from services import model_choices

    for key in model_choices.KEYS:
        if isinstance(payload.get(key), str):
            if username:
                model_choices.get(username, key, token)  # an old credential copy goes first
                model_choices.set(username, key, payload[key])
            creds.pop(key, None)

    if username and token:
        save_credentials(username, token, creds)

    prefs: dict[str, Any] = {}
    if payload.get("language") in supported_languages:
        prefs["language"] = payload["language"]
    if payload.get("theme") in _VALID_THEMES:
        prefs["theme"] = payload["theme"]
    if isinstance(payload.get("push_text_to_paperless"), bool):
        prefs["push_text_to_paperless"] = payload["push_text_to_paperless"]
    if isinstance(payload.get("voice_memos_enabled"), bool):
        prefs["voice_memos_enabled"] = payload["voice_memos_enabled"]
    if isinstance(payload.get("start_page"), str):
        prefs["start_page"] = payload["start_page"]
    if isinstance(payload.get("chat_on_open"), str) and payload["chat_on_open"] in ("last", "new"):
        prefs["chat_on_open"] = payload["chat_on_open"]
    if isinstance(payload.get("hidden_modules"), list):
        prefs["hidden_modules"] = [str(k) for k in payload["hidden_modules"]]
    return prefs
