"""Proactive Phase 8: dossiers, incremental updates, revisits, version bump,
the guard inside Werkbank runs."""

import asyncio
import json
import logging
from datetime import timedelta

import pytest


@pytest.fixture
def env(proactive_on, tmp_path, monkeypatch):
    from config.settings import settings
    from proactive import findings, prefs, users

    root = tmp_path / "vaults"
    (root / "alice").mkdir(parents=True)
    monkeypatch.setattr(settings, "vault_root", root)
    monkeypatch.setattr(settings, "app_path", tmp_path)
    monkeypatch.setattr(settings, "extraction_sidecar_path", "sidecars")
    (tmp_path / "sidecars").mkdir()
    for i, text in {
        10: "Bausparvertrag abgeschlossen am 01.03.2015, Bausparsumme 50.000 EUR.",
        11: "Jahreskontoauszug 2020: Guthaben 12.400 EUR, Zins 0,5 %.",
        12: "Zuteilung möglich ab 01.01.2027. Bitte teilen Sie uns mit, ob Sie das Darlehen in Anspruch nehmen.",
    }.items():
        (tmp_path / "sidecars" / f"{i}.json").write_text(json.dumps({"pages": [{"page_text": text}]}))
    findings._index.clear()
    p = prefs.get("alice")
    p.optin, p.language = True, "en"
    prefs.save(p)
    monkeypatch.setattr(users, "eligible", lambda: [("alice", "t")])
    monkeypatch.setattr(users, "token", lambda u: "t")
    from proactive import models
    from proactive.models import ResolvedModel

    monkeypatch.setattr(models, "resolve_model", lambda u, t, p=None: ResolvedModel("qwen", "local", "default", "qwen3"))
    import proactive.tasks.topics as topics

    monkeypatch.setattr(topics, "resolve_model", lambda u, t, p=None: ResolvedModel("qwen", "local", "default", "qwen3"))
    return root


BUILD = {
    "mode": "build",
    "doc_ids": [10, 11],
    "read_doc_ids": [10, 11],
    "current_state": "Guthaben 12.400 EUR.",
    "timeline": [
        {"date": "2020-12-31", "event": "Jahreskontoauszug", "doc_id": 11},
        {"date": "2015-03-01", "event": "Vertrag abgeschlossen", "doc_id": 10},
        {"date": "2019-01-01", "event": "invented", "doc_id": 999},      # not a dossier document
        {"date": "irgendwann", "event": "no date", "doc_id": 10},        # unparsable
    ],
    "open_questions": ["Darlehen nehmen?"],
}


@pytest.fixture
def remote(monkeypatch):
    from proactive import internal_client

    calls = []

    async def dossier(user, topic, seed, existing, model, doc_ids=None):
        calls.append({"topic": topic, "seed": seed, "existing": existing, "doc_ids": doc_ids})
        if doc_ids:
            return {"mode": "relook", "doc_ids": doc_ids, "read_doc_ids": doc_ids,
                    "current_state": "Neu gelesen.", "open_questions": [],
                    "timeline": [{"date": "2026-10-30", "event": "Brief", "doc_id": max(doc_ids)}]}
        if existing:
            return {
                "mode": "update", "doc_ids": sorted(set(existing["doc_ids"]) | {seed}), "read_doc_ids": [seed],
                "current_state": "Zuteilung ab 2027.",
                "timeline": existing["timeline"] + [{"date": "2026-10-20", "event": "Zuteilungsschreiben", "doc_id": seed}],
                "open_questions": ["Darlehen nehmen?"],
            }
        return json.loads(json.dumps(BUILD))

    monkeypatch.setattr(internal_client, "dossier", dossier)
    return calls


def _run(kind, user="", payload=None, gate_ok=True):
    import proactive.tasks  # noqa: F401
    from proactive import jobs
    from proactive.worker import Worker

    class G:
        woke_host = False

        async def local_ready(self, may_wake=True):
            return gate_ok

    jobs.enqueue(kind, user, payload or {})
    asyncio.run(Worker(gate=G()).tick_once())


def test_build_validates_the_timeline_and_round_trips(env, remote):
    from proactive import dossiers

    _run("dossier_update", "alice", {"topic": "bausparvertrag", "doc_id": 10})
    d = dossiers.load("alice", "bausparvertrag")
    assert d.doc_ids == [10, 11]
    assert [(t["date"], t["doc_id"]) for t in d.timeline] == [("2015-03-01", 10), ("2020-12-31", 11)]
    assert d.open_questions == ["Darlehen nehmen?"] and d.revisit_after
    text = (env / "alice" / "PaperlessBrain Findings" / "Dossiers" / "bausparvertrag.md").read_text()
    assert "documents/11/details" in text and "invented" not in text


