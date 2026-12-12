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


def test_start_refuses_without_grant_or_access(store, monkeypatch):
    started = []
    monkeypatch.setattr(reingest, "_run", lambda ids, p, v: started.append(ids) or asyncio.sleep(0))
    monkeypatch.setattr("services.vision.build_vision_client", lambda u, t: object())

    async def go(user, ids, readable):
        return await reingest.start(ids, "default", user, "tok", _Client(readable))

    assert asyncio.run(go("anna", [1, 2], {1, 2})) == "denied"
    reingest.grant("anna", "")
    assert asyncio.run(go("anna", [1, 2], set())) == "empty"
    from services import sync_state

    try:
        assert asyncio.run(go("anna", [1, 2, 3], {2, 3})) is None
        assert started == [[2, 3]]
        assert reingest.job("ben")["log"] == [] and not reingest.job("ben")["mine"]
        assert reingest.job("anna")["mine"]
    finally:
        reingest._JOB["running"] = False
        reingest._JOB["user"] = ""
        sync_state.is_running[0] = False
