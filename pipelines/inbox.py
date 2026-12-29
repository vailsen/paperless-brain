"""The inbox: documents waiting with the no-ingest tag, a short analysis of
each, and filing one (docs/inbox-triage-plan.md).

- Everything runs as the user who opened the inbox, with their token: the list,
  the sources, the writes. Never the superuser, never a background grant.
- The analysis is short on purpose (about half of what arrives is deleted):
  Docling on the first two pages, always on this server's CPU, one text-only
  request to the ingestion model, the number check on found values.
- `accept` writes the fields in one PATCH and takes the tag off: the document
  is then in the reading queue. The user starts the reading (dashboard), which
  reads afresh: nothing of the analysis is reused.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field, replace

from services import inbox_store as store
from services import inbox_triage as tri

log = logging.getLogger(__name__)

PAGES = 2            # read by the analysis
QUERY_CHARS = 2000   # of the text, to find the neighbours
NEIGHBOURS = 8


def stamp(doc) -> str:
    return doc.modified.isoformat()


# ── the list ──────────────────────────────────────────────────────────────────


async def tag_id(client) -> int | None:
    """The no-ingest tag as the user sees it, or None (not set, not visible)."""
    from werkbank.settings_store import get_no_ingest_tag

    name = get_no_ingest_tag()
    if not name:
        return None
    return next((i for i, n in (await client.get_tag_map()).items() if n == name), None)


async def list_inbox(client) -> list:
    """The waiting documents the user may change, newest first."""
    tid = await tag_id(client)
    if tid is None:
        return []
    docs = await client.list_catalogue(tag_id=tid)
    return sorted((d for d in docs if d.user_can_change is not False),
                  key=lambda d: (d.added, d.id), reverse=True)


# ── the first pages ───────────────────────────────────────────────────────────

_TEXT_LOCKS: dict[int, asyncio.Lock] = {}


async def first_pages(doc, token: str, client) -> dict:
    """The first pages' text, tables and (scans) numbers with their boxes:
    from the store, else by Docling, else Paperless' own text. Raises when
    the user may not read the document."""
    from services import doc_image_service

    if await doc_image_service.visible_doc(doc.id, token) is None:
        raise PermissionError(f"document {doc.id} is not readable")
    async with _TEXT_LOCKS.setdefault(doc.id, asyncio.Lock()):
        hit = store.load_text(doc.id, stamp(doc))
        if hit is not None:
            return hit
        try:
            src = await doc_image_service.fetch_source(doc.id, token)
            if not src or not src[1]:
                raise RuntimeError("the file could not be downloaded")
            data = await _docling(src[1])
        except Exception as exc:  # noqa: BLE001 — not a PDF, or Docling failed
            log.warning("[inbox] #%s: Docling failed (%s: %s), using Paperless' text", doc.id,
                        type(exc).__name__, exc)
            full = await client.get_document(doc.id)
            data = {"source": "paperless", "total_pages": doc.page_count or 1, "tables": [], "numbers": [],
                    "pages": [{"page_number": 1, "page_text": full.content or "", "scan": False}]}
        data["modified"] = stamp(doc)
        store.save_text(doc.id, data)
        return data


async def _docling(pdf: bytes) -> dict:
    from pipelines import hybrid_read
    from services import docling_reader as dr
    from services import number_check
    from werkbank.settings_store import get_archive_language

    checks, sizes = await asyncio.to_thread(hybrid_read.precheck, pdf)
    lang = dr.ocr_lang(get_archive_language())
    out: dict = {"source": "docling", "total_pages": len(checks), "pages": [], "tables": [], "numbers": []}
    for scan, first, last in hybrid_read.runs(checks[:PAGES], PAGES):
        run = await dr.convert(pdf, first, last, scan=scan, lang=lang, local=True)
        for n in range(first, last + 1):
            if scan:
                # Before the Markdown: joining a form's rows changes the items.
                out["numbers"] += [{"page": n, "text": i.text, "box": list(i.box)}
                                   for i in number_check.number_items(run.doc, n, sizes[n - 1][1])]
            out["pages"].append({"page_number": n, "page_text": dr.page_markdown(run.doc, n), "scan": scan})
            out["tables"] += [{**t, "page_number": n} for t in dr.page_tables(run.doc, n)]
    return out


def plain_text(text: dict) -> str:
    return "\n\n".join(p["page_text"] for p in text["pages"])


# ── the sources that need no model ────────────────────────────────────────────


async def paperless_opinions(client, doc_id: int) -> dict[str, list]:
    try:
        s = await client.suggestions(doc_id)
    except Exception as exc:  # noqa: BLE001 — one source less
        log.warning("[inbox] #%s: Paperless' suggestions failed: %s", doc_id, exc)
        return {}
    out = {f: [tri.Opinion(tri.PAPERLESS, id=int(i)) for i in s[kind]] for f, kind in tri.KINDS.items()}
    out["date"] = [tri.Opinion(tri.PAPERLESS, name=d) for x in s["dates"] if (d := tri.iso_date(x))]
    return out


async def archive_opinions(client, doc_id: int, text: str, skip_tags: set[int]) -> dict[str, list]:
    """How the nearest read documents are filed — those the user can read."""
    query = text[:QUERY_CHARS].strip()
    if not query:
        return {}
    from services.clients import chroma

    async def visible() -> dict:
        return {"paperless_id": {"$in": sorted((await client.visible_ids()) - {doc_id}) or [-1]}}

    try:
        hits = (await chroma.query([query], n_results=NEIGHBOURS * 8, include=["metadatas", "distances"],
                                   where_pending=visible()))[0]
        best: dict[int, float] = {}
        for h in hits:
            pid = int(h["metadata"]["paperless_id"])
            best[pid] = min(h["distance"], best.get(pid, h["distance"]))
        near = sorted(best, key=best.get)[:NEIGHBOURS]
        docs = await client.list_documents(ids=near) if near else []
    except Exception as exc:  # noqa: BLE001
        log.warning("[inbox] #%s: neighbours failed: %s", doc_id, exc)
        return {}
    # Asked as the user, and only what was asked for counts.
    docs = sorted((d for d in docs if d.id in best), key=lambda d: best[d.id])
    out = tri.neighbour_votes([(best[d.id], {
        "correspondent": d.correspondent_id, "document_type": d.document_type_id,
        "storage_path": d.storage_path_id, "tags": d.tag_ids}) for d in docs], skip_tags)
    out["near"] = [{"id": d.id, "title": d.title or "", "pages": d.page_count or 1} for d in docs]
    return out


# ── field rules ───────────────────────────────────────────────────────────────

FOUND, AMBIGUOUS, UNFIT, LATER, NONE, SET = "found", "ambiguous", "unfit", "later", "none", "set"


def may_come_later(rule, read_pages: int, total_pages: int) -> bool:
    """Whether a rule that found nothing looks at pages the analysis did not
    read. An area reads the PDF's text layer on every page: never later."""
    from services import field_rules as fr

    if rule.by_area or total_pages <= read_pages:
        return False
    page = fr.region_page(rule, total_pages)
    return page is None or page > read_pages


