"""The inbox (pipelines/inbox.py, app_ui/inbox_draft.py) against a fake
Paperless that answers in the pinned shapes (tests/fixtures/inbox_paperless.json)."""

import asyncio
import copy
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app_ui.inbox_draft import Draft, access_pref, remembered_access
from models.custom_field import FieldValue
from pipelines import field_fill, inbox, ingest_job
from services import field_rules as fr
from services import inbox_store as store
from services import number_check
from services.custom_fields import FieldDef
from services.paperless import (DocumentChanged, FieldConflict, PaperlessClient, PaperlessRefused, same_instant)

FX = json.loads((Path(__file__).parent / "fixtures" / "inbox_paperless.json").read_text())
TAG = "To-Do"


class FakePaperless:
    def __init__(self):
        self.doc = copy.deepcopy(FX["document"])
        self.names = {"tags": {2: TAG, 4: "Strom"}, "correspondents": {58: "Stadtwerke"},
                      "document_types": {20: "Rechnung"}, "users": {3: "alice"}, "storage_paths": {}}
        self.calls: list[tuple[str, str, dict]] = []
        self.refuse: dict | None = None
        self.no_users = False

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path.removeprefix("/api/").strip("/")
        body = json.loads(req.content) if req.content else {}
        self.calls.append((req.method, path, body or dict(req.url.params)))
        if req.method in ("POST", "PATCH") and self.refuse:
            return httpx.Response(self.refuse["status"], json=self.refuse["body"])
        if path == "ui_settings":
            return httpx.Response(200, json=FX["ui_settings"])
        if path.endswith("suggestions"):
            return httpx.Response(200, json=FX["suggestions"])
        if path == "groups":
            return httpx.Response(403, json={"detail": "no"})
        if path in self.names:
            if req.method == "POST":
                new = max(self.names[path], default=0) + 100
                self.names[path][new] = body["name"]
                return httpx.Response(201, json={"id": new, **body})
            key = "username" if path == "users" else "name"
            return httpx.Response(200, json={"next": None, "results": [{"id": i, key: n}
                                                                       for i, n in self.names[path].items()]})
        if path == "custom_fields":
            return httpx.Response(200, json={"results": []})
        if path == f"documents/{self.doc['id']}":
            if req.method == "DELETE":
                return httpx.Response(204)
            if req.method == "PATCH":
                self.doc.update({k: v for k, v in body.items() if k != "set_permissions"})
            return httpx.Response(200, json=self.doc)
        return httpx.Response(404, json={"detail": "not found"})

    def writes(self, method="PATCH"):
        return [c for c in self.calls if c[0] == method]


@pytest.fixture
def env(monkeypatch, tmp_path):
    fake = FakePaperless()
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(fake), **{k: v for k, v in kw.items()}))
    monkeypatch.setattr(store, "_dir", lambda: tmp_path / "inbox")
    monkeypatch.setattr(field_fill, "_dir", lambda: tmp_path / "rules")
    from werkbank import settings_store
    monkeypatch.setattr(settings_store, "get_no_ingest_tag", lambda: TAG)
    PaperlessClient._SHARED_MAPS.clear()
    fake.client = PaperlessClient("http://paperless.test", "tok-alice")
    fake.read = []

    async def _queue(client, doc):
        fake.read.append((doc.id, copy.deepcopy(fake.doc)))
        return inbox.QUEUED

    fake.real_queue = inbox._queue
    monkeypatch.setattr(inbox, "_queue", _queue)
    inbox._RUNS.clear()
    return fake


def _doc(**kw):
    d = dict(id=1005, title="scan_0001", modified=datetime.fromisoformat(FX["document"]["modified"]),
             created=datetime(2026, 12, 20), added=datetime(2026, 12, 20), correspondent_id=None,
             document_type_id=None, storage_path_id=None, tag_ids=[2, 4], custom_fields=[], page_count=2,
             user_can_change=True)
    return SimpleNamespace(**{**d, **kw})


def _choice(**kw):
    return inbox.Choice(**{**dict(correspondent=58, document_type=20, storage_path=None, created="2026-12-01",
                                  tags=[4]), **kw})


ME = {"owner": 3, "permissions": {"view": {"users": [], "groups": []}, "change": {"users": [], "groups": []}}}


