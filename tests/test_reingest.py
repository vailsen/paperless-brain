"""The user re-ingest: the admin's grant gates it, and only readable ids are read."""

import asyncio

import pytest

from pipelines import reingest


@pytest.fixture
def store(monkeypatch):
    data: dict[str, str] = {}
    import werkbank.settings_store as ws

    monkeypatch.setattr(ws, "get", lambda k: data.get(k, ""))
    monkeypatch.setattr(ws, "set_value", lambda k, v: data.__setitem__(k, v))
    return data


def test_grant_expires_and_revokes(store):
    assert not reingest.granted("anna")
    reingest.grant("anna", "2000-01-01T00:00")  # already over
    assert not reingest.granted("anna")
    reingest.grant("anna", "")
    reingest.grant("ben", "2999-01-01T00:00")
    assert reingest.granted("anna") and reingest.granted("ben")
    reingest.revoke("anna")
    assert not reingest.granted("anna") and reingest.granted("ben")
    assert not reingest.granted("")


class _Client:
    def __init__(self, readable):
        self.readable = readable

    async def readable_ids(self, ids, batch=200):
        return set(ids) & self.readable


def test_run_reads_only_what_the_user_can_see(store, monkeypatch):
    from pipelines import ingest_job

    started = []
    monkeypatch.setattr(ingest_job, "_run",
                        lambda items, u, t, c, v: started.append([i.doc_id for i in items]) or asyncio.sleep(0))
    monkeypatch.setattr("services.vision.build_vision_client", lambda u, t: object())

    def items(ids, redo=False):
        return [ingest_job.Item(i, "vision", redo=redo) for i in ids]

    async def go(user, its, readable):
        return await ingest_job.start(its, user, "tok", _Client(readable))

    # Outdated documents need the admin's grant; new ones do not.
    assert asyncio.run(go("anna", items([1, 2], redo=True), {1, 2})) == "denied"
    assert asyncio.run(go("anna", items([1, 2]), set())) == "empty"
    from services import sync_state

    try:
        assert asyncio.run(go("anna", items([1, 2, 3]), {2, 3})) is None
        assert started == [[2, 3]]
        assert ingest_job.state("ben")["log"] == [] and not ingest_job.state("ben")["mine"]
        assert ingest_job.state("ben")["busy"]
        assert ingest_job.state("anna")["mine"]
        assert asyncio.run(go("ben", items([2]), {2})) == "running"
    finally:
        ingest_job._JOB["running"] = False
        ingest_job._JOB["user"] = ""
        sync_state.is_running[0] = False
    reingest.grant("anna", "")
    try:
        assert asyncio.run(go("anna", items([1], redo=True), {1})) is None
    finally:
        ingest_job._JOB["running"] = False
        ingest_job._JOB["user"] = ""
        sync_state.is_running[0] = False