async def rule_values(user: str, doc, text: dict, defs: dict, token: str) -> list[dict]:
    """What the user's active rules find in the first pages. The scope is
    left to the card: a new document has no type yet, and the rule applies
    or not by what the user chooses there."""
    from pipelines import field_fill as ff
    from services import custom_fields as cf
    from services import field_rules as fr

    data = ff.load(user)
    out = []
    for rule in ff.rules(user):
        fdef = defs.get(rule.field_id)
        if rule.state != fr.ACTIVE or fdef is None:
            continue
        free = replace(rule, scope={}, rename=False)
        try:
            words = await ff.page_words(free, doc, text, token) if fr.has_region(free) else None
            plan = ff.plan_document(free, doc, text, fdef, data, words=words)
        except Exception as exc:  # noqa: BLE001 — one rule never ends the analysis
            log.warning("[inbox] #%s: rule %s failed: %s", doc.id, rule.id, exc)
            continue
        if plan.action == ff.REMOVED:
            continue
        row = {"rule": rule.id, "rev": rule.rev, "field": rule.field_id, "name": fdef.name, "scope": rule.scope,
               "status": NONE, "value": None, "display": "", "values": [], "checked": False, "ocr": "",
               "places": [{"page": c.page, "raw": c.raw, "context": c.context, "source": c.source}
                          for c in plan.evidence[:6]]}
        if plan.action in (ff.WRITE, ff.CHANGE):
            row.update(status=FOUND, value=plan.new, display=cf.display(fdef, plan.new))
        elif plan.action in (ff.SAME, ff.MANUAL):
            row.update(status=SET, value=plan.current, display=cf.display(fdef, plan.current))
        elif plan.action == ff.UNFIT:
            row.update(status=UNFIT, display=plan.new_display)
        elif plan.action == ff.AMBIGUOUS:
            row["status"] = AMBIGUOUS
            for v in plan.competitors:
                try:
                    api = fr.to_api(v, fdef)
                except fr.Unfit:
                    continue
                row["values"].append({"value": api, "display": cf.display(fdef, api)})
        elif may_come_later(rule, len(text["pages"]), text["total_pages"]):
            row["status"] = LATER
        out.append(row)
    return out