def test_new_letter_updates_incrementally(env, remote, caplog):
    from proactive import dossiers

    _run("dossier_update", "alice", {"topic": "bausparvertrag", "doc_id": 10})
    with caplog.at_level(logging.INFO, logger="proactive.topics"):
        _run("dossier_update", "alice", {"topic": "bausparvertrag", "doc_id": 12})
    assert remote[1]["existing"]["doc_ids"] == [10, 11]  # the old dossier went in
    assert any("update — read 1 document(s)" in r.message for r in caplog.records)
    d = dossiers.load("alice", "bausparvertrag")
    assert d.doc_ids == [10, 11, 12] and d.timeline[-1]["doc_id"] == 12
    assert d.current_state == "Zuteilung ab 2027."


def test_relook_reads_every_document_and_keeps_what_the_user_added(env, remote):
    """The two newest letters were in the Documents tab but not in the
    timeline: "Relook" rebuilds from the dossier's documents, the ones the
    user added and those of its findings — and keeps the user's insights."""
    from proactive import dossiers, findings, windows

    assert "dossier_relook" in windows.USER_REQUESTED_KINDS  # may wake the host
    _run("dossier_update", "alice", {"topic": "bausparvertrag", "doc_id": 10})
    asyncio.run(dossiers.add_documents("alice", "bausparvertrag", [30]))
    asyncio.run(findings.upsert("alice", findings.Finding(
        finding_id="", kind="insight", title="Zuteilung", topic="bausparvertrag", urgency="medium",
        doc_ids=[31], evidence_hash="h", finding_key="k31", body="x")))
    d = dossiers.load("alice", "bausparvertrag")
    assert dossiers.pending_docs("alice", d) == [30, 31]
    _run("dossier_relook", "alice", {"topic": "bausparvertrag"})
    assert remote[-1]["doc_ids"] == [10, 11, 30, 31]
    d = dossiers.load("alice", "bausparvertrag")
    assert d.current_state == "Neu gelesen." and d.added_docs == [30]
    assert dossiers.pending_docs("alice", d) == []
    asyncio.run(dossiers.remove_document("alice", "bausparvertrag", 30))
    assert 30 not in dossiers.load("alice", "bausparvertrag").doc_ids


def test_revisit_interval_follows_interest(env):
    from datetime import date

    from proactive import dossiers, interests

    today = date(2026, 10, 26)
    assert dossiers.revisit_after("alice", "x", today) == "2027-01-24"  # unknown → 90 days
    for _ in range(3):
        asyncio.run(interests.record("alice", "hot", "interested"))
    assert dossiers.revisit_after("alice", "hot", today) == "2026-11-25"  # weight 2.0 → 30 days
    for _ in range(4):
        asyncio.run(interests.record("alice", "cold", "dismissed"))
    assert dossiers.revisit_after("alice", "cold", today) == "2027-04-24"  # weight 0.33 → 180 days
    asyncio.run(interests.record("alice", "gone", "never", mute=True))
    assert dossiers.revisit_after("alice", "gone", today) is None


def test_version_bump_rebuilds_once(env, remote, monkeypatch):
    from config import proactive as cfgmod
    from proactive import jobs
    from proactive.tasks import topics

    _run("dossier_update", "alice", {"topic": "bausparvertrag", "doc_id": 10})
    monkeypatch.setenv("PROACTIVE_ANALYSIS_VERSION", "2")
    cfgmod.proactive_settings.cache_clear()
    asyncio.run(topics.schedule_topics("alice"))
    asyncio.run(topics.schedule_topics("alice"))
    assert jobs.pending_count(kind="dossier_build") == 1


def test_rebuild_waits_for_a_window(env, remote, monkeypatch):
    from config import proactive as cfgmod
    from proactive import clock, dossiers, jobs

    _run("dossier_update", "alice", {"topic": "bausparvertrag", "doc_id": 10})
    monkeypatch.setenv("PROACTIVE_ANALYSIS_VERSION", "2")
    now = clock.local_now()
    far = now + timedelta(hours=6)
    monkeypatch.setenv("PROACTIVE_SWEEP_WINDOWS", f"{far:%H:%M}-{far + timedelta(hours=1):%H:%M}/10")
    cfgmod.proactive_settings.cache_clear()
    _run("dossier_build", "alice", {"topic": "bausparvertrag"})
    (j,) = [jobs.get(i) for i in range(1, 10) if jobs.get(i) and jobs.get(i).kind == "dossier_build"]
    # Outside a window a backlog job is not even picked up (and so never wakes
    # the host): untouched, not deferred.
    assert j.status == "queued" and j.attempts == 0 and j.last_error is None
    monkeypatch.setenv("PROACTIVE_SWEEP_WINDOWS", f"{now - timedelta(hours=1):%H:%M}-{now + timedelta(hours=3):%H:%M}/10")
    cfgmod.proactive_settings.cache_clear()
    _run("heartbeat")
    assert remote[-1]["existing"] is None  # a full rebuild, not an update
    assert dossiers.load("alice", "bausparvertrag").analysis_version == 2


