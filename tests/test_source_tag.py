"""The source tag (services/source_tag.py) and the debug bundle (services/doc_debug.py)."""

import asyncio
import io
import json
import re
import zipfile
from datetime import datetime, timezone

import pytest

from models.paperless_document import PaperlessDocument


def _run(coro):
    return asyncio.run(coro)


def _doc(i, corr=None, tags=()):
    when = datetime(2026, 10, 1, tzinfo=timezone.utc)
    return PaperlessDocument(
        id=i, title=f"Doc {i}", original_file_name="x.pdf", notes=[], mime_type="application/pdf",
        tags=[f"t{t}" for t in tags], added=when, created=when, modified=when, page_count=2,
        pdf_url="", correspondent=f"c{corr}" if corr else None, document_type=None,
        correspondent_id=corr, document_type_id=None, tag_ids=list(tags),
    )


DEMO = 7
DOCS = {1: _doc(1, corr=1, tags=(DEMO,)), 2: _doc(2, corr=1), 3: _doc(3, corr=2, tags=(DEMO, 4))}
SIDECAR = {
    "full_summary": "Police mit Selbstbeteiligung 500 EUR.", "full_summary_summarized": "Police.",
    "pages": [{"page_number": 1, "page_text": "Selbstbeteiligung 500 EUR", "images": []}],
    "tables": [], "actions": [], "cross_references": [], "prompt_version": "0.6",
}


# ── Scope semantics ──────────────────────────────────────────────────────────


def test_required_tag_is_all_of_and_ands_with_the_expert_scope():
    from services.expert_scope import Scope

    pool = Scope().requiring(DEMO)
    assert not pool.unrestricted
    assert [i for i, d in DOCS.items() if pool.allows(d)] == [1, 3]
    # An expert's tags are any-of; the pool is laid over them, never OR-ed in.
    expert = Scope.from_meta({"tags": [4]}).requiring(DEMO)
    assert [i for i, d in DOCS.items() if expert.allows(d)] == [3]
    assert Scope().requiring(None) == Scope()


def test_apply_leaves_none_alone_without_a_tag(monkeypatch):
    from services import source_tag, user_prefs
    from services.expert_scope import Scope

    prefs = {}
    monkeypatch.setattr(user_prefs, "_stored", lambda u: prefs)
    assert source_tag.apply(None, "alice") is None          # unchanged setup, unchanged behaviour
    prefs[source_tag.PREF] = {"id": DEMO, "name": "Demo"}
    assert source_tag.apply(None, "alice") == Scope(required_tags=frozenset({DEMO}))
    tok = source_tag.suspended.set(True)                    # a proactive deep dive
    try:
        assert source_tag.apply(None, "alice") is None
    finally:
        source_tag.suspended.reset(tok)
    prefs[source_tag.PREF] = None
    assert source_tag.current("alice") is None


# ── The client and the tools behind it ───────────────────────────────────────


@pytest.fixture
def archive(monkeypatch):
    from services import chat_service, clients, expert_scope
    from services.paperless import PaperlessClient

    async def list_documents(self, *a, ids=None, tag_ids_any=None, **k):
        out = list(DOCS.values())
        if ids is not None:
            out = [d for d in out if d.id in set(ids)]
        return out  # ignores tag_ids_any, as Paperless ignores an unknown filter

    async def list_catalogue(self, *a, **k):
        return list(DOCS.values())

    async def download(self, doc_id):
        return b"%PDF"

    monkeypatch.setattr(PaperlessClient, "list_documents", list_documents)
    monkeypatch.setattr(PaperlessClient, "list_catalogue", list_catalogue)
    monkeypatch.setattr(PaperlessClient, "download_document", download)
    monkeypatch.setattr(chat_service.sidecar_service, "load_sidecar", lambda i: SIDECAR)
    monkeypatch.setattr(clients.sidecar_service, "load_sidecar", lambda i: SIDECAR)
    expert_scope._SCOPED_IDS.clear()
    return chat_service


def test_pooled_client_hides_like_unknown(archive):
    from services.expert_scope import Scope, ScopedPaperlessClient

    pl = ScopedPaperlessClient("http://x", "t", Scope().requiring(DEMO))
    assert [d.id for d in _run(pl.list_documents())] == [1, 3]
    assert _run(pl.visible_ids()) == {1, 3}
    assert _run(pl.readable_ids([1, 2, 3])) == {1, 3}
    with pytest.raises(IndexError):
        _run(pl.get_document(2))
    with pytest.raises(IndexError):
        _run(pl.download_document(2))


def _tool(cs, name, inputs, scope):
    async def go():
        cs._current_token.set("t")
        cs._current_owner.set("alice")
        cs._current_scope.set(scope)
        text, docs, _events = await cs.execute_tool(name, inputs)
        return text

    return _run(go())


def test_out_of_pool_answers_exactly_like_no_such_document(archive):
    from services.expert_scope import Scope

    pool = Scope().requiring(DEMO)
    hidden = _tool(archive, "get_document_details", {"document_id": 2}, pool)
    unknown = _tool(archive, "get_document_details", {"document_id": 999}, pool)
    assert re.sub(r"\d+", "N", hidden) == re.sub(r"\d+", "N", unknown)
    assert "500" not in hidden
    assert _tool(archive, "get_document_details", {"document_id": 1}, pool).startswith("Details for document #1")


