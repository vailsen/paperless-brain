"""Tables back into the page text (services/table_text.py), and paragraphs a
born-digital page does not show out of it (text_layer.drop_unsupported).
Cases from VS 2026/226, whose page 2 came back without its measurement table."""

from services import table_text as tt
from services import text_layer as tl

MESSPUNKTE = {"page_number": 2, "caption": "Messpunkte", "rows": [
    {"Druck [bar]": "100", "Lastwechsel": "2 037 000", "Status": "Durchläufer", "lfd. Nr.": "1", "Versagensstelle": "--"},
    {"Druck [bar]": "120", "Lastwechsel": "624 800", "Status": "Ausfall", "lfd. Nr.": "5",
     "Versagensstelle": "1. tragender Gewindegang"},
]}
PAGE2 = "2 Analysedaten\nDurchläufer: Maximum-Likelihood (MLH)\n\n3 Messpunkte\n\n4 Ergebnisse"


def test_a_table_the_text_lacks_is_appended_row_by_row():
    text, n = tt.with_tables(PAGE2, [MESSPUNKTE])
    assert n == 1
    assert text.startswith(PAGE2)
    assert "Druck [bar]: 120 | Lastwechsel: 624 800 | Status: Ausfall | lfd. Nr.: 5" in text
    # Short, common values elsewhere on the page do not make it look present.
    assert not tt.is_in_text(MESSPUNKTE, PAGE2 + " 100 bar Ausfallwahrscheinlichkeit 120")


def test_a_table_already_in_the_text_is_not_doubled():
    page = PAGE2 + "\n1 | Druck [bar]: 100 | Lastwechsel: 2 037 000 | Status: Durchläufer\n" \
                   "5 | Druck [bar]: 120 | Lastwechsel: 624800 | Status: Ausfall | 1. tragender Gewindegang"
    assert tt.with_tables(page, [MESSPUNKTE]) == (page, 0)


def test_repair_checks_the_whole_document_and_rewrites_full_text():
    sc = {"pages": [{"page_number": 1, "page_text": "Seite eins"}, {"page_number": 2, "page_text": PAGE2}],
          "tables": [MESSPUNKTE], "full_text": "old"}
    assert tt.repair_sidecar(sc)
    assert "624 800" in sc["pages"][1]["page_text"] and "624 800" in sc["full_text"]
    assert not tt.repair_sidecar(sc)  # idempotent


LAYER3 = ("Betriebsfeste Auslegung von Bauteilen Ermittlung von Wöhlerlinien KR 094/095 5 Diagramme "
          "Druck linear 200 175 150 125 Druck [bar] 100 75 50 25 Ausfälle 1 / 90 Durchläufer "
          "MLH-Verteilung p_D 50 / 50 Freigabedruck 63 bar 0 103 104 105 106 107 Lastwechselzahl")


def test_prose_the_page_does_not_show_is_dropped():
    page = ("Betriebsfeste Auslegung von Bauteilen\nErmittlung von Wöhlerlinien\n\n"
            "Druck [bar] von 0 bis 200, Lastwechselzahl (logarithmische Skala) von 10³ bis 10⁷. "
            "Wöhlerkurven mit den Linien 1/90 (durchgezogen rot) und 50/50 (gestrichelt rot), "
            "Datenpunkte: Ausfälle (gelbe Kreise) bei ca. 6·10⁴.")
    kept, dropped = tl.drop_unsupported(page, LAYER3)
    assert kept == "Betriebsfeste Auslegung von Bauteilen\nErmittlung von Wöhlerlinien"
    assert len(dropped) == 1 and dropped[0].startswith("Druck [bar] von 0 bis 200")


def test_short_or_supported_paragraphs_stay():
    page = "5 Diagramme\n\nDruck linear Druck [bar] Lastwechselzahl Ausfälle Durchläufer Freigabedruck 63 bar"
    assert tl.drop_unsupported(page, LAYER3) == (page, [])
    assert tl.drop_unsupported(page, "") == (page, [])


def test_raster_share_counts_picture_area():
    assert tl.raster_share([(0.8, 0.02, 0.95, 0.08)]) < tl.RASTER_MAX_SHARE  # a logo
    assert tl.raster_share([(0.1, 0.6, 0.9, 0.9)]) > tl.RASTER_MAX_SHARE  # a photo
