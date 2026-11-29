"""Read-only Paperless-ngx access for the worker, always as one user.

The proactive system never writes to Paperless (CLAUDE.md invariant) — this
module only issues GET requests, and a test pins that. Every user-specific call
takes that user's token (`background_access.token_for`); Paperless decides what
they may see. The superuser token appears only in `newest_ids_admin()`, which
feeds the new-document cursor and returns ids, never content.

A 401 means the stored token is no longer valid: `TokenRejected` lets the
caller mark the grant `needs_reauth` instead of retrying forever.
"""

from __future__ import annotations

import httpx

TIMEOUT = 30.0


class TokenRejected(Exception):
    """Paperless answered 401 for this user's token."""


def _base() -> str:
    from config.settings import settings

    return settings.paperless_url.rstrip("/")


async def _get(token: str, path: str, params: dict | None = None) -> httpx.Response:
    async with httpx.AsyncClient(
        headers={"Authorization": f"Token {token}"}, timeout=TIMEOUT
    ) as c:
        r = await c.get(_base() + path, params=params)
    if r.status_code == 401:
        raise TokenRejected(path)
    return r


async def _hidden() -> frozenset[int]:
    """The benchmark's test documents: never analysed, never notified about."""
    from services import test_docs

    return await test_docs.hidden_ids()


async def can_read(token: str, doc_id: int) -> bool:
    """The authoritative access check (architecture §6): 404/403 → no.
    A benchmark test document is no document here (`services.test_docs`)."""
    if int(doc_id) in await _hidden():
        return False
    r = await _get(token, f"/api/documents/{int(doc_id)}/", {"fields": "id"})
    if r.status_code in (403, 404):
        return False
    r.raise_for_status()
    return True


#: Page size for the id walk; ids only, so one page covers a home archive.
ID_PAGE = 500


async def ids_after(token: str, after_id: int, limit: int = 25) -> list[int]:
    """Document ids > `after_id` this user can read, ascending.

    Filtered here, not by Paperless: its document filterset has no `id__gt`, and
    an unknown filter is silently ignored — the query returned the oldest
    documents, so the new-document poll re-queued #2–#115 as "new" every five
    minutes and the sweep never got past its first document. Newest first, until
    a page reaches `after_id`."""
    out: list[int] = []
    hidden = await _hidden()
    page = 1
    while True:
        r = await _get(
            token,
            "/api/documents/",
            {"ordering": "-id", "page_size": ID_PAGE, "page": page, "fields": "id"},
        )
        r.raise_for_status()
        data = r.json()
        ids = [int(d["id"]) for d in data.get("results", [])]
        out.extend(i for i in ids if i > after_id and i not in hidden)
        if not ids or min(ids) <= after_id or not data.get("next"):
            break
        page += 1
    return sorted(out)[: int(limit)]


async def newest_ids_admin(after_id: int, limit: int = 100) -> list[int]:
    """New-document poller: ids > cursor across the archive (superuser token —
    ids only; anything user-facing re-checks with the user's own token)."""
    from config.settings import settings

    return await ids_after(settings.paperless_superuser_token, after_id, limit)


async def max_id_admin() -> int:
    from config.settings import settings

    r = await _get(
        settings.paperless_superuser_token,
        "/api/documents/",
        {"ordering": "-id", "page_size": 1, "fields": "id"},
    )
    r.raise_for_status()
    res = r.json().get("results", [])
    return int(res[0]["id"]) if res else 0


async def document(token: str, doc_id: int) -> dict | None:
    """Title, dates and names for one document, or None without access."""
    if int(doc_id) in await _hidden():
        return None
    r = await _get(
        token,
        f"/api/documents/{int(doc_id)}/",
        {"fields": "id,title,created,added,correspondent,document_type,tags,content"},
    )
    if r.status_code in (403, 404):
        return None
    r.raise_for_status()
    return r.json()


async def whoami(token: str) -> dict:
    """`/api/ui_settings/` carries the user; used for the guard's name list."""
    r = await _get(token, "/api/ui_settings/")
    r.raise_for_status()
    return r.json().get("user", {}) or {}
