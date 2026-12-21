"""Hybrid ingestion (docs/hybrid-ingestion-plan.md): routing, the number
check's merge, the document reading's cleaning, the learned time estimate and
when a hybrid sidecar is outdated. No Docling and no model run here."""

from __future__ import annotations


from config.extraction_rules import DOCUMENT_PROMPT_VERSION, PROMPT_VERSION
from pipelines import doc_reading, hybrid_read
from pipelines.hybrid_read import HybridPage, PageCheck
from services import ingest_profiles, ingest_stats, number_check
from services.sidecar_service import is_outdated

PROFILE = ingest_profiles.HYBRID


# ── number check ─────────────────────────────────────────────────────────────


def test_merge_takes_numbers_from_the_reading_and_keeps_ocr_words():
    text, taken, differing = number_check.merge("Blutdruck 143/86 mmHg Puls 7l", "Blutdmck 148/86 mmHg Puls 71")
    assert "148/86" in text and "Blutdruck" in text   # a word-only change keeps OCR
    # "7l" → "71" is too unlike to be the same group (MERGE_MIN_RATIO): kept.
    assert text == "Blutdruck 148/86 mmHg Puls 7l"
    assert taken and differing == 1


def test_merge_keeps_ocr_when_the_digits_are_the_same():
    # A TÜV approval number: OCR had it right, the reading changed its dots.
    text, taken, differing = number_check.merge("e4*2001/116* 0076*27-..;", "e4*2001/116* 0076*27--;")
    assert text == "e4*2001/116* 0076*27-..;" and taken == [] and differing == 1


def test_merge_keeps_ocr_where_the_reading_differs_only_in_spacing_or_is_unsure():
    text, taken, differing = number_check.merge("Wert 143/88", "Wert 143 / 88")
    assert text == "Wert 143/88" and not taken and differing == 1
    text, taken, _ = number_check.merge("Wert 143/88", "Wert 14?/88")
    assert text == "Wert 143/88" and not taken


def test_has_number_wants_three_digits_or_a_fraction():
    assert number_check.has_number("Rechnung 2024")
    assert number_check.has_number("RR 12/8")
    assert not number_check.has_number("Seite 2")


def test_full_vision_only_past_the_measured_rate():
    res = number_check.Result(items=10, changed=3, calls=1)
    assert number_check.needs_full_vision(res, min_items=8, max_rate=0.25)
    assert not number_check.needs_full_vision(   # too few numbers to judge by
        number_check.Result(items=4, changed=3, calls=1), min_items=8, max_rate=0.25)


# ── routing ──────────────────────────────────────────────────────────────────


def test_runs_group_pages_of_one_kind_and_respect_the_length():
    c = [PageCheck("digital", ""), PageCheck("digital", ""), PageCheck("scan", ""),
         PageCheck("empty", ""), PageCheck("digital", "")]
    assert hybrid_read.runs(c, 10) == [(False, 1, 2), (True, 3, 3), (False, 4, 5)]
    assert hybrid_read.runs(c[:2], 1) == [(False, 1, 1), (False, 2, 2)]


def test_a_digital_page_that_lost_text_goes_to_vision():
    p = HybridPage(1, "digital", page_text="x" * 100, scores={"parse": 0.95, "layout": 0.9})
    hybrid_read.route_digital(p, PageCheck("digital", "", letters=1000), PROFILE)
    assert p.route == "vision"
    p = HybridPage(1, "digital", page_text="x" * 900, scores={"parse": 0.95, "layout": 0.9})
    hybrid_read.route_digital(p, PageCheck("digital", "", letters=1000), PROFILE)
    assert p.route == "docling"


def test_a_page_whose_text_has_no_unicode_mapping_goes_to_vision():
    # A chart drawn in a Type 3 font without ToUnicode (#993): Docling's text
    # is glyph codes and its scores say 1.0.
    p = HybridPage(1, "digital", page_text="0121341 567 910111213 " * 40,
                   scores={"parse": 1.0, "layout": 0.9})
    hybrid_read.route_digital(p, PageCheck("digital", "", letters=500, unmapped=0.86), PROFILE)
    assert p.route == "vision" and "Unicode" in p.why
    p = HybridPage(1, "digital", page_text="x" * 900, scores={"parse": 1.0, "layout": 0.9})
    hybrid_read.route_digital(p, PageCheck("digital", "", letters=1000, unmapped=0.02), PROFILE)
    assert p.route == "docling"


