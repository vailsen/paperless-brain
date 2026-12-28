# services/paperless.py

import asyncio
import hashlib
import time
from typing import ClassVar

import httpx

from models.paperless_document import PaperlessDocument


# Why a login attempt failed. The caller turns these into translated text — this
# module has no user context and must not build UI strings.
AUTH_NOT_CONFIGURED = "not_configured"   # PAPERLESS_URL never filled in
AUTH_UNREACHABLE = "unreachable"         # DNS / refused / timeout
AUTH_INVALID = "invalid"                 # Paperless rejected the credentials
AUTH_SERVER_ERROR = "server_error"       # reachable, but answered with an error

# Hostnames shipped in .env.example. Someone who starts the app without editing
# .env lands on a name that does not resolve, and "check your details" would send
# them hunting through their password instead of their config.
_PLACEHOLDER_MARKERS = (".example.", "example.lan", "example.com", "changeme")


def parse_task(payload) -> tuple[str, int | None, str]:
    """(STATUS, document id, message) of the first task in a `/api/tasks/?task_id=`
    answer, for both API shapes.

    Paperless ≤ 2.x: a bare list, `status` "SUCCESS", `related_document`, `result`.
    Paperless 3.x: paginated (`results`), `status` "success", `related_document_ids`,
    `result_data` ({"document_id": …} or {"error_message": …}). Reading only the old
    shape made every upload look pending forever.
    """
    items = payload.get("results") if isinstance(payload, dict) else payload
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        return "PENDING", None, ""
    item = items[0]
    status = str(item.get("status") or "PENDING").upper()
    data = item.get("result_data")
    ids = item.get("related_document_ids") or []
    doc = item.get("related_document")
    if doc in (None, "") and ids:
        doc = ids[0]
    if doc in (None, "") and isinstance(data, dict):
        doc = data.get("document_id")
    try:
        doc = int(doc) if doc not in (None, "") else None
    except (TypeError, ValueError):
        doc = None
    if isinstance(data, dict):
        msg = str(data.get("error_message") or data.get("message") or "")
    else:
        msg = str(data or "")
    return status, doc, msg or str(item.get("result") or "")


def is_placeholder_url(base_url: str) -> bool:
    """True when PAPERLESS_URL is empty or still the .env.example value."""
    url = (base_url or "").strip().lower()
    return not url or any(m in url for m in _PLACEHOLDER_MARKERS)


def authenticate(
    base_url: str, username: str, password: str
) -> tuple[str | None, str]:
    """Fetch a Paperless API token. Returns (token, "") or (None, reason).

    The reason matters: a wrong password and an unreachable server used to be
    indistinguishable, so a fresh install with an unedited .env told the user to
    check credentials that were perfectly fine.
    """
    if is_placeholder_url(base_url):
        return None, AUTH_NOT_CONFIGURED
    try:
        r = httpx.post(
            f"{base_url.rstrip('/')}/api/token/",
            json={"username": username, "password": password},
            timeout=5,
        )
    except Exception:
        # httpx raises RequestError for DNS/connect/timeout, but a malformed URL
        # surfaces as other types — none of them mean "bad password".
        return None, AUTH_UNREACHABLE

    if r.status_code in (400, 401, 403):
        return None, AUTH_INVALID
    if r.status_code >= 400:
        return None, AUTH_SERVER_ERROR
    try:
        token = r.json().get("token")
    except Exception:
        return None, AUTH_SERVER_ERROR
    return (token, "") if token else (None, AUTH_SERVER_ERROR)


def who_is(base_url: str, token: str, *, timeout: float = 5) -> tuple[str | None, str]:
    """The Paperless username behind an API token: (username, "") or (None, reason).

    `/api/ui_settings/` is what Paperless' own web app asks first; it answers
    `{"user": {"username": …}}` for the token's user (paperless-ngx
    `UiSettingsView`). A wrong token answers 401 — AUTH_INVALID.
    """
    if is_placeholder_url(base_url):
        return None, AUTH_NOT_CONFIGURED
    token = (token or "").strip()
    if not token or any(c.isspace() for c in token) or len(token) > 200:
        return None, AUTH_INVALID
    try:
        r = httpx.get(
            f"{base_url.rstrip('/')}/api/ui_settings/",
            headers={"Authorization": f"Token {token}", "Accept": "application/json"},
            timeout=timeout,
        )
    except Exception:
        return None, AUTH_UNREACHABLE
    if r.status_code in (400, 401, 403):
        return None, AUTH_INVALID
    if r.status_code >= 400:
        return None, AUTH_SERVER_ERROR
    try:
        name = (r.json().get("user") or {}).get("username")
    except Exception:
        return None, AUTH_SERVER_ERROR
    return (str(name), "") if name else (None, AUTH_SERVER_ERROR)


def get_token(base_url: str, username: str, password: str) -> str | None:
    """Token or None. Use authenticate() when the failure reason matters."""
    return authenticate(base_url, username, password)[0]


