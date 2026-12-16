"""Loop 2 — topics (architecture §5, Phase 8): dossier build and incremental
update, topic revisits, rebuild after an analysis-version bump.

Revisits and rebuilds are backlog work: they run only inside a sweep window
and each counts one document against the window's budget. An update for a new
document is new-document work and runs any time.
"""

from __future__ import annotations

import logging
from pathlib import Path

from proactive import analysis, clock, dossiers, folder_overview, jobs, llm, prefs, users, windows
from proactive.jobs import Defer, Job, handler
from proactive.models import resolve_model
from proactive.tasks import daily

log = logging.getLogger("proactive.topics")


def _model_payload(m) -> dict:
    return {"name": m.name, "lane": m.lane, "source": m.source, "model_id": m.model_id}


async def _build_or_update(user: str, topic: str, seed: int, *, rebuild: bool = False,
                           doc_ids: list[int] | None = None) -> None:
    from proactive.internal_client import InternalUnavailable
    from proactive.internal_client import dossier as remote

    tok = users.token(user)
    if not tok:
        return
    model = resolve_model(user, tok)
    if model is None:
        raise Defer("no allowed model", 3600)
    llm.check_cloud_cap(user, model)
    existing = dossiers.load(user, topic)
    payload = None if (existing is None or rebuild) else existing.existing_payload()
    if doc_ids and existing is not None:
        payload = existing.existing_payload()  # a relook sees the saved insights too
    try:
        res = await remote(user, topic, seed, payload, _model_payload(model), doc_ids=doc_ids)
    except InternalUnavailable as exc:
        raise Defer(f"app not reachable ({exc})", 600) from exc
    if res.get("error"):
        log.info("%s: dossier %s not written: %s", user, topic, res["error"])
        if doc_ids and existing is not None and res["error"] == "no documents":
            # None of its documents is readable any more: a rescan cannot do
            # better, so it stops asking for one (night after night).
            existing.stale = ""
            existing.rescanned_docs = sorted(set(doc_ids))
            await dossiers.write(user, existing)
        return
    llm.record_cloud_doc(user, model)
    lang = prefs.get(user).content_language
    d = dossiers.from_result(user, topic, res, lang=lang, version=analysis.version(), existing=existing)
    if existing is not None and existing.stale and not doc_ids:
        # Only a rescan reads every document of the matter; an update for one
        # new letter leaves the hand changes still unread.
        d.stale = existing.stale
    if doc_ids:
        # What the rescan was given and could not read in (gone, no access,
        # beyond its newest RELOOK_MAX_DOCS): covered, not pending.
        d.rescanned_docs = sorted(set(doc_ids) - set(d.doc_ids))
    await dossiers.write(user, d)
    log.info(
        "%s: dossier %s %s — read %d document(s), %d timeline entries",
        user, topic, res.get("mode", "?"), len(res.get("read_doc_ids") or []), len(d.timeline),
    )


@handler("dossier_update", needs_llm=True)
async def dossier_update(job: Job) -> None:
    """Triage said: this document continues a longer matter."""
    await _build_or_update(job.user, job.payload["topic"], int(job.payload.get("doc_id") or 0))


@handler("dossier_relook", needs_llm=True)
async def dossier_relook(job: Job) -> None:
    """The user pressed "Relook" on a dossier: rebuild it from every document
    of the matter — its own, the ones the user added, those of its findings.
    User-requested, so it runs outside the sweep windows (and may wake the
    host, `windows.USER_REQUESTED_KINDS`). Insights and research stay."""
    d = dossiers.load(job.user, job.payload["topic"])
    if d is None:
        return
    ids = dossiers.all_doc_ids(job.user, d)
    if not ids:
        log.info("%s: relook of %s — no documents", job.user, d.topic)
        return
    await _build_or_update(job.user, d.topic, 0, doc_ids=ids)


def _in_window_or_defer() -> windows.OpenWindow:
    win = windows.current()
    if win is None:
        raise Defer("outside the sweep windows", 1800)
    if windows.processed(win.start_iso) >= win.window.max_docs:
        raise Defer("window budget used up", 1800)
    return win


@handler("dossier_build", needs_llm=True)
async def dossier_build(job: Job) -> None:
    """Full rebuild after `PROACTIVE_ANALYSIS_VERSION` was bumped."""
    win = _in_window_or_defer()
    d = dossiers.load(job.user, job.payload["topic"])
    if d is None or d.analysis_version >= analysis.version():
        return
    await _build_or_update(job.user, d.topic, d.last_doc_id, rebuild=True)
    windows.add_processed(win.start_iso, job.model_key or "dossier")


