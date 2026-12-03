"""'Find with AI' for a dossier (services/dossier_search)."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime

from services import dossier_search as ds


@dataclass
class _Doc:
    id: int
    title: str
    correspondent: str = ""
    created: datetime = field(default_factory=lambda: datetime(2026, 3, 1))


class _Client:
    def __init__(self, docs):
        self.docs = {d.id: d for d in docs}

    async def list_documents(self, ids=None, correspondent=None, fetch_all=True, page_size=25):
        if ids is not None:
            return [self.docs[i] for i in ids if i in self.docs]
        return [d for d in self.docs.values() if d.correspondent == "Roofer GmbH"][:page_size]

    async def get_correspondent_map(self):
        return {7: "Roofer GmbH", 8: "Bank"}


@dataclass
class _Hit:
    document: _Doc


def test_candidates_come_from_search_and_known_senders_never_from_the_dossier(monkeypatch):
    import pipelines.search as ps

    docs = [_Doc(1, "Roof offer", "Roofer GmbH"), _Doc(2, "Roof invoice", "Roofer GmbH"),
            _Doc(3, "Bank statement", "Bank"), _Doc(4, "Gutter repair", "Roofer GmbH")]
    client = _Client(docs)

    async def search(filters, semantic_query=None, n_results=20, paperless_client=None, **kw):
        assert paperless_client is client                    # always as the user
        return [_Hit(docs[0]), _Hit(docs[2])]

    monkeypatch.setattr(ps, "search", search)
    got = asyncio.run(ds.candidates(client, "roof repair", "Roof", have={1}, own_ids=[1]))
    assert set(got) == {3, 2, 4}                             # 1 is already in it
    assert got[2]["sender"] == "Roofer GmbH" and got[2]["date"] == "2026-03-01"


def test_only_offered_documents_are_suggested_each_once():
    cands = {2: {"title": "Roof invoice", "date": "2026-03-01", "sender": "Roofer GmbH"},
             4: {"title": "Gutter repair", "date": "2026-03-01", "sender": "Roofer GmbH"}}
    raw = {"documents": [{"id": 2, "reason": "The roof invoice."}, {"id": 99, "reason": "made up"},
                         {"id": 2, "reason": "again"}, {"id": "x"}, {"id": 4, "reason": "  Same   roofer. "}]}
    out = ds.picked(raw, cands)
    assert [(s.id, s.reason) for s in out] == [(2, "The roof invoice."), (4, "Same roofer.")]
    assert ds.picked(None, cands) == []


def test_suggest_asks_the_findings_model_once_and_validates(monkeypatch, proactive_on):
    import werkbank.llm_lane as lane
    from proactive import models
    from proactive.dossiers import Dossier

    calls = []

    async def fake_cands(client, description, label, have, own_ids):
        return {5: {"title": "Roof invoice", "date": "2026-03-01", "sender": "Roofer GmbH"}}

    async def fake_llm(system, messages, *, model, user_id, token, json_schema, tool_name, max_tokens=0, **kw):
        calls.append(messages[0]["content"])
        return {"documents": [{"id": 5, "reason": "Invoice for the roof."}, {"id": 6, "reason": "not offered"}]}

    monkeypatch.setattr(ds, "candidates", fake_cands)
    monkeypatch.setattr(lane, "complete_structured", fake_llm)
    monkeypatch.setattr(models, "resolve_model",
                        lambda user, token, prefs=None: models.ResolvedModel("qwen", "local", "user", "qwen3"))
    d = Dossier(topic="roof", label="Roof")
    out, n = asyncio.run(ds.suggest("alice", "tok", object(), d, "the roof repair 2025"))
    assert n == 1 and [s.id for s in out] == [5]
    assert len(calls) == 1 and "the roof repair 2025" in calls[0] and "#5 | 2026-03-01 | Roofer GmbH" in calls[0]

    monkeypatch.setattr(models, "resolve_model", lambda user, token, prefs=None: None)
    try:
        asyncio.run(ds.suggest("alice", "tok", object(), d, "x"))
        raise AssertionError("no model must not search")
    except ds.SearchUnavailable:
        pass