# (base_url, auth header) → (monotonic time, ids). Module level: a client is
# created per tool call, the token is what identifies the reader.
_VISIBLE_IDS: dict[tuple[str, str], tuple[float, set[int]]] = {}
_IDS_REFRESHING: set[tuple[str, str]] = set()
_IDS_TASKS: set[asyncio.Task] = set()  # keeps background refreshes referenced


class FieldConflict(Exception):
    """A custom field changed between reading and writing it."""

    def __init__(self, doc_id: int, field_id: int, current: object):
        super().__init__(f"document {doc_id}, field {field_id} changed meanwhile")
        self.doc_id, self.field_id, self.current = doc_id, field_id, current


class DocumentChanged(Exception):
    """The document was changed in Paperless since it was read."""


class PaperlessRefused(Exception):
    """Paperless answered a write with an error; the text is its own message."""

    def __init__(self, resp: httpx.Response):
        self.status = resp.status_code
        super().__init__(self._message(resp))

    @staticmethod
    def _message(resp: httpx.Response) -> str:
        try:
            body = resp.json()
        except ValueError:
            return f"HTTP {resp.status_code}"

        def texts(x) -> list[str]:
            if isinstance(x, dict):
                return [t for v in x.values() for t in texts(v)]
            if isinstance(x, list):
                return [t for v in x for t in texts(v)]
            return [str(x)]

        return "; ".join(texts(body))[:300] or f"HTTP {resp.status_code}"


#: Paperless' `MatchingModel.MATCH_AUTO`.
MATCH_AUTO = 6


def same_instant(a, b) -> bool:
    """Two timestamps of Paperless', whatever their spelling ("Z", "+01:00")."""
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(a)) == datetime.fromisoformat(str(b))
    except (TypeError, ValueError):
        return bool(a) and str(a) == str(b)