def rule_applies(row: dict, doc, correspondent, document_type, tags: set) -> bool:
    """The rule's scope against what the card holds now."""
    from types import SimpleNamespace

    from services.field_rules import Rule

    return Rule(scope=row.get("scope") or {}).in_scope(SimpleNamespace(
        correspondent_id=correspondent, document_type_id=document_type, tag_ids=list(tags),
        custom_fields=doc.custom_fields))


def rows_to_check(rows: list[dict], text: dict) -> dict[int, list[dict]]:
    """The numbers on scan pages that hold a found value, per page."""
    from services.custom_fields import compact

    raws: dict[int, set[str]] = {}
    for r in rows:
        if r["status"] in (FOUND, AMBIGUOUS, UNFIT):
            for p in r["places"]:
                if p["page"] and p["source"] != "area" and compact(p["raw"]):
                    raws.setdefault(int(p["page"]), set()).add(compact(p["raw"]))
    out: dict[int, list[dict]] = {}
    for n in text.get("numbers") or []:
        t = compact(n["text"])
        if any(raw in t or (len(t) >= 3 and t in raw) for raw in raws.get(n["page"], ())):
            out.setdefault(n["page"], []).append(n)
    return out


def corrected(text: dict, changes: list[tuple[int, str, str]]) -> dict:
    """The text with OCR's readings replaced: (page, was, is)."""
    pages, tables = [dict(p) for p in text["pages"]], []
    for p in pages:
        for page, was, new in changes:
            if page == p["page_number"]:
                p["page_text"] = p["page_text"].replace(was, new)
    for t in text["tables"]:
        rows = []
        for row in t["rows"]:
            row = dict(row)
            for page, was, new in changes:
                if page == t["page_number"]:
                    row = {k: v.replace(was, new) if isinstance(v, str) else v for k, v in row.items()}
            rows.append(row)
        tables.append({**t, "rows": rows})
    return {**text, "pages": pages, "tables": tables}


async def check_numbers(vision, user: str, doc, text: dict, rows: list[dict], defs: dict, token: str) -> list[dict]:
    """Found values from OCR text, their lines read again by the vision model
    (`number_check`); the rules then run on the corrected text. The rows as
    they were when nothing had to be checked or the model did not answer."""
    from services import doc_image_service, number_check

    todo = rows_to_check(rows, text)
    if not todo:
        return rows
    src = await doc_image_service.fetch_source(doc.id, token)
    if not src:
        return rows
    changes: list[tuple[int, str, str]] = []
    read_pages: set[int] = set()
    for page, numbers in todo.items():
        items = [number_check.Item(n["text"], tuple(n["box"]),
                                   lambda v, p=page, was=n["text"]: changes.append((p, was, v)))
                 for n in numbers]
        res = await number_check.check_page(vision, None, src[1], page, items=items)
        if res.calls:
            read_pages.add(page)
    if not read_pages:
        return rows
    before = {r["rule"]: r["display"] for r in rows if r["status"] == FOUND}
    if changes:
        rows = await rule_values(user, doc, corrected(text, changes), defs, token)
    for r in rows:
        r["checked"] = any(p["page"] in read_pages and p["source"] != "area" for p in r["places"])
        was = before.get(r["rule"], "")
        if r["status"] == FOUND and was and was != r["display"]:
            r["ocr"] = was
    return rows


