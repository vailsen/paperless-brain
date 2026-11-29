"""Benchmark test documents: hidden from everything except a benchmark run.

The admin names one Paperless tag (Admin > Model benchmark, default
`_model_test_document_`). Documents carrying it are the synthetic test set:
ingested like any other document (the sync uses the superuser token and never
asks this module), but no user sees them — not in the browser, the dashboard,
search, chat tools, briefings or the proactive worker. Only a benchmark run
sees them, and a run sees exactly its frozen snapshot of ids (`run_ids`),
test documents included.

Enforced where every user-facing document path already goes through:
`services.expert_scope.ScopedPaperlessClient` (chat tools, pages) and
`proactive.paperless_ro` (the worker). Imports neither `services.clients` nor
anything that loads a model, so the worker may use it.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time

import httpx

log = logging.getLogger(__name__)

DEFAULT_TAG = "_model_test_document_"
SETTING_KEY = "bench_test_tag"
TTL_S = 60.0

# Set by the benchmark runner for the length of a run: only these ids exist.
_run_ids: contextvars.ContextVar[frozenset[int] | None] = contextvars.ContextVar(
    "bench_run_ids", default=None
)

_cache: dict = {"at": 0.0, "name": "", "tag_id": None, "ids": frozenset()}
_lock = asyncio.Lock()


_name_cache: dict = {"at": -1e9, "name": DEFAULT_TAG}


def tag_name() -> str:
    """The admin's tag name (a SQLite read at most every few seconds: the
    scoped client asks for every document it lists)."""
    now = time.monotonic()
    if now - _name_cache["at"] > 5:
        from werkbank.settings_store import get

        _name_cache.update(at=now, name=(get(SETTING_KEY) or "").strip() or DEFAULT_TAG)
    return _name_cache["name"]


def set_tag_name(name: str) -> None:
    from werkbank.settings_store import set_value

    set_value(SETTING_KEY, (name or "").strip())
    invalidate()


def invalidate() -> None:
    _cache["at"] = 0.0
    _name_cache["at"] = -1e9


def run_ids() -> frozenset[int] | None:
    """The run's snapshot while a benchmark runs in this context, else None."""
    return _run_ids.get()


def set_run_ids(ids) -> contextvars.Token:
    return _run_ids.set(frozenset(int(i) for i in ids))


def reset_run_ids(token: contextvars.Token) -> None:
    _run_ids.reset(token)


def is_test_doc(doc, name: str | None = None) -> bool:
    """For a parsed document (tag names in `tags`) — no request."""
    name = name or tag_name()
    return bool(name) and name in (getattr(doc, "tags", None) or [])


async def _fetch() -> tuple[int | None, frozenset[int]]:
    from config.settings import settings

    base = settings.paperless_url.rstrip("/")
    headers = {"Authorization": f"Token {settings.paperless_superuser_token}"}
    name = tag_name()
    async with httpx.AsyncClient(headers=headers, timeout=20) as c:
        r = await c.get(f"{base}/api/tags/", params={"name__iexact": name, "page_size": 20})
        r.raise_for_status()
        tid = next((int(t["id"]) for t in r.json().get("results", [])
                    if str(t.get("name", "")).lower() == name.lower()), None)
        if tid is None:
            return None, frozenset()
        ids: set[int] = set()
        page = 1
        while True:
            r = await c.get(f"{base}/api/documents/", params={
                "tags__id__all": tid, "fields": "id,tags", "page_size": 500, "page": page})
            r.raise_for_status()
            data = r.json()
            # Re-checked: Paperless answers an unknown filter as if unfiltered.
            ids |= {int(d["id"]) for d in data.get("results", []) if tid in (d.get("tags") or [])}
            if not data.get("next"):
                break
            page += 1
    return tid, frozenset(ids)


async def _refresh() -> None:
    async with _lock:
        if time.monotonic() - _cache["at"] < TTL_S and _cache["name"] == tag_name():
            return
        try:
            tid, ids = await _fetch()
            _cache.update(at=time.monotonic(), name=tag_name(), tag_id=tid, ids=ids)
        except Exception as exc:  # noqa: BLE001 — keep the last answer, retry later
            log.warning("[test-docs] lookup failed: %s: %s", type(exc).__name__, exc)
            _cache["at"] = time.monotonic() - TTL_S + 10


async def hidden_ids() -> frozenset[int]:
    """Ids of every document carrying the test tag (superuser view, cached)."""
    if time.monotonic() - _cache["at"] >= TTL_S or _cache["name"] != tag_name():
        await _refresh()
    return _cache["ids"]


async def tag_id() -> int | None:
    await hidden_ids()
    return _cache["tag_id"]


async def gate() -> tuple[frozenset[int] | None, frozenset[int]]:
    """(only, hidden): inside a run only its snapshot exists and nothing is
    hidden; outside one, test documents are hidden."""
    only = run_ids()
    if only is not None:
        return only, frozenset()
    return None, await hidden_ids()
