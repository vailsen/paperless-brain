"""Cross-reference index — normalisation, matching and incremental updates.

The index is what makes `get_related_documents` work: it links an invoice
number on one document to the same number on another. Two things must hold —
label variants of the same reference type collapse together, and trivial values
(bare years, short numbers) never match, or every document sharing "2023" would
appear related to every other.
"""

import json

import pytest
from services import cross_ref_index

from services.cross_ref_index import (
    CrossRefIndex,
    _is_trivial,
    _normalise,
    _normalise_type,
    links_by_value,
)


def _sidecar(tmp_dir, doc_id: int, refs: list[dict]) -> None:
    (tmp_dir / f"{doc_id}.json").write_text(
        json.dumps({"paperless_id": doc_id, "cross_refs": refs})
    )


# ── normalisation ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("value", ["2023", "1999", "42", "7", "abc", "   x  "])
def test_trivial_values_are_rejected(value):
    """Bare years and short strings would relate every document to every other."""
    assert _is_trivial(value)


@pytest.mark.parametrize("value", ["RE-2023-0815", "12345", "AZ 4 K 1234/23"])
def test_substantive_values_are_kept(value):
    assert not _is_trivial(value)


def test_normalise_is_case_whitespace_and_separator_insensitive():
    assert _normalise("  RE-2023-0815  ") == _normalise("re-2023-0815")
    assert _normalise("AZ   4 K") == _normalise("az4k")
    assert _normalise("DE89 3704 0044 0532 0130 00") == _normalise("de89370400440532013000")
    assert _normalise("65822/61741") == _normalise("65822 / 61741")


@pytest.mark.parametrize(
    "a,b",
    [
        ("Rechnungs-Nr.", "Rechnungsnummer"),
        ("RECHNUNGSNR", "rechnungsnummer"),
        ("IdNummer", "Identifikationsnummer"),
        ("Gläubiger-ID", "Gläubigeridentifikationsnummer"),
    ],
)
def test_type_label_variants_collapse(a, b):
    """Same reference type written differently must still match."""
    assert _normalise_type(a) == _normalise_type(b)


def test_distinct_types_do_not_collapse():
    assert _normalise_type("Rechnungsnummer") != _normalise_type("Kundennummer")


# ── build & query ────────────────────────────────────────────────────────────


def test_build_ignores_unreadable_and_foreign_files(tmp_sidecar_dir):
    _sidecar(tmp_sidecar_dir, 1, [{"type": "Rechnungsnummer", "value": "RE-1"}])
    (tmp_sidecar_dir / "index.json").write_text("{}")
    (tmp_sidecar_dir / "broken.json").write_text("{not json")
    (tmp_sidecar_dir / "notes.txt").write_text("ignored")

    idx = CrossRefIndex()
    idx.build(str(tmp_sidecar_dir))  # must not raise
    assert idx.find_by_value("RE-1") == {1}


def test_documents_sharing_a_reference_are_related(tmp_sidecar_dir):
    _sidecar(tmp_sidecar_dir, 1, [{"type": "Rechnungsnummer", "value": "RE-2023-0815"}])
    _sidecar(tmp_sidecar_dir, 2, [{"type": "Rechnungs-Nr.", "value": "re-2023-0815"}])
    idx = CrossRefIndex()
    idx.build(str(tmp_sidecar_dir))

    related = idx.get_related(1)
    assert len(related) == 1
    assert related[0]["matching_ids"] == [2], "label variant + case must still match"
    assert idx.has_related(1)


def test_same_value_under_a_different_type_does_not_match(tmp_sidecar_dir):
    """A customer number equal to an invoice number is a coincidence, not a link."""
    _sidecar(tmp_sidecar_dir, 1, [{"type": "Rechnungsnummer", "value": "12345"}])
    _sidecar(tmp_sidecar_dir, 2, [{"type": "Kundennummer", "value": "12345"}])
    idx = CrossRefIndex()
    idx.build(str(tmp_sidecar_dir))
    assert idx.get_related(1)[0]["matching_ids"] == []


def test_trivial_values_are_listed_but_never_match(tmp_sidecar_dir):
    _sidecar(tmp_sidecar_dir, 1, [{"type": "Jahr", "value": "2023"}])
    _sidecar(tmp_sidecar_dir, 2, [{"type": "Jahr", "value": "2023"}])
    idx = CrossRefIndex()
    idx.build(str(tmp_sidecar_dir))

    related = idx.get_related(1)
    assert related[0]["value"] == "2023", "raw ref still shown in the dialog"
    assert related[0]["matching_ids"] == []
    assert not idx.has_related(1)
    assert idx.find_by_value("2023") == set()