class PaperlessClient:
    """Wraps the Paperless-ngx REST API."""

    _MAP_TTL = 60.0
    _IDS_TTL = 600.0  # stale ids only cost a slot, never access (see visible_ids)  # seconds — tags/correspondents/types/users change rarely
    # Tag colours are re-picked by hand in the Paperless UI, so they change far
    # more rarely than the name maps and are read once per card render.
    _TAG_COLOR_TTL = 900.0  # 15 minutes

    # Name maps shared by every client of the same token: the chat and the
    # library build a fresh client per load, and each used to fetch all four
    # maps again. Keyed by a hash of base URL + token — the maps are what that
    # token may see, so they are never shared between users.
    _SHARED_MAPS: ClassVar[dict[str, tuple[float, tuple[dict, dict, dict, dict]]]] = {}

    # What a document list needs — no `content` (the whole OCR text of every
    # document, which made the library take seconds to load).
    LIST_FIELDS = (
        "id", "title", "correspondent", "document_type", "tags", "owner", "created",
        "added", "modified", "original_file_name", "mime_type", "page_count", "notes",
        "custom_fields", "user_can_change", "storage_path",
    )

    # Custom field definitions per token (field permissions are per user in
    # Paperless), like the name maps — kept apart from them so the four-map
    # tuple every caller unpacks stays as it is.
    _SHARED_FIELD_DEFS: ClassVar[dict[str, tuple[float, dict]]] = {}

    def __init__(self, base_url: str, token: str):
        self.base_url = base_url.rstrip("/")
        self.headers = {"Authorization": f"Token {token}"}
        self._maps_key = hashlib.sha256(f"{self.base_url}\0{token}".encode()).hexdigest()
        self._maps_cache: tuple[dict, dict, dict, dict] | None = None
        self._maps_ts: float = 0.0
        self._tag_colors: dict[str, str] | None = None
        self._tag_colors_ts: float = 0.0

    async def _fetch_maps(self) -> tuple[dict, dict, dict, dict]:
        """Return (tag_map, corr_map, dt_map, user_map), cached per client for _MAP_TTL.

        These were previously re-fetched on every list_documents call (4 extra
        requests each). They change rarely, so a short TTL cache is safe and cuts
        request volume dramatically for chat sessions that list documents often.
        """
        now = time.monotonic()
        shared = PaperlessClient._SHARED_MAPS.get(self._maps_key)
        if shared is not None and (self._maps_cache is None or shared[0] > self._maps_ts):
            self._maps_ts, self._maps_cache = shared
        if self._maps_cache is not None and now - self._maps_ts < self._MAP_TTL:
            return self._maps_cache
        try:
            # Explicit timeout: httpx's 5 s default is too tight for a Paperless
            # busy with its own consumer, and a read timeout here used to abort
            # whatever called it — including a running sync.
            async with httpx.AsyncClient(headers=self.headers, timeout=30) as client:
                tags_resp, corr_resp, dt_resp, users_resp = await asyncio.gather(
                    client.get(f"{self.base_url}/api/tags/?page_size=1000"),
                    client.get(f"{self.base_url}/api/correspondents/?page_size=1000"),
                    client.get(f"{self.base_url}/api/document_types/?page_size=1000"),
                    client.get(f"{self.base_url}/api/users/?page_size=100"),
                )
            for resp in (tags_resp, corr_resp, dt_resp, users_resp):
                resp.raise_for_status()
            maps = (
                {t["id"]: t["name"] for t in tags_resp.json()["results"]},
                {c["id"]: c["name"] for c in corr_resp.json()["results"]},
                {d["id"]: d["name"] for d in dt_resp.json()["results"]},
                {u["id"]: u["username"] for u in users_resp.json().get("results", [])},
            )
        except Exception as exc:
            # Tags/correspondents/types change rarely, so serving the previous
            # maps past their TTL beats failing the caller. Only a client that
            # never fetched successfully has nothing to fall back on.
            if self._maps_cache is None:
                raise
            print(
                f"[paperless] metadata map refresh failed "
                f"({type(exc).__name__}: {exc}) — serving stale maps",
                flush=True,
            )
            self._maps_ts = now  # don't hammer a struggling server every call
            return self._maps_cache
        self._maps_cache = maps
        self._maps_ts = now
        PaperlessClient._SHARED_MAPS[self._maps_key] = (now, maps)
        return maps

    async def get_custom_fields(self) -> dict:
        """``{field id: FieldDef}`` the token can see, cached like the name maps.

        Never fails its caller: no definitions only means no fields shown — a
        document list must not break over them."""
        from services.custom_fields import parse_def

        now = time.monotonic()
        hit = PaperlessClient._SHARED_FIELD_DEFS.get(self._maps_key)
        if hit is not None and now - hit[0] < self._MAP_TTL:
            return hit[1]
        try:
            async with httpx.AsyncClient(headers=self.headers, timeout=30) as client:
                resp = await client.get(f"{self.base_url}/api/custom_fields/", params={"page_size": 1000})
            resp.raise_for_status()
            defs = {}
            for raw in resp.json().get("results", []):
                d = parse_def(raw)
                defs[d.id] = d
        except Exception as exc:  # noqa: BLE001
            if hit is not None:
                PaperlessClient._SHARED_FIELD_DEFS[self._maps_key] = (now, hit[1])
                return hit[1]
            print(f"[paperless] custom field definitions failed ({type(exc).__name__}: {exc})", flush=True)
            return {}
        PaperlessClient._SHARED_FIELD_DEFS[self._maps_key] = (now, defs)
        return defs

    def invalidate_custom_fields(self) -> None:
        PaperlessClient._SHARED_FIELD_DEFS.pop(self._maps_key, None)

    async def update_custom_fields(
        self, doc_id: int, changes: dict[int, object], expect: dict[int, object] | None = None,
    ) -> list[dict]:
        """Set custom field values on one document: ``{field id: value}``, a
        value of ``...`` (Ellipsis) takes the field off the document.

        Paperless' PATCH replaces the document's whole ``custom_fields`` list
        (bulk_edit would not, but it runs as a background task — its result is
        not readable right after), so the list is read immediately before and
        merged. ``expect``: the values the caller decided on (None = empty or
        absent); one that changed since raises `FieldConflict` and nothing is
        written — a hand edit in between wins. Returns the list Paperless
        stored."""
        async with httpx.AsyncClient(headers=self.headers, timeout=60) as client:
            cur = await client.get(
                f"{self.base_url}/api/documents/{doc_id}/", params={"fields": "id,custom_fields"},
            )
            cur.raise_for_status()
            merged = self._merge_fields(doc_id, cur.json().get("custom_fields"), changes, expect)
            resp = await client.patch(
                f"{self.base_url}/api/documents/{doc_id}/",
                json={"custom_fields": merged},
            )
        resp.raise_for_status()
        return resp.json().get("custom_fields") or []

    @staticmethod
    def _merge_fields(doc_id: int, current: list[dict] | None, changes: dict[int, object],
                      expect: dict[int, object] | None) -> list[dict]:
        """The whole `custom_fields` list to write: `current` with `changes`
        (`...` = take the field off). `FieldConflict` when a value is no
        longer what `expect` says."""
        merged: dict[int, object] = {int(f["field"]): f.get("value") for f in current or []}
        for fid, want in (expect or {}).items():
            have = merged.get(int(fid))
            if (have in (None, "", [])) != (want in (None, "", [])) or (
                want not in (None, "", []) and str(have) != str(want)
            ):
                raise FieldConflict(doc_id, int(fid), have)
        for fid, value in changes.items():
            if value is ...:
                merged.pop(int(fid), None)
            else:
                merged[int(fid)] = value
        return [{"field": f, "value": v} for f, v in merged.items()]

    # ── The inbox (docs/inbox-triage-plan.md) ────────────────────────────────

    async def account(self) -> dict:
        """The token's user as `/api/ui_settings/` tells it: ``{"id",
        "username", "superuser", "groups": [ids], "permissions": {"add_tag",
        …}}`` (Paperless strips the app label from the names)."""
        async with httpx.AsyncClient(headers=self.headers, timeout=30) as client:
            r = await client.get(f"{self.base_url}/api/ui_settings/")
        r.raise_for_status()
        body = r.json()
        user = body.get("user") or {}
        return {"id": user.get("id"), "username": user.get("username") or "",
                "superuser": bool(user.get("is_superuser")), "groups": list(user.get("groups") or []),
                "permissions": set(body.get("permissions") or [])}

    async def named(self, endpoint: str, label: str = "name") -> dict[int, str] | None:
        """``{id: name}`` of an endpoint, asked now; None when this token may
        not list it (`users` and `groups` need a permission of their own)."""
        rows = await self._rows(endpoint)
        return None if rows is None else {int(x["id"]): str(x.get(label) or "") for x in rows}

    async def users(self) -> tuple[dict[int, str] | None, set[int]]:
        """``{id: name}`` as `named`, and the superusers among them."""
        rows = await self._rows("users")
        return (None if rows is None else {int(x["id"]): str(x.get("username") or "") for x in rows},
                {int(x["id"]) for x in rows or [] if x.get("is_superuser")})

    async def delete_document(self, doc_id: int, *, modified: str) -> None:
        """Move a document to Paperless' trash. One changed since `modified`
        raises `DocumentChanged` and stays."""
        async with httpx.AsyncClient(headers=self.headers, timeout=60) as client:
            cur = await self._document_state(client, doc_id)
            if not same_instant(cur.get("modified"), modified):
                raise DocumentChanged(doc_id)
            r = await client.delete(f"{self.base_url}/api/documents/{doc_id}/")
        if r.status_code >= 400:
            raise PaperlessRefused(r)

    async def _rows(self, endpoint: str) -> list[dict] | None:
        out: list[dict] = []
        page = 1
        async with httpx.AsyncClient(headers=self.headers, timeout=30) as client:
            while True:
                r = await client.get(f"{self.base_url}/api/{endpoint}/", params={"page_size": 1000, "page": page})
                if r.status_code in (401, 403, 404):
                    return None
                r.raise_for_status()
                body = r.json()
                out += body.get("results") or []
                if not body.get("next"):
                    return out
                page += 1

    async def suggestions(self, doc_id: int) -> dict[str, list]:
        """Paperless' own suggestions for a document: `correspondents`, `tags`,
        `document_types`, `storage_paths` (ids) and `dates` (ISO). Paperless
        caches them per document, not per user: an id may be one this token
        cannot see. 403 without the right to change the document."""
        async with httpx.AsyncClient(headers=self.headers, timeout=60) as client:
            r = await client.get(f"{self.base_url}/api/documents/{doc_id}/suggestions/")
        r.raise_for_status()
        body = r.json()
        return {k: list(body.get(k) or []) for k in
                ("correspondents", "tags", "document_types", "storage_paths", "dates")}

    async def document_state(self, doc_id: int) -> dict:
        """The raw document with owner and full permissions, asked now (no text)."""
        async with httpx.AsyncClient(headers=self.headers, timeout=30) as client:
            return await self._document_state(client, doc_id)

    async def _document_state(self, client: httpx.AsyncClient, doc_id: int) -> dict:
        r = await client.get(f"{self.base_url}/api/documents/{doc_id}/", params={
            "full_perms": "true",
            "fields": "id,title,modified,created,correspondent,document_type,storage_path,tags,"
                      "custom_fields,owner,permissions"})
        r.raise_for_status()
        return r.json()

    async def create_object(self, endpoint: str, name: str, *, owner: int | None,
                            permissions: dict | None = None) -> int:
        """Create a correspondent, document type or tag; its id. `owner` None =
        nobody (sent explicitly: leaving it out makes the token's user the
        owner). Matching "Auto", so Paperless' classifier learns the new
        object from the user's filing — the API's default is "Any word"."""
        payload: dict = {"name": name, "matching_algorithm": MATCH_AUTO, "owner": owner}
        if permissions is not None:
            payload["set_permissions"] = permissions
        async with httpx.AsyncClient(headers=self.headers, timeout=30) as client:
            r = await client.post(f"{self.base_url}/api/{endpoint}/", json=payload)
        if r.status_code >= 400:
            raise PaperlessRefused(r)
        self.invalidate_maps()
        return int(r.json()["id"])

    async def file_document(self, doc_id: int, *, modified: str, payload: dict,
                            tags_add: set[int], tags_remove: set[int],
                            field_changes: dict[int, object] | None = None,
                            field_expect: dict[int, object] | None = None) -> dict:
        """File a document in one PATCH. It is read right before: one changed
        since `modified` raises `DocumentChanged`, a field that is not what
        `field_expect` says `FieldConflict`, and nothing is written. Tags and
        custom fields are lists Paperless replaces whole, so both are computed
        from what was just read. Returns the stored document."""
        async with httpx.AsyncClient(headers=self.headers, timeout=60) as client:
            cur = await self._document_state(client, doc_id)
            if not same_instant(cur.get("modified"), modified):
                raise DocumentChanged(doc_id)
            body = dict(payload)
            body["tags"] = sorted((set(cur.get("tags") or []) - set(tags_remove)) | set(tags_add))
            if field_changes:
                body["custom_fields"] = self._merge_fields(
                    doc_id, cur.get("custom_fields"), field_changes, field_expect)
            r = await client.patch(f"{self.base_url}/api/documents/{doc_id}/", json=body)
        if r.status_code >= 400:
            raise PaperlessRefused(r)
        return r.json()

    def invalidate_maps(self) -> None:
        """Forget the name maps (an object was created)."""
        PaperlessClient._SHARED_MAPS.pop(self._maps_key, None)
        self._maps_cache = None

    async def get_tag_colors(self) -> dict[str, str]:
        """Return ``{tag_name: hex_colour}`` for every tag, cached for 15 minutes.

        Keyed by name, not id, because that is what ``PaperlessDocument.tags``
        carries by the time a card renders. Tags without a colour are omitted so
        the caller can tell "no colour set" from "colour is black".
        """
        now = time.monotonic()
        if self._tag_colors is not None and now - self._tag_colors_ts < self._TAG_COLOR_TTL:
            return self._tag_colors
        try:
            async with httpx.AsyncClient(headers=self.headers, timeout=30) as client:
                resp = await client.get(f"{self.base_url}/api/tags/?page_size=200")
            resp.raise_for_status()
            # `color` since Paperless-ngx 1.x; `colour` on older builds.
            colors = {
                t["name"]: (t.get("color") or t.get("colour"))
                for t in resp.json()["results"]
                if t.get("color") or t.get("colour")
            }
        except Exception as exc:
            # Same reasoning as _fetch_maps: stale colours beat no colours, and
            # the caller's fallback hue would visibly reshuffle every chip.
            if self._tag_colors is None:
                print(
                    f"[paperless] tag colour fetch failed "
                    f"({type(exc).__name__}: {exc}) — using fallback hues",
                    flush=True,
                )
                return {}
            self._tag_colors_ts = now
            return self._tag_colors
        self._tag_colors = colors
        self._tag_colors_ts = now
        return colors

    def invalidate_tag_colors(self) -> None:
        """Drop the tag-colour cache so the next read re-fetches. Called on manual sync."""
        self._tag_colors = None
        self._tag_colors_ts = 0.0

    async def get_user_map(self) -> dict[int, str]:
        return (await self._fetch_maps())[3]

    async def get_tag_map(self) -> dict[int, str]:
        return (await self._fetch_maps())[0]

    async def get_correspondent_map(self) -> dict[int, str]:
        return (await self._fetch_maps())[1]

    async def get_document_types_map(self) -> dict[int, str]:
        return (await self._fetch_maps())[2]

    async def list_users(self) -> dict[int, str]:
        """Return {user_id: username} for all Paperless users."""
        return (await self._fetch_maps())[3]

    async def list_documents(
        self,
        page: int = 1,
        page_size: int = 100,
        fetch_all: bool = True,
        ids: list[int] | None = None,
        query: str | None = None,
        correspondent: list[int] | None = None,
        document_type: list[int] | None = None,
        tags: list[int] | None = None,
        tag_ids_any: list[int] | None = None,
        created: dict[str:str] | None = None,
        added: dict[str:str] | None = None,
        owner: int | None = None,
    ) -> list[PaperlessDocument]:
        """Fetch a page / all of documents, optionally filtered by IDs."""
        # List of tuples supports repeated keys (needed for tags__id__all)
        filter_params: list[tuple] = [("page_size", page_size)]

        if ids:
            filter_params.append(("id__in", ",".join(str(i) for i in ids)))
        if query:
            filter_params.append(("search", query))
        if correspondent:
            filter_params.append(
                ("correspondent__id__in", ",".join(str(c) for c in correspondent))
            )
        if document_type:
            filter_params.append(
                ("document_type__id__in", ",".join(str(d) for d in document_type))
            )
        # tags filtered client-side after fetch (server-side tags__id__all is broken
        # for repeated params — Django Filter base class takes last-wins)
        if tag_ids_any:
            filter_params.append(("tags__id__in", ",".join(str(i) for i in tag_ids_any)))
        if created:
            if created.get("after"):
                filter_params.append(("created__gt", created["after"]))
            if created.get("before"):
                filter_params.append(("created__lt", created["before"]))
        if added:
            if added.get("after"):
                filter_params.append(("added__gt", added["after"]))
            if added.get("before"):
                filter_params.append(("added__lt", added["before"]))
        if owner is not None:
            filter_params.append(("owner__id__in", str(owner)))

        results = []
        # Fetch the (cached) metadata maps concurrently with the first docs page.
        maps_task = asyncio.create_task(self._fetch_maps())
        defs_task = asyncio.create_task(self.get_custom_fields())
        async with httpx.AsyncClient(headers=self.headers) as client:
            docs_resp = await client.get(
                f"{self.base_url}/api/documents/",
                params=filter_params + [("page", page)],
            )
            response = docs_resp.json()
            results.extend(response["results"])
            if fetch_all:
                while response["next"]:
                    page += 1
                    docs_resp = await client.get(
                        f"{self.base_url}/api/documents/",
                        params=filter_params + [("page", page)],
                    )
                    response = docs_resp.json()
                    results.extend(response["results"])

        tag_map, corr_map, dt_map, user_map = await maps_task
        defs = await defs_task

        if tags:
            tag_set = set(tags)
            results = [r for r in results if tag_set.issubset(r["tags"])]

        return [
            self._parse_document(doc, tag_map, corr_map, dt_map, user_map, defs)
            for doc in results
        ]

    async def list_catalogue(self, page_size: int = 250, tag_id: int | None = None) -> list[PaperlessDocument]:
        """Every document the token can see, metadata only (`LIST_FIELDS`);
        with `tag_id` only those carrying that tag (checked again here:
        Paperless answers an unknown filter as if unfiltered).

        For lists and trees. The first page tells the count; the rest are
        fetched in parallel instead of one after the other."""
        params = [("page_size", page_size), ("fields", ",".join(self.LIST_FIELDS))]
        if tag_id is not None:
            params.append(("tags__id__all", int(tag_id)))
        maps_task = asyncio.create_task(self._fetch_maps())
        defs_task = asyncio.create_task(self.get_custom_fields())
        async with httpx.AsyncClient(headers=self.headers, timeout=60) as client:
            first = await client.get(f"{self.base_url}/api/documents/", params=params + [("page", 1)])
            first.raise_for_status()
            data = first.json()
            results = list(data["results"])
            pages = -(-int(data.get("count") or 0) // page_size)
            if pages > 1:
                sem = asyncio.Semaphore(4)  # gentle on Paperless

                async def _page(n: int) -> list[dict]:
                    async with sem:
                        r = await client.get(f"{self.base_url}/api/documents/", params=params + [("page", n)])
                        r.raise_for_status()
                        return r.json()["results"]

                for chunk in await asyncio.gather(*(_page(n) for n in range(2, pages + 1))):
                    results.extend(chunk)
        tag_map, corr_map, dt_map, user_map = await maps_task
        defs = await defs_task
        seen: set[int] = set()
        docs = []
        for raw in results:  # a document added between two pages may shift one
            if raw["id"] in seen:
                continue
            seen.add(raw["id"])
            if tag_id is not None and int(tag_id) not in (raw.get("tags") or []):
                continue
            raw.setdefault("notes", [])
            raw.setdefault("mime_type", "")
            raw.setdefault("original_file_name", "")
            docs.append(self._parse_document(raw, tag_map, corr_map, dt_map, user_map, defs))
        return docs

    async def readable_ids(self, ids: list[int], batch: int = 200) -> set[int]:
        """Which of ``ids`` this token may read — asked of Paperless now, never
        from a cache, but for the ids only (``fields=id``), all batches at once.

        The dashboard's deadline check used to load every referenced document
        in full, OCR text included, one batch after the other. A batch that
        fails is left out (fail closed), and only ids that were asked for count:
        Paperless answers an unknown filter as if unfiltered."""
        wanted = sorted({int(i) for i in ids})
        chunks = [wanted[k:k + batch] for k in range(0, len(wanted), batch)]
        if not chunks:
            return set()
        async with httpx.AsyncClient(headers=self.headers, timeout=30) as client:
            async def one(chunk: list[int]) -> set[int]:
                r = await client.get(f"{self.base_url}/api/documents/", params=[
                    ("id__in", ",".join(str(i) for i in chunk)), ("fields", "id"),
                    ("page_size", len(chunk))])
                r.raise_for_status()
                return {int(d["id"]) for d in r.json().get("results", [])} & set(chunk)

            results = await asyncio.gather(*(one(c) for c in chunks), return_exceptions=True)
        return set().union(*(r for r in results if isinstance(r, set)))

    async def visible_ids(self) -> set[int]:
        """Ids of every document this token can read.

        Lets a search filter by visibility *before* it ranks: Chroma holds every
        user's chunks, and dropping the unreadable documents after the top-n cut
        left a user with fewer results than asked for.

        Paperless needs ~0.5 s for the list, so it is cached per token; an entry
        older than `_IDS_TTL` is returned once more while a refresh runs in the
        background. Stale ids cannot leak anything: every hit is fetched again
        with this token afterwards, and what it cannot read is dropped there.
        """
        key = (self.base_url, self.headers.get("Authorization", ""))
        hit = _VISIBLE_IDS.get(key)
        if hit is not None:
            if time.monotonic() - hit[0] >= self._IDS_TTL and key not in _IDS_REFRESHING:
                _IDS_REFRESHING.add(key)
                task = asyncio.create_task(self._refresh_visible_ids(key))
                _IDS_TASKS.add(task)
                task.add_done_callback(_IDS_TASKS.discard)
            return hit[1]
        return await self._refresh_visible_ids(key)

    async def visible_ids_fresh(self) -> set[int]:
        """`visible_ids`, asked of Paperless now (and the cache refreshed) —
        for a check that must not rest on a minute-old list."""
        return await self._refresh_visible_ids((self.base_url, self.headers.get("Authorization", "")))

    async def _refresh_visible_ids(self, key: tuple[str, str]) -> set[int]:
        try:
            ids: set[int] = set()
            page = 1
            async with httpx.AsyncClient(headers=self.headers, timeout=60) as client:
                while True:
                    r = await client.get(
                        f"{self.base_url}/api/documents/",
                        params={"page_size": 1000, "fields": "id", "page": page},
                    )
                    r.raise_for_status()
                    body = r.json()
                    ids.update(d["id"] for d in body["results"])
                    if not body.get("next"):
                        break
                    page += 1
            _VISIBLE_IDS[key] = (time.monotonic(), ids)
            return ids
        finally:
            _IDS_REFRESHING.discard(key)

    async def list_specific_fields(
        self,
        page: int = 1,
        page_size: int = 100,
        fetch_all: bool = True,
        tags: list[int] | None = None,
        fields: list[str] | None = None,
    ) -> list[dict]:
        """Fetch optional fields of a page / all of documents, optionally filtered by tag names."""
        params = {"page": page, "page_size": page_size}
        if fields:
            params["fields"] = ",".join(fields)

        results = []
        async with httpx.AsyncClient(headers=self.headers) as client:
            docs_resp = await client.get(
                f"{self.base_url}/api/documents/", params=params
            )
            response = docs_resp.json()
            results.extend(response["results"])
            if fetch_all:
                while response["next"]:
                    page += 1
                    params.update({"page": page})
                    docs_resp = await client.get(
                        f"{self.base_url}/api/documents/", params=params
                    )
                    response = docs_resp.json()
                    results.extend(response["results"])
        if tags:
            tag_set = set(tags)
            results = [r for r in results if tag_set.issubset(r["tags"])]

        return results

    async def original_checksums(self, ids: list[int], parallel: int = 8) -> dict[int, str]:
        """The checksum Paperless stores of each document's original file
        (`/api/documents/{id}/metadata/`, `original_checksum`) — the same file
        uploaded twice has the same one, without downloading either. Documents
        the token cannot read, or a failed request, are left out."""
        sem = asyncio.Semaphore(parallel)
        out: dict[int, str] = {}
        async with httpx.AsyncClient(headers=self.headers, timeout=30) as client:
            async def one(doc_id: int) -> None:
                async with sem:
                    try:
                        r = await client.get(f"{self.base_url}/api/documents/{doc_id}/metadata/")
                        if r.status_code == 200:
                            c = (r.json() or {}).get("original_checksum")
                            if c:
                                out[doc_id] = str(c)
                    except (httpx.HTTPError, ValueError):
                        pass

            await asyncio.gather(*(one(i) for i in ids))
        return out

    async def get_document(self, doc_id: int) -> PaperlessDocument:
        """Get a specific document from paperless by id"""
        return (await self.list_documents(ids=[doc_id]))[0]

    async def download_document(self, doc_id: int) -> bytes:
        """Download a specific document as bytes by id"""
        async with httpx.AsyncClient(headers=self.headers, timeout=60) as client:
            resp = await client.get(f"{self.base_url}/api/documents/{doc_id}/download/")
            resp.raise_for_status()
            return resp.content

    async def download_document_named(self, doc_id: int) -> tuple[bytes, str]:
        """Download a document's original file; returns (bytes, filename).

        Filename comes from the Content-Disposition header Paperless sends,
        so the extension matches the actual original file type.
        """
        import re as _re

        async with httpx.AsyncClient(headers=self.headers, timeout=60) as client:
            resp = await client.get(f"{self.base_url}/api/documents/{doc_id}/download/")
            resp.raise_for_status()
            cd = resp.headers.get("content-disposition", "")
            m = _re.search(r'filename="?([^";]+)"?', cd)
            filename = m.group(1) if m else f"dokument_{doc_id}.pdf"
            return resp.content, filename

    async def get_thumbnail(self, doc_id: int) -> bytes:
        async with httpx.AsyncClient(headers=self.headers) as client:
            response = await client.get(
                f"{self.base_url}/api/documents/{doc_id}/thumb/"
            )
        response.raise_for_status()
        return response.content

    async def update_document_content(self, doc_id: int, content: str) -> None:
        """Overwrite the OCR text Paperless stores for a document.

        Paperless keeps no history of the text: the previous OCR result is gone
        after this call, and re-running OCR (reprocess, rotate, split, merge)
        overwrites it back. Callers must have decided that the new text is the
        better one.
        """
        async with httpx.AsyncClient(headers=self.headers, timeout=60) as client:
            resp = await client.patch(
                f"{self.base_url}/api/documents/{doc_id}/",
                json={"content": content},
            )
        resp.raise_for_status()

    async def update_document_title(self, doc_id: int, title: str) -> None:
        """Set a document's title.

        Paperless re-derives the stored file name from its filename format on
        every save, so with `PAPERLESS_FILENAME_FORMAT={{ title }}` this call is
        also what renames the file on disk. Without a filename format it only
        changes the title.
        """
        async with httpx.AsyncClient(headers=self.headers, timeout=60) as client:
            resp = await client.patch(
                f"{self.base_url}/api/documents/{doc_id}/",
                json={"title": title},
            )
        resp.raise_for_status()

    async def create_note(self, doc_id: int, note: str) -> str:
        """Add a note to a document. Returns "" on success, else the error text.

        Paperless attributes the note to the owner of the token in use, so this
        must be called with the user's own client — never the superuser one.
        Requires `change_document` on the document; Paperless answers 403 when
        the user may only view it, and 200 with an ``error`` key when saving
        itself fails.
        """
        async with httpx.AsyncClient(headers=self.headers, timeout=30) as client:
            resp = await client.post(
                f"{self.base_url}/api/documents/{doc_id}/notes/",
                json={"note": note},
            )
        if resp.status_code == 403:
            return "no permission to add notes to this document"
        if resp.status_code == 404:
            return "document not found"
        if resp.status_code >= 400:
            return f"HTTP {resp.status_code}"
        try:
            body = resp.json()
        except ValueError:
            return ""
        if isinstance(body, dict) and body.get("error"):
            return str(body["error"])
        return ""

    def _get_or_create_sync(self, endpoint: str, name: str) -> int:
        """Sync helper: find entity by name or create it; returns ID."""
        import requests as _req
        resp = _req.get(
            f"{self.base_url}/api/{endpoint}/",
            headers=self.headers,
            params={"name__iexact": name, "page_size": 20},
            timeout=15,
        )
        resp.raise_for_status()
        for item in resp.json().get("results", []):
            if item["name"].lower() == name.lower():
                return item["id"]
        resp2 = _req.post(
            f"{self.base_url}/api/{endpoint}/",
            headers=self.headers,
            json={"name": name},
            timeout=15,
        )
        resp2.raise_for_status()
        return resp2.json()["id"]

    def _upload_document_sync(
        self,
        pdf_bytes: bytes,
        filename: str,
        title: str,
        tag_names: list[str],
        correspondent_name: str | None,
        document_type_name: str | None,
    ) -> str:
        import requests as _req
        from datetime import date as _date

        tag_ids = [self._get_or_create_sync("tags", n) for n in tag_names if n]
        correspondent_id = (
            self._get_or_create_sync("correspondents", correspondent_name)
            if correspondent_name else None
        )
        doc_type_id = (
            self._get_or_create_sync("document_types", document_type_name)
            if document_type_name else None
        )

        form_data: list[tuple[str, str]] = [
            ("title", title),
            ("created", _date.today().isoformat()),
        ]
        if correspondent_id is not None:
            form_data.append(("correspondent", str(correspondent_id)))
        if doc_type_id is not None:
            form_data.append(("document_type", str(doc_type_id)))
        for tid in tag_ids:
            form_data.append(("tags", str(tid)))

        resp = _req.post(
            f"{self.base_url}/api/documents/post_document/",
            headers=self.headers,
            data=form_data,
            files={"document": (filename, pdf_bytes, "application/pdf")},
            timeout=60,
        )
        resp.raise_for_status()
        try:
            body = resp.json()
            if isinstance(body, dict):
                return str(body.get("task_id", "ok"))
            return str(body)
        except Exception:
            return "ok"

    async def upload_document(
        self,
        pdf_bytes: bytes,
        filename: str,
        title: str,
        tag_names: list[str],
        correspondent_name: str | None = None,
        document_type_name: str | None = None,
    ) -> str:
        """Upload PDF to Paperless. Returns the task_id string."""
        import asyncio
        return await asyncio.to_thread(
            self._upload_document_sync,
            pdf_bytes, filename, title, tag_names, correspondent_name, document_type_name,
        )

    async def poll_task_result(
        self,
        upload_task_id: str,
        timeout: int = 90,
        interval: float = 3.0,
    ) -> int | None:
        """Poll Paperless /api/tasks/ until the document ID is available.

        Returns the document ID (int) on SUCCESS, or None on timeout / FAILURE.
        Paperless processes uploads asynchronously — typical delay is 5–30 s.
        """
        import asyncio
        import time

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                async with httpx.AsyncClient(headers=self.headers, timeout=10) as client:
                    resp = await client.get(
                        f"{self.base_url}/api/tasks/",
                        params={"task_id": upload_task_id},
                    )
                    resp.raise_for_status()
                    status, doc_id, _msg = parse_task(resp.json())
                    if status == "SUCCESS":
                        return doc_id
                    if status in ("FAILURE", "REVOKED"):
                        return None
            except Exception:
                pass
            await asyncio.sleep(interval)
        return None

    def _parse_document(
        self,
        raw: dict,
        tag_map: dict,
        corr_map: dict,
        dt_map: dict,
        user_map: dict | None = None,
        field_defs: dict | None = None,
    ) -> PaperlessDocument:
        """Convert raw API dict into a typed PaperlessDocument."""
        from services.custom_fields import values_of

        owner_id = raw.get("owner")
        raw["custom_fields"] = values_of(raw.get("custom_fields"), field_defs or {})
        raw.update(
            {
                "correspondent_id": raw.get("correspondent"),
                "document_type_id": raw.get("document_type"),
                "storage_path_id": raw.get("storage_path"),
                "tag_ids": list(raw.get("tags") or []),
                "tags": [tag_map.get(t, str(t)) for t in raw["tags"]],
                "correspondent": corr_map.get(raw["correspondent"]),
                "document_type": dt_map.get(raw["document_type"]),
                "owner_name": (user_map or {}).get(owner_id) if owner_id else None,
            }
        )
        return PaperlessDocument(
            **raw,
            pdf_url=f"{self.base_url}/api/documents/{raw['id']}/download/",
        )
