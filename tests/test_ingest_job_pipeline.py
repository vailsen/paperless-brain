"""The reading run's two queues (pipelines/ingest_job.py): the next document is
read while the last one is embedded, and a stop still stores what was read."""

import asyncio
import sys
import types

import pytest

from pipelines import ingest_job


class _Idx:
    def rebuild(self, *_a):
        pass


class _Sidecars:
    extr_path = "/nonexistent"

    def create_index_file(self):
        pass


@pytest.fixture
def run_env(monkeypatch):
    events: list[str] = []
    clients = types.ModuleType("services.clients")
    clients.chroma = clients.paperless = clients.thumbnail_service = object()
    clients.sidecar_service = _Sidecars()
    clients.cross_ref_index = _Idx()
    monkeypatch.setitem(sys.modules, "services.clients", clients)

    import pipelines.ingest as ingest_mod
    import pipelines.paperless_db_sync as sync_mod
    import services.user_prefs as prefs

    async def _state(*_a):
        return types.SimpleNamespace(deleted_ids=[])

    async def _ingest(doc_id, *_a, defer_store=False, **_k):
        assert defer_store
        events.append(f"read-start {doc_id}")
        await asyncio.sleep(0.05)
        events.append(f"read-end {doc_id}")

        async def _store():
            events.append(f"store-start {doc_id}")
            await asyncio.sleep(0.08)
            events.append(f"store-end {doc_id}")

        return {"store": _store}

    async def _after(*_a, **_k):
        events.append("after")

    monkeypatch.setattr(sync_mod, "check_sync_state", _state)
    monkeypatch.setattr(ingest_mod, "ingest_document", _ingest)
    monkeypatch.setattr(ingest_job, "_after", _after)
    monkeypatch.setattr(ingest_job, "_eta", lambda *_a: 0.0)
    monkeypatch.setattr(prefs, "bind_user", lambda *_a: None)
    monkeypatch.setattr(prefs, "get_pref", lambda _k, d=None: False)
    ingest_job._JOB.update(running=True, stop=False, user="u", total=0, done=0, failed=0,
                           ingested=0, read=0, embed_waiting=0, removed=0)
    return events


def _items(n):
    return [ingest_job.Item(i, "hybrid") for i in range(1, n + 1)]


def test_reading_overlaps_embedding(run_env):
    asyncio.run(ingest_job._run(_items(3), "u", "", None, object()))
    ev = run_env
    # Document 2 is read while document 1 is embedded.
    assert ev.index("read-start 2") < ev.index("store-end 1")
    assert [e for e in ev if e.startswith("store-end")] == ["store-end 1", "store-end 2", "store-end 3"]
    assert ev[-1] == "after"
    assert ingest_job._JOB["ingested"] == 3 and ingest_job._JOB["done"] == 3
    assert ingest_job._JOB["embed_waiting"] == 0


def test_stop_still_stores_what_was_read(run_env, monkeypatch):
    read = {"n": 0}
    orig = ingest_job._stopped
    monkeypatch.setattr(ingest_job, "_stopped", lambda: read["n"] >= 1 or orig())
    import pipelines.ingest as ingest_mod

    inner = ingest_mod.ingest_document

    async def _counting(*a, **k):
        r = await inner(*a, **k)
        read["n"] += 1
        return r

    monkeypatch.setattr(ingest_mod, "ingest_document", _counting)
    asyncio.run(ingest_job._run(_items(3), "u", "", None, object()))
    assert "store-end 1" in run_env and "read-start 2" not in run_env


def test_docling_reads_the_next_document_ahead(run_env, monkeypatch):
    """With the admin's switch and docling-serve, each document gets its
    conversions read ahead, the next one's started (after this one's) while
    this one is read; every one is cancelled when its reading is done."""
    import pipelines.ingest as ingest_mod
    from pipelines import hybrid_read
    from services import docling_reader, ingest_profiles
    from werkbank import settings_store as ws

    made: list = []

    class _Ahead:
        def __init__(self, pdf_bytes=None, *, lang="", fetch=None, after=None):
            self.after, self.cancelled, self.converting, self.spans = after, False, False, []
            made.append(self)
            run_env.append(f"ahead {len(made)}")

        def cancel(self):
            self.cancelled = True

    monkeypatch.setattr(hybrid_read, "DoclingAhead", _Ahead)
    monkeypatch.setattr(ws, "get_docling_ahead", lambda: True)
    monkeypatch.setattr(ws, "get_archive_language", lambda: "de")
    monkeypatch.setattr(docling_reader, "endpoint", lambda: "http://docling")
    monkeypatch.setattr(ingest_profiles, "get_profile",
                        lambda _p: types.SimpleNamespace(mode="hybrid", name="Hybrid"))
    got: list = []
    inner = ingest_mod.ingest_document

    async def _seen(doc_id, *a, docling_ahead=None, **k):
        got.append(docling_ahead)
        return await inner(doc_id, *a, **k)

    monkeypatch.setattr(ingest_mod, "ingest_document", _seen)
    asyncio.run(ingest_job._run(_items(3), "u", "", None, object()))
    assert got == made and len(made) == 3
    assert made[0].after is None and made[1].after is made[0] and made[2].after is made[1]
    # Document 2's conversions were started before document 1 was read.
    assert run_env.index("ahead 2") < run_env.index("read-end 1")
    assert all(a.cancelled for a in made) and ingest_job._AHEADS == []


def test_no_reading_ahead_without_the_switch(run_env, monkeypatch):
    import pipelines.ingest as ingest_mod
    from werkbank import settings_store as ws

    monkeypatch.setattr(ws, "get_docling_ahead", lambda: False)
    got: list = []
    inner = ingest_mod.ingest_document

    async def _seen(doc_id, *a, docling_ahead=None, **k):
        got.append(docling_ahead)
        return await inner(doc_id, *a, **k)

    monkeypatch.setattr(ingest_mod, "ingest_document", _seen)
    asyncio.run(ingest_job._run(_items(2), "u", "", None, object()))
    assert got == [None, None]


def test_a_document_added_while_reading_is_read_in_the_same_run(run_env, monkeypatch):
    import pipelines.ingest as ingest_mod

    inner = ingest_mod.ingest_document

    class _Client:
        async def readable_ids(self, ids):
            return set(ids)

    async def _adding(doc_id, *a, **k):
        if doc_id == 1:   # the last document of the run, being read
            assert await ingest_job.add([ingest_job.Item(9, "hybrid")], "u", _Client()) is None
        return await inner(doc_id, *a, **k)

    monkeypatch.setattr(ingest_mod, "ingest_document", _adding)
    asyncio.run(ingest_job._run(_items(1), "u", "", None, object()))
    assert "store-end 9" in run_env and ingest_job._JOB["ingested"] == 2
    assert not ingest_job._JOB["open"]