def _accept(env, choice, doc=None):
    return asyncio.run(inbox.accept("alice", env.client, doc or _doc(), choice))


# ── accept ────────────────────────────────────────────────────────────────────


def test_accept_is_one_patch_then_the_queue(env):
    store.save_record("alice", 1005, {"modified": inbox.stamp(_doc()), "stage": "done"})
    assert _accept(env, _choice(fields={7: "R-1"}, fields_seen={7: None})) == inbox.QUEUED
    (_m, path, body), = env.writes()
    assert path == "documents/1005"
    assert body["correspondent"] == 58 and body["document_type"] == 20 and body["created"] == "2026-12-01"
    assert body["tags"] == [4]                                    # the no-ingest tag is off
    assert {"field": 1, "value": "kept"} in body["custom_fields"] and {"field": 7, "value": "R-1"} in body["custom_fields"]
    assert "owner" not in body and "set_permissions" not in body  # not touched, not sent
    # Queued once it is filed: the title template needs its fields.
    assert env.read[0][1]["correspondent"] == 58
    assert store.load("alice")["docs"] == {}


@pytest.mark.parametrize("indexed, readable, out", [
    (set(), {1005}, inbox.QUEUED), ({1005}, {1005}, inbox.QUEUED), ({1005}, set(), inbox.UNREADABLE)])
def test_accept_starts_no_reading_and_drops_an_old_index_entry(env, monkeypatch, indexed, readable, out):
    import sys

    from pipelines import delete

    gone = []

    async def start(*_a, **_k):
        raise AssertionError("the user starts the reading")

    async def ids():
        return indexed

    async def drop(doc_id, *_a):
        gone.append(doc_id)

    async def may_read(_ids):
        return readable

    monkeypatch.setitem(sys.modules, "services.clients",
                        SimpleNamespace(chroma=None, sidecar_service=None, thumbnail_service=None))
    monkeypatch.setattr(ingest_job, "start", start)
    monkeypatch.setattr(ingest_job, "indexed_ids", ids)
    monkeypatch.setattr(delete, "delete_document", drop)
    monkeypatch.setattr(env.client, "readable_ids", may_read)
    monkeypatch.setattr(inbox, "_queue", env.real_queue)
    assert _accept(env, _choice()) == out
    assert gone == sorted(indexed)


def test_accept_refuses_a_document_changed_meanwhile(env):
    env.doc["modified"] = "2026-12-21T08:00:00+01:00"
    with pytest.raises(DocumentChanged):
        _accept(env, _choice(correspondent="Neue Firma", new_access=ME))
    assert not env.writes() and not env.writes("POST") and not env.read


def test_accept_refuses_a_field_that_is_not_empty_any_more(env):
    with pytest.raises(FieldConflict):
        _accept(env, _choice(fields={1: "mine"}, fields_seen={1: None}))
    assert not env.writes()


def test_new_objects_are_created_once_with_auto_matching(env):
    _accept(env, _choice(correspondent="Neue Firma", tags=[4, "Haus"], new_access={**ME, "owner": None}))
    posts = env.writes("POST")
    assert [(p, b["name"]) for _m, p, b in posts] == [("correspondents", "Neue Firma"), ("tags", "Haus")]
    assert all(b["matching_algorithm"] == 6 and "owner" in b and b["owner"] is None for _m, _p, b in posts)
    assert set(env.writes()[0][2]["tags"]) == {4, 104}
    # The next document of the batch proposing the same name finds it existing.
    env.doc = copy.deepcopy(FX["document"])
    _accept(env, _choice(correspondent="neue firma", tags=["HAUS"], new_access=ME))
    assert len(env.writes("POST")) == 2


def test_a_refusal_carries_paperless_own_words(env):
    env.refuse = FX["refused_owner_change"]
    with pytest.raises(PaperlessRefused, match="Insufficient permissions"):
        _accept(env, _choice(access=ME))
    env.refuse = FX["refused_duplicate_name"]
    with pytest.raises(PaperlessRefused, match="unique constraint"):
        _accept(env, _choice(correspondent="Neu", new_access=ME))
    assert not env.read


def test_a_kept_inbox_tag_is_reported_not_read(env, monkeypatch):
    async def keeps(self, *a, **k):
        return {"tags": [2, 4]}

    monkeypatch.setattr(PaperlessClient, "file_document", keeps)
    assert _accept(env, _choice()) == inbox.TAG_KEPT and not env.read


