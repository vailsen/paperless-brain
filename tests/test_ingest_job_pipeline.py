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
