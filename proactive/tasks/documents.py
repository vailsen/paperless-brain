"""Loop 1 — documents (architecture §5): new documents and the backlog sweep.

New documents: poll Paperless with `id__gt={cursor}` (superuser token, ids
only) every `PROACTIVE_NEWDOC_POLL_SECONDS`. The first poll only sets the
cursor to the newest id — the existing archive is the sweep's job, within its
windows and budget. Each new id becomes a `doc_new` job once its text is there
(the app's sync may read it days later): analyse once, then for every eligible
user who can read it (their own token) derive their deadline findings and
(Phase 7) triage. Not budgeted.

The same poll picks up documents that were read late and that no sweep will
reach any more (`_late`), so no document stays unanalysed for good.

Backlog: the sweep (`proactive/tasks/sweep.py`) calls `process_for_user` for one
(user, document) at a time, inside the windows.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from proactive import analysis, clock, deadlines, jobs, users
from proactive.db import connect, kv_get, kv_set
from proactive.jobs import Defer, Job, handler
from proactive.models import ResolvedModel, resolve_model
from proactive.paperless_ro import TokenRejected, can_read, document, max_id_admin, newest_ids_admin

log = logging.getLogger("proactive.documents")

NEWDOC_POLL = "newdoc_poll"
DOC_NEW = "doc_new"
#: kv: new documents whose text is not there yet (a list of ids), and the late
#: ones already handed out (`{id: mtime of the sidecar}`), each once per reading.
WAITING = "docs_waiting"
LATE_TRIED = "docs_late_tried"
#: Late documents per poll; the rest follows with the next one.
LATE_BATCH = 10

#: Per-user work after the analysis (Phase 7 adds triage). Each returns whether
#: it used the LLM.
_after_analysis: list = []


def after_analysis(fn):
    """Register `async fn(user, token, analysis, doc, model) -> bool`."""
    _after_analysis.append(fn)
    return fn


def _cursor() -> int | None:
    with connect() as conn:
        r = conn.execute("SELECT last_doc_id FROM newdoc_cursor WHERE id = 1").fetchone()
    return r["last_doc_id"] if r else None


def _set_cursor(doc_id: int) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO newdoc_cursor (id, last_doc_id) VALUES (1, ?)"
            " ON CONFLICT(id) DO UPDATE SET last_doc_id = MAX(last_doc_id, excluded.last_doc_id)",
            (int(doc_id),),
        )


@handler(NEWDOC_POLL)
async def newdoc_poll(job: Job) -> None:
    cur = _cursor()
    if cur is None:
        _set_cursor(await max_id_admin())
        log.info("new-document cursor initialised at %s", _cursor())
        return
    ids = await newest_ids_admin(cur, limit=100)
    for doc_id in ids:
        if not _sidecar(doc_id).exists():
            _wait_for(doc_id)
        else:
            _enqueue_new(doc_id)
        _set_cursor(doc_id)
    if ids:
        log.info("%d new document(s) after #%s", len(ids), cur)
    late = _late(cur)
    for doc_id in late:
        _enqueue_new(doc_id)
    if late:
        log.info("%d document(s) whose text came later: %s", len(late), late)


def _enqueue_new(doc_id: int) -> None:
    jobs.enqueue(DOC_NEW, "", {"doc_id": doc_id, "first_seen": clock.now_iso()},
                 needs_llm=True, model=_operator_model(), dedupe_key=f"doc_new:{doc_id}")


def _sidecar_dir() -> Path:
    from config.settings import settings

    return Path(settings.app_path) / settings.extraction_sidecar_path


def _sidecar(doc_id: int) -> Path:
    return _sidecar_dir() / f"{int(doc_id)}.json"


def _waiting() -> list[int]:
    return json.loads(kv_get(WAITING, "[]"))


def _wait_for(doc_id: int) -> None:
    kv_set(WAITING, json.dumps(sorted({*_waiting(), int(doc_id)})))


def _late(cursor: int) -> list[int]:
    """Documents up to the new-document cursor that have a text but no analysis
    and that nothing else will reach: those that waited for their text, and
    those every user's sweep has already passed. Each once per reading, as a
    document nobody opted in can read never gets an analysis."""
    from proactive.tasks import sweep

    passed = cursor
    for user, _tok in users.eligible():
        last, finished = sweep.cursor(user)
        if not finished:
            passed = min(passed, last)
    waiting = set(_waiting())
    with connect() as conn:
        known = {r[0] for r in conn.execute(
            "SELECT doc_id FROM doc_analysis WHERE analysis_version = ?", (analysis.version(),))}
    tried = json.loads(kv_get(LATE_TRIED, "{}"))
    out = []
    for path in _sidecar_dir().glob("[0-9]*.json"):
        if not path.stem.isdigit():
            continue
        doc_id = int(path.stem)
        if doc_id in known or not (doc_id in waiting or doc_id <= passed):
            continue
        mtime = int(path.stat().st_mtime)
        if tried.get(str(doc_id)) != mtime:
            out.append((doc_id, mtime))
    out = sorted(out, reverse=True)[:LATE_BATCH]  # the newest first: their deadlines still count
    if out:
        kv_set(LATE_TRIED, json.dumps({**tried, **{str(i): m for i, m in out}}))
    if waiting & (known | {i for i, _m in out}):
        kv_set(WAITING, json.dumps(sorted(waiting - known - {i for i, _m in out})))
    return [i for i, _m in out]


def _operator_model() -> ResolvedModel | None:
    from config.proactive import proactive_settings

    cfg = proactive_settings()
    name = cfg.proactive_model_fixed or cfg.proactive_model_default
    if not name:
        return None
    return ResolvedModel(name, "local", "fixed" if cfg.proactive_model_fixed else "default", name)


async def _readers(doc_id: int) -> list[tuple[str, str, dict]]:
    """Eligible users who can read the document, with its metadata as they see it."""
    out = []
    for user, tok in users.eligible():
        try:
            if not await can_read(tok, doc_id):
                continue
            meta = await document(tok, doc_id) or {}
        except TokenRejected:
            users.token_rejected(user)
            continue
        out.append((user, tok, meta))
    return out


@handler(DOC_NEW, needs_llm=True)
async def doc_new(job: Job) -> None:
    doc_id = int(job.payload["doc_id"])
    readers = await _readers(doc_id)
    if not readers:
        return  # nobody opted in can read it — nothing to do, no LLM spent
    user0, tok0, meta0 = readers[0]
    model = _operator_model() or resolve_model(user0, tok0)
    if model is None:
        log.info("doc %s: no allowed model for %s — skipped", doc_id, user0)
        return
    try:
        a, _used = await analysis.ensure(doc_id, model, user0, tok0, doc_date=str(meta0.get("created", ""))[:10])
    except analysis.NoText:
        _wait_for(doc_id)  # the poll brings it back when it has been read
        return
    for user, tok, meta in readers:
        await per_user(user, tok, a, meta, resolve_model(user, tok) or model)


async def per_user(user: str, token: str, a: analysis.Analysis, meta: dict, model: ResolvedModel) -> bool:
    """Everything one user gets from one analysed document. Returns used_llm."""
    from proactive import prefs

    lang = prefs.get(user).content_language
    corr = meta.get("correspondent")
    await deadlines.findings_for(user, a, doc_title=str(meta.get("title") or ""), lang=lang,
                                 correspondent=corr if isinstance(corr, int) else None)
    used = False
    for fn in _after_analysis:
        used = bool(await fn(user, token, a, meta, model)) or used
    return used


async def process_for_user(user: str, token: str, doc_id: int, model: ResolvedModel) -> bool:
    """The sweep's processor: one backlog document for one user."""
    meta = await document(token, doc_id)
    if meta is None:
        return False  # no access (any more)
    try:
        a, used = await analysis.ensure(doc_id, model, user, token, doc_date=str(meta.get("created", ""))[:10])
    except analysis.NoText:
        return False  # never ingested: nothing to read
    return await per_user(user, token, a, meta, model) or used


DOC_REPROCESS = "doc_reprocess"


def reprocess_key(user: str, doc_id: int) -> str:
    return f"{DOC_REPROCESS}:{user}:{int(doc_id)}"


@handler(DOC_REPROCESS, needs_llm=True)
async def doc_reprocess(job: Job) -> None:
    """A dossier was reset: read one of its documents again, as if new — a
    fresh analysis (when the text is there to make one), then everything per
    user. User-requested, so outside the sweep windows too."""
    from proactive import users

    doc_id = int(job.payload["doc_id"])
    tok = users.token(job.user)
    if not tok:
        return
    model = resolve_model(job.user, tok)
    if model is None:
        raise Defer("no allowed model", 3600)
    if analysis.sidecar_text(doc_id) is not None:
        analysis.forget(doc_id)
    await process_for_user(job.user, tok, doc_id, model)


def install() -> None:
    from proactive.tasks import sweep

    sweep.set_processor(process_for_user)