def test_revisit_can_produce_a_finding(env, remote, monkeypatch):
    from config import proactive as cfgmod
    from proactive import clock, dossiers, findings, llm, paperless_ro, web

    _run("dossier_update", "alice", {"topic": "bausparvertrag", "doc_id": 10})
    d = dossiers.load("alice", "bausparvertrag")
    d.revisit_after = "2000-01-01"
    asyncio.run(dossiers.write("alice", d))
    now = clock.local_now()
    monkeypatch.setenv("PROACTIVE_SWEEP_WINDOWS", f"{now - timedelta(hours=1):%H:%M}-{now + timedelta(hours=1):%H:%M}/10")
    cfgmod.proactive_settings.cache_clear()

    async def whoami(t):
        return {"username": "alice"}

    async def searx(q, **kw):
        return [{"url": "https://bausparen.example/2026", "title": "", "snippet": ""}]

    async def fetch(url):
        return "Bausparzinsen 2026 gestiegen."

    async def structured(model, user, token, **kw):
        return {"worth_finding": True, "title": "Zuteilung prüfen", "summary": "Zinsen gestiegen.",
                "urgency": "medium", "recommendation": "Darlehen prüfen.",
                "evidence_quotes": [{"doc_id": 11, "quote": "Jahreskontoauszug 2020: Guthaben 12.400 EUR, Zins 0,5 %."}],
                "sources": ["https://bausparen.example/2026"]}

    monkeypatch.setattr(paperless_ro, "whoami", whoami)
    monkeypatch.setattr(web, "_searx", searx)
    monkeypatch.setattr(web, "_fetch", fetch)
    monkeypatch.setattr(llm, "structured", structured)
    _run("dossier_revisit", "alice", {"topic": "bausparvertrag"})
    (f,) = findings.list_findings("alice")
    assert f.advice and f.topic == "bausparvertrag" and "https://bausparen.example/2026" in f.body
    assert dossiers.load("alice", "bausparvertrag").revisit_after > "2026"


# ── Werkbank hooks ───────────────────────────────────────────────────────────


def test_web_query_guard_applies_inside_werkbank_belts():
    from werkbank.v2 import registry
    from werkbank.v2.tools import ToolBelt, web_query_guard

    from proactive import guard

    belt = ToolBelt(registry=registry.load_defaults(), allowed_tools=["web_search"], persist=False)
    called = []

    async def fake_call(name, args):
        called.append(args)
        return "results"

    belt._call = fake_call
    token = web_query_guard.set(lambda q: guard.check(q, ["alice"]))
    try:
        out = asyncio.run(belt.execute("web_search", {"query": "Alice Vertrag Nr. 4711"}))
        assert "query rejected" in out and called == []
        assert asyncio.run(belt.execute("web_search", {"query": "Bausparen Zinsen 2026"})) == "results"
    finally:
        web_query_guard.reset(token)
    # interactive runs: no guard
    assert asyncio.run(belt.execute("web_search", {"query": "Alice Vertrag Nr. 4711"})) == "results"


def test_deep_dive_runs_werkbank_in_the_background_with_guard_and_yield(monkeypatch):
    from proactive import deep_dive_app, paperless_ro
    from proactive.findings import Finding
    from proactive.models import ResolvedModel
    from werkbank import llm_lane
    from werkbank.v2 import pipeline, store
    from werkbank.v2.tools import web_query_guard

    seen = {"status": []}

    async def whoami(t):
        return {"first_name": "Alice", "username": "alice"}

    def create_draft(request, user, model):
        seen["request"] = request
        return "run1"

    async def brief_draft(run_id, user, model):
        return object()

    async def start_run(run_id, user, model, *, notify=True, progress=None, note_meta=None):
        seen["notify"] = notify
        seen["note_meta"] = note_meta
        screen = web_query_guard.get()
        seen["guarded"] = screen is not None and screen("Alice Riester") is not None
        seen["yields"] = llm_lane.yield_to_chat.get()

    monkeypatch.setattr(paperless_ro, "whoami", whoami)
    monkeypatch.setattr(pipeline, "register_token", lambda u, t: None)
    monkeypatch.setattr(pipeline, "create_draft", create_draft)
    monkeypatch.setattr(pipeline, "brief_draft", brief_draft)
    monkeypatch.setattr(pipeline, "confirm_draft", lambda r, u, b: None)
    monkeypatch.setattr(pipeline, "start_run", start_run)
    monkeypatch.setattr(store, "set_run_status", lambda r, u, st: seen["status"].append(st))
    f = Finding(finding_id="abcdefg", kind="insight", title="Riester", topic="riester", doc_ids=[1], body="b")
    model = ResolvedModel("q", "local", "default", "q")

    async def go():
        run_id = await deep_dive_app.start("alice", "tok", f, model)
        assert pipeline.is_executing(run_id)  # answered before the run is over
        await pipeline._running[run_id]
        return run_id

    assert asyncio.run(go()) == "run1"
    assert seen["guarded"] and seen["yields"] and "generic terms" in seen["request"]
    assert seen["notify"] is False  # its result message is the notification
    assert seen["status"] == ["running"]  # listed as running, not as "start / resume"
    assert seen["note_meta"]["finding"].startswith("[[")  # the research note links back
    assert web_query_guard.get() is None and llm_lane.yield_to_chat.get() is False