# ── the client ────────────────────────────────────────────────────────────────


def test_pinned_shapes(env):
    async def go():
        acc = await env.client.account()
        assert acc["id"] == 3 and acc["groups"] == [1] and not acc["superuser"]
        assert inbox.may_add(acc) == {"correspondent", "tags"}    # no add_documenttype
        assert await env.client.named("groups") is None           # 403: not listed
        ops = await inbox.paperless_opinions(env.client, 1005)
        assert [o.id for o in ops["correspondent"]] == [58] and ops["date"][0].name == "2026-12-01"

    asyncio.run(go())
    assert same_instant("2026-12-20T10:00:00+01:00", "2026-12-20T09:00:00Z")
    assert not same_instant(None, None)


def test_the_list_checks_the_tag_itself(env, monkeypatch):
    """Paperless answers an unknown filter as if unfiltered."""
    def raw(i, tags, can=True):
        return {"id": i, "title": "t", "correspondent": None, "document_type": None, "tags": tags, "owner": None,
                "created": "2026-12-01", "added": f"2026-12-0{i}T00:00:00Z", "modified": "2026-12-01T00:00:00Z",
                "user_can_change": can}

    inner = FakePaperless.__call__

    def call(self, req):
        if req.url.path == "/api/documents/":
            assert req.url.params["tags__id__all"] == "2"
            return httpx.Response(200, json={"count": 4, "results": [raw(1, [2]), raw(2, [4]), raw(3, [2, 4]),
                                                                     raw(4, [2], can=False)]})
        return inner(self, req)

    monkeypatch.setattr(FakePaperless, "__call__", call)
    assert [d.id for d in asyncio.run(inbox.list_inbox(env.client))] == [3, 1]


def test_access_rights():
    acc = {"id": 3, "superuser": False, "groups": [1]}
    assert inbox.may_set_access(acc, 3) and inbox.may_set_access(acc, None) and not inbox.may_set_access(acc, 4)
    assert inbox.still_visible(acc, {"owner": None}) and not inbox.still_visible(acc, {"owner": 4})
    assert inbox.still_visible(acc, {"owner": 4, "permissions": {"change": {"groups": [1]}}})
    # "me" is remembered as such, not as an id.
    pref = access_pref({**ME}, 3)
    assert pref["owner"] == "me" and remembered_access(pref, 8)["owner"] == 8
    assert remembered_access({"owner": None}, 3)["owner"] is None and remembered_access(None, 3) is None


# ── field rules on the short sidecar ──────────────────────────────────────────


FIELD = FieldDef(id=7, name="Rechnungsnummer")


def _rule(**kw):
    return fr.Rule(**{**dict(id="r1", field_id=7, pattern=fr.pattern_from_examples(["R-2026-0312"]),
                             labels=["Rechnungsnummer"], state=fr.ACTIVE), **kw})


def _text(page1="", total=2, scan=False, **kw):
    return {"source": "docling", "modified": "m", "total_pages": total, "tables": [], "numbers": [],
            "pages": [{"page_number": 1, "page_text": page1, "scan": scan},
                      {"page_number": 2, "page_text": "", "scan": scan}], **kw}


def _rows(env, rule, text, doc=None, **kw):
    asyncio.run(field_fill.save_rule("alice", rule))
    return asyncio.run(inbox.rule_values("alice", doc or _doc(**kw), text, {7: FIELD}, ""))


def test_a_rule_finds_its_value(env):
    row, = _rows(env, _rule(), _text("Rechnungsnummer: R-2026-0312"))
    assert row["status"] == inbox.FOUND and row["value"] == "R-2026-0312" and row["places"][0]["page"] == 1


def test_ambiguous_shows_both_and_ticks_none(env):
    row, = _rows(env, _rule(labels=[]), _text("R-2026-0312 und R-2026-0999"))
    assert row["status"] == inbox.AMBIGUOUS and len(row["values"]) == 2
    d = Draft(_doc(), {2}, rec={"stage": "done", "fields": {}, "rules": [row]})
    assert d.rules[7] == "" and d.choice({7: FIELD}).fields == {}


