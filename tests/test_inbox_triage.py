"""The inbox's merging and checks (services/inbox_triage.py): agreement, tag
sets, names, dates, the model's answer."""

import json

import pytest

from services import inbox_triage as tri
from services.inbox_triage import AI, ARCHIVE, PAPERLESS, Opinion

NAMES = {1: "Telekom Deutschland GmbH", 2: "Stadtwerke Musterstadt", 3: "Muster Bank AG"}
TEXT = "Stadtwerke\nMusterstadt\nRechnung vom 1. Dezember 2026\nfällig 15.12.2026\nNeue Firma e.K."


def test_two_sources_agree_over_the_current_value():
    m = tri.merge_single([Opinion(PAPERLESS, id=1), Opinion(AI, id=2), Opinion(ARCHIVE, id=2)], NAMES, 3)
    assert m.pick == "id:2" and m.agreed
    assert m.options[0]["sources"] == [AI, ARCHIVE]


def test_a_lone_opinion_only_fills_an_empty_field():
    assert tri.merge_single([Opinion(AI, id=2)], NAMES, None).pick == "id:2"
    assert not tri.merge_single([Opinion(AI, id=2)], NAMES, None).agreed
    assert tri.merge_single([Opinion(AI, id=2)], NAMES, 1).pick == ""


def test_disagreement_ticks_nothing():
    m = tri.merge_single([Opinion(AI, id=2), Opinion(PAPERLESS, id=1)], NAMES, None)
    assert m.pick == "" and len(m.options) == 2


def test_one_source_twice_is_not_agreement():
    m = tri.merge_single([Opinion(PAPERLESS, id=2), Opinion(PAPERLESS, id=2), Opinion(PAPERLESS, id=1)], NAMES, None)
    assert m.pick == ""


def test_an_invisible_or_rejected_object_is_no_option():
    m = tri.merge_single([Opinion(PAPERLESS, id=99), Opinion(AI, id=2), Opinion(ARCHIVE, id=2)], NAMES, None,
                         rejected={"id:2"})
    assert m.options == [] and m.pick == ""


def test_tags_are_a_set():
    names = {1: "a", 2: "b", 3: "c", 9: "To-Do"}
    m = tri.merge_tags([Opinion(PAPERLESS, id=1), Opinion(AI, id=1), Opinion(AI, id=2), Opinion(PAPERLESS, id=3),
                        Opinion(PAPERLESS, id=9)], names, {3, 9}, skip={9})
    assert [o["key"] for o in m.options] == ["id:1", "id:2"]   # 3 is there already, 9 is the inbox tag
    assert m.picks == ["id:1"] and not m.agreed


def test_exact_and_similar_names():
    assert tri.exact("telekom deutschland gmbh.", NAMES) == 1
    assert tri.exact("Telekom", NAMES) is None
    assert tri.similar("Telekom", NAMES) == [1]
    assert tri.similar("Stadtwerke Musterstadt GmbH", NAMES) == [2]
    # A word many carry says nothing.
    many = {i: f"Firma{i} GmbH" for i in range(1, 6)}
    assert tri.similar("Andere GmbH", many) == []


def test_date_must_be_in_the_text():
    m = tri.merge_date([Opinion(AI, name="2026-12-01"), Opinion(PAPERLESS, name="2026-12-01")], text=TEXT)
    assert m.pick == "2026-12-01" and m.agreed and "Dezember" in m.options[0]["passage"]
    m = tri.merge_date([Opinion(AI, name="2026-11-30"), Opinion(PAPERLESS, name="2026-11-30")], text=TEXT)
    assert m.pick == "" and m.options[0]["unchecked"]


def test_paperless_listing_other_dates_holds_a_lone_date_back():
    m = tri.merge_date([Opinion(AI, name="2026-12-01"), Opinion(PAPERLESS, name="2026-12-15")], text=TEXT)
    assert m.pick == ""


def test_find_name_over_lines_and_whole_words():
    assert tri.find_name("Stadtwerke Musterstadt", TEXT) == "Stadtwerke"
    assert tri.find_name("Stadt", TEXT) is None


def _answer(**kw):
    base = {"correspondent": {"name": ""}, "document_type": {"name": ""}, "tags": [], "date": {"value": ""}}
    return {**base, **kw}


KIND_NAMES = {"correspondents": NAMES, "document_types": {20: "Rechnung"}, "tags": {4: "Strom"}, "storage_paths": {}}
ALL = {"correspondent", "document_type", "tags"}


def test_canned_answer_maps_names_to_ids():
    a = _answer(correspondent={"name": "STADTWERKE Musterstadt", "new": True, "reason": "head"},
                document_type="Rechnung", tags=[{"name": "strom"}, {"name": "Strom"}],
                date={"value": "2026-12-01"})
    out = tri.ai_opinions(a, KIND_NAMES, TEXT, ALL)
    assert [o.id for o in out["correspondent"]] == [2] and out["correspondent"][0].reason == "head"
    assert [o.id for o in out["document_type"]] == [20] and [o.id for o in out["tags"]] == [4]
    assert out["date"][0].name == "2026-12-01"