# ── one document ──────────────────────────────────────────────────────────────


@dataclass
class Names:
    """What the user can see and add, for one analysis."""

    kinds: dict[str, dict[int, str]]
    can_add: set[str]
    skip_tags: set[int]


async def names_for(client, can_add: set[str], storage_paths: dict[int, str]) -> Names:
    from services import test_docs

    tags = await client.get_tag_map()
    skip = {i for i, n in tags.items() if n == test_docs.tag_name()}
    tid = await tag_id(client)
    if tid is not None:
        skip.add(tid)
    return Names({"correspondents": await client.get_correspondent_map(),
                  "document_types": await client.get_document_types_map(),
                  "tags": {i: n for i, n in tags.items() if i not in skip},
                  "storage_paths": storage_paths}, can_add, skip)


def may_add(account: dict) -> set[str]:
    """The kinds of object Paperless lets this user create."""
    return {f for f, perm in tri.ADD_PERMISSION.items()
            if account.get("superuser") or perm in (account.get("permissions") or ())}


def merge_fields(doc, sources: list[dict[str, list]], names: Names, text: str,
                 rejected: dict[str, set[str]], similar: dict[str, list[int]] | None = None) -> dict:
    similar = similar or {}

    def ops(fld: str) -> list:
        return [o for s in sources for o in s.get(fld) or []]

    out = {
        "correspondent": tri.merge_single(
            ops("correspondent"), names.kinds["correspondents"], doc.correspondent_id, text=text,
            rejected=rejected.get("correspondent", set()), similar_ids=similar.get("correspondent", [])),
        "document_type": tri.merge_single(
            ops("document_type"), names.kinds["document_types"], doc.document_type_id,
            rejected=rejected.get("document_type", set()), similar_ids=similar.get("document_type", [])),
        "tags": tri.merge_tags(ops("tags"), names.kinds["tags"], set(doc.tag_ids), skip=names.skip_tags,
                               rejected=rejected.get("tags", set()), similar_ids=similar.get("tags", [])),
        "date": tri.merge_date(ops("date"), text=text, rejected=rejected.get("date", set())),
    }
    if names.kinds["storage_paths"]:
        out["storage_path"] = tri.merge_single(ops("storage_path"), names.kinds["storage_paths"],
                                               doc.storage_path_id, rejected=rejected.get("storage_path", set()))
    return {k: v.to_dict() for k, v in out.items()}