@pytest.mark.parametrize("total,region,status", [
    (2, {}, inbox.NONE), (9, {}, inbox.LATER), (9, {"page": 1}, inbox.NONE),
    (9, {"page": 5}, inbox.LATER), (9, {"page": -1}, inbox.LATER), (2, {"page": -1}, inbox.NONE)])
def test_later_is_never_shown_as_empty(env, total, region, status):
    row, = _rows(env, _rule(region=region), _text("nichts", total=total))
    assert row["status"] == status


def test_last_page_is_the_documents_not_the_analysis(env):
    """Page 2 of 9 is not "the last page": a value there must not be taken."""
    t = _text(total=9)
    t["pages"][1]["page_text"] = "Rechnungsnummer: R-2026-0312"
    assert _rows(env, _rule(region={"page": -1}), t)[0]["status"] == inbox.LATER


def test_scope_follows_the_card(env):
    row, = _rows(env, _rule(scope={"document_types": [20]}), _text("Rechnungsnummer: R-2026-0312"))
    d = Draft(_doc(), {2}, rec={"stage": "done", "fields": {}, "rules": [row]})
    assert d.active_rows() == [] and d.choice({7: FIELD}).fills == []
    d.values["document_type"] = "id:20"
    assert d.choice({7: FIELD}).fields == {7: "R-2026-0312"}


def _filled(value):
    return _doc(custom_fields=[FieldValue(field_id=7, name="n", data_type="string", value=value, display=value)])


def test_ownership_of_a_rules_value(env):
    """Accepted unchanged: the rule's, corrected by a later run. Edited: the
    user's. Taken out: never again."""
    row, = _rows(env, _rule(), _text("Rechnungsnummer: R-2026-0312"))
    later = {"pages": [{"page_text": "Rechnungsnummer: R-2026-0313"}]}

    def plan(doc):
        return field_fill.plan_document(_rule(), doc, later, FIELD, field_fill.load("alice")).action

    def file(text):
        d = Draft(_doc(), {2}, rec={"stage": "done", "fields": {}, "rules": [row]})
        d.rules[7] = text
        c = d.choice({7: FIELD})
        asyncio.run(field_fill.record_filed("alice", 1005, c.fills, c.cleared))
        return c

    assert file("R-2026-0312").fields == {7: "R-2026-0312"}
    assert plan(_filled("R-2026-0312")) == field_fill.CHANGE
    asyncio.run(field_fill._update("alice", lambda d: d.update(fills={}, cleared={})))
    assert file("R-2026-9999").fields == {7: "R-2026-9999"}
    assert plan(_filled("R-2026-9999")) == field_fill.MANUAL
    assert file("").fields == {}
    assert plan(_doc()) == field_fill.REMOVED


# ── the number check ──────────────────────────────────────────────────────────


def test_only_lines_with_a_found_value_are_read_again(env, monkeypatch):
    t = _text("Rechnungsnummer: R-2026-0372\nBetrag 123,45", scan=True,
              numbers=[{"page": 1, "text": "Rechnungsnummer: R-2026-0372", "box": [0, 0, 9, 9]},
                       {"page": 1, "text": "Betrag 123,45", "box": [0, 9, 9, 18]}])
    rows = _rows(env, _rule(), t)
    seen = []

    async def check(vision, doc, pdf, page, *, items):
        seen.extend(i.text for i in items)
        items[0].setter("Rechnungsnummer: R-2026-0312")
        return number_check.Result(items=1, calls=1)

    async def src(doc_id, token):
        return None, b"pdf"

    from services import doc_image_service
    monkeypatch.setattr(number_check, "check_page", check)
    monkeypatch.setattr(doc_image_service, "fetch_source", src)
    row, = asyncio.run(inbox.check_numbers(None, "alice", _doc(), t, rows, {7: FIELD}, ""))
    assert seen == ["Rechnungsnummer: R-2026-0372"]
    assert row["value"] == "R-2026-0312" and row["checked"] and row["ocr"] == "R-2026-0372"


# ── one analysis ──────────────────────────────────────────────────────────────


