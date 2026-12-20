"""The reading dialog's history tab and the run view's links and wide axis."""

import json

from app_ui import ingest_run_view as rv
from services import ingest_stats


def test_history_newest_first_with_failed_and_junk(tmp_path):
    p = tmp_path / "stats.jsonl"
    lines = [
        json.dumps({"ts": 1, "doc": 5, "pages": 2, "seconds": 10, "ok": True}),
        "not json",
        json.dumps({"ts": 2, "doc": 7, "pages": 0, "seconds": 0, "ok": False}),
        json.dumps({"ts": 3, "pages": 1}),   # no document id
    ]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert [h["doc"] for h in ingest_stats.history(p)] == [7, 5]


def _doc(i: int) -> dict:
    return {"id": i, "title": f"Doc <{i}>", "state": "done", "read_start": 100.0 + i,
            "read_end": 101.0 + i, "embed_start": 101.0 + i, "embed_end": 102.0 + i}


def _t(s, **kw):
    return s.format(**kw) if kw else s


def test_run_view_titles_are_links():
    html = rv.docs_html(_t, [_doc(12)], now=200.0)
    assert 'data-pb-open="12"' in html
    assert "Doc &lt;12&gt;" in html


def test_run_view_scrolls_sideways_from_many_documents():
    few = rv.docs_html(_t, [_doc(i) for i in range(rv.WIDE_FROM - 1)], now=500.0)
    many = rv.docs_html(_t, [_doc(i) for i in range(rv.WIDE_FROM)], now=500.0)
    assert "is-wide" not in few
    assert "is-wide" in many
    assert f"{rv.WIDE_FROM * rv.WIDE_PX_PER_DOC}px" in many


def test_run_view_widens_only_with_begun_documents():
    waiting = [{"id": 900 + i, "title": "w", "state": "waiting"} for i in range(rv.WIDE_FROM * 2)]
    html = rv.docs_html(_t, [_doc(1)] + waiting, now=500.0)
    assert "is-wide" not in html
