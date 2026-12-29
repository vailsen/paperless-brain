"""The ingestion run the dashboard starts (docs/hybrid-ingestion-plan.md,
"Ingestion control").

The user picks in the reading dialog what is read — new documents, outdated or
any already-read ones (with the admin's re-ingest grant), a profile per document — and this runs it in
the background of the app process: it outlives the page that started it, and a
restart forgets it (what was read is read, the rest is simply still new).

- **A run ingests only what its user can see.** The dialog lists the user's own
  catalogue (`candidates`), and `start` asks Paperless again (`readable_ids`)
  before anything is read. Removing documents Paperless no longer has stays
  global: it reveals nothing.
- One run at a time in the app, never beside another (`sync_state.is_running`).
  Its log and progress are its user's; another user sees only that one runs.
- After the documents, the steps a sync always took: the deadline review, the
  text write-back, the title renames, the field rules, the index rebuild —
  each by the starting user's own preferences.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass

log = logging.getLogger(__name__)


@dataclass
class Item:
    doc_id: int
    profile_id: str
    redo: bool = False          # outdated: removed from the index first
    pages: int | None = None
    title: str = ""


#: One activity sample a second, this many kept (the run view shows the last minutes).
SAMPLES_MAX = 1800

_JOB: dict = {
    "running": False, "stop": False, "user": "", "total": 0, "done": 0, "failed": 0,
    "current": None, "current_title": "", "current_started": 0.0, "started": 0.0,
    "finished": 0, "log": deque(maxlen=400), "seq": 0, "eta": 0.0, "removed": 0,
    "ingested": 0, "read": 0, "embed_waiting": 0,
    # For the run view (app_ui/ingest_control.py): one entry per document, and
    # a sample per second of what works — `docs` and `samples` stay after the
    # run until the next one starts.
    "docs": [], "samples": deque(maxlen=SAMPLES_MAX), "tps": None, "phase_started": 0.0,
    "llm": "", "embedder": "", "eta_rest": 0.0, "eta_cur": 0.0,
}

#: Documents read and waiting to be embedded, at most: past it the reading
#: waits (each holds its PDF and pages in memory).
EMBED_QUEUE_MAX = 3
#: Docling conversions running ahead of the reading (`hybrid_read.DoclingAhead`).
_AHEADS: list = []
_TASK: list = [None]


def _log(msg: str) -> None:
    _JOB["log"].append(f"[{time.strftime('%H:%M:%S')}] {msg}")
    _JOB["seq"] += 1


def state(username: str) -> dict:
    """The run as `username` may see it: another user's run is only "busy"."""
    if _JOB["user"] != username:
        return {"running": False, "busy": _JOB["running"], "mine": False, "log": [], "seq": 0,
                "total": 0, "done": 0, "failed": 0, "current": None, "current_title": "",
                "eta": 0.0, "finished": _JOB["finished"]}
    j = {k: v for k, v in _JOB.items() if k not in ("log", "docs", "samples")}
    j["log"] = list(_JOB["log"])
    j["docs"] = [{**d, "phases": [list(p) for p in d.get("phases") or []],
                  "ahead": [list(p) for p in d.get("ahead") or []]} for d in _JOB["docs"]]
    # Counts down while a document is read: the documents after it, plus what
    # is left of this one's estimate (it stood still on the last document).
    if _JOB["running"] and _JOB["current"]:
        left = _JOB["eta_cur"] - (time.monotonic() - _JOB["current_started"])
        j["eta"] = _JOB["eta_rest"] + max(0.0, left)
    j["samples"] = list(_JOB["samples"])
    j["busy"] = j["running"]
    j["mine"] = True
    return j


def request_stop(username: str) -> bool:
    if _JOB["running"] and _JOB["user"] == username:
        _JOB["stop"] = True
        _log("Stop requested — finishing the current document…")
        return True
    return False


# ── what the dialog lists ─────────────────────────────────────────────────────


