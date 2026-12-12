"""A user's re-ingest: which of their documents were read how, and reading chosen ones again.

Off for everyone until the admin grants it to a user, for a while or until
revoked (`grant` / `granted`, global settings) — the admin never sees the
documents, only who may. Standard ingestion stays the admin's (the active
profile); here the user picks the profile for their own re-read.

`overview(ids=)` lists the sidecars of the documents the user can open, with the
prompt version and the ingestion profile they were read with; `start()` checks
the grant and Paperless access again, then re-reads the chosen set with the
chosen profile in the background (the app process, like a sync). Its log and
progress are the starting user's only. One job at a time, and never
beside a sync: both set `sync_state.is_running`, both go through the same
`delete_document` + `ingest_document`. The job outlives the page that started
it; a restart forgets it — what was read is read, the rest is simply not.

The sync's own re-ingest of outdated documents (dashboard) stays as it was:
this is the place for a deliberate choice — some documents, another profile.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import deque

logger = logging.getLogger(__name__)

#: Profile key of a sidecar read before profiles existed.
BEFORE_PROFILES = "_none"

_JOB: dict = {
    "running": False, "stop": False, "total": 0, "done": 0, "failed": 0,
    "current": None, "profile": "", "started": 0.0, "finished": 0,
    "log": deque(maxlen=200), "seq": 0, "user": "",
}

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
    return bool(username) and username in grants()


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


_TASK: list = [None]


def overview(current_version: str, ids: set[int]) -> list[dict]:
    """One row per sidecar of `ids` (what the user can open): id, version,
    outdated, profile id/name, pages, pictures."""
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
        rows.append({
            "id": int(pid),
            "version": str(data.get("prompt_version", "")) or "?",
            "outdated": is_outdated(data, current_version),
            "profile": prof.get("id") or BEFORE_PROFILES,
            "profile_name": prof.get("name") or "",
            "pages": len(pages),
            "pictures": sum(len(p.get("images") or []) for p in pages if isinstance(p, dict))
            or (1 if _mentions_pictures(data) else 0),
        })
    rows.sort(key=lambda r: -r["id"])
    return rows


def job(username: str) -> dict:
    """The job as `username` may see it: another user's job is only "busy"."""
    if _JOB["user"] != username:
        return {"running": False, "busy": _JOB["running"], "mine": False, "log": [], "seq": 0,
                "total": 0, "done": 0, "failed": 0, "current": None, "profile": "",
                "finished": _JOB["finished"]}
    j = dict(_JOB)
    j["log"] = list(_JOB["log"])
    j["busy"] = j["running"]
    j["mine"] = True
    return j


def request_stop(username: str) -> None:
    if _JOB["running"] and _JOB["user"] == username:
        _JOB["stop"] = True


async def start(ids: list[int], profile_id: str, username: str, token: str, client) -> str | None:
    """Start the job; returns None, or why it did not start
    ("denied" / "running" / "sync" / "empty").

    `client` is the user's own Paperless client: only the ids it can read now
    are re-read, whatever the page sent."""
    from services import ingest_profiles, sync_state

    if not granted(username):
        return "denied"
    if _JOB["running"]:
        return "running"
    if sync_state.is_running[0]:
        return "sync"
    allowed = await client.readable_ids(list(ids))
    ids = [i for i in ids if i in allowed]
    if not ids:
        return "empty"
    if _JOB["running"] or sync_state.is_running[0]:  # started while we asked Paperless
        return "running"
    profile = ingest_profiles.get_profile(profile_id) or ingest_profiles.active()
    # The vision client is built here, in the user's session: a cloud model's
    # key is readable only with their token (`build_vision_client`).
    from services.vision import build_vision_client

    vision = build_vision_client(username, token)
    _JOB.update(running=True, stop=False, total=len(ids), done=0, failed=0, current=None,
                profile=profile.name, started=time.monotonic(), user=username)
    _JOB["log"].clear()
    sync_state.is_running[0] = True
    _TASK[0] = asyncio.create_task(_run(list(ids), profile, vision))  # kept: no GC mid-run
    return None


def _log(msg: str) -> None:
    _JOB["log"].append(f"[{time.strftime('%H:%M:%S')}] {msg}")
    _JOB["seq"] += 1


async def _run(ids: list[int], profile, vision) -> None:
    from config.settings import settings
    from pipelines.delete import delete_document
    from pipelines.ingest import ingest_document
    from services import sync_state
    from services.clients import chroma, cross_ref_index, paperless, sidecar_service, thumbnail_service

    model = getattr(vision, "model", "") or "?"
    _log(f"Re-ingesting {len(ids)} document(s) with profile \"{profile.name}\", model {model}")
    try:
        for i, doc_id in enumerate(ids, 1):
            if _JOB["stop"]:
                _log("Stopped")
                break
            _JOB["current"] = doc_id
            _log(f"#{doc_id} ({i}/{len(ids)})…")
            try:
                await delete_document(doc_id, chroma, sidecar_service, thumbnail_service)
                await ingest_document(doc_id, paperless, chroma, vision, sidecar_service,
                                      thumbnail_service, log=_log, profile=profile)
                _log(f"  ✓ #{doc_id}")
            except Exception as exc:  # noqa: BLE001 — one document never ends the job
                _JOB["failed"] += 1
                _log(f"  ✗ #{doc_id}: {exc}")
                logger.warning("re-ingest #%s failed: %s", doc_id, exc)
            _JOB["done"] = i
            await asyncio.sleep(0)
        try:
            sidecar_service.create_index_file()
            cross_ref_index.rebuild(str(settings.app_path / settings.extraction_sidecar_path))
            _log("Index updated")
        except Exception as exc:  # noqa: BLE001
            _log(f"  ✗ Index: {exc}")
    finally:
        _JOB.update(running=False, stop=False, current=None, finished=_JOB["finished"] + 1)
        sync_state.is_running[0] = False