async def analyse(user: str, doc, token: str, client, vision, names: Names, on_step=lambda s: None) -> None:
    """One document's record: first with what needs no model, then complete."""
    from config.inbox_prompt import build
    from services.vision import _archive_language_name

    on_step("text")
    text = await first_pages(doc, token, client)
    plain = plain_text(text)
    on_step("sources")
    defs = await client.get_custom_fields()
    ours, archive, rows = await asyncio.gather(
        paperless_opinions(client, doc.id), archive_opinions(client, doc.id, plain, names.skip_tags),
        rule_values(user, doc, text, defs, token))
    rec = {"modified": stamp(doc), "stage": "code", "ai_error": "", "text_source": text["source"],
           "near": archive.get("near") or [],   # what "Archive" compared with
           "read_pages": len(text["pages"]), "total_pages": text["total_pages"], "rules": rows,
           "scan_pages": [p["page_number"] for p in text["pages"] if p["scan"]],
           "fields": merge_fields(doc, [ours, archive], names, plain, store.rejected(user, doc.id))}
    store.save_record(user, doc.id, rec)
    on_step("model")
    similar: dict[str, list[int]] = {}
    sources = [ours, archive]
    try:
        if not plain.strip():
            raise ValueError("the document has no text")
        answer = await vision.text_answer(build(
            plain, {k: list(v.values()) for k, v in names.kinds.items()}, _archive_language_name()), quick=True)
        ai = tri.ai_opinions(tri.parse_answer(answer), names.kinds, plain, names.can_add)
        similar = ai.pop("similar")
        sources.append(ai)
    except Exception as exc:  # noqa: BLE001 — the card then shows the other sources
        log.warning("[inbox] #%s: the model's part failed: %s: %s", doc.id, type(exc).__name__, exc)
        rec["ai_error"] = f"{type(exc).__name__}: {exc}"[:200]
    if not rec["ai_error"]:
        try:
            rec["rules"] = await check_numbers(vision, user, doc, text, rows, defs, token)
        except Exception as exc:  # noqa: BLE001 — OCR's reading stays, shown as not checked
            log.warning("[inbox] #%s: number check failed: %s", doc.id, exc)
    # What the user turned down while the model worked counts as well.
    rec["fields"] = merge_fields(doc, sources, names, plain, store.rejected(user, doc.id), similar)
    rec["stage"] = "done"
    store.save_record(user, doc.id, rec)


# ── the run: one per user, in the process ─────────────────────────────────────


@dataclass
class Run:
    queue: list = field(default_factory=list)   # documents still to analyse
    current: int | None = None
    step: str = ""
    error: dict[int, str] = field(default_factory=dict)
    task: asyncio.Task | None = None
    started: float = 0.0


_RUNS: dict[str, Run] = {}


def run_of(user: str) -> Run:
    return _RUNS.setdefault(user, Run())


async def warm_model(user: str, token: str) -> None:
    """Load the ingestion model when the analysis is started: it reads the
    first pages meanwhile. Does nothing for a cloud model, a loaded one or a busy host."""
    from services import chat_warm_up
    from services.vision import OllamaVisionClient, OpenAICompatibleVisionClient, build_vision_client
    from services.model_registry import get_by_name
    from services.user_prefs import bind_user
    from werkbank.settings_store import get_ingest_model_name

    try:
        bind_user(user)
        vision = build_vision_client(user, token)
        if isinstance(vision, OllamaVisionClient):
            entry = {"backend": "ollama", "lane": "local", "base_url": vision.base_url, "model": vision.model}
        elif isinstance(vision, OpenAICompatibleVisionClient):
            entry = get_by_name(get_ingest_model_name(), user, token)
        else:
            return
        await chat_warm_up.warm(entry, vision, user, purpose="ingest")
    except Exception:  # noqa: BLE001 — the analysis itself reports a broken model
        log.info("[inbox] loading the model failed", exc_info=True)


def needs_analysis(user: str, doc) -> bool:
    rec = store.record(user, doc.id, stamp(doc))
    return rec is None or rec.get("stage") != "done"


def ensure(user: str, token: str, client, account: dict, docs: list) -> Run:
    """Analyse what is missing or outdated, one document after the other,
    in the order given. A running task takes the new list over."""
    run = run_of(user)
    run.queue = [d for d in docs if d.id != run.current and needs_analysis(user, d)]
    if run.queue and (run.task is None or run.task.done()):
        run.error.clear()
        run.task = asyncio.create_task(_work(user, token, client, account, run))
    return run


def refresh(user: str, docs: list) -> None:
    """Give a waiting run the documents as they are now; what is gone leaves it.
    Starts nothing: the user does (`ensure`)."""
    run, now = run_of(user), {d.id: d for d in docs}
    run.queue = [now[d.id] for d in run.queue if d.id in now]


def skip(user: str, doc_id: int) -> None:
    """The user is done with this document: no analysis for it."""
    run = run_of(user)
    run.queue = [d for d in run.queue if d.id != doc_id]