def test_deep_dive_result_reports_the_run_state(monkeypatch):
    from proactive import deep_dive_app
    from proactive.findings import Finding
    from proactive.models import ResolvedModel
    from werkbank import llm_lane
    from werkbank.v2 import pipeline, store

    async def condensed(*a, **k):
        return {"summary": "s", "recommendation": "r", "evidence": [], "sources": ["https://x"]}

    status = {"run1": "running"}
    monkeypatch.setattr(store, "run_status", lambda r, u: status.get(r))
    monkeypatch.setattr(store, "load_report", lambda r, u: "report")
    monkeypatch.setattr(store, "fetched_pages", lambda r, u: {"https://x": "2026-10-26"})
    monkeypatch.setattr(llm_lane, "complete_structured", condensed)
    from vault import research

    async def note_for_run(user, run_id):
        return "PaperlessBrain Research/26-10-29 Riester.md"

    monkeypatch.setattr(research, "note_for_run", note_for_run)
    f = Finding(finding_id="abcdefg", kind="insight", title="Riester", topic="riester", doc_ids=[1], body="b")
    m = ResolvedModel("q", "local", "default", "q")

    def res(run_id):
        return asyncio.run(deep_dive_app.result("alice", "tok", run_id, f, m))

    assert res("nope") == {"state": "gone"}
    assert res("run1") == {"state": "stalled"}  # nothing in this process works on it
    monkeypatch.setattr(pipeline, "is_executing", lambda r: True)
    assert res("run1") == {"state": "running"}
    status["run1"] = "done"
    out = res("run1")
    assert out["state"] == "done" and out["fetched"] == {"https://x": "2026-10-26"} and out["run_id"] == "run1"
    assert out["note"] == "PaperlessBrain Research/26-10-29 Riester.md"


def test_a_proactive_run_waits_while_a_user_chats(monkeypatch):
    from services import gpu_yield
    from werkbank import llm_lane

    busy = [True, True, False]
    slept = []

    async def sleep(s):
        slept.append(s)

    monkeypatch.setattr(gpu_yield, "chat_busy", lambda: busy.pop(0))
    monkeypatch.setattr(llm_lane.asyncio, "sleep", sleep)

    asyncio.run(llm_lane._wait_for_chat(llm_lane._LOCAL_SEM))  # unset: no wait
    assert slept == []

    async def proactive():
        llm_lane.yield_to_chat.set(True)
        await llm_lane._wait_for_chat(llm_lane._API_SEM)    # cloud lane: no wait
        await llm_lane._wait_for_chat(llm_lane._LOCAL_SEM)

    asyncio.run(proactive())
    assert len(slept) == 2 and busy == []


def test_the_deep_dive_is_asked_the_findings_question_not_handed_its_sources():
    """The request carries what was noticed and the quotes behind it. Not the
    sources triage happened to fetch (they ended up as the report's own), not
    the disclaimer, and no list of generic options to work through."""
    from proactive import findings
    from proactive.deep_dive_app import research_request
    from proactive.findings import Finding

    body = findings.render_body(
        "de", summary="Die jährliche Sondertilgung von 17.500 € wurde nicht genutzt.",
        evidence=[{"doc_id": 129, "quote": "Sondertilgungsmöglichkeit: bis zu 17.500,00 EUR (5 %)"}],
        sources=[{"url": "https://www.wikipedia.de/", "retrieved": "2026-10-27"}],
        recommendation="Sondertilgung prüfen.",
    )
    f = Finding(finding_id="abcdefg", kind="insight", title="Sondertilgung ungenutzt?", lang="de",
                doc_ids=[129], body=body)
    request = research_request(f)
    assert "17.500 € wurde nicht genutzt" in request
    assert '"Sondertilgungsmöglichkeit: bis zu 17.500,00 EUR (5 %)" (#129)' in request
    assert "wikipedia" not in request and findings.disclaimer("de") not in request
    assert "renegotiate" not in request and "generic terms" in request
    # the named document is where it was noticed — the binding one is searched for
    assert "Noticed in: #129" in request and "signed contract" in request


def test_research_request_carries_notes_and_the_findings_language():
    from proactive import deep_dive_app, findings
    from proactive.findings import Finding

    body = findings.join_timeline(
        [findings.note_entry("de", "OP im April 2024 erfolgt.", "2026-10-30")],
        findings.render_body("de", summary="Wirbelgleiten Grad 4."),
    )
    f = Finding(finding_id="abcdefg", kind="insight", title="Wirbelgleiten", topic="ortho", doc_ids=[347],
                body=body, lang="de")
    req = deep_dive_app.research_request(f)
    assert "OP im April 2024 erfolgt." in req and "Wirbelgleiten Grad 4." in req
    assert req.rstrip().endswith(deep_dive_app.RESEARCH_LANGUAGE.format(language="German")) or \
        "German" in req.splitlines()[-1] or "Deutsch" in req.splitlines()[-1]