def test_canned_answer_drops_what_does_not_hold():
    a = _answer(correspondent={"name": "Erfunden KG", "new": True}, document_type={"name": "Mahnung"},
                tags=[{"name": 12}, None, {"name": "x" * 200, "new": True}], date={"value": "2026-13-40"},
                storage_path={"name": "Erfundener Pfad", "new": True})
    out = tri.ai_opinions(a, KIND_NAMES, TEXT, ALL)
    # not in the text / not marked new / no name / no date / storage paths are never new
    assert all(out[k] == [] for k in ("correspondent", "document_type", "tags", "date", "storage_path"))


def test_a_similar_name_stays_an_alternative():
    out = tri.ai_opinions(_answer(correspondent={"name": "Stadtwerke Musterstadt GmbH", "new": True}), KIND_NAMES,
                          TEXT + "\nStadtwerke Musterstadt GmbH", ALL)
    assert out["correspondent"][0].id is None and out["similar"]["correspondent"] == [2]


def test_no_new_object_without_the_permission():
    a = _answer(correspondent={"name": "Neue Firma e.K.", "new": True}, tags=[{"name": "Neu", "new": True}])
    assert tri.ai_opinions(a, KIND_NAMES, TEXT, ALL)["correspondent"][0].name == "Neue Firma e.K."
    out = tri.ai_opinions(a, KIND_NAMES, TEXT, {"tags"})
    assert out["correspondent"] == [] and out["tags"][0].key == "new:neu"


def test_parse_answer():
    assert tri.parse_answer('<think>{no}</think>```json\n{"a": 1}\n```') == {"a": 1}
    for bad in ("", "no json", "[1]"):
        with pytest.raises(ValueError):
            tri.parse_answer(bad)
    with pytest.raises(json.JSONDecodeError):
        tri.parse_answer("{a: }")


def test_neighbour_votes():
    near = [(0.10, {"correspondent": 2, "tags": [4, 9]}), (0.11, {"correspondent": 2, "tags": [4]}),
            (0.30, {"correspondent": 1, "tags": []})]
    out = tri.neighbour_votes(near, {9})
    assert [o.id for o in out["correspondent"]] == [2] and [o.id for o in out["tags"]] == [4]
    assert tri.neighbour_votes(near[:1], set())["correspondent"] == []   # one document is no vote
    assert tri.neighbour_votes([], set())["tags"] == []


def _rec(**fields):
    ok = {"pick": "id:1", "agreed": True, "options": [{}]}
    f = {"correspondent": ok, "document_type": ok, "date": ok, "tags": {"picks": [], "agreed": True}, **fields}
    return {"stage": "done", "ai_error": "", "fields": f, "rules": []}


def test_all_agree():
    assert tri.all_agree(_rec())
    assert not tri.all_agree({**_rec(), "ai_error": "x"})
    assert not tri.all_agree(_rec(date={"pick": "", "agreed": False}))
    assert not tri.all_agree(_rec(document_type={"pick": "new:x", "agreed": True}))
    assert not tri.all_agree(_rec(tags={"picks": [], "agreed": False}))
    assert not tri.all_agree({**_rec(), "rules": [{"status": "ambiguous"}]})


def test_a_more_exact_type_is_offered_beside_a_general_one():
    kinds = {**KIND_NAMES, "document_types": {20: "Rechnung", 6: "Information"}}
    general = {"name": "Information", "specific": "Rücksendeerinnerung"}
    ops = tri.ai_opinions(_answer(document_type=general), kinds, TEXT, ALL)["document_type"]
    m = tri.merge_single(ops, kinds["document_types"], None)
    assert [o["name"] for o in m.options] == ["Information", "Rücksendeerinnerung"]
    assert m.pick == "id:6"          # offered, neither chosen nor in the way
    # Existing, without the right to add, or beside a new name: nothing extra.
    for entry, can in ((dict(general, specific="rechnung"), ALL), (general, {"tags"}),
                       (dict(general, name="Neu", new=True), ALL), (dict(general, specific=5), ALL)):
        assert not [o for o in tri.ai_opinions(_answer(document_type=entry), kinds, TEXT, can)["document_type"] if o.extra]


@pytest.mark.parametrize("name, ok", [("Erinnerung", True), ("Return reminder", True),
                                      ("Erinnerungsbrief zur Geräte-Rücksendung", False), ("x" * 41, False)])
def test_a_new_type_or_tag_is_a_label_not_a_sentence(name, ok):
    kinds = {**KIND_NAMES, "document_types": {6: "Information"}}
    new = {"name": name, "new": True}
    out = tri.ai_opinions(_answer(document_type=new, tags=[new]), kinds, TEXT, ALL)
    assert bool(out["document_type"]) is ok and bool(out["tags"]) is ok
    out = tri.ai_opinions(_answer(document_type={"name": "Information", "specific": name}), kinds, TEXT, ALL)
    assert any(o.extra for o in out["document_type"]) is ok


def test_a_long_existing_name_and_a_long_correspondent_stay():
    kinds = {**KIND_NAMES, "document_types": {7: "Bescheid über die Grundsteuer"}}
    out = tri.ai_opinions(_answer(document_type="Bescheid über die Grundsteuer",
                                  correspondent={"name": "Amt für Abfall Musterstadt", "new": True}),
                          kinds, "Amt für Abfall Musterstadt", ALL)
    assert out["document_type"][0].id == 7 and out["correspondent"][0].name == "Amt für Abfall Musterstadt"