def retry(user: str, token: str, client, account: dict, doc) -> Run:
    """Analyse this document again, next. Docling's text of an unchanged file
    is the same and stays; Paperless' own text was a way out, so Docling
    tries again."""
    text = store.load_text(doc.id, stamp(doc))
    if text and text.get("source") == "paperless":
        store.forget_text(doc.id)
    data = store.load(user)["docs"].get(str(doc.id))
    if data:
        store.save_record(user, doc.id, {**data, "stage": "code", "ai_error": ""})
    run = run_of(user)
    run.error.pop(doc.id, None)
    return ensure(user, token, client, account, [doc] + [d for d in run.queue if d.id != doc.id])


async def _work(user: str, token: str, client, account: dict, run: Run) -> None:
    from services.user_prefs import bind_user
    from services.vision import build_vision_client

    bind_user(user)
    try:
        vision = build_vision_client(user, token)
        paths = await client.named("storage_paths") or {}
        while run.queue:
            doc = run.queue.pop(0)
            run.current, run.started = doc.id, time.time()

            def step(s: str) -> None:
                run.step = s

            try:
                # Asked per document (cached a minute): an object created for
                # one is an existing one for the next.
                names = await names_for(client, may_add(account), paths)
                await analyse(user, doc, token, client, vision, names, step)
            except Exception as exc:  # noqa: BLE001 — one document never ends the run
                log.warning("[inbox] #%s: analysis failed", doc.id, exc_info=True)
                run.error[doc.id] = f"{type(exc).__name__}: {exc}"[:200]
            run.current, run.step = None, ""
    except Exception as exc:  # noqa: BLE001
        log.warning("[inbox] the run for %s ended", user, exc_info=True)
        for d in run.queue:
            run.error[d.id] = f"{type(exc).__name__}: {exc}"[:200]
        run.queue.clear()
    finally:
        run.current, run.step = None, ""


# ── accept ────────────────────────────────────────────────────────────────────


@dataclass
class Choice:
    """What the card holds. An existing object is its id, a new one its name,
    None is nothing."""

    correspondent: int | str | None
    document_type: int | str | None
    storage_path: int | None
    created: str
    tags: list[int | str]
    tags_removed: set[int] = field(default_factory=set)
    #: {field id: API value or ... (take it off)} and what the card saw there.
    fields: dict[int, object] = field(default_factory=dict)
    fields_seen: dict[int, object] = field(default_factory=dict)
    fills: list[dict] = field(default_factory=list)      # `field_fill.record_filed`
    cleared: list[int] = field(default_factory=list)
    #: {"owner": id | None, "permissions": {...}}; None = leave as it is.
    access: dict | None = None
    new_access: dict | None = None                       # for the objects created


#: What became of the document.
QUEUED, UNREADABLE, TAG_KEPT = "queued", "unreadable", "tag_kept"

_ENDPOINT = {"correspondent": "correspondents", "document_type": "document_types", "tags": "tags"}
_ACCEPT_LOCKS: dict[str, asyncio.Lock] = {}


async def _resolve(client, kind: str, value, access: dict | None) -> int | None:
    """The id of a chosen object; a new name that exists by now is that one."""
    if value is None or isinstance(value, int):
        return value
    have = await {"correspondent": client.get_correspondent_map, "document_type": client.get_document_types_map,
                  "tags": client.get_tag_map}[kind]()
    oid = tri.exact(value, have)
    if oid is not None:
        return oid
    if not access:
        raise ValueError("no owner given for a new object")
    return await client.create_object(_ENDPOINT[kind], value, owner=access.get("owner"),
                                      permissions=access.get("permissions"))