def test_a_document_never_relates_to_itself(tmp_sidecar_dir):
    _sidecar(tmp_sidecar_dir, 1, [
        {"type": "Rechnungsnummer", "value": "RE-1"},
        {"type": "Rechnungsnummer", "value": "RE-1"},
    ])
    idx = CrossRefIndex()
    idx.build(str(tmp_sidecar_dir))
    assert all(r["matching_ids"] == [] for r in idx.get_related(1))


def test_unknown_document_returns_empty(tmp_sidecar_dir):
    idx = CrossRefIndex()
    idx.build(str(tmp_sidecar_dir))
    assert idx.get_related(999) == []
    assert not idx.has_related(999)


def test_find_by_value_handles_blank_input(tmp_sidecar_dir):
    idx = CrossRefIndex()
    idx.build(str(tmp_sidecar_dir))
    assert idx.find_by_value("") == set()
    assert idx.find_by_value("   ") == set()


# ── incremental updates ──────────────────────────────────────────────────────


def test_add_document_links_to_existing(tmp_sidecar_dir):
    _sidecar(tmp_sidecar_dir, 1, [{"type": "Rechnungsnummer", "value": "RE-9"}])
    idx = CrossRefIndex()
    idx.build(str(tmp_sidecar_dir))

    idx.add_document(2, [{"type": "Rechnungsnummer", "value": "RE-9"}])
    assert idx.get_related(1)[0]["matching_ids"] == [2]
    assert idx.find_by_value("RE-9") == {1, 2}


def test_add_document_replaces_previous_entries(tmp_sidecar_dir):
    """Re-ingesting a document must not leave its old references behind."""
    idx = CrossRefIndex()
    idx.build(str(tmp_sidecar_dir))
    idx.add_document(1, [{"type": "Rechnungsnummer", "value": "OLD-1"}])
    idx.add_document(1, [{"type": "Rechnungsnummer", "value": "NEW-1"}])

    assert idx.find_by_value("OLD-1") == set()
    assert idx.find_by_value("NEW-1") == {1}


def test_remove_document_clears_its_references(tmp_sidecar_dir):
    idx = CrossRefIndex()
    idx.build(str(tmp_sidecar_dir))
    idx.add_document(1, [{"type": "Rechnungsnummer", "value": "RE-7"}])
    idx.add_document(2, [{"type": "Rechnungsnummer", "value": "RE-7"}])

    idx.remove_document(1)
    assert idx.find_by_value("RE-7") == {2}
    assert idx.get_related(2)[0]["matching_ids"] == []


def test_remove_unknown_document_is_a_noop(tmp_sidecar_dir):
    idx = CrossRefIndex()
    idx.build(str(tmp_sidecar_dir))
    idx.remove_document(12345)  # must not raise


def test_find_by_value_ignores_spacing_and_case(tmp_sidecar_dir):
    _sidecar(tmp_sidecar_dir, 1, [{"type": "Vertragsnummer", "value": "VT 3704 0044 0532 01"}])
    _sidecar(tmp_sidecar_dir, 2, [{"type": "Rechnungsnummer", "value": "vr1000631423"}])
    idx = CrossRefIndex()
    idx.build(str(tmp_sidecar_dir))
    assert idx.find_by_value("vt37040044053201") == {1}
    assert idx.find_by_value("Vt 3704-0044 0532 01") == {1}
    assert idx.find_by_value("VR 1000631423") == {2}


# ── Identifiers link on their value, whatever the label ──────────────────────


@pytest.mark.parametrize("value", ["31937800", "200025792", "123456", "D 042.0221", "VS 2026/226", "KE 052/26", "KE 52/6"])
def test_identifiers_link_by_value(value):
    assert links_by_value(value)


@pytest.mark.parametrize(
    "value",
    ["12345", "76131", "A 123", "Max Mustermann", "DRUCKFILT DWP", "02.12.2026", "2026-12-02", "§ 15 BGB",
     "Art. 12 GG", "1.234,56 €", "1234.56 EUR"],
)
def test_other_values_need_the_type(value):
    assert not links_by_value(value)


