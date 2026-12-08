"""Hard facts in chat answers, checked against their sources (`services/fact_check.py`)."""

import pytest

from services import fact_check as fc


def _found(fact_text: str, page: str, kind: str | None = None) -> bool:
    f = next((x for x in fc.facts(fact_text, hard_only=False) if x.text == fact_text.strip()), None)
    f = f or fc.Fact(0, len(fact_text), fact_text, kind or "code")
    return bool(fc.find(f, page))


# ── What counts as a hard fact ───────────────────────────────────────────────

def test_hard_facts_and_what_is_left_alone():
    text = ("Der Betrag von 1.240,00 € ist am 14. März 2026 fällig.[^3-p1] Die IBAN lautet "
            "DE89 3704 0044 0532 0130 00, die Rechnung R-2026-0312 (siehe Seite 5, #241). "
            "Im Jahr 2026 gab es 12 Zahlungen. Zins: 4,5 %. "
            "Link [x](https://ex.com/2026/12345) und `code 99999`.")
    got = [(f.text, f.kind) for f in fc.facts(text)]
    assert got == [("1.240,00", "number"), ("14. März 2026", "date"),
                   ("DE89 3704 0044 0532 0130 00", "code"), ("R-2026-0312", "code"), ("4,5", "number")]


def test_two_numbers_side_by_side_stay_two():
    assert [f.text for f in fc.facts("am 14.03.2026 1.240,00 EUR")] == ["14.03.2026", "1.240,00"]


@pytest.mark.parametrize("text,want", [
    ("Sum: 1 691.90 EUR", ["1 691.90"]),
    ("Summe 1\u202f691,90 €", ["1\u202f691,90"]),           # narrow no-break space
    ("12\u00a0345\u00a0678 kWh", ["12\u00a0345\u00a0678"]),
])
def test_a_space_as_thousands_separator_joins_the_number(text, want):
    """Qwen wrote "1 691.90 EUR": read as "1" and "691.90", the sum was missed."""
    assert [f.text for f in fc.facts(text)] == want


# ── Spaces, separators, case ─────────────────────────────────────────────────

@pytest.mark.parametrize("answer,page", [
    ("DE89 3704 0044 0532 0130 00", "IBAN: de89370400440532013000"),
    ("DE89370400440532013000", "IBAN DE89 3704 0044 0532 0130 00 BIC"),
    ("VR1000631423", "Vertrag VR 1000631423 vom"),
    ("R-2026-0312", "Re.-Nr. R 2026/0312"),
    ("AB-102C", "Kundennummer ab 102c"),
    ("AB-1O2C", "Kundennummer ab 102c"),          # OCR: letter O for zero
])
def test_ids_ignore_spaces_separators_and_case(answer, page):
    assert _found(answer, page)


def test_an_id_is_never_a_piece_of_a_longer_one():
    assert not _found("AB-102", "Kundennummer AB-1029")
    assert not _found("1000631423", "VR 10006314231")


# ── Numbers: dot/comma, thousands, currency ──────────────────────────────────

@pytest.mark.parametrize("answer,page", [
    ("1.240,00", "Betrag EUR 1,240.00"),
    ("1,240.00", "Betrag 1.240,00 €"),
    ("1240", "Betrag 1.240,00 €"),
    ("1.240", "Summe: 1240,00"),
    ("1 240,00", "Summe 1.240,00"),
    ("4,5", "Zinssatz 4.5%"),
    ("12.345.678", "12,345,678 Kunden"),
])
def test_numbers_compare_by_value(answer, page):
    assert _found(answer, page, "number")


def test_a_number_is_not_found_inside_another():
    assert not _found("240", "Betrag 1.240,00", "number")
    assert not _found("1.240,50", "Betrag 1.240,00", "number")


def test_three_zeros_are_a_thousands_mark_never_a_decimal():
    """"> 1.000 Mitarbeiter" was checked against the "(1)" of "§ 16 (1) ArbEG"."""
    assert not _found("1.000", "Unter Bezugnahme auf § 16 (1) ArbEG", "number")
    assert _found("1.000", "rund 1000 Beschäftigte", "number")
    assert _found("1.240", "Zinssatz 1,24 %", "number")  # other digits keep both readings