@pytest.fixture
def analysed(env, monkeypatch):
    async def pages(doc, token, client):
        return _text("Stadtwerke\nRechnung vom 01.12.2026")

    async def near(client, doc_id, text, skip):
        return {}

    monkeypatch.setattr(inbox, "first_pages", pages)
    monkeypatch.setattr(inbox, "archive_opinions", near)

    def run(answer):
        prompts = []

        class Vision:
            async def text_answer(self, prompt, quick=False):
                assert quick          # filing needs no thinking, and thinking takes ten times as long
                prompts.append(prompt)
                if isinstance(answer, Exception):
                    raise answer
                return answer

        async def go():
            names = await inbox.names_for(env.client, {"correspondent", "tags"}, {})
            await inbox.analyse("alice", _doc(), "", env.client, Vision(), names)

        asyncio.run(go())
        return store.record("alice", 1005, inbox.stamp(_doc())), prompts[0]

    return run


def test_analysis_merges_and_does_not_tell_the_model(analysed):
    rec, prompt = analysed(json.dumps({"correspondent": {"name": "Stadtwerke"}, "document_type": {"name": "Rechnung"},
                                       "tags": [], "date": {"value": "2026-12-01"}}))
    f = rec["fields"]
    assert rec["stage"] == "done" and f["correspondent"]["pick"] == "id:58" and f["correspondent"]["agreed"]
    assert f["date"]["pick"] == "2026-12-01" and f["date"]["agreed"]
    assert TAG not in prompt                                  # the inbox tag is no choice
    assert "suggest" not in prompt.lower().replace("suggested", "")
    assert Draft(_doc(), {2}, rec=rec).agreed()


def test_a_failed_model_leaves_the_code_sources(analysed):
    for answer in (RuntimeError("host asleep"), "I cannot do that."):
        rec, _p = analysed(answer)
        assert rec["stage"] == "done" and rec["ai_error"]
        assert rec["fields"]["correspondent"]["options"][0]["sources"] == ["paperless"]
        assert not Draft(_doc(), {2}, rec=rec).agreed()


def test_a_rejected_suggestion_stays_away(analysed):
    store.reject("alice", 1005, "correspondent", "id:58")
    rec, _p = analysed(json.dumps({"correspondent": {"name": "Stadtwerke"}}))
    assert rec["fields"]["correspondent"]["options"] == []


def test_touched_fields_keep_the_users_value(analysed):
    rec, _p = analysed(json.dumps({"correspondent": {"name": "Stadtwerke"}, "date": {"value": "2026-12-01"}}))
    d = Draft(_doc(), {2})
    d.values["correspondent"] = "new:Mein Name"
    d.touched.add("correspondent")
    d.fill(rec)
    assert d.values["correspondent"] == "new:Mein Name" and d.date == "2026-12-01"
    assert d.new_names() == ["Mein Name"] and not d.agreed()


def test_the_run_goes_on_after_a_failure(env, monkeypatch):
    done = []

    async def analyse(user, doc, *a, **k):
        if doc.id == 1:
            raise RuntimeError("broken")
        done.append(doc.id)

    monkeypatch.setattr(inbox, "analyse", analyse)
    from services import vision
    monkeypatch.setattr(vision, "build_vision_client", lambda u, t: object())

    async def go():
        run = inbox.ensure("alice", "t", env.client, {"permissions": set()}, [_doc(id=1), _doc(id=2), _doc(id=3)])
        await run.task
        return run

    run = asyncio.run(go())
    assert done == [2, 3] and list(run.error) == [1] and run.current is None


def test_store_forgets_what_left_the_inbox(env):
    for i in (1, 2):
        store.save_text(i, {"modified": "m"})
        store.save_record("alice", i, {"modified": "m"})
    store.reject("alice", 3, "tags", "id:1")
    store.keep_only("alice", {2})
    assert store.load_text(1, "m") is None and store.load_text(2, "m") and store.load_text(2, "other") is None
    assert set(store.load("alice")["docs"]) == {"2"} and store.load("alice")["rejected"] == {}


# ── Docling ───────────────────────────────────────────────────────────────────


def test_triage_never_asks_docling_serve(monkeypatch):
    from services import docling_reader as dr

    monkeypatch.setattr(dr, "endpoint", lambda: "http://gpu")
    monkeypatch.setattr(dr, "_local_sync", lambda *a: "local")

    async def remote(*a):
        return "remote"

    monkeypatch.setattr(dr, "_remote", remote)
    assert asyncio.run(dr.convert(b"", 1, 2, scan=False, local=True)) == "local"
    assert asyncio.run(dr.convert(b"", 1, 2, scan=False)) == "remote"


