"""Re-ingest: who may read their documents again, and how each was read.

Off for everyone until the admin grants it to a user, for a while or until
revoked (`grant` / `granted`, global settings) — the admin never sees the
documents, only who may. With the grant, the dashboard's reading dialog lets the
user tick outdated documents — or any document already read — to read again (`overview`: the sidecars of the documents the
user can open, with the prompt version, profile and reading path), and the
ingestion run (`pipelines.ingest_job`) reads the ticked ones again.
"""

from __future__ import annotations

import json
import logging
import os

logger = logging.getLogger(__name__)

#: Profile key of a sidecar read before profiles existed.
BEFORE_PROFILES = "_none"


GRANTS_KEY = "reingest_grants"


def _grants_raw() -> dict[str, str]:
    from werkbank.settings_store import get

    try:
        d = json.loads(get(GRANTS_KEY) or "{}")
    except ValueError:
        return {}
    return {str(k): str(v or "") for k, v in d.items()} if isinstance(d, dict) else {}


def grants() -> dict[str, str]:
    """{username: until} of every live grant; until = ISO time, "" = until revoked."""
    from datetime import datetime

    now = datetime.now().isoformat(timespec="minutes")
    return {u: t for u, t in _grants_raw().items() if not t or t > now}


def granted(username: str | None) -> bool:
    """Whether `username` may read outdated documents again: an admin always
    (a `PROMPT_VERSION` step needs someone to apply it), others by grant."""
    if not username:
        return False
    from services.admin import is_admin

    return is_admin(username) or username in grants()


def grant(username: str, until: str = "") -> None:
    from werkbank.settings_store import set_value

    username = (username or "").strip()
    if not username:
        raise ValueError("username")
    g = grants()
    g[username] = until
    set_value(GRANTS_KEY, json.dumps(g))


def revoke(username: str) -> None:
    from werkbank.settings_store import set_value

    g = grants()
    g.pop(username, None)
    set_value(GRANTS_KEY, json.dumps(g))




def overview(current_version: str, ids: set[int]) -> list[dict]:
    """One row per sidecar of `ids` (what the user can open): id, version,
    outdated, profile id/name, pages, pictures, vision_pages (pages the vision
    model read: every page outside the hybrid path), read_on (the sidecar's
    date), scan_score."""
    from datetime import datetime

    from services.clients import sidecar_service
    from services.sidecar_service import _mentions_pictures, is_outdated

    rows: list[dict] = []
    path = sidecar_service.extr_path
    for filename in os.listdir(path):
        if filename == "index.json" or not filename.endswith(".json"):
            continue
        try:
            with open(f"{path}/{filename}") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        pid = data.get("paperless_id")
        if pid is None or int(pid) not in ids:
            continue
        prof = data.get("ingest_profile") or {}
        pages = data.get("pages") or []
        extractor = data.get("extractor") or "vision"
        try:
            read_on = datetime.fromtimestamp(os.path.getmtime(f"{path}/{filename}")).strftime("%Y-%m-%d")
        except OSError:
            read_on = ""
        rows.append({
            "id": int(pid),
            "version": str(data.get("prompt_version", "")) or "?",
            "outdated": is_outdated(data, current_version),
            "profile": prof.get("id") or BEFORE_PROFILES,
            "profile_name": prof.get("name") or "",
            "extractor": extractor,
            "pages": len(pages),
            "vision_pages": (sum(1 for p in pages if isinstance(p, dict) and p.get("extractor") == "vision")
                             if extractor == "hybrid" else len(pages)),
            "read_on": read_on,
            "scan_score": data.get("scan_score"),
            "pictures": sum(len(p.get("images") or []) for p in pages if isinstance(p, dict))
            or (1 if _mentions_pictures(data) else 0),
        })
    rows.sort(key=lambda r: -r["id"])
    return rows