def test_an_identifier_links_under_different_labels(tmp_sidecar_dir):
    """A part number labelled "Typ" on one form and "SAP-Nr." on the next is one part."""
    _sidecar(tmp_sidecar_dir, 1, [{"type": "Typ", "value": "31937800"}])
    _sidecar(tmp_sidecar_dir, 2, [{"type": "SAP-Nr. Kopfteil", "value": "31937800"}])
    _sidecar(tmp_sidecar_dir, 3, [{"type": "Teilenummer", "value": "D 042.0221"}])
    _sidecar(tmp_sidecar_dir, 4, [{"type": "Kopfteil", "value": "D042.0221"}])
    idx = CrossRefIndex()
    idx.build(str(tmp_sidecar_dir))
    assert idx.get_related(1)[0]["matching_ids"] == [2]
    assert idx.get_related(3)[0]["matching_ids"] == [4]


def test_a_name_still_needs_the_same_label(tmp_sidecar_dir):
    _sidecar(tmp_sidecar_dir, 1, [{"type": "Hausverwaltung", "value": "Max Mustermann"}])
    _sidecar(tmp_sidecar_dir, 2, [{"type": "Patientenname", "value": "Max Mustermann"}])
    idx = CrossRefIndex()
    idx.build(str(tmp_sidecar_dir))
    assert idx.get_related(1)[0]["matching_ids"] == []


def test_a_value_naming_two_identifiers_links_by_each(tmp_sidecar_dir):
    _sidecar(tmp_sidecar_dir, 1, [{"type": "Teile-Bezeichnung", "value": "D 042.2205 (31932300)"}])
    _sidecar(tmp_sidecar_dir, 2, [{"type": "SAP-Nr.", "value": "31932300"}])
    _sidecar(tmp_sidecar_dir, 3, [{"type": "Rohteil", "value": "D042.2205"}])
    _sidecar(tmp_sidecar_dir, 4, [{"type": "Hinweis", "value": "Seite 3 (Anhang)"}])
    idx = CrossRefIndex()
    idx.build(str(tmp_sidecar_dir))
    rel = {r["value"]: r["matching_ids"] for r in idx.get_related(1)}
    assert rel == {"D 042.2205": [3], "31932300": [2]}
    assert [r["value"] for r in idx.get_related(4)] == ["Seite 3 (Anhang)"]


# ── Identifiers the form prints as "label: value" ─────────────────────────────

from services.cross_ref_index import complete, label_refs  # noqa: E402

_REPORT_PAGE = (
    "1 Projektdaten\nKopfteil: D 042.0221\nGehäuse: D 044.0101\nProjekt-Nr.: 200025792\n"
    "Datum: 02.12.2026\nRohteilhersteller: Roots Cast\nBearbeiter: s.kugler\n"
    "Lastwechsel stat./zeitf./dauerf.: 10 000 / 200 000 / 3 000 000\nFreigabedruck: 63,0 bar\n"
    "Neigung k: 16,17\nStreubreite T_N: 1 : 1,96\nKosten: 17 h\n"
    "Freigabe erfüllt: p_D 1 / 90 = 104,6 bar ≥ Freigabedruck 63,0 bar\n"
    "Lastwechsel: 2 037 000\n"
    "Messpunkte: lfd. Nr.: 1 | Druck [bar]: 100 | Lastwechsel: 2 037 000\n"
)


def test_label_refs_takes_identifiers_only():
    assert label_refs(_REPORT_PAGE) == [
        {"type": "Kopfteil", "value": "D 042.0221"},
        {"type": "Gehäuse", "value": "D 044.0101"},
        {"type": "Projekt-Nr.", "value": "200025792"},
    ]


def test_label_refs_leaves_sender_data_out():
    letter = (
        "Telefon: 0821 1234567\nFax: 0821 1234568\nIBAN: DE89 3704 0044 0532 0130 00\n"
        "USt-IdNr.: DE123456789\nPLZ: 86150\nAmtsgericht Augsburg HRB: 12345678\n"
        "Kundennummer: 4711-0815\nRechnungsnummer: RE-2026-0042\nAktenzeichen: 3 O 123/24\n"
    )
    assert [r["value"] for r in label_refs(letter)] == ["4711-0815", "RE-2026-0042", "3 O 123/24"]