# ── delete, analyse again, load the model ─────────────────────────────────────


def test_delete_only_what_the_user_saw(env):
    store.save_record("alice", 1005, {"modified": inbox.stamp(_doc()), "stage": "done"})
    env.doc["modified"] = "2026-12-21T08:00:00+01:00"
    with pytest.raises(DocumentChanged):
        asyncio.run(inbox.delete("alice", env.client, _doc()))
    assert not env.writes("DELETE") and store.load("alice")["docs"]
    env.doc["modified"] = FX["document"]["modified"]
    asyncio.run(inbox.delete("alice", env.client, _doc()))
    assert [p for _m, p, _b in env.writes("DELETE")] == ["documents/1005"]
    assert store.load("alice")["docs"] == {}


def test_who_may_delete():
    me = {"id": 3, "superuser": False, "permissions": {"delete_document"}}
    assert inbox.may_delete(me, 3) and inbox.may_delete(me, None) and not inbox.may_delete(me, 4)
    assert not inbox.may_delete({**me, "permissions": {"change_document"}}, 3)
    assert inbox.may_delete({"id": 1, "superuser": True, "permissions": set()}, 4)


def test_superusers_are_told_apart(env, monkeypatch):
    async def rows(endpoint):
        return [{"id": 1, "username": "root", "is_superuser": True}, {"id": 3, "username": "alice"}]

    monkeypatch.setattr(env.client, "_rows", rows)
    assert asyncio.run(env.client.users()) == ({1: "root", 3: "alice"}, {1})


@pytest.mark.parametrize("source, kept", [("docling", True), ("paperless", False)])
def test_analyse_again(env, monkeypatch, source, kept):
    doc, seen = _doc(), []
    monkeypatch.setattr(inbox, "ensure", lambda *a: seen.append([d.id for d in a[-1]]))
    store.save_text(1005, {"modified": inbox.stamp(doc), "source": source})
    store.save_record("alice", 1005, {"modified": inbox.stamp(doc), "stage": "done"})
    store.reject("alice", 1005, "tags", "id:4")
    inbox.run_of("alice").queue = [_doc(id=7), doc]
    inbox.retry("alice", "t", env.client, {}, doc)
    assert seen == [[1005, 7]] and inbox.needs_analysis("alice", doc)
    assert (store.load_text(1005, inbox.stamp(doc)) is not None) is kept
    assert store.rejected("alice", 1005) == {"tags": {"id:4"}}   # turned down stays turned down


def test_the_ingestion_model_is_loaded(monkeypatch):
    from services import chat_warm_up, vision
    calls = []

    async def warm(entry, client, user, purpose):
        calls.append((entry["model"], user, purpose))

    monkeypatch.setattr(chat_warm_up, "warm", warm)
    monkeypatch.setattr(vision, "build_vision_client", lambda u, t: vision.OllamaVisionClient("http://h", "m"))
    asyncio.run(inbox.warm_model("alice", "t"))
    monkeypatch.setattr(vision, "build_vision_client", lambda u, t: vision.AnthropicVisionClient("c", "k"))
    asyncio.run(inbox.warm_model("alice", "t"))
    assert calls == [("m", "alice", "ingest")]


def test_a_waiting_run_follows_the_list_and_starts_nothing(env):
    run = inbox.run_of("carol")
    run.queue = [_doc(id=1), _doc(id=2), _doc(id=3)]
    now = _doc(id=2)
    inbox.refresh("carol", [now, _doc(id=3), _doc(id=4)])
    assert [d.id for d in run.queue] == [2, 3] and run.queue[0] is now and run.task is None
    inbox.skip("carol", 2)
    assert [d.id for d in run.queue] == [3]


def test_custom_fields_without_a_value_are_folded(env):
    d = Draft(_doc(), {2})
    rows = [{"field": i, "status": s} for i, s in enumerate(
        (inbox.FOUND, inbox.NONE, inbox.LATER, inbox.AMBIGUOUS, inbox.UNFIT, inbox.SET, inbox.NONE))]
    d.rules = {6: "typed"}
    shown, rest = d.split_rows(rows)
    assert [r["field"] for r in shown] == [0, 3, 4, 5, 6] and [r["field"] for r in rest] == [1, 2]