REVISIT_SCHEMA = {
    "type": "object",
    "properties": {
        "worth_finding": {"type": "boolean"},
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "urgency": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
        "recommendation": {"type": "string"},
        "evidence_quotes": {"type": "array", "items": {
            "type": "object",
            "properties": {"doc_id": {"type": "integer"}, "quote": {"type": "string"}},
            "required": ["doc_id", "quote"],
        }},
        "sources": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["worth_finding", "title", "summary", "urgency", "recommendation", "evidence_quotes", "sources"],
}

REVISIT_SYSTEM = """\
You keep watch over one matter in a person's documents. Below are the dossier \
and current web pages about the topic. Is there something NEW — a changed law, \
a better market offer, a deadline in the dossier that now matters — worth \
telling them? If not, worth_finding = false. Write in {language}. evidence_quotes: \
sentences copied exactly from the dossier's documents (with their id). sources: \
URLs of the pages below you relied on, only those.\
"""


@handler("dossier_revisit", needs_llm=True)
async def dossier_revisit(job: Job) -> None:
    """The web may have changed without a new document (architecture §5, loop 2)."""
    from i18n import language_name
    from proactive import findings, guard, scoring
    from proactive.paperless_ro import whoami
    from proactive.web import QueryRejected, WebRun

    win = _in_window_or_defer()
    user, topic = job.user, job.payload["topic"]
    tok = users.token(user)
    d = dossiers.load(user, topic)
    if not tok or d is None:
        return
    today = clock.local_now().date()
    if d.revisit_after is None or d.revisit_after > today.isoformat():
        return
    model = resolve_model(user, tok)
    if model is None:
        raise Defer("no allowed model", 3600)
    llm.check_cloud_cap(user, model)
    try:
        names = guard.user_names(await whoami(tok))
    except Exception:
        names = [user.lower()]
    run = WebRun(names=names)
    pages = []
    try:
        for hit in await run.search(f"{topic.replace('-', ' ')} {today.year}", max_results=4):
            page = await run.fetch(hit["url"])
            if page:
                pages.append((hit["url"], page))
            if len(pages) >= 2:
                break
    except QueryRejected:
        pass
    except Exception as exc:
        log.info("%s: revisit web lookup failed: %s", user, type(exc).__name__)
    lang = language_name(d.lang)
    raw = await llm.structured(
        model, user, tok,
        system=REVISIT_SYSTEM.format(language=lang),
        messages=[{"role": "user", "content": f"Today: {clock.local_now().date().isoformat()}\n\n"
                   + dossiers.render_body(d) + "\n\n" + "\n\n".join(
            f"Page {u}:\n{p[:4000]}" for u, p in pages) + f"\n\nWrite in {lang}."}],
        json_schema=REVISIT_SCHEMA, tool_name="revisit",
    )
    llm.record_cloud_doc(user, model)
    windows.add_processed(win.start_iso, model.key)
    if raw.get("worth_finding"):
        texts = {i: analysis.sidecar_text(i) or "" for i in d.doc_ids}
        rec, ev, src = scoring.validate_advice(
            str(raw.get("recommendation") or ""), raw.get("evidence_quotes") or [], raw.get("sources") or [],
            doc_texts=texts, fetched=run.fetched,
        )
        if ev:
            f = findings.Finding(
                finding_id="", kind="insight", title=str(raw.get("title") or topic)[:150], topic=topic,
                urgency=str(raw.get("urgency") or "medium"), advice=bool(rec),
                doc_ids=sorted({e["doc_id"] for e in ev}),
                evidence_hash=findings.evidence_hash([e["doc_id"] for e in ev], [e["quote"] for e in ev] + [topic]),
                analysis_version=analysis.version(), finding_key=f"revisit:{topic}:{today:%Y-%m}", lang=d.lang,
                body=findings.render_body(d.lang, summary=str(raw.get("summary") or ""), evidence=ev,
                                          sources=src, recommendation=rec),
            )
            await findings.upsert(user, f)
    d.revisit_after = dossiers.revisit_after(user, topic, today)
    await dossiers.write(user, d)


@daily.also
async def schedule_topics(user: str) -> None:
    """Nightly: rebuilds after a version bump, revisits that are due."""
    today = clock.local_now().date().isoformat()
    ver = analysis.version()
    tok = users.token(user)
    model = resolve_model(user, tok) if tok else None
    for d in dossiers.list_dossiers(user):
        if d.analysis_version < ver:
            jobs.enqueue("dossier_build", user, {"topic": d.topic}, model=model,
                         dedupe_key=f"dossier_build:{user}:{d.topic}:{ver}")
        elif d.revisit_after and d.revisit_after <= today:
            jobs.enqueue("dossier_revisit", user, {"topic": d.topic}, model=model,
                         dedupe_key=f"dossier_revisit:{user}:{d.topic}:{today}")


@handler("dossier_mark")
async def dossier_mark(job: Job) -> None:
    """One finding's mark in its dossier (queued by `reactions.react` when the
    user marks it done or dismissed, or opens it again). No model; nothing is
    written when the dossier already says so."""
    fid = str((job.payload or {}).get("finding_id") or "")
    if fid:
        await dossiers.sync_marks(job.user, fid)


MARK_BACKFILL = "dossier_mark_backfill"


@handler(MARK_BACKFILL)
async def dossier_mark_backfill(job: Job) -> None:
    """Findings marked done or dismissed before dossiers recorded it: for each
    whose dossier does not say so yet, a `dossier_mark` job. Runs at every
    worker start; once all are recorded it queues nothing."""
    from proactive import findings
    from proactive.reactions import DOSSIER_MARK, MARKED

    for user in _vault_users():
        try:
            items = findings.list_findings(user)
        except Exception:  # noqa: BLE001 — one user's broken folder must not stop the rest
            log.warning("%s: findings not readable for the dossier marks", user, exc_info=True)
            continue
        queued = 0
        for f in items:
            if f.status in MARKED and dossiers.mark_needed(user, f) is not None:
                if jobs.enqueue(DOSSIER_MARK, user, {"finding_id": f.finding_id},
                                dedupe_key=f"{DOSSIER_MARK}:{user}:{f.finding_id}:{f.status}"):
                    queued += 1
        if queued:
            log.info("%s: %d dossier mark(s) queued for findings settled earlier", user, queued)


def _vault_users() -> list[str]:
    """Every user with a findings folder — marks need no Paperless token."""
    from config.settings import settings
    from proactive.paths import findings_rel

    root = Path(settings.vault_root)
    try:
        rel = findings_rel()
        return sorted(p.name for p in root.iterdir() if p.is_dir() and (p / rel).is_dir())
    except (OSError, ValueError):
        return []


STALE_CHECK = "dossier_stale_check"
STALE_CHECK_SECONDS = 1800


@handler(STALE_CHECK)
async def dossier_stale_check(job: Job) -> None:
    """A dossier that asks for a rescan — changed by hand, or with documents of
    the matter not read in yet (`dossiers.needs_rescan`, exactly the
    navigator's "Rescan pending") — is rescanned in the night: inside a sweep
    window, every half hour, a `dossier_relook` for each — the same job as the
    button, deduplicated by its key, so a queued one is not queued twice."""
    if windows.current() is None:
        return
    for user, tok in users.eligible():
        model = resolve_model(user, tok)
        if model is None:
            continue
        for d in dossiers.needs_rescan(user):
            if not dossiers.all_doc_ids(user, d):
                continue
            if jobs.enqueue("dossier_relook", user, {"topic": d.topic}, needs_llm=True, model=model,
                            dedupe_key=dossiers.relook_key(user, d.topic)):
                log.info("%s: dossier %s — rescan queued (%s)", user, d.topic,
                         f"changed by hand since {d.stale}" if d.stale
                         else f"{len(dossiers.pending_docs(user, d))} unread document(s)")
        # A folder's overview after its dossiers changed — after their own
        # rescans, which change them again (the job waits for those).
        for folder in folder_overview.stale_folders(user):
            jobs.enqueue("folder_overview", user, {"folder": folder}, needs_llm=True, model=model,
                         dedupe_key=folder_overview.job_key(user, folder))


@handler("folder_overview", needs_llm=True)
async def folder_overview_job(job: Job) -> None:
    """Write a folder's overview (`proactive/folder_overview.py`). Queued in
    the sweep window for a stale folder, or by the user's "Build now"
    (`windows.USER_REQUESTED_KINDS`)."""
    from i18n import language_name

    user, folder = job.user, str(job.payload.get("folder") or "")
    tok = users.token(user)
    if not tok or folder not in dossiers.folders(user):
        return
    ds = folder_overview.dossiers_in(user, folder)
    if not ds or not folder_overview.is_stale(user, folder):
        return
    if any(jobs.is_pending(dossiers.relook_key(user, d.topic)) for d in ds):
        raise Defer("a dossier of the folder is being rescanned", 900)
    model = resolve_model(user, tok)
    if model is None:
        raise Defer("no allowed model", 3600)
    llm.check_cloud_cap(user, model)
    lang = prefs.get(user).content_language
    given = folder_overview.prompt(ds)
    raw = await llm.structured(
        model, user, tok,
        system=folder_overview.SYSTEM.format(language=language_name(lang)),
        messages=[{"role": "user", "content": f"Folder: {folder}\n\n{given}\n\nWrite in {language_name(lang)}."}],
        json_schema=folder_overview.SCHEMA, tool_name="folder_overview",
    )
    llm.record_cloud_doc(user, model)
    text, lines = folder_overview.validated(raw, ds, given)
    await folder_overview.write(user, folder, folder_overview.Overview(
        built=clock.local_now().date().isoformat(), built_from=folder_overview.fingerprint(ds),
        lang=lang, text=text, lines=lines))
    log.info("%s: folder overview %s — %d dossier(s), %d line(s)", user, folder, len(ds), len(lines))