# ── Archive and trash ─────────────────────────────────────────────────────

_IDS: dict = {}


def _fid(name):
    from proactive import findings

    return _IDS.setdefault(name, findings.new_finding_id())


def _finding(topic, fid, status="surfaced", deadline=None, kind="insight", docs=(10,)):
    from proactive import findings

    return findings.Finding(finding_id=_fid(fid), kind=kind, title=fid, status=status, topic=topic,
                            doc_ids=list(docs), finding_key=f"k:{fid}", deadline=deadline,
                            deadline_kind="payment" if deadline else None, lang="en", body="x")


def test_archive_closes_findings_notes_new_docs_and_unarchive_reopens(env):
    from proactive import dossiers, findings

    async def go():
        await dossiers.create_manual("alice", "Bauspar", "Geld/Spar")
        await findings.create("alice", _finding("bauspar", "f1"))
        await findings.create("alice", _finding("bauspar", "f2", status="dismissed"))
        await findings.create("alice", _finding("bauspar", "f3", deadline="2020-01-01", kind="deadline"))
        a = await dossiers.archive("alice", "bauspar")
        assert a.shelf == dossiers.ARCHIVE and a.archived_from == "Geld/Spar"
        assert dossiers.load("alice", "bauspar") is None and dossiers.list_dossiers("alice") == []
        assert "_Archive" not in " ".join(dossiers.folders("alice"))
        assert findings.get("alice", _fid("f1")).status == "done"
        assert findings.get("alice", _fid("f2")).status == "dismissed"   # closed already: not ours to reopen
        assert set(a.closed_findings) == {_fid("f1"), _fid("f3")}
        # an archived matter: new finding written as done, new doc only noted
        new = await findings.create("alice", _finding("bauspar", "f4", status="new"))
        assert new.status == "done"
        assert await dossiers.note_archived_doc("alice", "bauspar", 12)
        back = await dossiers.unarchive("alice", a.pbrain_id)
        assert back.folder == "Geld/Spar" and not back.archived and 12 in back.added_docs
        assert findings.get("alice", _fid("f1")).status == "surfaced"
        assert findings.get("alice", _fid("f3")).status == "done"        # its date has passed

    asyncio.run(go())


def test_delete_keeps_a_record_and_findings_restore_brings_it_back(env):
    from proactive import dossiers, findings

    async def go():
        d = await dossiers.create_manual("alice", "Bauspar")
        await findings.create("alice", _finding("bauspar", "f1"))
        rec = await dossiers.delete_dossier("alice", d.pbrain_id)
        assert rec.shelf == dossiers.TRASH and rec.deleted
        assert dossiers.load("alice", "bauspar") is None and findings.get("alice", _fid("f1")) is not None
        assert [x.pbrain_id for x in dossiers.list_shelf("alice", dossiers.TRASH)] == [d.pbrain_id]
        out = await dossiers.restore("alice", d.pbrain_id)
        assert out.shelf == "" and dossiers.load("alice", "bauspar") is not None
        assert dossiers.list_shelf("alice", dossiers.TRASH) == []

    asyncio.run(go())


def test_reset_deletes_findings_and_returns_every_document(env):
    from proactive import dossiers, findings

    async def go():
        d = await dossiers.create_manual("alice", "Bauspar")
        await dossiers.add_documents("alice", "bauspar", [11])
        await findings.create("alice", _finding("bauspar", "f1", docs=(10, 12)))
        ids = await dossiers.reset_dossier("alice", d.pbrain_id)
        assert ids == [10, 11, 12]
        assert findings.get("alice", _fid("f1")) is None and dossiers.load("alice", "bauspar") is None
        (rec,) = dossiers.list_shelf("alice", dossiers.TRASH)
        assert rec.reset and set(rec.added_docs) == {10, 11, 12}
        # the record can be reset again later — same documents
        assert await dossiers.reset_dossier("alice", rec.pbrain_id) == [10, 11, 12]
        assert await dossiers.purge("alice", rec.pbrain_id)
        assert dossiers.list_shelf("alice", dossiers.TRASH) == []

    asyncio.run(go())


def test_delete_folder_moves_its_dossiers_up(env):
    from proactive import dossiers

    async def go():
        await dossiers.create_manual("alice", "Bauspar", "Geld/Spar")
        await dossiers.ensure_folder("alice", "Leer")
        assert await dossiers.delete_folder("alice", "Geld/Spar") == 1
        assert dossiers.load("alice", "bauspar").folder == "Geld"
        assert "Geld/Spar" not in dossiers.folders("alice")
        assert await dossiers.delete_folder("alice", "Leer") == 0 and "Leer" not in dossiers.folders("alice")
        with pytest.raises(dossiers.DossierError):
            await dossiers.delete_folder("alice", "_Archive")

    asyncio.run(go())


