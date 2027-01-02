"""Where the helper services run: Docling (reads PDFs), Whisper (speech to
text) and SearXNG (web search). Set in the admin area, like the embedding models.

Stored in `werkbank_settings` as JSON, one row per service:

    docling_service: {"use": "local" | "remote" | "off", "url", "key"}
    whisper_service: {"use": "off" | "local" | "remote", "url", "key",
                      "model",        # the id a remote service expects
                      "local_model",  # services/whisper_local.py MODELS
                      "language"}     # "" = detect
    searxng_service: {"use": "remote" | "off", "url"}

`key` is sealed (`session_auth.seal`) and never leaves this module except
through `key_of`.

The `.env` names from before (DOCLING_*, WHISPER_*, SEARXNG_HOST) only seed it: until
something is stored they are what counts, and `adopt_env` stores them at the
first start of an install that has an admin. After that they are ignored.
Without an admin nobody could change a stored value, so nothing is stored.
"""

from __future__ import annotations

import json
import logging

log = logging.getLogger(__name__)

DOCLING = "docling_service"
WHISPER = "whisper_service"
SEARXNG = "searxng_service"

_USES = {DOCLING: ("local", "remote", "off"), WHISPER: ("off", "local", "remote"),
         SEARXNG: ("off", "remote")}
_FIELDS = {DOCLING: ("url",), WHISPER: ("url", "model", "local_model", "language"),
           SEARXNG: ("url",)}


def _from_env(service: str) -> dict:
    from config.settings import settings

    if service == DOCLING:
        url = (settings.docling_url or "").strip()
        return {"use": "remote" if url else "local", "url": url, "plain_key": settings.docling_api_key}
    if service == SEARXNG:
        url = (settings.searxng_host or "").strip()
        return {"use": "remote" if url else "off", "url": url, "plain_key": ""}
    url = (settings.whisper_url or "").strip()
    return {"use": "remote" if url else "off", "url": url, "plain_key": settings.whisper_api_key,
            "model": settings.whisper_model, "local_model": "", "language": settings.whisper_language}


def _stored(service: str) -> dict | None:
    from werkbank import settings_store as ws

    try:
        data = json.loads(ws.get(service) or "null")
    except ValueError:
        log.warning("[services] %s is not readable, using the defaults", service)
        return None
    return data if isinstance(data, dict) and data.get("use") in _USES[service] else None


def get(service: str) -> dict:
    """The setup of a service, every field present. Remote without an address
    counts as local for Docling and as off for the others."""
    raw = _stored(service) or _from_env(service)
    out = {"use": raw["use"], "has_key": bool(raw.get("key") or raw.get("plain_key")),
           **{f: str(raw.get(f) or "").strip() for f in _FIELDS[service]}}
    out["url"] = out["url"].rstrip("/")
    if out["use"] == "remote" and not out["url"]:
        out["use"] = _USES[service][0]
    return out


def searxng_url() -> str:
    """The web search's address, "" while it is switched off."""
    setup = get(SEARXNG)
    return setup["url"] if setup["use"] == "remote" else ""


def key_of(service: str) -> str:
    raw = _stored(service)
    if raw is None:
        return _from_env(service)["plain_key"] or ""
    if not raw.get("key"):
        return ""
    from services.session_auth import open_sealed

    try:
        return open_sealed(raw["key"])
    except ValueError:
        log.warning("[services] the key of %s no longer decrypts (STORAGE_SECRET changed?)", service)
        return ""


def save(service: str, *, key: str | None = None, **changes) -> dict:
    """Change fields and store. `key` None keeps the stored one, "" removes it."""
    from services.session_auth import seal
    from werkbank import settings_store as ws

    now = get(service)
    new = {"use": now["use"], **{f: now[f] for f in _FIELDS[service]}}
    for name, value in changes.items():
        if name not in new:
            raise ValueError(f"unknown field {name}")
        new[name] = str(value or "").strip()
    if new["url"]:
        new["url"] = normalize_url(new["url"])
    if new["use"] not in _USES[service]:
        raise ValueError("unknown use")
    if new["use"] == "remote" and not new["url"]:
        raise ValueError("url required")
    secret = key_of(service) if key is None else key.strip()
    new["key"] = seal(secret) if secret else ""
    ws.set_value(service, json.dumps(new))
    return get(service)


def normalize_url(url: str) -> str:
    """`host:5001/` → `http://host:5001`. Raises ValueError for no address."""
    from urllib.parse import urlsplit

    url = url.strip()
    if "://" not in url:
        url = f"http://{url}"
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("not an address")
    return url.rstrip("/")


def adopt_env() -> None:
    """At app start: take the services' settings over from `.env`, once."""
    from config.settings import settings

    if not (settings.admin_users or "").strip():
        return
    for service, name in ((DOCLING, "DOCLING_*"), (WHISPER, "WHISPER_*"), (SEARXNG, "SEARXNG_HOST")):
        env = _from_env(service)
        if not env["url"] or _stored(service) is not None:
            continue
        if service == SEARXNG and "searxng_host" not in settings.model_fields_set:
            continue  # only the built-in default address
        try:
            save(service)
            log.info("[services] %s taken over from .env; now set in the admin area, "
                     "the lines in .env can go", name)
        except Exception:  # noqa: BLE001 — .env keeps counting
            log.warning("[services] could not take over %s from .env", name, exc_info=True)
