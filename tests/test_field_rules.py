"""Custom fields and field rules (docs/field-rules-plan.md)."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from models.custom_field import FieldValue
from pipelines import field_fill as ff
from services import custom_fields as cf
from services import field_rules as fr

VS_EXAMPLES = ["VS 2026/111", "VS2026/111", "VS26/111", "VS 2026/111-E"]


def _rule(**kw) -> fr.Rule:
    r = fr.Rule(field_id=1, field_name="Versuchs-Nr.", examples=kw.pop("examples", VS_EXAMPLES), **kw)
    r.pattern = fr.pattern_from_examples(r.examples)
    return r


def _find(rule: fr.Rule, text: str) -> list[str]:
    rx = fr.compile_pattern(rule.pattern)
    return [fr.canonical(rule.pattern, m) for m in rx.finditer(text)]


# ── Patterns ──────────────────────────────────────────────────────────────────


def test_every_spelling_is_one_canonical_value():
    r = _rule()
    assert _find(r, "VS 2026/111 VS2026/111 vs 26/111") == ["VS 2026/111"] * 3


def test_suffix_is_part_of_the_value():
    r = _rule()
    assert _find(r, "Bericht VS 2026/111-E (englisch)") == ["VS 2026/111-E"]
    assert _find(r, "vs26/16-e") == ["VS 2026/16-E"]


def test_never_inside_a_longer_word_or_number():
    r = _rule()
    assert _find(r, "ABVS 2026/111 und VS 2026/1112345") == []


def test_year_slot_is_found_and_written_with_four_digits():
    p = fr.pattern_from_examples(["VS 2026/111", "VS26/12"])
    assert [s.kind for s in p.slots] == ["lit", "year", "digits"]
    assert fr._year4("26") == "2026"
    assert fr._year4("98") == "1998"


def test_examples_of_different_shapes_are_refused():
    with pytest.raises(ValueError):
        fr.pattern_from_examples(["VS 2026/111", "2026/111 VS"])


def test_an_invoice_number_and_a_date_are_patterns_too():
    inv = fr.pattern_from_examples(["RE-2024-0815", "RE 2024 0816"])
    rx = fr.compile_pattern(inv)
    assert [fr.canonical(inv, m) for m in rx.finditer("Rechnung RE2024-0817")] == ["RE-2024-0817"]
    d = fr.pattern_from_examples(["14.03.2026", "4.3.2026"])
    rx = fr.compile_pattern(d)
    assert [m.group(0) for m in rx.finditer("Prüfdatum: 4.3.2026")] == ["4.3.2026"]


def test_expert_regex_with_a_value_group():
    p = fr.Pattern(regex=r"Kunde\s*(?P<value>K\d{5})")
    rx = fr.compile_pattern(p)
    m = next(rx.finditer("Kunde K12345"))
    assert fr.canonical(p, m) == "K12345"


# ── Candidates and the decision ───────────────────────────────────────────────

SIDECAR = {
    "pages": [
        {"page_number": 1, "page_text": "Prüfbericht Nr. VS26/199\nBezug: VS 2025/147\nKunde X"},
        {"page_number": 2, "page_text": "Versuchs-Nr.\nVS 2026/199\nsiehe VS 2025/158"},
    ],
    "tables": [{"page_number": 2, "rows": [{"Versuch": "VS 25/147", "Ergebnis": "ok"}]}],
    "cross_refs": [{"type": "Prüfnummer", "value": "VS 2026/199"}],
}


def test_labelled_value_wins_and_mentions_are_not_own():
    r = _rule(labels=["Versuchs-Nr.", "Prüfbericht*"], not_after=["siehe", "Bezug"])
    cands = fr.candidates(r, SIDECAR, title="Bericht VS 2026/199")
    by_value = {(c.value, c.source): c for c in cands}
    assert by_value[("VS 2025/147", "text")].negated
    assert by_value[("VS 2025/158", "text")].negated
    # label on the line above, form layout
    assert any(c.labelled and c.page == 2 and c.label == "Versuchs-Nr." for c in cands)
    d = fr.decide(r, cands)
    assert (d.outcome, d.values, d.reason) == (fr.FOUND, ["VS 2026/199"], "labelled")


def test_all_takes_every_value_but_mentions():
    r = _rule(labels=["Versuchs-Nr."], not_after=["siehe", "Bezug"], takes=fr.TAKES_ALL,
              label_mode=fr.LABEL_OFF)
    d = fr.decide(r, fr.candidates(r, SIDECAR))
    assert d.values == ["VS 2026/199", "VS 2025/147"]  # the table row is not after a not-after word
    r.include_mentions = True
    assert "VS 2025/158" in fr.decide(r, fr.candidates(r, SIDECAR)).values


def test_two_values_at_one_step_is_ambiguous():
    sc = {"pages": [{"page_number": 1, "page_text": "VS 2026/1 und VS 2026/2"}]}
    r = _rule(label_mode=fr.LABEL_PREFERRED)
    d = fr.decide(r, fr.candidates(r, sc))
    assert d.outcome == fr.AMBIGUOUS and d.values == ["VS 2026/1", "VS 2026/2"]


def test_required_label_ignores_unlabelled_values():
    sc = {"pages": [{"page_number": 1, "page_text": "VS 2026/1"}]}
    r = _rule(labels=["Versuchs-Nr."], label_mode=fr.LABEL_REQUIRED)
    assert fr.decide(r, fr.candidates(r, sc)).outcome == fr.NO_MATCH
    r.label_mode = fr.LABEL_PREFERRED
    assert fr.decide(r, fr.candidates(r, sc)).values == ["VS 2026/1"]


def test_title_beats_other_values():
    sc = {"pages": [{"page_number": 1, "page_text": "VS 2026/1 und VS 2026/2"}]}
    r = _rule(label_mode=fr.LABEL_PREFERRED, use_title=True)
    d = fr.decide(r, fr.candidates(r, sc, title="VS 2026/2 Ergebnis"))
    assert (d.values, d.reason) == (["VS 2026/2"], "in the title")


def test_the_title_is_not_read_unless_asked():
    sc = {"pages": [{"page_number": 1, "page_text": "VS 2026/1"}]}
    r = _rule(label_mode=fr.LABEL_PREFERRED)
    cands = fr.candidates(r, sc, title="VS 2026/2 Ergebnis")
    assert all(c.source != fr.SRC_TITLE for c in cands)
    assert fr.decide(r, cands).values == ["VS 2026/1"]


def test_table_header_is_a_label():
    sc = {"pages": [{"page_number": 1, "page_text": ""}],
          "tables": [{"page_number": 1, "rows": [{"Versuchs-Nr.": "VS 26/7", "x": "1"}]}]}
    r = _rule(labels=["Versuchs-Nr."], label_mode=fr.LABEL_REQUIRED)
    assert fr.decide(r, fr.candidates(r, sc)).values == ["VS 2026/7"]


# ── Field types ───────────────────────────────────────────────────────────────


def _def(kind: str, **kw) -> cf.FieldDef:
    return cf.FieldDef(id=1, name="F", data_type=kind, **kw)


def test_values_fit_their_field_type():
    assert fr.to_api("VS 2026/1", _def("string")) == "VS 2026/1"
    assert fr.to_api("1.240,50 €", _def("monetary")) == "EUR1240.50"
    assert fr.to_api("12", _def("integer")) == 12
    assert fr.to_api("14.03.2026", _def("date")) == "2026-03-14"
    assert fr.to_api("x", _def("boolean")) is True
    sel = _def("select", options=(("a1", "Bestanden"), ("a2", "Ausfall")))
    assert fr.to_api("bestanden", sel) == "a1"


def test_unfit_values_are_refused_never_forced():
    with pytest.raises(fr.Unfit):
        fr.to_api("x" * 200, _def("string"))
    with pytest.raises(fr.Unfit):
        fr.to_api("1,5", _def("integer"))
    with pytest.raises(fr.Unfit):
        fr.to_api("Unbekannt", _def("select", options=(("a1", "Bestanden"),)))
    with pytest.raises(fr.Unfit):
        fr.to_api("03/04/2026", _def("date"))  # d/m or m/d: two readings


# ── The write table ───────────────────────────────────────────────────────────


def _doc(value=None, can_change=True, doc_id=5):
    fields = [] if value is None else [FieldValue(field_id=1, name="F", value=value, display=str(value))]
    return SimpleNamespace(id=doc_id, title="Bericht", custom_fields=fields, user_can_change=can_change,
                           document_type_id=None, correspondent_id=None, tag_ids=[])


SC_ONE = {"pages": [{"page_number": 1, "page_text": "Versuchs-Nr.: VS 2026/9"}]}


def _plan(doc, data=None, sc=SC_ONE, **kw):
    r = _rule(labels=["Versuchs-Nr."], **kw)
    data = data or {"fills": {}, "cleared": {}, "scanned": {}}
    return ff.plan_document(r, doc, sc, _def("string"), data)


def test_empty_field_is_written():
    p = _plan(_doc())
    assert (p.action, p.new) == (ff.WRITE, "VS 2026/9")


def test_value_set_by_hand_is_never_touched():
    p = _plan(_doc("VS 2026/8"))
    assert p.action == ff.MANUAL


def test_our_value_may_change_or_clear():
    data = {"fills": {"5": {"1": {"value": "VS 2026/8", "rule": "r"}}}, "cleared": {}, "scanned": {}}
    assert _plan(_doc("VS 2026/8"), data).action == ff.CHANGE
    assert _plan(_doc("VS 2026/8"), data, sc={"pages": [{"page_text": "nichts"}]}).action == ff.CLEAR
    data["fills"]["5"]["1"]["value"] = "VS 2026/9"
    assert _plan(_doc("VS 2026/9"), data).action == ff.SAME


def test_value_the_user_removed_is_not_written_again():
    data = {"fills": {"5": {"1": {"value": "VS 2026/9", "rule": "r"}}}, "cleared": {}, "scanned": {}}
    assert _plan(_doc(None), data).action == ff.REMOVED
    data = {"fills": {}, "cleared": {"5": {"1": "2026-12-10"}}, "scanned": {}}
    assert _plan(_doc(None), data).action == ff.REMOVED


def test_no_write_permission_and_out_of_scope():
    assert _plan(_doc(can_change=False)).action == ff.READ_ONLY
    p = _plan(_doc(), scope={"document_types": [99]})
    assert p.action == ff.NO_MATCH and p.reason == "out of scope"


# ── Custom fields in the app ──────────────────────────────────────────────────


def test_definitions_and_display():
    d = cf.parse_def({"id": 3, "name": "Ergebnis", "data_type": "select",
                      "extra_data": {"select_options": [{"id": "x1", "label": "Bestanden"}]}})
    assert cf.display(d, "x1") == "Bestanden"
    m = cf.parse_def({"id": 4, "name": "Preis", "data_type": "monetary", "extra_data": {}})
    assert cf.display(m, "EUR12.50") == "12.50 EUR"
    old = cf.parse_def({"id": 5, "name": "Alt", "data_type": "select",
                        "extra_data": {"select_options": ["a", "b"]}})
    assert cf.display(old, 1) == "b"


def test_values_of_skips_invisible_fields():
    defs = {1: cf.parse_def({"id": 1, "name": "Versuchs-Nr.", "data_type": "string"})}
    out = cf.values_of([{"field": 1, "value": "VS 2026/1"}, {"field": 9, "value": "geheim"}], defs)
    assert [(f.name, f.display) for f in out] == [("Versuchs-Nr.", "VS 2026/1")]


def test_field_value_matches_in_any_spelling():
    doc = _doc("VS 2026/111")
    doc.custom_fields[0].name = "Versuchs-Nr."
    assert cf.matches(doc, "vs26/111")
    assert cf.matches(doc, "2026/111")
    assert not cf.matches(doc, "VS 2026/111-E")
    assert cf.matches(doc, "", field_name="versuchs-nr.")
    assert not cf.matches(doc, "VS 2026/111", field_name="Other")


def test_browser_facet_and_quick_filter():
    from app_ui import doc_facets as fx

    doc = SimpleNamespace(
        id=1, title="t", correspondent=None, document_type=None, tags=[], owner_name=None,
        created=datetime(2026, 1, 1), added=datetime(2026, 1, 1),
        custom_fields=[FieldValue(field_id=7, name="Versuchs-Nr.", data_type="string",
                                  value="VS 2026/1", display="VS 2026/1")])
    assert fx.field_facets([doc]) == {"field:7": "Versuchs-Nr."}
    assert fx.values_of(doc, "field:7") == ["VS 2026/1"]
    f = fx.Filters(text="vs26/1")
    assert fx.matches(doc, f)
    f = fx.Filters()
    f.cycle("field:7", "VS 2026/1")
    q = fx.to_query(f)
    assert ("k", "7:VS 2026/1") in q

    class P(dict):
        def getlist(self, k):
            return [v for kk, v in q if kk == k]

    back, _x = fx.from_query(P())
    assert back.sel == {"field:7": {"VS 2026/1": 1}}


def test_one_number_never_splits_into_two_slots():
    p = fr.pattern_from_examples(["30 439 29308", "35813/60237"])
    rx = fr.compile_pattern(p)
    assert [m.group(0) for m in rx.finditer("2026_03_31_Bericht")] == []
    assert [fr.canonical(p, m) for m in rx.finditer("St.-Nr. 35813/60237")] == ["35813 60237"]


def test_labels_are_preferred_by_default_and_no_page_counts():
    """Labelled first, then the title, then the only value — no step that
    prefers a page (a "first page" step was not universal)."""
    assert fr.Rule().label_mode == fr.LABEL_PREFERRED
    sc = {"pages": [{"page_number": 1, "page_text": "VS 2026/1"},
                    {"page_number": 2, "page_text": "VS 2026/2"}]}
    r = _rule()
    d = fr.decide(r, fr.candidates(r, sc))
    assert (d.outcome, d.reason) == (fr.AMBIGUOUS, "only value")



def test_examples_define_the_shape():
    """One example "VS26/111-E" matches only that shape: the suffix is
    required and no year slot is guessed. Nothing after the label then: the
    two cited "-E" reports are two values — ambiguous, nothing written."""
    p = fr.pattern_from_examples(["VS26/111-E"])
    assert not p.tail
    sc = {"pages": [{"page_number": 1, "page_text": (
        "Versuchsbericht Nr. VS 2026/230\n\n"
        "Vorausgegangene Berichte: VS 26/83-E, VS 26/179-E")}]}
    r = fr.Rule(field_id=1, examples=["VS26/111-E"], labels=["Versuchsbericht Nr."], pattern=p)
    assert fr.decide(r, fr.candidates(r, sc)).outcome == fr.AMBIGUOUS
    r.examples = ["VS26/111-E", "VS 2026/111"]
    r.pattern = fr.pattern_from_examples(r.examples)
    assert fr.decide(r, fr.candidates(r, sc)).values == ["VS2026/230"]


def test_a_year_needs_both_spellings_in_the_examples():
    one = fr.pattern_from_examples(["VS 2026/111"])
    assert [s.kind for s in one.slots] == ["lit", "digits", "digits"]
    rx = fr.compile_pattern(one)
    assert [m.group(0) for m in rx.finditer("VS 26/83 und VS 2026/84")] == ["VS 2026/84"]
    both = fr.pattern_from_examples(["VS 2026/111", "VS 26/111"])
    assert both.slots[1].kind == "year"


# ── Where on the page ─────────────────────────────────────────────────────────

SC_957 = {"pages": [{"page_number": 1, "page_text": (
    "Versuchsbericht Nr. VS 2026/230\n\nVorausgegangene Berichte: VS 26/83-E, VS 26/204")}]}


def _w(text, y):
    return SimpleNamespace(text=text, box=(0.1, y, 0.05, 0.01))


# The OCR layer of #957 p. 1: the own number high up, the cited ones at 46 %.
WORDS_957 = {1: [_w("Versuchsbericht", 0.11), _w("Nr.", 0.11), _w("VS", 0.115), _w("2026/230", 0.115),
                 _w("Vorausgegangene", 0.46), _w("Berichte:", 0.46), _w("VS", 0.462), _w("26/83-E,", 0.462),
                 _w("VS", 0.462), _w("26/204", 0.462)]}


def _band(**kw):
    return _rule(examples=["VS 2026/111", "VS 26/111-E"], label_mode=fr.LABEL_OFF,
                 region={"page": 1, "top": 0, "bottom": 33}, **kw)


def test_a_band_takes_only_what_is_printed_inside_it():
    r = _band()
    cands, why = fr.region_filter(r, fr.candidates(r, SC_957), WORDS_957, 1)
    d = fr.decide(r, cands)
    assert (d.outcome, d.values) == (fr.FOUND, ["VS 2026/230"])
    # Without the band the three values are ambiguous.
    r.region = {}
    assert fr.decide(r, fr.candidates(r, SC_957)).outcome == fr.AMBIGUOUS


def test_a_band_without_a_text_layer_takes_nothing():
    r = _band()
    p = ff.plan_document(r, _doc(), SC_957, _def("string"),
                         {"fills": {}, "cleared": {}, "scanned": {}}, words={})
    assert (p.action, p.reason) == (ff.NO_MATCH, "position not found")
    r.region = {"page": 1, "top": 60, "bottom": 100}
    p = ff.plan_document(r, _doc(), SC_957, _def("string"),
                         {"fills": {}, "cleared": {}, "scanned": {}}, words=WORDS_957)
    assert (p.action, p.reason) == (ff.NO_MATCH, "not in the region")


def test_an_empty_region_is_no_region():
    assert not fr.has_region(_rule(region={"page": 0, "top": 0, "bottom": 100}))
    assert fr.has_region(_rule(region={"page": -1}))
    assert fr.region_page(_rule(region={"page": -1}), 4) == 4


# ── Renaming by a rule ────────────────────────────────────────────────────────


def _rdoc(title="Bericht", original="Bericht.pdf"):
    d = _doc()
    d.title, d.original_file_name = title, original
    d.created, d.document_type, d.correspondent = datetime(2026, 11, 13), "Versuchsbericht", "ARGO"
    return d


def _rplan(doc, data=None, done=None, described=None, template="{year}_{value}_{correspondent}"):
    r = _rule(labels=["Versuchs-Nr."], rename=True, rename_template=template)
    data = data or {"fills": {}, "cleared": {}, "scanned": {}, "titles": {}}
    return ff.plan_document(r, doc, SC_ONE, _def("string"), data,
                            titles_done=done or {}, described=described or {})


def test_a_rule_renames_with_its_value():
    p = _rplan(_rdoc())
    assert (p.title_action, p.new_title) == (ff.TITLE_RENAME, "2026_VS_2026_9_ARGO")


def test_a_title_typed_by_hand_is_never_renamed():
    assert _rplan(_rdoc(title="Mein Titel")).title_action == ff.TITLE_MANUAL
    # The template rename's title and the rule's own last title are not by hand.
    done = {"5": {"to": "2026_Versuchsbericht_Balg"}}
    assert _rplan(_rdoc(title="2026_Versuchsbericht_Balg"), done=done).title_action == ff.TITLE_RENAME
    data = {"fills": {}, "cleared": {}, "scanned": {}, "titles": {"5": {"to": "alt"}}}
    assert _rplan(_rdoc(title="alt"), data=data).title_action == ff.TITLE_RENAME
    assert _rplan(_rdoc(title="geändert"), data=data).title_action == ff.TITLE_MANUAL


def test_a_rename_waits_for_the_description_in_the_preview():
    p = _rplan(_rdoc(), template="{value}_{description}")
    assert p.new_title == f"VS_2026_9_{ff.DESCRIPTION_LATER}"
    from pipelines import title_rename as tr

    p = _rplan(_rdoc(), template="{value}_{description}",
               described={"5": {"subject": "Balg Öleinlagerung", "doc_type": "", "v": tr.DESCRIPTION_VERSION}})
    assert p.new_title == "VS_2026_9_Balg_Öleinlagerung"


def test_no_rename_without_a_value_or_when_off():
    p = _rplan(_rdoc(), template="")
    assert p.title_action == ff.TITLE_NONE
    r = _rule(labels=["Versuchs-Nr."], rename=False, rename_template="{value}")
    p = ff.plan_document(r, _rdoc(), SC_ONE, _def("string"), {"fills": {}, "cleared": {}, "scanned": {}})
    assert p.title_action == ff.TITLE_NONE


# ── A drawn area ──────────────────────────────────────────────────────────────


def _wb(text, x, y, w=0.06, h=0.012):
    return SimpleNamespace(text=text, box=(x, y, w, h))


# An address block top left, a report number top right, body text below.
WORDS_AREA = {1: [
    _wb("Muster", 0.08, 0.10), _wb("GmbH", 0.15, 0.10),
    _wb("Hauptstr.", 0.08, 0.12), _wb("5", 0.16, 0.12),
    _wb("Nr.", 0.70, 0.10), _wb("VS", 0.74, 0.10), _wb("2026/230", 0.78, 0.10),
    _wb("Bezug:", 0.08, 0.40), _wb("VS", 0.16, 0.40), _wb("26/83", 0.20, 0.40),
]}
#: A rough freehand loop around the address block.
LOOP = [[0.05, 0.08], [0.25, 0.07], [0.27, 0.14], [0.06, 0.15]]
#: Around the report number, top right.
LOOP_NR = [[0.65, 0.08], [0.95, 0.08], [0.95, 0.13], [0.65, 0.13]]


def test_a_drawn_loop_takes_what_is_inside_as_written():
    r = fr.Rule(field_id=1, extract=fr.EXTRACT_TEXT, region={"page": 1, "shape": LOOP})
    cands, why = fr.area_candidates(r, WORDS_AREA, 1)
    d = fr.decide(r, cands)
    assert (d.outcome, d.values) == (fr.FOUND, ["Muster GmbH\nHauptstr. 5"])
    # A short text field gets one line.
    assert fr.to_api(d.values[0], _def("string")) == "Muster GmbH Hauptstr. 5"


def test_separate_terms_are_one_value_per_line():
    r = fr.Rule(field_id=1, extract=fr.EXTRACT_TERMS, region={"page": 1, "shape": LOOP})
    p = ff.plan_document(r, _doc(), None, _def("string"),
                         {"fills": {}, "cleared": {}, "scanned": {}}, words=WORDS_AREA)
    assert (p.action, p.new_display) == (ff.WRITE, "Muster GmbH, Hauptstr. 5")
    assert fr.area_terms(["a; b", "c | a"]) == ["a", "b", "c"]


def test_an_area_needs_no_analysis_but_a_text_layer():
    r = fr.Rule(field_id=1, extract=fr.EXTRACT_TEXT, region={"page": 1, "shape": LOOP})
    p = ff.plan_document(r, _doc(), None, _def("string"),
                         {"fills": {}, "cleared": {}, "scanned": {}}, words={})
    assert (p.action, p.reason) == (ff.NO_MATCH, "position not found")


def test_a_pattern_inside_a_drawn_area():
    r = _rule(examples=["VS 2026/111", "VS 26/111"], label_mode=fr.LABEL_OFF,
              region={"page": 1, "shape": LOOP_NR})
    sc = {"pages": [{"page_number": 1, "page_text": "Nr. VS 2026/230\nBezug: VS 26/83"}]}
    cands, _why = fr.region_filter(r, fr.candidates(r, sc), WORDS_AREA, 1)
    assert fr.decide(r, cands).values == ["VS 2026/230"]


def test_an_older_band_is_a_full_width_rectangle():
    r = fr.Rule(region={"page": 1, "top": 0, "bottom": 33})
    assert fr.region_shape(r) == [(0.0, 0.0), (1.0, 0.0), (1.0, 0.33), (0.0, 0.33)]
    assert fr.in_region(r, 0.9, 0.2) and not fr.in_region(r, 0.5, 0.5)


def test_a_drawn_stroke_is_thinned_and_kept_on_the_page():
    import math

    stroke = [[0.5 + 0.3 * math.cos(t / 100), 0.5 + 0.3 * math.sin(t / 100)] for t in range(0, 629)]
    stroke.append([1.4, -0.2])
    shape = fr.simplify_shape(stroke)
    assert 3 <= len(shape) <= fr.SHAPE_MAX_POINTS
    assert all(0 <= x <= 1 and 0 <= y <= 1 for x, y in shape)
    assert fr.in_polygon([tuple(p) for p in shape], 0.5, 0.5)
    assert fr.simplify_shape([[0.1, 0.1], [0.1, 0.1]]) == []


def test_scope_by_a_custom_field_that_has_a_value():
    r = fr.Rule(scope={"fields": [1]})
    assert r.in_scope(_doc(value="x"))
    assert not r.in_scope(_doc())


def test_an_expert_regex_with_anchors_finds_the_value_in_running_text():
    # Written for the value alone, ^…$ matched only a page that was nothing
    # but the value: "VS 2026/7" in a sentence was never found.
    p = fr.Pattern(regex=r"^VS\s?(19|20)?\d{2}/\d{1,3}(-E(-V)?|-V(-E)?)?$")
    rx = fr.compile_pattern(p)
    assert rx.search("Prüfbericht VS 2026/7 vom 3.2.").group(0) == "VS 2026/7"
    assert rx.search("VS 2026/7123") is None
    assert fr._unanchored(r"\Aab\Z") == "ab"
    assert fr._unanchored(r"ab\$") == r"ab\$"  # an escaped dollar stays


def test_a_rule_title_value_has_no_spaces_or_slashes():
    assert ff.title_value("VS 2026/7-E") == "VS_2026_7-E"
    assert ff.title_value(" a: b ") == "a_b"


def test_area_text_layers_are_read_once(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from services import citations, doc_image_service

    ff._WORDS.clear()
    doc = SimpleNamespace(id=7, page_count=1, modified="2026-12-01")
    rule = fr.Rule(extract=fr.EXTRACT_TEXT, region={"page": 1, "shape": [[0, 0], [1, 0], [1, 1], [0, 1]]})
    reads = []

    async def seen(doc_id, token):
        return doc

    async def src(doc_id, token):
        return doc, b"%PDF"

    monkeypatch.setattr(doc_image_service, "visible_doc", seen)
    monkeypatch.setattr(doc_image_service, "fetch_source", src)
    monkeypatch.setattr(citations, "pdf_words", lambda pdf, p: reads.append(p) or ["w"])
    for _ in range(2):
        assert asyncio.run(ff.page_words(rule, doc, None, "tok")) == {1: ["w"]}
    assert reads == [1]


def test_a_misread_reference_is_not_a_second_value_in_the_area():
    """#972: the layer prints "VS 2026/18-E" in the area; a reference the
    model wrote as "VS 2026/18 -E" gives "VS 2026/18" under an expert regex,
    and the forgiving lookup put it on the same first word."""
    sc = {"pages": [{"page_number": 1, "page_text": "Test Report No. VS 2026/18-E"}],
          "cross_refs": [{"type": "Version", "value": "VS 2026/18 -E"}]}
    words = {1: [_wb("Nr.", 0.70, 0.10), _wb("VS", 0.74, 0.10), _wb("2026/18-E", 0.78, 0.10)]}
    r = _rule(label_mode=fr.LABEL_PREFERRED, region={"page": 1, "shape": LOOP_NR})
    r.pattern = fr.Pattern(regex=r"^VS\s?(19|20)?\d{2}/\d{1,3}(-E-V|-E|-V-E|-V)?$")
    cands, why = fr.region_filter(r, fr.candidates(r, sc), words, 1)
    d = fr.decide(r, cands)
    assert (d.outcome, d.values) == (fr.FOUND, ["VS 2026/18-E"])