def test_triage_offers_every_dossier_and_maps_a_renamed_one_back(env):
    from proactive import dossiers, triage

    async def go():
        await dossiers.create_manual("alice", "Bauspar")
        await dossiers.rename("alice", "bauspar", "LBS Vertrag")
        assert "LBS Vertrag" in triage._labels("alice", [], "en")
        assert triage._dossier_key("alice", "LBS Vertrag") == "bauspar"   # the dossier's own key
        assert triage._dossier_key("alice", "Strom") == "strom"

    asyncio.run(go())


def test_merge_moves_everything_and_keeps_the_name_as_alias(env):
    from proactive import dossiers, findings, triage

    async def go():
        a = await dossiers.create_manual("alice", "Riester")
        b = await dossiers.create_manual("alice", "Riester-Rente")
        await dossiers.add_documents("alice", "riester", [11])
        await dossiers.add_question("alice", "riester", "Zulage 2025?")
        await findings.create("alice", _finding("riester", "m1", docs=(12,)))
        out = await dossiers.merge("alice", a.pbrain_id, b.pbrain_id)
        assert out.topic == "riester-rente" and "riester" in out.aliases
        assert {11, 12} <= set(dossiers.all_doc_ids("alice", out))
        assert "Zulage 2025?" in out.open_questions
        assert findings.get("alice", _fid("m1")).topic == "riester-rente"
        assert dossiers.load("alice", "riester") is None
        (rec,) = dossiers.list_shelf("alice", dossiers.TRASH)
        assert rec.merged_into == "riester-rente"
        # the old name now leads to the merged dossier
        assert triage._dossier_key("alice", "Riester") == "riester-rente"
        await dossiers.restore("alice", rec.pbrain_id)
        assert "riester" not in dossiers.load("alice", "riester-rente").aliases

    asyncio.run(go())


def test_moved_documents_stay_out_and_take_their_findings(env):
    from proactive import dossiers, findings, triage

    async def go():
        alt = await dossiers.create_manual("alice", "Altersvorsorge")
        met = await dossiers.create_manual("alice", "Altersvorsorge Metallrente")
        await dossiers.add_documents("alice", "altersvorsorge", [10, 11])
        await findings.create("alice", _finding("altersvorsorge", "x1", docs=(11,)))
        await findings.create("alice", _finding("altersvorsorge", "x2", docs=(10, 11)))
        n = await dossiers.move_documents("alice", alt.pbrain_id, [11], met.pbrain_id)
        assert n == 1 and findings.get("alice", _fid("x1")).topic == "altersvorsorge-metallrente"
        assert findings.get("alice", _fid("x2")).topic == "altersvorsorge"   # one doc stayed
        assert dossiers.all_doc_ids("alice", dossiers.load("alice", "altersvorsorge")) == [10]  # x2 can't pull 11 back
        assert 11 in dossiers.all_doc_ids("alice", dossiers.load("alice", "altersvorsorge-metallrente"))
        # a rebuild that names 11 again keeps it out
        d = dossiers.from_result("alice", "altersvorsorge", {"doc_ids": [10, 11]}, lang="de", version=1,
                                 existing=dossiers.load("alice", "altersvorsorge"))
        assert 11 not in d.doc_ids
        # triage sees where a similar document lives; the longer name is not swallowed by the shorter
        assert triage._doc_dossiers("alice")[11] == "Altersvorsorge Metallrente"
        assert triage._dossier_key("alice", "Altersvorsorge") == "altersvorsorge"

    asyncio.run(go())


def test_hand_changes_mark_rescan_pending_and_only_a_rescan_clears_it(env, remote):
    from proactive import dossiers

    async def go():
        a = await dossiers.create_manual("alice", "Bauspar")
        assert not dossiers.load("alice", "bauspar").stale
        await dossiers.add_documents("alice", "bauspar", [10, 11])
        assert [d.topic for d in dossiers.stale_dossiers("alice")] == ["bauspar"]
        b = await dossiers.create_manual("alice", "Bauspar Neu")
        await dossiers.move_documents("alice", a.pbrain_id, [11], b.pbrain_id)
        assert {d.topic for d in dossiers.stale_dossiers("alice")} == {"bauspar", "bauspar-neu"}

    asyncio.run(go())
    # an update for one new letter keeps the mark; a rescan clears it
    from proactive.tasks.topics import _build_or_update

    asyncio.run(_build_or_update("alice", "bauspar", 10))
    assert dossiers.load("alice", "bauspar").stale
    asyncio.run(_build_or_update("alice", "bauspar", 0, doc_ids=[10]))
    assert not dossiers.load("alice", "bauspar").stale


