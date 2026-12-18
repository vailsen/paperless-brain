"""services/line_check — OCR paragraphs that lost words (#731)."""

from services.line_check import accept, garbled


def test_gaps_mark_a_garbled_paragraph():
    assert garbled("Sie haben Kapitaleinkünfte erzielt, die dem gesonderten Steuertarif Abn   tr r r (Rte habe ich")
    assert garbled("Deor       d die Berücksichtigung")


def test_letter_spaced_headings_and_plain_text_are_not():
    assert not garbled("Bescheid für 2025 über E i n k o m m e n s t e u e r , Solidaritätszuschlag")
    assert not garbled("Sie haben Kapitalerträge erzielt. Diese sind bis zur Höhe steuerfrei.")


def test_accept_takes_the_whole_paragraph():
    ocr = "Sie haben Kapitaleinkünfte erzielt, die dem gesonderten Steuertarif Abn   tr r r (Rte habe ich mit 1 € auf die Abgeltungsteuer angerechnet."
    read = ("Sie haben Kapitaleinkünfte erzielt, die dem gesonderten Steuertarif (Abgeltungsteuer) unterliegen. "
            "Ihre ausländischen Steuern auf Kapitaleinkünfte habe ich mit 1 € auf die Abgeltungsteuer angerechnet.")
    assert accept(ocr, read)


def test_accept_refuses_another_paragraph_or_a_short_reading():
    ocr = "Sie haben Kapitaleinkünfte erzielt, die dem gesonderten Steuertarif Abn   tr r r (Rte habe ich angerechnet."
    assert not accept(ocr, "Bitte zahlen Sie unbar, möglichst durch Überweisung oder Einzahlung auf ein Konto des Finanzamts.")
    assert not accept(ocr, "Sie haben Kapitaleinkünfte erzielt.")