async def accept(user: str, client, doc, choice: Choice) -> str:
    """File the document; it then waits in the reading queue. Raises `DocumentChanged`,
    `FieldConflict` or `PaperlessRefused` with nothing written to it (an
    object created before that stays; the card then finds it existing)."""
    from pipelines import field_fill
    from services.paperless import DocumentChanged, same_instant

    async with _ACCEPT_LOCKS.setdefault(user, asyncio.Lock()):
        tid = await tag_id(client)
        if tid is None:
            raise ValueError("the no-ingest tag is not visible")
        # Before anything is created: a changed document leaves no new objects behind.
        state = await client.document_state(doc.id)
        if not same_instant(state.get("modified"), stamp(doc)):
            raise DocumentChanged(doc.id)
        if any(isinstance(v, str) for v in [choice.correspondent, choice.document_type, *choice.tags]):
            client.invalidate_maps()
        payload: dict = {
            "correspondent": await _resolve(client, "correspondent", choice.correspondent, choice.new_access),
            "document_type": await _resolve(client, "document_type", choice.document_type, choice.new_access),
        }
        tags = {await _resolve(client, "tags", t, choice.new_access) for t in choice.tags}
        if choice.storage_path != doc.storage_path_id:
            payload["storage_path"] = choice.storage_path
        if choice.created:
            payload["created"] = choice.created
        if choice.access is not None:
            payload["owner"] = choice.access.get("owner")
            payload["set_permissions"] = choice.access.get("permissions")
        stored = await client.file_document(
            doc.id, modified=stamp(doc), payload=payload, tags_add=tags - {tid},
            tags_remove=set(choice.tags_removed) | {tid},
            field_changes=choice.fields, field_expect=choice.fields_seen)
        await field_fill.record_filed(user, doc.id, choice.fills, choice.cleared)
        store.forget(user, doc.id)
        run = run_of(user)
        run.queue = [d for d in run.queue if d.id != doc.id]
        if tid in (stored.get("tags") or []):
            return TAG_KEPT   # a tag below it is still set: Paperless keeps the parent
        return await _queue(client, doc)


async def delete(user: str, client, doc) -> None:
    """Move the document to Paperless' trash. Raises `DocumentChanged` or
    `PaperlessRefused` with nothing deleted."""
    async with _ACCEPT_LOCKS.setdefault(user, asyncio.Lock()):
        await client.delete_document(doc.id, modified=stamp(doc))
        store.forget(user, doc.id)
        skip(user, doc.id)


async def _queue(client, doc) -> str:
    """Leave the document to the reading queue: without the tag and outside
    the index it is new (`ingest_job.candidates`). The user starts the reading."""
    from pipelines import ingest_job
    from pipelines.delete import delete_document
    from services.clients import chroma, sidecar_service, thumbnail_service

    try:
        # Read once and put back into the inbox: its entry describes it as it
        # was before this filing, and would keep it out of the queue.
        if doc.id in await ingest_job.indexed_ids():
            await delete_document(doc.id, chroma, sidecar_service, thumbnail_service)
    except Exception:  # noqa: BLE001 — filed it is
        log.warning("[inbox] #%s: removing the old index entry failed", doc.id, exc_info=True)
    return QUEUED if doc.id in await client.readable_ids([doc.id]) else UNREADABLE


# ── owner and permissions ─────────────────────────────────────────────────────


def may_set_access(account: dict, owner: int | None) -> bool:
    """Paperless lets the owner (or a superuser) change owner and
    permissions, and anyone who may change it those of a document without owner."""
    return bool(account.get("superuser")) or owner is None or owner == account.get("id")


def may_delete(account: dict, owner: int | None) -> bool:
    """Deleting needs the global right and, on a document that belongs to
    someone else, more than the change right: Paperless refuses that."""
    return bool(account.get("superuser")) or (
        "delete_document" in (account.get("permissions") or ()) and owner in (None, account.get("id")))


def still_visible(account: dict, access: dict) -> bool:
    """Whether the user can read an object with this owner and permissions."""
    owner, perms = access.get("owner"), access.get("permissions") or {}
    if account.get("superuser") or owner is None or owner == account.get("id"):
        return True
    for kind in ("view", "change"):   # a change right includes the view right
        p = perms.get(kind) or {}
        if account.get("id") in (p.get("users") or []) or set(account.get("groups") or []) & set(p.get("groups") or []):
            return True
    return False
