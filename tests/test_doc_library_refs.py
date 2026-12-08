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
    return NS(id=i, title=f"Doc {i}", created=datetime.datetime(2026, 11, day), tags=[], correspondent="", document_type="")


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
