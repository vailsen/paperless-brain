"""A form's labels and values back on one line (services/docling_reader.join_field_rows).

Docling's layout model read a scanned invoice's vehicle block as two columns —
every label, then every value — so "Kennz.: KA-ZY 244" became "Kennz.: /
KM-Stand: / KA-ZY 244 / …" in the text (seen on the dev server, 2026-12-18)."""

from docling_core.types.doc import (BoundingBox, CoordOrigin, DocItemLabel, DoclingDocument,
                                    GroupLabel, ProvenanceItem, Size)

from services.docling_reader import join_field_rows, page_markdown


def _doc(items, label=GroupLabel.KEY_VALUE_AREA):
    d = DoclingDocument(name="t")
    d.add_page(page_no=1, size=Size(width=600, height=800))
    g = d.add_group(label=label)
    for text, (l, t, r, b) in items:
        bb = BoundingBox(l=l, t=t, r=r, b=b, coord_origin=CoordOrigin.BOTTOMLEFT)
        d.add_text(label=DocItemLabel.TEXT, text=text, parent=g,
                   prov=ProvenanceItem(page_no=1, bbox=bb, charspan=(0, len(text))))
    return d


# Docling's order (labels first), boxes as on the real page.
VEHICLE = [
    ("Kennz.:", (310, 563, 343, 551)),
    ("KM-Stand:", (310, 541, 354, 529)),
    ("KA-ZY 244", (369, 563, 414, 553)),
    ("WF0PXXGCHPKL59007", (368, 553, 467, 542)),
    ("110399", (369, 541, 401, 530)),
    ("Ident-Nr.:", (310, 552, 350, 540)),
    ("Erstzul.:", (310, 530, 345, 518)),
    ("Nächste HU:", (310, 518, 362, 507)),
    ("12.06.2019", (368, 530, 415, 519)),
]


def test_labels_and_values_on_one_line():
    md = page_markdown(_doc(VEHICLE), 1)
    lines = [l for l in md.splitlines() if l.strip()]
    assert lines == ["Kennz.: KA-ZY 244", "Ident-Nr.: WF0PXXGCHPKL59007", "KM-Stand: 110399",
                     "Erstzul.: 12.06.2019", "Nächste HU:"]


def test_idempotent():
    d = _doc(VEHICLE)
    first = page_markdown(d, 1)
    assert join_field_rows(d, 1) == 0
    assert page_markdown(d, 1) == first


def test_other_groups_untouched():
    d = _doc(VEHICLE, label=GroupLabel.LIST)
    assert join_field_rows(d, 1) == 0


def test_collapsed_tables_are_found():
    from types import SimpleNamespace as NS

    from services.docling_reader import collapsed_tables

    def table(*cells):
        return NS(prov=[NS(page_no=1)], data=NS(table_cells=[NS(text=c) for c in cells]))

    block = table("Einkünfte aus nichtselbständiger Arbeit Bruttoarbeitslohn ab Werbungskosten",
                  "90.645 2.280 1.510 480 138 86.237")
    rows = table("Bruttoarbeitslohn", "90.645", "Werbungskosten", "2.280")
    periods = table("Zeitraum", "01.01.2026 31.12.2026", "Zeitraum", "01.01.2025 31.12.2025")
    assert collapsed_tables(NS(tables=[block, rows, periods]), 1) == 1
    assert collapsed_tables(NS(tables=[block]), 2) == 0