async def indexed_ids() -> set[int]:
    """Documents with chunks in the active index."""
    from services.clients import chroma

    rows = await chroma.get(where={"chunk_index": {"$eq": 0}}, include=["metadatas"])
    return {int(r["metadata"]["paperless_id"]) for r in rows if r.get("metadata", {}).get("paperless_id") is not None}


async def candidates(client) -> dict:
    """{"new": rows, "outdated": rows, "read": rows, "inbox": rows} of the documents `client`
    (the user's own, scoped) can see. A row: id, title, created, pages,
    correspondent. Also "inbox": the documents held back by the no-ingest tag
    that the user may change (`pipelines/inbox.py`). Outdated and read rows also version, profile, extractor,
    vision_pages, read_on, scan_score. "read" is every document with a sidecar
    (outdated ones included): the overview, and what may be read again.
    "leftover" is a number: what `remove_leftovers` would take out."""
    from config.extraction_rules import PROMPT_VERSION
    from pipelines import reingest
    from werkbank.settings_store import get_no_ingest_tag

    docs = await client.list_catalogue()
    skip_tag = get_no_ingest_tag()
    have = await indexed_ids()

    def _row(d) -> dict:
        return {"id": d.id, "title": d.title or "", "created": str(d.created or "")[:10],
                "pages": d.page_count, "correspondent": d.correspondent or ""}

    new = [_row(d) for d in docs if d.id not in have and not (skip_tag and skip_tag in (d.tags or []))]
    inbox = [_row(d) for d in docs if skip_tag and skip_tag in (d.tags or []) and d.user_can_change is not False]
    by_id = {d.id: d for d in docs}
    outdated, read = [], []
    for r in await asyncio.to_thread(reingest.overview, PROMPT_VERSION, set(by_id)):
        row = _row(by_id[r["id"]])
        row.update(version=r["version"], profile=r["profile"], profile_name=r["profile_name"],
                   extractor=r.get("extractor", "vision"), pages=row["pages"] or r["pages"],
                   vision_pages=r.get("vision_pages"), read_on=r.get("read_on", ""),
                   scan_score=r.get("scan_score"), outdated=r["outdated"])
        read.append(row)
        if r["outdated"]:
            outdated.append(row)
    for rows in (new, outdated, read):
        rows.sort(key=lambda r: r["created"], reverse=True)
    try:
        leftover = len(have - await _belongs())
    except Exception as exc:  # noqa: BLE001 — the lists stand without the number
        log.warning("counting leftover documents failed: %s", exc)
        leftover = 0
    return {"new": new, "outdated": outdated, "read": read, "inbox": inbox, "leftover": leftover}


async def _belongs() -> set[int]:
    """Every document that may be in the index: all of Paperless (superuser,
    ids only) but those with the no-ingest tag — `check_sync_state`'s rule."""
    from pipelines.inbox import tag_id
    from services.clients import paperless

    ids = await paperless.visible_ids_fresh()
    tid = await tag_id(paperless)
    return ids if tid is None else ids - {d.id for d in await paperless.list_catalogue(tag_id=tid)}


async def _drop_leftovers() -> list[int]:
    """Take out of the index what Paperless no longer has or what got the
    no-ingest tag again (global: it reveals nothing). The ids removed."""
    from pipelines.delete import delete_document
    from pipelines.paperless_db_sync import check_sync_state
    from services.clients import chroma, paperless, sidecar_service, thumbnail_service

    gone = (await check_sync_state(paperless, chroma)).deleted_ids
    for doc_id in gone:
        await delete_document(doc_id, chroma, sidecar_service, thumbnail_service)
    return gone


async def remove_leftovers() -> int | None:
    """What every run does first, on its own: with nothing new to read no run
    can be started. How many were removed, or None while a run is going."""
    from config.settings import settings
    from services import sync_state
    from services.clients import cross_ref_index, sidecar_service

    if _JOB["running"] or sync_state.is_running[0]:
        return None
    sync_state.is_running[0] = True
    try:
        gone = await _drop_leftovers()
        if gone:
            sidecar_service.create_index_file()
            cross_ref_index.rebuild(str(settings.app_path / settings.extraction_sidecar_path))
        return len(gone)
    finally:
        sync_state.is_running[0] = False