def test_less_and_greater_than_signs_are_no_html_tag():
    """A blood test answer (2026-12-04): "(< 3.0 mmol/L) … 0.1 mmol/L above … (> 1.0
    mmol/L)" — read as one tag from "<" to ">", every number between was hidden."""
    text = ("LDL: 3.1 mmol/L (reference < 3.0 mmol/L), 0.1 mmol/L above.\n"
            "- HbA1c: 5.4% (< 5.7%)\n- HDL: 1.6 mmol/L (> 1.0 mmol/L)")
    got = [f.text for f in fc.facts(text, hard_only=False) if f.kind == "number"]
    assert got == ["3.1", "3.0", "0.1", "5.4", "5.7", "1.6", "1.0"]
    assert [f.text for f in fc.facts("a <b>1.240,00</b> € and <span class='x'>99,90</span>")] == ["1.240,00", "99,90"]


def test_a_long_number_inside_an_id_counts():
    assert _found("4711", "Kd-Nr. 4711-0815", "number")
    assert not _found("4711", "Kd-Nr. 47110815", "number")


# ── Dates ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("answer,page", [
    ("14.03.2026", "fällig am 2026-03-14"),
    ("2026-03-14", "fällig am 14.03.2026"),
    ("14. März 2026", "Datum: 14.3.2026"),
    ("March 14, 2026", "Datum 14.03.26"),
    ("14.03.2026", "due 14 March 2026"),
])
def test_dates_compare_by_day(answer, page):
    assert _found(answer, page, "date")


def test_a_different_day_is_no_match():
    assert not _found("14.03.2026", "fällig am 15.03.2026", "date")


# ── An answer against its sources ────────────────────────────────────────────

PAGES = {
    3: [(1, "Rechnung R-2026-0312 vom 2026-03-01"), (2, "Gesamtbetrag EUR 1,240.00, fällig 14.03.2026")],
    7: [(1, "Kontoauszug 99,90 €")],
}


def _pages(doc):
    return PAGES.get(doc, [])


def test_verify_marks_facts_found_in_cited_sources():
    text = ("Die Rechnung über 1.240,00 € ist am 14. März 2026 fällig.[^3-p1]\n"
            "Abgebucht wurden 99,90 €.[^7-p1] Unbelegt: 555,55 €.")
    got = [(v.text, v.doc, v.page) for v in fc.verify(text, {3, 7}, _pages)]
    # Cited p1, found on p2 of the same document; 555,55 is in no source.
    assert got == [("1.240,00", 3, 2), ("14. März 2026", 3, 2), ("99,90", 7, 1)]


def test_verify_reads_only_documents_the_user_was_shown():
    text = "Die Rechnung über 1.240,00 € ist fällig.[^3-p2]"
    assert fc.verify(text, set(), _pages) == []
    assert fc.verify(text, {7}, _pages) == []


def test_verify_takes_a_table_rows_citation():
    text = "| Posten | Betrag | Quelle |\n|---|---|---|\n| Rechnung | 1.240,00 € | [^3-p2] |"
    assert [(v.text, v.page) for v in fc.verify(text, {3}, _pages)] == [("1.240,00", 2)]


def test_verify_without_any_citation_marks_nothing():
    assert fc.verify("1.240,00 € laut Rechnung.", {3}, _pages) == []


def test_word_spans_find_the_fact_on_the_text_layer():
    words = ["Gesamtbetrag", "EUR", "1,240.00", "fällig", "14.03.2026"]
    assert fc.word_spans("1.240,00", words) == [2]
    assert fc.word_spans("14. März 2026", words) == [4]
    iban = ["IBAN", "DE89", "3704", "0044", "0532", "0130", "00", "BIC"]
    assert fc.word_spans("DE89370400440532013000", iban) == [1, 2, 3, 4, 5, 6]
    assert fc.word_spans("555,55", words) == []


# ── The mark goes behind the unit ────────────────────────────────────────────