def test_complete_leaves_web_addresses_dates_and_counts_out():
    # An English receipt: "https:" splits a link into label and value, the
    # date is written with slashes, "1 patch" is a count.
    receipt = (
        "Receipt #: 69371242\nAmount Description: 1 patch\n"
        "Donated At: 11/07/2026 20:48:54 EEST\nPaid: 2026-07-11\n"
        "https://www.youtube.com/@SomeChannel\nOr Twitter: https://twitter.com/some\n"
        "Contact: info@example.org\nKennz.: KA ZY 243\n"
    )
    refs = complete([], [{"page_text": receipt}])
    assert [r["value"] for r in refs] == ["69371242", "KA ZY 243"]


def test_complete_adds_what_the_model_left_out_once():
    model = [
        {"type": "Teile-Nummer", "value": "D 042.0221"},
        {"type": "Rohteil", "value": "D 042.2205 (31932300)"},
    ]
    refs = complete(model, [{"page_text": _REPORT_PAGE}, {"page_text": "Gehäuse: D044.0101"}])
    assert [r["value"] for r in refs] == ["D 042.0221", "D 042.2205", "31932300", "D 044.0101", "200025792"]


def test_build_completes_an_older_sidecar(tmp_path):
    for doc_id, refs, text in (
        (1, [], "Gehäuse: D 044.0101"),
        (2, [{"type": "Zeichnung", "value": "D 044.0101"}], ""),
    ):
        (tmp_path / f"{doc_id}.json").write_text(
            json.dumps({"paperless_id": doc_id, "cross_refs": refs, "pages": [{"page_text": text}]})
        )
    idx = CrossRefIndex()
    idx.build(str(tmp_path))
    assert idx.get_related(1) == [{"type": "Gehäuse", "value": "D 044.0101", "matching_ids": [2]}]


def test_a_decimal_is_no_identifier():
    assert not links_by_value("16,17")
    assert not links_by_value("1.234,5")


# ── noise, report series, report years ───────────────────────────────────────


@pytest.mark.parametrize("value", [
    "35 mm²/s", "2140 cm²", "6,3 mg/cm²", "13,4 g", "80 °C", "5,54 bar",
    "Diagramm 3", "Tabelle 1", "Abb. 2", "KW48/26", "Autor 23.11.2026 -ku-",
    "Diagr. 4 zu VS 26/199",
])
def test_measurements_and_parts_of_the_document_never_link(value):
    """The same viscosity, "Diagramm 3" or an author's date stamp on two test
    reports does not make them related."""
    assert _is_trivial(value)


@pytest.mark.parametrize("value", ["47016277", "D 042.0221", "VS 2026/199", "NFD0517F", "EW41395"])
def test_identifiers_are_no_noise(value):
    assert not _is_trivial(value)


def test_a_report_number_with_or_without_its_century_is_one():
    assert _normalise("VS 2026/199") == _normalise("VS 26/199")
    assert _normalise("RE-2023-0815") == "re20230815"  # no slash: left as it was


def test_a_series_of_report_numbers_becomes_one_reference_each():
    from services.cross_ref_index import expand

    refs = expand([{"type": "Vorausgegangene Berichte", "value": "VS 25/147, /158, /161, 26/16"}])
    assert [r["value"] for r in refs] == ["VS 25/147", "VS 25/158", "VS 25/161", "VS 26/16"]


def test_the_forms_label_lines_bring_no_noise():
    from services.cross_ref_index import label_refs

    text = "spez. Schmutzkapazität: 6,3 mg/cm²\nAutor: 23.11.2026 -ku-\nTermin: KW48/26\nGehäuse: D 044.0101"
    assert [r["value"] for r in label_refs(text)] == ["D 044.0101"]


def test_page_counters_and_per_page_form_numbers_are_not_references():
    from services.cross_ref_index import complete, is_noise

    assert is_noise("00001 von 00004") and is_noise("Blatt 2 von 4") and is_noise("page 3 of 8")
    assert not is_noise("35813/60237")
    pages = [{"page_text": f"Steuernummer 35813/60237\nForm.Nr. 03121{k} G 001310101 / 007269"} for k in (4, 5, 6, 7)]
    refs = complete([{"type": "Form.Nr.", "value": "031214 G 001310101 / 007269"},
                     {"type": "Steuernummer", "value": "35813/60237"},
                     {"type": "IdNr.", "value": "73 261 941 050"},
                     {"type": "IdNr", "value": "73 261 941 050"}], pages)
    assert [r["value"] for r in refs] == ["35813/60237", "73 261 941 050"]


