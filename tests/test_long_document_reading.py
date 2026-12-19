"""A long document is read as an excerpt: its beginning, its end and the
headings of all pages (pipelines/doc_reading.py)."""

import asyncio
import json

import pytest

from pipelines import doc_reading
from pipelines.doc_reading import outline, outline_text, plan


def _pages(n: int, chars: int = 2_000, heading_every: int = 0) -> list[dict]:
    out = []
    for i in range(1, n + 1):
        text = ("x " * (chars // 2)).strip()
        if heading_every and i % heading_every == 0:
            text = f"## Chapter {i // heading_every}\n\n{text}"
        out.append({"page_number": i, "page_text": text, "images": []})
    return out


@pytest.fixture(autouse=True)
def _no_admin_setting(monkeypatch):
    from werkbank import settings_store as ws

    monkeypatch.setattr(ws, "get_full_read_pages", lambda: None)


def test_a_short_document_is_read_whole():
    p = plan(_pages(20))
    assert not p.long and p.head == list(range(1, 21)) and p.tail == []


def test_a_long_document_is_read_at_its_beginning_and_its_end():
    limit = doc_reading.full_read_limit()
    p = plan(_pages(2_000))
    assert p.long and p.limit == limit
    assert p.head[0] == 1 and p.tail[-1] == 2_000
    read = sum(len(doc_reading.page_block(pg)) for pg in _pages(2_000) if pg["page_number"] in p.pages)
    assert read <= limit * (doc_reading.HEAD_SHARE + doc_reading.TAIL_SHARE) + 2_100


def test_the_limit_is_text_not_sheets():
    assert not plan(_pages(200, chars=100)).long       # 200 nearly empty scans
    assert plan(_pages(25, chars=6_000)).long          # 25 dense pages


def test_head_and_tail_keep_at_least_one_page_each():
    p = plan(_pages(5, chars=60_000), limit=10_000)
    assert p.head == [1] and p.tail == [5]


def test_zero_reads_every_document_whole(monkeypatch):
    from werkbank import settings_store as ws

    monkeypatch.setattr(ws, "get_full_read_pages", lambda: 0)
    assert not plan(_pages(2_000)).long


def test_outline_keeps_a_running_head_once():
    pages = [{"page_number": i, "page_text": "## Contents\n\n### 1 Scope" if i == 1 else "## Contents\ntext"}
             for i in (1, 2, 3)]
    assert outline(pages) == [{"page": 1, "level": 2, "heading": "Contents"},
                              {"page": 1, "level": 3, "heading": "1 Scope"}]


def test_outline_text_spans_the_whole_document_within_its_limit():
    items = outline(_pages(2_000, chars=50, heading_every=2))
    text = outline_text(items, limit=600)
    lines = text.splitlines()
    assert len(text) <= 600 and lines[0].startswith("p. 2:")
    assert int(lines[-1].split(":")[0][3:]) > 1_800   # chapters from start to end


class _Vision:
    def __init__(self):
        self.prompts = []

    async def text_answer(self, prompt):
        self.prompts.append(prompt)
        return json.dumps({"page_summaries": {}, "summary": "s", "actions": [],
                           "cross_references": [], "document_type": "Handbuch"})


def test_read_sends_only_the_excerpt():
    pages = _pages(400, chars=3_000)
    for p in pages:
        p["page_text"] += f" PAGE{p['page_number']}MARK"
    rp = plan(pages)
    v = _Vision()
    res = asyncio.run(doc_reading.read(v, pages, language="German", read_plan=rp))
    sent = "\n".join(v.prompts)
    assert "PAGE1MARK" in sent and "PAGE400MARK" in sent and "PAGE200MARK" not in sent
    assert "excerpt of a document of 400 pages" in v.prompts[0]
    assert res.document_type == "Handbuch" and res.summary == ""   # several parts: reduced later


def test_a_long_hybrid_sidecar_read_in_full_is_outdated():
    from config.extraction_rules import DOCUMENT_PROMPT_VERSION, PROMPT_VERSION
    from pipelines.hybrid_read import HYBRID_VERSION
    from services.sidecar_service import is_outdated

    base = {"extractor": "hybrid", "hybrid_version": HYBRID_VERSION,
            "document_prompt_version": DOCUMENT_PROMPT_VERSION, "prompt_version": PROMPT_VERSION}
    long_pages = [{**p, "extractor": "docling"} for p in _pages(300)]
    short_pages = [{**p, "extractor": "docling"} for p in _pages(5)]
    assert is_outdated({**base, "pages": long_pages}, PROMPT_VERSION)
    assert not is_outdated({**base, "pages": long_pages, "excerpt": {"limit": 1}}, PROMPT_VERSION)
    assert not is_outdated({**base, "pages": short_pages}, PROMPT_VERSION)
    assert is_outdated({**base, "pages": short_pages, "excerpt": {"limit": 1}}, PROMPT_VERSION)