def _chart_doc(cls: str, labels: list[str]):
    from docling_core.types.doc import (BoundingBox, DocItemLabel, DoclingDocument, ProvenanceItem,
                                        Size)

    doc = DoclingDocument(name="t")
    doc.add_page(page_no=1, size=Size(width=600, height=800))
    prov = ProvenanceItem(page_no=1, bbox=BoundingBox(l=10, t=700, r=500, b=100), charspan=(0, 0))
    pic = doc.add_picture(prov=prov)
    for t in labels:
        doc.add_text(label=DocItemLabel.TEXT, text=t, prov=prov, parent=pic)
    from docling_core.types.doc.document import (PictureClassificationMetaField,
                                                 PictureClassificationPrediction, PictureMeta)

    pic.meta = PictureMeta(classification=PictureClassificationMetaField(
        predictions=[PictureClassificationPrediction(class_name=cls, confidence=0.9)]))
    return doc


def test_a_charts_ticks_and_marker_glyphs_are_dropped():
    from services import docling_reader

    labels = ["0", "50", "250", "0.5", "Volume Flow Rate in l/min", "27.02.2026 -ku-",
              "24.02.2026", "七", "□", "Density (15 °C): 0.86 g/cm³"]
    doc = _chart_doc("line_chart", labels)
    dropped = docling_reader.prune_chart_labels(doc, 1)
    assert dropped == ["0", "50", "250", "0.5", "七", "□"]
    md = docling_reader.page_markdown(doc, 1)
    assert "Volume Flow Rate" in md and "24.02.2026" in md and "七" not in md
    assert "250" not in md
    assert docling_reader.prune_chart_labels(doc, 1) == []
    # A drawing's bare numbers are its dimensions: kept.
    assert docling_reader.prune_chart_labels(_chart_doc("engineering_drawing", ["120", "45"]), 1) == []


def test_dropped_chart_labels_do_not_come_back_from_the_layer():
    md, n = hybrid_read.restore_lost_lines("Volume Flow Rate", "0 50 100 150\nVolume Flow Rate",
                                           dropped=["0", "50", "100", "150"])
    assert n == 0 and md == "Volume Flow Rate"


def test_a_scan_routes_by_score_sharpness_and_ocr():
    good = {"score": 80, "issues": []}
    p = HybridPage(1, "scan", page_text="y" * 400, scores={"ocr": 0.95, "layout": 0.9}, scan_quality=good)
    hybrid_read.route_scan(p, PROFILE)
    assert p.route == "docling_ocr"
    for sq, sc in (({"score": 30, "issues": []}, {"ocr": 0.95}),
                   ({"score": 80, "issues": ["sharpness"]}, {"ocr": 0.95}),
                   (good, {"ocr": 0.5}), (good, {})):
        p = HybridPage(1, "scan", page_text="y" * 400, scores=sc, scan_quality=sq)
        hybrid_read.route_scan(p, PROFILE)
        assert p.route == "vision", (sq, sc)


def test_lines_docling_dropped_come_back_from_the_layer():
    md, n = hybrid_read.restore_lost_lines("Rechnung Nr. 4711", "Rechnung Nr. 4711\nBetrag 1.240,00 EUR")
    assert n == 1 and md.endswith("Betrag 1.240,00 EUR")
    assert hybrid_read.restore_lost_lines("Rechnung 4711", "Rechnung 4711") == ("Rechnung 4711", 0)


def test_the_page_record_says_how_it_was_read():
    p = HybridPage(2, "scan", route="docling_ocr", why="ok", scan_quality={"score": 70})
    rec = p.record()
    assert rec["extractor"] == "docling_ocr" and rec["scan_quality"] == {"score": 70}
    assert "number_check" not in rec


# ── Docling's pictures ───────────────────────────────────────────────────────


def test_logos_signatures_and_codes_are_no_pictures():
    from services.docling_reader import _KIND

    assert {_KIND[k] for k in ("logo", "icon", "signature", "qr_code", "bar_code")} == {None}
    assert _KIND["bar_chart"] == "chart" and _KIND["photograph"] == "photo"