# ── the run ───────────────────────────────────────────────────────────────────


async def start(items: list[Item], username: str, token: str, client) -> str | None:
    """Start the run; None, or why not ("running" / "empty" / "denied").
    `client` is the user's own Paperless client: only what it can read now is
    read, whatever the page sent. Outdated items need the re-ingest grant."""
    from pipelines import reingest
    from services import sync_state

    if _JOB["running"] or sync_state.is_running[0]:
        return "running"
    if any(i.redo for i in items) and not reingest.granted(username):
        return "denied"
    allowed = await client.readable_ids([i.doc_id for i in items]) if items else set()
    items = [i for i in items if i.doc_id in allowed]
    if not items:
        return "empty"
    if _JOB["running"] or sync_state.is_running[0]:   # started while we asked Paperless
        return "running"
    from services.vision import build_vision_client

    # Built here, in the user's session: a cloud model's key is readable only
    # with their token (`build_vision_client`).
    vision = build_vision_client(username, token)
    _JOB.update(running=True, stop=False, user=username, total=len(items), done=0, failed=0,
                current=None, current_title="", started=time.monotonic(), eta=0.0, removed=0,
                ingested=0, read=0, embed_waiting=0, tps=None, eta_rest=0.0, eta_cur=0.0,
                llm=getattr(vision, "model", "") or "", embedder=_embedder_name())
    _JOB["log"].clear()
    _JOB["samples"].clear()
    _JOB["docs"] = [{"id": i.doc_id, "title": i.title, "pages": i.pages, "redo": i.redo,
                     "state": "waiting", "step": ""} for i in items]
    sync_state.is_running[0] = True
    sync_state.stop_requested[0] = False
    _TASK[0] = asyncio.create_task(_run(items, username, token, client, vision))
    return None


def _embedder_name() -> str:
    try:
        from services import embedding_registry

        return embedding_registry.active_model().get("name") or ""
    except Exception:  # noqa: BLE001
        return ""


def phase_of(step: str) -> str:
    """What a reading step keeps busy: "docling" (the Docling server), "model"
    (the model host), or "" (downloading, nothing yet)."""
    s = (step or "").strip().lower()
    if not s or s.startswith(("profile", "with the reading hint")):
        return ""
    if s.startswith("docling"):
        return "docling"
    return "model"


def _doc(doc_id: int) -> dict:
    for d in _JOB["docs"]:
        if d["id"] == doc_id:
            return d
    d = {"id": doc_id, "title": "", "state": "waiting", "step": ""}
    _JOB["docs"].append(d)
    return d


def _phase(d: dict, kind: str) -> None:
    """Close the document's open phase and open `kind` ("" = none): the run
    view colours each document's bar by them."""
    now = time.time()
    phases = d.setdefault("phases", [])
    if phases and phases[-1][2] is None:
        if phases[-1][0] == kind:
            return
        phases[-1][2] = now
    if kind:
        phases.append([kind, now, None])


def _doc_logger(d: dict):
    """The run's log, and the document's current step and phase for the run view."""
    def _f(msg: str) -> None:
        _log(msg)
        m = msg.strip().rstrip("…").strip()
        if m and not m.startswith("embedding"):
            d["step"] = m
    return _f


def _reporter(d: dict):
    """Where the document stands (`services.ingest_progress`): its sub-step
    for the run view, and the phase its bar is coloured by."""
    def _f(step: dict) -> None:
        d["sub"] = step
        _phase(d, step.get("kind") or "")
    return _f


async def _sampler(vision) -> None:
    """Once a second while the run works: which lane is busy, and the model
    host's requests in flight (`inference_activity`, every process's)."""
    from services import inference_activity

    host = inference_activity.host_of(getattr(vision, "base_url", "") or "")
    while _JOB["running"]:
        reading = next((d for d in _JOB["docs"] if d["state"] == "reading"), None)
        sub_kind = ((reading or {}).get("sub") or {}).get("kind")
        snap = inference_activity.snapshot(host) if host else {"running": [], "last": None}
        # Docling converting a later document meanwhile (`DoclingAhead`).
        ahead = any(a.converting for a in _AHEADS)
        if snap.get("last"):
            _JOB["tps"] = snap["last"].get("tps")
        _JOB["samples"].append((
            round(time.time(), 1),
            ({"llm": "model"}.get(sub_kind, sub_kind) if sub_kind else
             phase_of(reading["step"]) if reading else ""),
            any(d["state"] == "embedding" for d in _JOB["docs"]),
            len(snap.get("running") or []),
            ahead,
        ))
        await asyncio.sleep(1.0)