def test_mark_goes_behind_the_unit():
    text = ("| Länge | 4.693 mm |\n| Leistung | 110,6 kW |\n| Reifen | 215/50 R18 |\n"
            "| Preis | 1.240,00 € gesamt |[^1-p1] Am 14.03.2026 milde.")
    pages = lambda d: [(1, "Länge 4693 mm Leistung 110,6 kW Reifen 215/50 R18 Preis EUR 1240,00 am 2026-03-14")]
    got = {v.text: text[v.start:v.mark] for v in fc.verify(text, {1}, pages)}
    assert got == {"4.693": "4.693 mm", "110,6": "110,6 kW", "215/50 R18": "215/50 R18",
                   "1.240,00": "1.240,00 €", "14.03.2026": "14.03.2026"}  # "m" of "milde" is no unit


# ── Finding the fact on the PDF's text layer, in widening circles ────────────

def test_text_layer_with_something_glued_on():
    assert fc.word_spans("215/50 R18", ["Bereifung:", "215/50R1891W"]) == [1]


def test_text_layer_with_one_character_misread():
    assert fc.word_spans("WF0PXXGCHPKL59007", ["FIN:", "WF0PXXGCHPKL58007"]) == [1]
    assert fc.word_spans("WF0PXXGCHPKL59007", ["FIN:", "WFOPXXGCHPKL58007"]) == [1]   # O for 0 is free
    assert fc.word_spans("WF0PXXGCHPKL59007", ["FIN:", "WF0PXXGCHPKL58017"]) == []    # two differences


def test_text_layer_with_the_parts_in_two_cells():
    words = ["Reifen", "215/50", "Felge", "7Jx18", "Last", "R18", "91W"]
    assert fc.word_spans("215/50 R18", words) == [1, 5]
    far = ["215/50"] + ["x"] * 30 + ["R18"]
    assert fc.word_spans("215/50 R18", far) == []


def test_verify_takes_a_table_rows_document_number():
    """One invoice per row, named as "#id" with no reference marker: each amount is
    looked up in its own row's document (a chat answer, 2026-11-30)."""
    pages = {251: [(1, "Rechnung Dezember 2025 · Betrag 66,64 €")],
             252: [(1, "Rechnung November 2025 · Betrag 133,28 €")]}
    text = ("| Doc | Month | Amount |\n|---|---|---|\n"
            "| [#252](#252) | Nov 2025 | 133.28 |\n| #251 | Dec 2025 | 66.64 |")
    got = [(v.text, v.doc) for v in fc.verify(text, {251, 252}, pages.get)]
    assert got == [("133.28", 252), ("66.64", 251)]
    assert [v.doc for v in fc.verify(text, {252}, pages.get)] == [252]  # #251 not shown to the user: no mark
    assert fc.verify("Item #1 costs 66.64.", {251}, pages.get) == []                  # "#1" is no source of 251


def test_a_fact_inside_a_formula_gets_no_mark():
    """The mark is HTML put into the text before rendering; inside $$…$$ it became
    LaTeX, and the chat showed "<span class=…" in italic maths (2026-11-30)."""
    pages = {941: [(1, "Kaltmiete 1.085,00 € · Nebenkosten 165,00 € · gesamt 1.250,00 €")]}
    text = ("The rent is 1,085.00 EUR.[^941-p1]\n\n$$1{,}085.00 + 165.00 = 1{,}250.00$$\n\n"
            "Inline $x = 165.00$ too.[^941-p1]")
    got = [v.text for v in fc.verify(text, {941}, pages.get)]
    assert got == ["1,085.00"]


@pytest.mark.parametrize("fact,words,want", [
    ("4110", ["Länge:", "4110mm"], [1]),        # a data sheet glues the unit on
    ("4110 mm", ["Länge:", "4110mm,", "Breite"], [1]),
    ("75 kW", ["Leistung", "75kW"], [1]),
    ("1.250,00", ["Summe", "1.250,00€"], [1]),
    ("4110", ["A4110B"], []),                   # never a piece of an id
    ("4110", ["VR4110xyz12"], []),
])
def test_a_number_with_its_unit_glued_on_is_marked(fact, words, want):
    assert fc.word_spans(fact, words) == want