# ── document reading ─────────────────────────────────────────────────────────


def test_parse_reads_fenced_and_thinking_answers():
    assert doc_reading.parse('```json\n{"summary": "a"}\n```') == {"summary": "a"}
    assert doc_reading.parse('<think>hm {"x":1}</think>{"summary": "b"}') == {"summary": "b"}
    assert doc_reading.parse("no json") == {}


def test_actions_need_an_iso_deadline_and_refs_must_be_in_the_text():
    acts = doc_reading._clean_actions([{"description": "Zahlen", "deadline": "2026-01-31"},
                                       {"description": "Bald", "deadline": "next week"}])
    assert [a["description"] for a in acts] == ["Zahlen"]
    refs = doc_reading._clean_refs([{"type": "Rechnung", "value": "RE-2024/0815"},
                                    {"type": "Akte", "value": "999999"}], "Rechnung re 2024 0815 vom")
    assert [r["value"] for r in refs] == ["RE-2024/0815"]


def test_parts_split_long_documents():
    pages = [{"page_number": i, "page_text": "w" * 1000} for i in range(1, 6)]
    assert [len(g) for g in doc_reading.parts(pages, limit=2100)] == [2, 2, 1]


# ── learned time estimate ────────────────────────────────────────────────────


def test_estimate_falls_back_then_learns(tmp_path):
    path = tmp_path / "s.jsonl"
    secs, learned = ingest_stats.estimate([(2, "hybrid", "hybrid")], path)
    assert not learned and secs == 2 * ingest_stats.DEFAULT_SPP["hybrid"]
    for i in range(ingest_stats.MIN_SAMPLES):
        ingest_stats.record(i, 2, 6.0, profile_id="hybrid", mode="hybrid", path=path)
    secs, learned = ingest_stats.estimate([(4, "hybrid", "hybrid"), (None, "hybrid", "hybrid")], path)
    assert learned and secs == 3.0 * 4 + 3.0 * 4   # unknown pages: the median of the known


def test_format_duration():
    assert ingest_stats.format_duration(30, lambda s: s) == "1 min"
    assert ingest_stats.format_duration(7800, lambda s: s) == "2 h 10 min"


# ── outdated ─────────────────────────────────────────────────────────────────


def _hybrid(**kw) -> dict:
    from pipelines.hybrid_read import HYBRID_VERSION

    return {"extractor": "hybrid", "hybrid_version": HYBRID_VERSION,
            "document_prompt_version": DOCUMENT_PROMPT_VERSION, "prompt_version": "0.1",
            "pages": [{"extractor": "docling"}], **kw}


def test_a_hybrid_sidecar_without_vision_pages_ignores_the_page_prompt():
    assert not is_outdated(_hybrid(), PROMPT_VERSION)
    assert is_outdated(_hybrid(pages=[{"extractor": "vision"}]), PROMPT_VERSION)
    assert is_outdated(_hybrid(hybrid_version="0"), PROMPT_VERSION)
    assert is_outdated(_hybrid(document_prompt_version="0"), PROMPT_VERSION)


def test_hybrid_3_to_4_rereads_only_documents_with_a_chart_on_a_docling_page():
    chart = [{"extractor": "docling", "images": [{"kind": "chart"}]}]
    assert is_outdated(_hybrid(hybrid_version="3", pages=chart), PROMPT_VERSION)
    assert not is_outdated(_hybrid(hybrid_version="3"), PROMPT_VERSION)
    assert not is_outdated(_hybrid(hybrid_version="3", pages=[
        {"extractor": "docling", "images": [{"kind": "photo"}]}]), PROMPT_VERSION)
    assert is_outdated(_hybrid(hybrid_version="2"), PROMPT_VERSION)


def test_scan_record_feeds_the_index(tmp_path):
    import json

    from services.sidecar_service import SidecarService

    svc = SidecarService.__new__(SidecarService)
    svc.extr_path = str(tmp_path)
    (tmp_path / "5.json").write_text(json.dumps({"paperless_id": 5, "scan_score": 31}))
    (tmp_path / "6.json").write_text(json.dumps({"paperless_id": 6}))
    svc.create_index_file()
    assert json.loads((tmp_path / "index.json").read_text())["scan_scores"] == {"5": 31}