def _stopped() -> bool:
    from services import sync_state

    return _JOB["stop"] or sync_state.stop_requested[0]


def _eta(items: list[Item], done: int) -> float:
    from services import ingest_profiles, ingest_stats

    rest = []
    for it in items[done:]:
        p = ingest_profiles.get_profile(it.profile_id) or ingest_profiles.active()
        rest.append((it.pages, p.id, p.mode))
    return ingest_stats.estimate(rest)[0] if rest else 0.0


async def _run(items: list[Item], username: str, token: str, client, vision) -> None:
    from config.settings import settings
    from pipelines.delete import delete_document
    from pipelines.ingest import ingest_document
    from services import ingest_profiles, ingest_progress, sync_state
    from services.clients import (chroma, cross_ref_index, paperless, sidecar_service,
                                  thumbnail_service)
    from services.user_prefs import bind_user, get_pref

    # Preferences are read by name from here on: the page may be long gone.
    bind_user(username)
    model = getattr(vision, "model", "") or "?"
    base = getattr(vision, "base_url", "")
    _log(f"Ingestion started — {len(items)} document(s), model {model}" + (f" @ {base}" if base else ""))

    async def _warm() -> None:
        # The model loads (and a sleeping host wakes) while Docling converts
        # the first document, not when its first page reaches the model.
        secs = await vision.warm_up()
        if secs is not None:
            _log(f"Model {model} ready after {secs:.0f} s")

    warm = asyncio.create_task(_warm())
    try:
        try:
            for doc_id in await _drop_leftovers():
                _JOB["removed"] += 1
                _log(f"Removed #{doc_id} (deleted in Paperless, or back in the inbox)")
        except Exception as exc:  # noqa: BLE001
            _log(f"  ✗ Checking for deleted documents: {exc}")

        _JOB["eta"] = _eta(items, 0)
        ingested: list[int] = []
        # Two queues, so neither waits for the other: reading (Docling and the
        # model, on the model host when configured) goes on with the next
        # document while this server embeds and stores the last one. A stop
        # ends the reading; what is already read is still embedded.
        to_store: asyncio.Queue = asyncio.Queue(maxsize=EMBED_QUEUE_MAX)

        # Docling reads ahead (admin setting, docling-serve only): the next
        # document's conversion runs while the model reads this one.
        from pipelines import hybrid_read
        from services import docling_reader
        from werkbank import settings_store as ws

        use_ahead = ws.get_docling_ahead() and bool(docling_reader.endpoint())
        ahead_lang = docling_reader.ocr_lang(ws.get_archive_language()) if use_ahead else ""
        aheads: dict[int, hybrid_read.DoclingAhead] = {}

        def _profile_of(it: Item):
            return ingest_profiles.get_profile(it.profile_id) or ingest_profiles.active()

        def _ahead(idx: int, after) -> hybrid_read.DoclingAhead | None:
            """Start reading item `idx` ahead (0-based), after `after`'s conversions."""
            if not use_ahead or idx >= len(items) or getattr(_profile_of(items[idx]), "mode", "") != "hybrid":
                return None
            doc_id = items[idx].doc_id
            a = hybrid_read.DoclingAhead(lang=ahead_lang, after=after,
                                         fetch=lambda: paperless.download_document(doc_id))
            _AHEADS.append(a)
            # Its conversions show in the document's row (run view).
            _doc(doc_id)["ahead"] = a.spans
            return a

        async def _reader() -> None:
            try:
                await _read_all()
            finally:
                for a in _AHEADS:
                    a.cancel()
                _AHEADS.clear()

        async def _read_all() -> None:
            if use_ahead:
                _log("Docling reads ahead: the next document is converted while the model reads this one")
            for i, it in enumerate(items, 1):
                if _stopped():
                    _log("⏹ Stopped")
                    break
                profile = _profile_of(it)
                cur = aheads.pop(i - 1, None) or _ahead(i - 1, None)
                if i < len(items):
                    nxt = _ahead(i, cur)
                    if nxt is not None:
                        aheads[i] = nxt
                _JOB.update(current=it.doc_id, current_title=it.title, current_started=time.monotonic())
                d = _doc(it.doc_id)
                d.update(state="reading", step="", read_start=time.time(), profile=profile.name)
                _JOB["eta_rest"] = _eta(items, i)
                _JOB["eta_cur"] = _eta([it], 0)
                verb = "Re-ingesting" if it.redo else "Ingesting"
                _log(f"{verb} #{it.doc_id} ({i}/{len(items)}) — profile \"{profile.name}\"…")
                try:
                    if it.redo:
                        await delete_document(it.doc_id, chroma, sidecar_service, thumbnail_service)
                    tok = ingest_progress.bind(_reporter(d))
                    try:
                        res = await ingest_document(it.doc_id, paperless, chroma, vision, sidecar_service,
                                                    thumbnail_service, log=_doc_logger(d), profile=profile,
                                                    defer_store=True, docling_ahead=cur)
                    finally:
                        ingest_progress.bind(None)
                        del tok
                        if cur is not None:
                            # Done with it: whatever it still holds frees the
                            # next document's turn at docling-serve.
                            cur.cancel()
                            if cur in _AHEADS:
                                _AHEADS.remove(cur)
                    _JOB["read"] += 1
                    _JOB["embed_waiting"] += 1
                    _phase(d, "")
                    d.update(state="queued", step="", sub=None, read_end=time.time(), pages=res.get("pages"),
                             routes=res.get("routes"), chunks=res.get("chunks"))
                    await to_store.put((i, it, res["store"]))
                except Exception as exc:  # noqa: BLE001 — one document never ends the run
                    _JOB["failed"] += 1
                    _JOB["done"] += 1
                    _phase(d, "")
                    d.update(state="failed", read_end=time.time(), error=str(exc)[:200])
                    _log(f"  ✗ #{it.doc_id}: {exc}")
                    log.warning("ingest #%s failed: %s", it.doc_id, exc)
                _JOB["eta"] = _eta(items, i)
                await asyncio.sleep(0)
            _JOB.update(current=None, current_title="")
            await to_store.put(None)

        async def _storer() -> None:
            while (job := await to_store.get()) is not None:
                _i, it, store = job
                d = _doc(it.doc_id)
                d.update(state="embedding", embed_start=time.time())
                _phase(d, "embed")
                ingest_progress.bind(_reporter(d))
                try:
                    await store()
                    _phase(d, "")
                    d.update(state="done", sub=None, embed_end=time.time())
                    _log(f"  ✓ #{it.doc_id}")
                    ingested.append(it.doc_id)
                    _JOB["ingested"] += 1
                    if get_pref("rename_titles", False) and not it.redo:
                        # Queued now: a run stopped before its rename step leaves
                        # these to the next one.
                        from pipelines.title_rename import enqueue as _rename_enqueue

                        await _rename_enqueue([it.doc_id])
                except Exception as exc:  # noqa: BLE001
                    _JOB["failed"] += 1
                    _phase(d, "")
                    d.update(state="failed", embed_end=time.time(), error=str(exc)[:200])
                    _log(f"  ✗ #{it.doc_id} (embedding): {exc}")
                    log.warning("ingest #%s store failed: %s", it.doc_id, exc)
                _JOB["embed_waiting"] -= 1
                _JOB["done"] += 1

        sampler = asyncio.create_task(_sampler(vision))
        try:
            await asyncio.gather(_reader(), _storer())
        finally:
            # Stopped one sample later by `running`; cancelled here so a test
            # or a failed run leaves no task behind.
            sampler.cancel()
        _JOB.update(current=None, current_title="")
        await _after(username, token, client, vision, ingested)
        try:
            sidecar_service.create_index_file()
            cross_ref_index.rebuild(str(settings.app_path / settings.extraction_sidecar_path))
            _log("Index updated")
        except Exception as exc:  # noqa: BLE001
            _log(f"  ✗ Index: {exc}")
        _log("⏹ Ingestion stopped" if _stopped() else "✅ Ingestion complete")
        if (ingested or _JOB["removed"]) and not _stopped():
            try:
                from i18n import get_translator
                from proactive.notify import enqueue_event

                _ = get_translator()   # the user's language: bound above
                # TODO i18n-plural
                enqueue_event(username, "sync", "/", _("{new} new, {removed} removed").format(
                    new=len(ingested), removed=_JOB["removed"]))
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001
        _log(f"❌ Error: {exc}")
    finally:
        if not warm.done():
            warm.cancel()
        _JOB.update(running=False, stop=False, current=None, current_title="", eta=0.0,
                    finished=_JOB["finished"] + 1)
        sync_state.is_running[0] = False
        sync_state.stop_requested[0] = False