def test_night_check_queues_a_rescan_for_each_pending_dossier(env, monkeypatch):
    from proactive import dossiers, jobs, windows
    from proactive.tasks import topics

    asyncio.run(dossiers.create_manual("alice", "Bauspar"))
    asyncio.run(dossiers.add_documents("alice", "bauspar", [10]))
    monkeypatch.setattr(windows, "current", lambda *a, **k: None)
    asyncio.run(topics.dossier_stale_check(None))
    assert not jobs.is_pending(dossiers.relook_key("alice", "bauspar"))   # daytime: nothing
    monkeypatch.setattr(windows, "current", lambda *a, **k: object())
    asyncio.run(topics.dossier_stale_check(None))
    assert jobs.is_pending(dossiers.relook_key("alice", "bauspar"))


def test_folder_rename_keeps_its_dossiers(env):
    from proactive import dossiers

    async def go():
        await dossiers.create_manual("alice", "Bauspar", "Geld/Spar")
        assert await dossiers.rename_folder("alice", "Geld/Spar", "Sparen") == "Geld/Sparen"
        assert dossiers.load("alice", "bauspar").folder == "Geld/Sparen"
        with pytest.raises(dossiers.DossierError):
            await dossiers.rename_folder("alice", "Geld", "_Archive")

    asyncio.run(go())


def test_night_check_also_rescans_a_dossier_with_unread_documents(env, monkeypatch):
    """"Rescan pending" lists dossiers changed by hand *and* those with
    documents not read in yet; the night took only the first kind, so the
    second waited in the list for good."""
    from proactive import dossiers, findings, jobs, windows
    from proactive.tasks import topics

    async def go():
        await dossiers.create_manual("alice", "Riester")
        d = dossiers.load("alice", "riester")
        d.doc_ids = [10]
        await dossiers.write("alice", d)
        await findings.create("alice", _finding("riester", "r1", docs=(10, 12)))  # 12 is new to it

    asyncio.run(go())
    d = dossiers.load("alice", "riester")
    assert not d.stale and dossiers.pending_docs("alice", d) == [12]
    monkeypatch.setattr(windows, "current", lambda *a, **k: object())
    asyncio.run(topics.dossier_stale_check(None))
    assert jobs.is_pending(dossiers.relook_key("alice", "riester"))


def test_a_rescan_that_cannot_read_a_document_does_not_ask_again(env, remote, monkeypatch):
    """A rescan reads what the user can still open, at most its newest
    RELOOK_MAX_DOCS: the rest stayed "unread" and the dossier pending forever."""
    from proactive import dossiers, findings, internal_client
    from proactive.tasks.topics import _build_or_update

    async def go():
        await dossiers.create_manual("alice", "Riester")
        d = dossiers.load("alice", "riester")
        d.doc_ids = [11]
        await dossiers.write("alice", d)
        await findings.create("alice", _finding("riester", "r2", docs=(10, 11, 12)))

    asyncio.run(go())
    assert dossiers.pending_docs("alice", dossiers.load("alice", "riester")) == [10, 12]

    async def reads_some(user, topic, seed, existing, model, doc_ids=None):  # 10 is gone
        return {"mode": "relook", "doc_ids": [11, 12], "read_doc_ids": [11, 12], "current_state": "x",
                "open_questions": [], "timeline": []}

    monkeypatch.setattr(internal_client, "dossier", reads_some)
    asyncio.run(_build_or_update("alice", "riester", 0, doc_ids=[10, 11, 12]))
    d = dossiers.load("alice", "riester")
    assert d.doc_ids == [11, 12] and d.rescanned_docs == [10]
    assert dossiers.pending_docs("alice", d) == [] and not dossiers.needs_rescan("alice")

    # A new document of the matter makes it pending again.
    asyncio.run(findings.create("alice", _finding("riester", "r3", docs=(14,))))
    assert dossiers.pending_docs("alice", dossiers.load("alice", "riester")) == [14]

    async def reads_none(user, topic, seed, existing, model, doc_ids=None):
        return {"error": "no documents"}

    monkeypatch.setattr(internal_client, "dossier", reads_none)
    asyncio.run(_build_or_update("alice", "riester", 0, doc_ids=[10, 11, 12, 14]))
    assert not dossiers.needs_rescan("alice")


# ── marks: what the user did with a matter's findings ────────────────────────


