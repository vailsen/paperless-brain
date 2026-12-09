"""The PDF's own text as the vision model's spelling reference (services/text_layer.py).

The cases are the misreadings of a real born-digital test report: the model
wrote "Strebweite" for "Streubreite" and slipped into Cyrillic inside
"doppellogarithmischer".
"""

import io

from services import text_layer as tl

REF = tl.Reference(
    "Die Diagramme 1 und 2 zeigen die errechneten Wöhlerlinien in einfach- und\n"
    "doppellogarithmischer Darstellung.\nStreubreite T_N 1 : 1,96\n"
    "1. tragender Gewindegang\nErmittlung der Wöhler-\nlinie mit drei Druckstufen\n"
    "Quasitatischer Betriebsdruck"
)


def test_a_misread_word_takes_the_references_spelling():
    text, changes = tl.correct("Strebweite T_N: 1 : 1,96", REF)
    assert text == "Streubreite T_N: 1 : 1,96"
    assert changes == [("Strebweite", "Streubreite")]


def test_a_cyrillic_drift_inside_a_word_is_repaired_from_the_reference():
    text, _ = tl.correct("in doppelloгарithmischer Darstellung", REF)
    assert text == "in doppellogarithmischer Darstellung"


def test_without_reference_cyrillic_drift_is_transliterated():
    text, _ = tl.correct("doppelloгарithmischer", None)
    assert text == "doppellogarithmischer"


def test_greek_units_are_never_guessed():
    assert tl.correct("5 μm Schicht", None)[0] == "5 μm Schicht"


def test_correct_words_and_other_inflections_stay():
    for word in ("tragenden", "Wöhlerlinie", "Wöhlerlinien", "Druckstufe", "Gewindegang"):
        assert tl.correct(word, REF)[0] == word, word


def test_the_original_typo_is_the_verbatim_text():
    # The page says "Quasitatischer"; the model "corrected" it.
    assert tl.correct("Quasistatischer", REF)[0] == "Quasitatischer"


def test_short_words_and_numbers_are_left_alone():
    assert tl.correct("Strab 2x106 LW", REF)[0] == "Strab 2x106 LW"


def test_tables_are_corrected_in_keys_and_cells():
    tables = [{"caption": "Ergebnisse", "rows": [{"Strebweite": "1 : 1.96", "Status": "Durchläufer"}]}]
    tl.correct_tables(tables, REF)
    # the word from the reference, and the number with the page's own decimal comma
    assert tables[0]["rows"][0] == {"Streubreite": "1 : 1,96", "Status": "Durchläufer"}


def test_prompt_block_is_empty_without_text_and_capped_with():
    assert tl.prompt_block("") == ""
    block = tl.prompt_block("x" * (tl.PROMPT_MAX_CHARS + 500))
    assert "Spelling reference" in block and "x" * (tl.PROMPT_MAX_CHARS + 1) not in block


def _pdf(text: str | None, scan: bool = False) -> bytes:
    from PIL import Image
    import pypdfium2 as pdfium

    if scan:
        buf = io.BytesIO()
        Image.new("RGB", (600, 800), "white").save(buf, format="PDF")
        return buf.getvalue()
    from weasyprint import HTML

    return HTML(string=f"<p>{text}</p>").write_pdf()


def test_born_digital_pages_give_their_text_and_scans_none():
    words = "Streubreite und doppellogarithmischer Darstellung der Wöhlerlinien " * 3
    assert "Streubreite" in tl.page_texts(_pdf(words))[0]
    assert tl.page_texts(_pdf(None, scan=True)) == [""]
    assert tl.page_texts(b"not a pdf") == []


# ── Numbers as printed, Greek from a Symbol font ─────────────────────────────


def test_a_decimal_keeps_the_separator_the_page_prints():
    ref = tl.Reference("Dp in mbar 31,0 36,0 Dichte 0.86 g/cm³ am 20.10.2026, Typ V3.0817-06X")
    assert tl.correct("Balg 31.0 mbar, 36.0 mbar", ref)[0] == "Balg 31,0 mbar, 36,0 mbar"
    # what the page prints with a point stays; dates and type codes are no decimals
    assert tl.correct("Dichte 0.86, 20.10.2026, V3.0817", ref)[0] == "Dichte 0.86, 20.10.2026, V3.0817"
    # a number the page does not print either way is left alone
    assert tl.correct("31.05", ref)[0] == "31.05"


def test_symbol_font_letters_become_the_greek_they_show():
    """A PDF drawing Δ, ν, ϑ in SymbolMT without ToUnicode hands out D, n, J."""

    class _Page:
        raw = None

        def __init__(self, text, fonts):
            self.text, self.fonts = text, fonts

        def count_chars(self):
            return len(self.text)

    import ctypes

    import pypdfium2.raw as raw

    page = _Page("Dp bei n = 35 und J in °C", "SSSSSSSSSSSSSSSSSSSSSSSSS")
    page.fonts = ["ABCDEF+SymbolMT" if i in (0, 7, 18) else "ABCDEF+ArialMT" for i in range(len(page.text))]

    def fake_info(_tp, i, buf, _n, _flags):
        ctypes.memmove(buf, page.fonts[i].encode() + b"\0", len(page.fonts[i]) + 1)
        return len(page.fonts[i]) + 1

    orig = raw.FPDFText_GetFontInfo
    raw.FPDFText_GetFontInfo = fake_info
    try:
        assert tl.symbol_to_greek(page, page.text) == "Δp bei ν = 35 und ϑ in °C"
    finally:
        raw.FPDFText_GetFontInfo = orig