async def _after(username: str, token: str, client, vision, ingested: list[int]) -> None:
    """The steps a sync always took after reading, by the user's preferences.
    Stopped: skipped (each is one more model run); the index is still rebuilt."""
    from services.clients import sidecar_service
    from services.user_prefs import get_pref

    if _stopped():
        return
    # The deadline review: drops content-free and duplicate deadlines before
    # the index is rebuilt (verdicts persist; only new actions hit the model).
    try:
        from services import model_choices as _mc

        review_model = _mc.get(username, "dream_model", token)
        if review_model:
            from services.action_review import collect_actions, review_actions
            from werkbank.llm_lane import create_llm

            acts = collect_actions(sidecar_service.extr_path)
            _log(f"Reviewing deadlines/actions ({len(acts)} total) with {review_model}…")
            n_rev, n_drop = await review_actions(sidecar_service.extr_path, acts,
                                                 create_llm(review_model, username, token))
            _log(f"  ✓ {n_rev} newly reviewed · {n_drop} discarded")
        else:
            _log("Deadline review skipped (no model configured under Settings > Memory maintenance)")
    except Exception as exc:  # noqa: BLE001
        _log(f"  ✗ Deadline review failed: {exc}")

    # The text write-back, with the user's own client (write permission per document).
    if get_pref("push_text_to_paperless", False) and not _stopped():
        try:
            from pipelines.text_push import push_vision_texts

            n_push, n_fail = await push_vision_texts(client, sidecar_service, log=_log)
            _log(f"  ✓ {n_push} text(s) pushed · {n_fail} failed")
        except Exception as exc:  # noqa: BLE001
            _log(f"  ✗ Text push failed: {exc}")

    # Titles of the documents runs ingested (this one's and a stopped one's).
    from pipelines.title_rename import queued as _rename_queued

    to_rename = _rename_queued() if get_pref("rename_titles", False) else []
    if to_rename and not _stopped():
        try:
            from pipelines.rechunk import after_rename
            from pipelines.title_rename import DEFAULT_TEMPLATE, rename_documents

            _log(f"Renaming {len(to_rename)} new document(s)…")
            n_ren, n_fail = await rename_documents(
                client, sidecar_service, vision.describe_for_title,
                get_pref("rename_title_template", DEFAULT_TEMPLATE) or DEFAULT_TEMPLATE,
                doc_ids=to_rename, log=_log, should_stop=_stopped, on_renamed=after_rename,
            )
            _log(f"  ✓ {n_ren} renamed · {n_fail} failed")
        except Exception as exc:  # noqa: BLE001
            _log(f"  ✗ Renaming failed: {exc}")

    # Field rules: every user with active rules gets the documents read (no model).
    if not _stopped():
        try:
            from pipelines.field_fill import catch_up_after_sync, user_client

            await catch_up_after_sync(username or None, user_client(token) if token else None)
        except Exception as exc:  # noqa: BLE001
            _log(f"  ✗ Field rules: {exc}")