def test_a_mark_sits_under_the_paragraph_it_concerns():
    from proactive import dossiers

    state = ("Die Steuererklärung 2024 ist abgegeben.\n\n"
             "Die Partnerin muss noch 1.234,56 EUR Steuern nachzahlen, fällig am 2026-12-10.\n\n"
             "Der Bescheid für 2023 ist bestandskräftig.")
    mark = {"finding": "abc1234", "title": "Steuernachzahlung 1.234,56 EUR zahlen", "status": "done",
            "by": "alice", "on": "2026-12-08", "deadline": "2026-12-10"}
    out = dossiers.with_marks(state, [mark])
    paras = out.split("\n\n")
    assert paras[1].startswith("Die Partnerin")
    assert paras[2].startswith("> ✓ Marked done: Steuernachzahlung")   # right under it
    assert "alice, 2026-12-08" in paras[2] and "<!-- pb:mark abc1234 -->" in paras[2]
    assert paras[3].startswith("Der Bescheid") and "✓" not in paras[0] + paras[3]
    assert dossiers._strip_marks(out) == state                    # parse gives the model's text back
    unrelated = dict(mark, title="Something else entirely", deadline="")
    assert dossiers.with_marks(state, [unrelated]).endswith("<!-- pb:mark abc1234 -->")  # no match: at the end


def test_done_marks_the_dossier_once_and_reopening_takes_it_back(env):
    from proactive import dossiers, findings, jobs, reactions

    async def go():
        await dossiers.create_manual("alice", "Steuer")
        d = dossiers.load("alice", "steuer")
        d.current_state = "Noch 500 EUR offen, zu zahlen bis 2026-12-10."
        await dossiers.write("alice", d)
        await findings.create("alice", _finding("steuer", "t1", kind="deadline", deadline="2026-12-10"))
        f = findings.get("alice", _fid("t1"))
        await findings.update("alice", f.finding_id, lambda x: {"title": "500 EUR zahlen"})

        queued = []
        orig = jobs.enqueue
        jobs.enqueue = lambda kind, user="", payload=None, **kw: queued.append((kind, payload)) or 1
        try:
            await reactions.react("alice", f.finding_id, "done", channel="app")
        finally:
            jobs.enqueue = orig
        assert queued == [("dossier_mark", {"finding_id": f.finding_id})]
        assert findings.get("alice", f.finding_id).status_changed

        assert await dossiers.sync_marks("alice", f.finding_id) is True
        d = dossiers.load("alice", "steuer")
        assert [m["status"] for m in d.marks] == ["done"]
        assert d.current_state == "Noch 500 EUR offen, zu zahlen bis 2026-12-10."   # the model's text, unchanged
        text = (env / "alice" / d.rel).read_text()
        assert "✓ Marked done: 500 EUR zahlen" in text
        assert "user_marks" in d.existing_payload()                  # a rebuild is told
        assert await dossiers.sync_marks("alice", f.finding_id) is False   # nothing to do: no write

        await reactions.react("alice", f.finding_id, "restore", channel="app")
        assert await dossiers.sync_marks("alice", f.finding_id) is True
        assert dossiers.load("alice", "steuer").marks == []

    asyncio.run(go())


def test_backfill_queues_only_findings_whose_dossier_lacks_the_mark(env, monkeypatch):
    from proactive import dossiers, findings, jobs
    from proactive.tasks import topics

    async def go():
        await dossiers.create_manual("alice", "Steuer")
        await findings.create("alice", _finding("steuer", "b1", status="done"))
        await findings.create("alice", _finding("steuer", "b2", status="surfaced"))
        await findings.create("alice", _finding("nodossier", "b3", status="done"))
        queued = []
        monkeypatch.setattr(jobs, "enqueue", lambda kind, user="", payload=None, **kw: queued.append(payload) or 1)
        await topics.dossier_mark_backfill(type("J", (), {"payload": {}, "user": ""})())
        assert queued == [{"finding_id": _fid("b1")}]
        await dossiers.sync_marks("alice", _fid("b1"))
        queued.clear()
        await topics.dossier_mark_backfill(type("J", (), {"payload": {}, "user": ""})())
        assert queued == []                                          # recorded: nothing more to do

    asyncio.run(go())


def test_a_deadline_with_another_topic_marks_the_dossier_holding_its_letter(env):
    """The real case: the dossier is "steuererklaerung", the deadline's topic came
    from its letter's analysis ("einkommensteuer-2024") — the letter is in the dossier."""
    from proactive import dossiers, findings

    async def go():
        await dossiers.create_manual("alice", "Steuererklärung")
        d = dossiers.list_dossiers("alice")[0]
        await dossiers.add_documents("alice", d.topic, [12])
        d = dossiers.load("alice", d.topic)
        d.current_state = "Die Partnerin muss noch 507,81 EUR nachzahlen."
        await dossiers.write("alice", d)
        await findings.create("alice", _finding("einkommensteuer-2024", "z1", status="done",
                                                kind="deadline", deadline="2026-11-10", docs=(12,)))
        await findings.update("alice", _fid("z1"), lambda x: {"title": "507,81 EUR nachzahlen"})
        assert await dossiers.sync_marks("alice", _fid("z1")) is True
        d = dossiers.load("alice", d.topic)
        assert [m["finding"] for m in d.marks] == [_fid("z1")]
        text = (env / "alice" / d.rel).read_text()
        assert "507,81 EUR nachzahlen." in text and "✓ Marked done: 507,81 EUR nachzahlen" in text

    asyncio.run(go())
