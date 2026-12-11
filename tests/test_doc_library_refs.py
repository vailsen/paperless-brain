"""The Library's "References" grouping (app_ui/doc_library.reference_nodes)."""

import datetime
from types import SimpleNamespace as NS

from app_ui.doc_library import build_nodes

REFS = {
    1: [{"type": "Typ", "value": "31937800"}, {"type": "Versuchsbericht Nr.", "value": "VS 2026/226"},
        {"type": "Jahr", "value": "2026"}],
    2: [{"type": "SAP-Nr. Kopfteil", "value": "31 937 800"}],
    3: [{"type": "Typ", "value": "31937800"}],
    99: [{"type": "Geheim", "value": "NOT-LISTED-4711"}],  # not among the listed documents
}


def _doc(i, day):
    return NS(id=i, title=f"Doc {i}", created=datetime.datetime(2026, 11, day), tags=[], correspondent="", document_type="",
              owner_name="", added=None)


def test_values_group_their_documents_shared_ones_first():
    docs = [_doc(1, 1), _doc(2, 5), _doc(3, 3)]
    nodes = build_nodes(docs, "reference", "(none)", refs_of=lambda i: REFS.get(i, []))
    labels = [n["label"] for n in nodes]
    # "31937800" in three documents, spelled two ways, labelled two ways; the year is trivial.
    assert labels == ["31937800 · Typ, SAP-Nr. Kopfteil", "VS 2026/226 · Versuchsbericht Nr."]
    shared = nodes[0]
    assert shared["count"] == 3
    assert [c["doc"] for c in shared["children"]] == [2, 3, 1]  # newest first
    assert {c["ref"] for c in shared["children"]} == {"Typ", "SAP-Nr. Kopfteil"}
    assert "ref" not in nodes[1]["children"][0]  # one label: said once, in the group


def test_only_the_listed_documents_references_are_read():
    nodes = build_nodes([_doc(1, 1)], "reference", "(none)", refs_of=lambda i: REFS.get(i, []))
    assert all("NOT-LISTED" not in n["label"] for n in nodes)


def test_every_document_row_carries_its_group_for_the_filter():
    # Filtering "IBAN" found the group and none of its rows: Quasar matched
    # each row on its own label. The rows carry the group's name now.
    docs = [_doc(1, 1), _doc(2, 5), _doc(3, 3)]
    nodes = build_nodes(docs, "reference", "(none)", refs_of=lambda i: REFS.get(i, []))
    for n in nodes:
        assert all(c["grp"] == n["label"] for c in n["children"])
    corr = build_nodes([NS(id=5, title="x", created=datetime.datetime(2026, 1, 1), tags=["Bank"],
                           correspondent="Sparkasse", document_type="")], "correspondent", "(none)")
    assert corr[0]["children"][0]["grp"] == "Sparkasse"


def test_a_group_opens_the_browser_filtered_to_it():
    from app_ui.doc_library import group_url

    docs = [_doc(1, 1), _doc(2, 5), _doc(3, 3)]
    nodes = build_nodes(docs, "reference", "(none)", refs_of=lambda i: REFS.get(i, []))
    assert group_url(nodes[0]) == "/browser?r=31937800"
    tagged = [NS(id=5, title="x", created=datetime.datetime(2026, 1, 1), tags=["Bank & Co"],
                 correspondent="", document_type="")]
    assert group_url(build_nodes(tagged, "tag", "(none)")[0]) == "/browser?t=Bank+%26+Co"
    # "(none)" is the browser's "~", not a correspondent of that name.
    assert group_url(build_nodes(tagged, "correspondent", "(none)")[0]) == "/browser?c=~"
    assert group_url(nodes[0]["children"][0]) == ""


def test_the_browser_filters_by_the_same_reference_key():
    from app_ui import doc_facets as fx
    from app_ui.doc_library import reference_groups

    docs = [_doc(1, 1), _doc(2, 5), _doc(3, 3)]
    groups = reference_groups(docs, refs_of=lambda i: REFS.get(i, []))
    refs: dict[int, set[str]] = {}
    for key, g in groups.items():
        for i in g["docs"]:
            refs.setdefault(i, set()).add(key)
    f, _extra = fx.from_query(_Params([("r", "31937800")]))
    assert [d.id for d in fx.apply(docs, f, refs=refs)] == [1, 2, 3]
    f, _extra = fx.from_query(_Params([("r", "vs26226")]))  # "VS 2026/226" = "VS 26/226"
    assert [d.id for d in fx.apply(docs, f, refs=refs)] == [1]
    assert fx.counts(docs, fx.Filters(), refs=refs)[fx.REF_FACET]["31937800"] == 3
    assert fx.facet_of_key("r") == fx.REF_FACET


class _Params:
    def __init__(self, items):
        self._items = items

    def getlist(self, key):
        return [v for k, v in self._items if k == key]

    def get(self, key, default=None):
        return next((v for k, v in self._items if k == key), default)


def test_custom_fields_nest_field_then_value_then_documents():
    from app_ui.doc_library import field_nodes, find_node, group_url
    from models.custom_field import FieldValue

    def fdoc(i, day, val):
        d = _doc(i, day)
        d.custom_fields = [FieldValue(field_id=7, name="Report", value=val, display=val, data_type="string")]
        return d

    docs = [fdoc(1, 1, "VS 1"), fdoc(2, 2, "VS 1"), fdoc(3, 3, "VS 2"), _doc(4, 4)]
    for d in docs:
        d.custom_fields = getattr(d, "custom_fields", None) or []
    nodes = field_nodes(docs)
    assert [n["label"] for n in nodes] == ["Report"]
    assert nodes[0]["count"] == 3
    vals = nodes[0]["children"]
    assert [(v["label"], v["count"]) for v in vals] == [("VS 1", 2), ("VS 2", 1)]
    node = find_node(nodes, vals[1]["id"])
    assert group_url(node) == "/browser?k=7%3AVS+2"