def test_memories_from_documents_outside_the_pool_are_dropped():
    from services.brain_service import BrainService

    class FakeChroma:
        async def count(self):
            return 3

        async def query(self, **k):
            return [[
                {"id": "a", "document": "from the demo document", "distance": 0.1,
                 "metadata": {"source_doc_id": 1}},
                {"id": "b", "document": "from a personal document", "distance": 0.2,
                 "metadata": {"source_doc_id": 2}},
                {"id": "c", "document": "no source document", "distance": 0.3, "metadata": {}},
            ]]

    brain = BrainService(chroma=FakeChroma())
    allowed = {1, 3}
    hits = _run(brain.search_hints("q", "alice", source_ok=lambda i: i in allowed))
    assert [h[0] for h in hits] == ["a", "c"]
    assert [h[0] for h in _run(brain.search_hints("q", "alice"))] == ["a", "b", "c"]


def test_source_ok_is_none_without_a_pool(archive):
    from services.expert_scope import Scope

    async def go(scope):
        archive._current_token.set("t")
        archive._current_scope.set(scope)
        return await archive._source_ok()

    assert _run(go(None)) is None
    assert _run(go(Scope.from_meta({"correspondents": [1]}))) is None   # an expert alone: unchanged
    ok = _run(go(Scope().requiring(DEMO)))
    assert ok(1) and ok(3) and not ok(2)


def test_werkbank_tools_run_inside_the_pool(monkeypatch):
    from services import chat_service, source_tag
    from werkbank.v2.tools import ToolBelt

    seen = {}

    async def fake_execute(name, args):
        seen["scope"] = chat_service._current_scope.get()
        return "ok", [], []

    monkeypatch.setattr(chat_service, "execute_tool", fake_execute)
    monkeypatch.setattr(source_tag, "tag_id", lambda username=None: DEMO if username == "alice" else None)
    belt = ToolBelt(registry=None, allowed_tools=["search"], user_id="alice", token="t", persist=False)
    _run(belt._call("search", {"query": "x"}))
    assert seen["scope"].required_tags == {DEMO}
    assert chat_service._current_scope.get() is None     # reset after the call


def test_pool_block_and_no_briefing(monkeypatch):
    from services import briefings, expert_prompt, source_tag

    class Ex:
        builtin = False
        expert_id = "e1"
        name = "E"
        personality = ""
        skills = []
        scope = __import__("services.expert_scope", fromlist=["Scope"]).Scope()

    monkeypatch.setattr(briefings, "load", lambda u, e: object())
    monkeypatch.setattr(briefings, "prompt_block", lambda b, ctx_window=0: "BRIEFING")
    monkeypatch.setattr(source_tag, "current", lambda u=None: {"id": DEMO, "name": "Demo"})
    te = _run(expert_prompt.for_turn("alice", "t", Ex()))
    assert "BRIEFING" not in te.blocks and any('"Demo"' in b for b in te.blocks)
    te = _run(expert_prompt.for_turn("alice", "t", Ex(), pooled=False))   # the findings dock
    assert "BRIEFING" in te.blocks and not any('"Demo"' in b for b in te.blocks)


# ── Debug bundle ─────────────────────────────────────────────────────────────


def test_debug_bundle_holds_every_record_but_the_pdf(tmp_path, monkeypatch):
    from services import clients, doc_debug, ingest_hints

    extr = tmp_path / "extr"
    extr.mkdir()
    (extr / "5.json").write_text(json.dumps(SIDECAR))
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    (thumbs / "5.jpg").write_bytes(b"\xff\xd8jpg")
    monkeypatch.setattr(clients.sidecar_service, "extr_path", str(extr))
    monkeypatch.setattr(clients.thumbnail_service, "thumb_path", str(thumbs))
    hints = tmp_path / "hints.json"
    hints.write_text(json.dumps({"5": {"text": "read 210/80", "by": "a", "at": "x"}}))
    monkeypatch.setattr(ingest_hints, "default_path", lambda: hints)

    class FakeChroma:
        async def get(self, where=None, **k):
            assert where == {"paperless_id": {"$eq": 5}}
            return [{"id": "paperless_5_chunk_1", "document": "b", "metadata": {"chunk_index": 1, "header": 2}},
                    {"id": "paperless_5_chunk_0", "document": "a", "metadata": {"chunk_index": 0, "header": 2}}]

    monkeypatch.setattr(clients, "chroma", FakeChroma())
    data = _run(doc_debug.build_bundle(5))
    zf = zipfile.ZipFile(io.BytesIO(data))
    names = set(zf.namelist())
    assert {"sidecar.json", "chunks.json", "thumbnail.jpg", "ingest_hint.json", "manifest.json"} <= names
    assert not any(n.endswith(".pdf") for n in names)
    assert [c["text"] for c in json.loads(zf.read("chunks.json"))] == ["a", "b"]
    manifest = json.loads(zf.read("manifest.json"))
    assert manifest["document_id"] == 5 and manifest["chunks"] == 2
    assert manifest["sidecar_outdated"] is False


def test_debug_route_is_admin_and_debug_mode_only(monkeypatch):
    from app_ui import doc_debug_routes
    from services import doc_debug

    monkeypatch.setattr(doc_debug, "enabled", lambda: False)
    monkeypatch.setattr(doc_debug_routes, "current_is_admin", lambda: True)
    assert _run(doc_debug_routes.doc_debug_bundle(5)).status_code == 404
    monkeypatch.setattr(doc_debug, "enabled", lambda: True)
    monkeypatch.setattr(doc_debug_routes, "current_is_admin", lambda: False)
    assert _run(doc_debug_routes.doc_debug_bundle(5)).status_code == 404