def test_two_invoices_on_one_page_stay():
    from services.cross_ref_index import complete

    pages = [{"page_text": "Rechnungen RE-2026-000123 und RE-2026-000124"}, {"page_text": "x"}, {"page_text": "y"}]
    refs = complete([{"type": "Rechnung", "value": "RE-2026-000123"},
                     {"type": "Rechnung", "value": "RE-2026-000124"}], pages)
    assert len(refs) == 2


# ── Sender data, norms and other non-links ───────────────────────────────────


@pytest.mark.parametrize("label,value", [
    ("IBAN", "DE89 3704 0044 0532 0130 00"),
    ("Bankverbindung", "DE89370400440532013000"),       # shape, whatever the label
    ("IBAN", "DEXX370400440XXXXXX000"),
    ("BIC", "COBADEFFXXX"),
    ("Gläubiger-ID", "DE98ZZZ09999999999"),
    ("Referenz", "DE98ZZZ09999999999"),
    ("USt-IdNr.", "DE123456789"),
    ("Steuernummer", "DE987654321"),                    # a VAT id under another label
    ("Registernummer", "HRB 12345"),
    ("Telefax", "0821 - 123 456"),
    ("Serviceadresse", "Musterstr. 12, 86150 Augsburg"),
    ("Strasse", "Musterstr. 12"),
    ("Sitz der Gesellschaft", "L-1234 Luxembourg"),
    ("Wohnort", "86150 Augsburg"),
])
def test_sender_data(label, value):
    assert cross_ref_index.is_sender_data(label, value)


@pytest.mark.parametrize("label,value", [
    ("Kundennummer", "123456789"),
    ("Steuernr.", "12/345/67890"),          # the case's own number at the tax office
    ("Kontonummer", "700123456"),           # a building-society contract
    ("Rechnungsnummer", "VR 1000631423"),
    ("Amtl. Kennzeichen", "A - BC 123"),
    ("Ident-Nr", "WVWZZZ1JZXW000001"),
    ("Mandatsreferenz", "MANDAT-0001-4711"),
    ("Zählernummer", "1ABC0001234567"),
    ("Prüfbericht", "VS 2026/226"),
    ("Flurstück", "1234/5"),
])
def test_case_numbers_are_not_sender_data(label, value):
    assert not cross_ref_index.is_sender_data(label, value)


def test_sender_data_is_never_indexed(tmp_sidecar_dir):
    for i in (1, 2):
        _sidecar(tmp_sidecar_dir, i, [{"type": "IBAN", "value": "DE89 3704 0044 0532 0130 00"},
                                     {"type": "Kundennummer", "value": "123456789"}])
    idx = CrossRefIndex()
    idx.build(str(tmp_sidecar_dir))
    assert idx.find_by_value("DE89370400440532013000") == set()
    assert [r["value"] for r in idx.refs_of(1)] == ["123456789"]
    assert idx.get_related(1)[0]["matching_ids"] == [2]


@pytest.mark.parametrize("value", ["## 2 Internet-Zugang", "1 Monat", "14 Tage", "3 months"])
def test_headings_and_durations_are_noise(value):
    assert cross_ref_index.is_noise(value)


@pytest.mark.parametrize("value", [
    "ISO 23369", "DIN EN 10204", "Richtlinie (EU) 2018/1972", "ECE R124 000659",
    "Best4Tires GmbH", "Muster 24 AG",
])
def test_norms_acts_and_companies_link_only_by_label(value):
    assert not links_by_value(value)


def test_nr_prefix_is_not_part_of_the_key():
    assert cross_ref_index._normalise("Nr.55099014") == cross_ref_index._normalise("55099014")
    assert cross_ref_index._normalise("Nr. 4711-0815") == "47110815"
    assert cross_ref_index._normalise("Nordring 12") != "12"


def test_label_refs_skips_crossed_out_values():
    # Extraction prompt 0.9 writes crossed-out text as ~~…~~: no longer valid.
    text = "Vertragsnummer: ~~VN-4711-22~~ VN-4711-23\nKundennummer: ~~K-99812~~\n"
    values = [r["value"] for r in label_refs(text)]
    assert "VN-4711-23" in values
    assert not any("4711-22" in v or "K-99812" in v for v in values)
