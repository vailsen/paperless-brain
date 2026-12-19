"""Docling reading ahead (pipelines/hybrid_read.DoclingAhead): the next
document is converted while the model reads this one."""

import asyncio
import types

import pytest

from pipelines import hybrid_read
from pipelines.hybrid_read import DoclingAhead, PageCheck


@pytest.fixture
def fake_docling(monkeypatch):
    """Twelve empty pages (runs 1–5, 6–10, 11–12 at REMOTE_RUN_MAX 5) and a
    docling-serve that logs each conversion."""
    from services import docling_reader

    calls: list[tuple] = []
    state = {"fail": set()}

    async def _convert(pdf, first, last, *, scan, lang=""):
        calls.append((pdf, first, last, "start"))
        await asyncio.sleep(0.01)
        if (first, last) in state["fail"]:
            raise RuntimeError("docling down")
        calls.append((pdf, first, last, "end"))
        return types.SimpleNamespace(doc=f"{pdf!r}:{first}-{last}", scores={})

    monkeypatch.setattr(docling_reader, "convert", _convert)
    monkeypatch.setattr(docling_reader, "endpoint", lambda: "http://docling")
    monkeypatch.setattr(docling_reader, "page_markdown", lambda doc, n: "")
    monkeypatch.setattr(hybrid_read, "precheck",
                        lambda pdf: ([PageCheck("empty", "") for _ in range(12)], [(595, 842)] * 12))
    return calls, state


def _profile():
    return types.SimpleNamespace(number_check=False, figure_min_pct=5)


def _read(pdf, ahead=None):
    async def go():
        import pipelines.hybrid_read as hr

        orig = hr.asyncio.to_thread

        async def _no_measure(fn, *a, **k):
            # The scan-quality measure opens the PDF; these pages are fakes.
            if getattr(fn, "__name__", "") == "_measure":
                return {}
            return await orig(fn, *a, **k)

        hr.asyncio.to_thread = _no_measure
        try:
            return await hybrid_read.read(pdf, _profile(), None, ahead=ahead)
        finally:
            hr.asyncio.to_thread = orig

    return go


def test_read_takes_the_conversions_read_ahead(fake_docling):
    calls, _ = fake_docling

    async def go():
        ahead = DoclingAhead(b"A")
        await asyncio.sleep(0.1)  # all three runs converted before reading starts
        pages = await _read(b"A", ahead)()
        return pages

    pages = asyncio.run(go())
    assert [c[1:3] for c in calls if c[3] == "end"] == [(1, 5), (6, 10), (11, 12)]
    assert len(calls) == 6  # nothing converted twice
    assert all(p.route == "empty" for p in pages)


def test_the_next_document_waits_for_the_one_before(fake_docling):
    calls, _ = fake_docling

    async def go():
        first = DoclingAhead(b"A")
        second = DoclingAhead(lang="de", after=first, fetch=lambda: asyncio.sleep(0, b"B"))
        assert await second.pdf_bytes() == b"B"  # fetched at once
        await asyncio.wait({first.task, second.task})

    asyncio.run(go())
    docs = [c[0] for c in calls]
    # One document at a time at docling-serve: every A before the first B.
    assert docs.index(b"B") > len(docs) - 1 - docs[::-1].index(b"A")


def test_a_failed_conversion_sends_its_pages_to_vision(fake_docling):
    calls, state = fake_docling
    state["fail"].add((6, 10))

    async def go():
        ahead = DoclingAhead(b"A")
        return await _read(b"A", ahead)()

    pages = asyncio.run(go())
    assert [p.route for p in pages[5:10]] == ["vision"] * 5
    assert all("Docling failed" in p.why for p in pages[5:10])
    assert all(p.route == "empty" for p in pages[:5] + pages[10:])


def test_a_cancelled_read_ahead_leaves_the_rest_to_read(fake_docling):
    calls, _ = fake_docling

    async def go():
        ahead = DoclingAhead(b"A")
        ahead.cancel()
        await asyncio.sleep(0)
        return await _read(b"A", ahead)()

    pages = asyncio.run(go())
    assert all(p.route == "empty" for p in pages)
    assert [c[1:3] for c in calls if c[3] == "end"] == [(1, 5), (6, 10), (11, 12)]


def test_read_ahead_holds_at_most_its_limit(fake_docling, monkeypatch):
    calls, _ = fake_docling
    monkeypatch.setattr(hybrid_read, "AHEAD_MAX_RUNS", 1)

    async def go():
        ahead = DoclingAhead(b"A")
        await asyncio.sleep(0.1)
        held = sum(1 for c in calls if c[3] == "end")
        await ahead.run(1, 5)
        await asyncio.sleep(0.05)
        after = sum(1 for c in calls if c[3] == "end")
        ahead.cancel()
        return held, after

    assert asyncio.run(go()) == (1, 2)


def test_reading_ahead_is_off_unless_the_admin_turns_it_on(monkeypatch):
    from werkbank import settings_store as ws

    store = {}
    monkeypatch.setattr(ws, "get", lambda k: store.get(k, ""))
    assert ws.get_docling_ahead() is False
    store[ws.DOCLING_AHEAD] = "1"
    assert ws.get_docling_ahead() is True
    store[ws.DOCLING_AHEAD] = "0"
    assert ws.get_docling_ahead() is False


def test_conversions_ahead_are_timed_for_the_run_view(fake_docling):
    async def go():
        ahead = DoclingAhead(b"A")
        await ahead.task
        return ahead.spans

    spans = asyncio.run(go())
    assert len(spans) == 3 and all(a <= b for a, b in spans)


def test_the_run_view_draws_docling_ahead_in_the_documents_row():
    from app_ui import ingest_run_view as rv

    def _(s):
        return s

    d = {"id": 7, "title": "Brief", "state": "done", "read_start": 110.0, "read_end": 120.0,
         "embed_start": 120.0, "embed_end": 122.0, "chunks": 2, "routes": {"docling": 1},
         "phases": [["llm", 111.0, 120.0]], "ahead": [[100.0, 104.0]]}
    out = rv.docs_html(_, [d], now=130.0)
    assert 'pb-rv-bar ahead' in out and "Docling ahead" in out
    # The axis starts at the conversion ahead, not at the reading.
    assert 'left:0.00%' in out
    assert "Docling, read ahead" in rv.legend_html(_, {"docs": [d]})
    assert "Docling, read ahead" not in rv.legend_html(_, {"docs": [{**d, "ahead": []}]})
