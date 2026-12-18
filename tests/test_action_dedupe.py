"""services/action_dedupe — issue #111: distinct obligations on one date, and
deadlines that are no calendar date."""

from services.action_dedupe import dedupe_actions, normalize_deadline, same_obligation


def test_distinct_obligations_on_one_date_are_kept():
    out = dedupe_actions([
        {"description": "Pay ZAN: 933.82 PLN", "deadline": "2026-11-10", "deadline_certain": True},
        {"description": "Pay ZAR: 507.81 PLN", "deadline": "2026-11-10", "deadline_certain": True},
    ])
    assert [a["description"] for a in out] == ["Pay ZAN: 933.82 PLN", "Pay ZAR: 507.81 PLN"]


def test_codes_alone_separate_obligations():
    assert not same_obligation("Pay ZAN", "Pay ZAR")


def test_paraphrases_on_one_date_collapse_to_the_longest():
    out = dedupe_actions([
        {"description": "Überweisung des 1. Zahlungsbetrags", "deadline": "2022-02-23T12:00:00"},
        {"description": "Überweisung des ersten Zahlungsbetrags", "deadline": "2022-02-23"},
    ])
    assert len(out) == 1
    assert out[0]["deadline"] == "2022-02-23"
    assert out[0]["description"] == "Überweisung des ersten Zahlungsbetrags"


def test_amount_on_one_side_only_is_a_paraphrase():
    assert same_obligation("Rechnung bezahlen", "Rechnung bezahlen: 120,00 EUR")


def test_different_tasks_same_day_are_kept():
    out = dedupe_actions([
        {"description": "Kündigung einreichen", "deadline": "2026-03-31"},
        {"description": "Zählerstand melden", "deadline": "2026-03-31"},
    ])
    assert len(out) == 2


def test_exact_duplicates_removed():
    a = {"description": "Pay  rent", "deadline": "2026-01-01"}
    b = {"description": "pay rent", "deadline": "2026-01-01"}
    assert len(dedupe_actions([a, b])) == 1
    assert len(dedupe_actions([{"description": "Call back"}, {"description": "call  back"}])) == 1


def test_normalize_deadline_rejects_non_dates():
    for bad in (None, "", "null", "P14D", "23:59:59 today", "2026-02-30", "2026-13-01", 20260101):
        assert normalize_deadline(bad) == "", bad
    assert normalize_deadline("2026-02-28") == "2026-02-28"
    assert normalize_deadline(" 2026-02-28T23:59:59 ") == "2026-02-28"


def test_invalid_deadline_kept_as_text_not_date():
    out = dedupe_actions([{"description": "Widerspruch einlegen", "deadline": "P14D"}])
    assert out[0]["deadline"] is None
    assert out[0]["deadline_text"] == "P14D"
    out = dedupe_actions([{"description": "x y z", "deadline": None}])
    assert "deadline_text" not in out[0]


def test_same_amount_differently_worded_is_one_obligation():
    # #731: the page pass and the document reading word one payment two ways.
    out = dedupe_actions([
        {"description": "Einkommensteuer-Vorauszahlung 2026 entrichten (1189.00 EUR)", "deadline": "2026-12-10"},
        {"description": "Zahlung der Jahresvorauszahlung 2026 in Höhe von 1.189,00 € für Einkommensteuer",
         "deadline": "2026-12-10"},
    ])
    assert len(out) == 1


def test_a_combined_payment_covers_the_single_ones():
    out = dedupe_actions([
        {"description": "Einkommensteuer-Vorauszahlung 2027 entrichten (297.00 EUR)", "deadline": "2027-03-10"},
        {"description": "Solidaritätszuschlag-Vorauszahlung 2027 entrichten (20.00 EUR)", "deadline": "2027-03-10"},
        {"description": "Zahlung der Vorauszahlung für 2027 in Höhe von 297,00 € für Einkommensteuer "
                        "und 20,00 € für Solidaritätszuschlag", "deadline": "2027-03-10"},
    ])
    assert len(out) == 1
    assert "20,00" in out[0]["description"] and "297,00" in out[0]["description"]


def test_years_alone_do_not_merge():
    assert not same_obligation("Vorauszahlung 2026 zahlen", "Steuererklärung 2026 abgeben")


def test_an_action_due_before_the_document_is_no_action():
    from datetime import datetime

    from services.action_dedupe import before_document

    letter = datetime(2026, 10, 22)
    assert before_document({"deadline": "2026-03-10"}, letter)
    assert not before_document({"deadline": "2026-11-26"}, letter)
    assert not before_document({"deadline": None}, letter)


def test_a_year_beside_no_amount_does_not_split():
    out = dedupe_actions([
        {"description": "Solidaritätszuschlag-Vorauszahlung 2026 entrichten", "deadline": "2026-12-10"},
        {"description": "Vorauszahlung 1.189,00 € Einkommensteuer und 83,00 € Solidaritätszuschlag entrichten.",
         "deadline": "2026-12-10"},
    ])
    assert len(out) == 1
