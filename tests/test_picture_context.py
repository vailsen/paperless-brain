"""Pictures tied to their document (services/picture_context.py)."""

import asyncio

from services import picture_context as pc

PAGES = [
    {"page_number": 1, "page_text": "Es versagten sechs von neun Prüflingen am ersten tragenden Gewindegang.",
     "images": [
         {"description": "Foto eines Kopfteils mit Riss am Gewinde, beschriftet '5/120'.", "belongs_to": "Versuchsergebnis"},
         {"description": "Handschriftliche Unterschrift", "belongs_to": "Unterschrift Abteilungsleiter"},
     ]},
    {"page_number": 2, "page_text": "5 | Druck [bar]: 120 | Lastwechsel: 624 800 | Status: Ausfall", "images": []},
]


class _Vision:
    def __init__(self, answer):
        self.answer = answer
        self.prompts = []

    async def text_answer(self, prompt):
        self.prompts.append(prompt)
        return self.answer


def _pages():
    import copy
    return copy.deepcopy(PAGES)


def test_a_supported_context_is_stored_and_signatures_are_not_asked_about():
    pages = _pages()
    v = _Vision("1: Prüfling 5 bei 120 bar; Ausfall nach 624800 Lastwechseln am ersten tragenden Gewindegang.")
    assert asyncio.run(pc.add_context(v, pages, "Versuchsbericht", "German")) == 1
    assert pages[0]["images"][0]["context"].startswith("Prüfling 5 bei 120 bar")
    assert "context" not in pages[0]["images"][1]
    assert "Unterschrift" not in v.prompts[0].split("Pictures:")[1]


def test_a_context_with_an_invented_number_is_dropped():
    pages = _pages()
    v = _Vision("1: Prüfling 5 bei 140 bar, Ausfall nach 59 600 Lastwechseln.")
    assert asyncio.run(pc.add_context(v, pages, "", "German")) == 0
    assert "context" not in pages[0]["images"][0]


def test_dash_means_nothing_to_add_and_failures_are_not_fatal():
    pages = _pages()
    assert asyncio.run(pc.add_context(_Vision("1: -"), pages, "", "German")) == 0

    class Broken:
        async def text_answer(self, prompt):
            raise RuntimeError("host down")

    assert asyncio.run(pc.add_context(Broken(), _pages(), "", "German")) == 0


def test_no_pictures_no_call():
    v = _Vision("1: x")
    assert asyncio.run(pc.add_context(v, [{"page_number": 1, "page_text": "t", "images": []}], "", "en")) == 0
    assert v.prompts == []


def test_numbers_match_with_or_without_separators():
    assert pc.numbers_supported("nach 624 800 Lastwechseln", "Lastwechsel: 624800")
    assert pc.numbers_supported("2x10⁶", "2x10⁶ LW")
    assert not pc.numbers_supported("bei 150 bar", "bei 120 bar")


def test_parse_answer_takes_numbered_lines_only():
    raw = "Here you go:\n1: Erstes Bild.\n**2**: Zweites.\n3: -\n9: out of range"
    assert pc.parse_answer(raw, 3) == {1: "Erstes Bild.", 2: "Zweites."}


# ── the close look at charts, diagrams and drawings ──────────────────────────


def _pdf_bytes():
    from weasyprint import HTML

    return HTML(string="<h1>Diagramm</h1><p>Druck linear</p>").write_pdf()


class _DetailVision:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    async def describe_detail(self, jpeg, kind, first, page_text, language, about=""):
        self.calls.append((kind, first, page_text))
        self.about = about
        assert jpeg[:2] == b"\xff\xd8"  # a real JPEG crop
        return self.answer


def _chart_pages():
    return [{"page_number": 1, "page_text": "5 Diagramme Druck linear", "images": [
        {"description": "Wöhler-Diagramm", "kind": "chart", "bbox": [0.1, 0.1, 0.8, 0.3]},
        {"description": "Foto", "kind": "photo", "bbox": [0.1, 0.5, 0.5, 0.3]},
        {"description": "Kleines Foto", "kind": "photo", "bbox": [0.8, 0.9, 0.1, 0.05]},
        {"description": "Zeichnung ohne Position", "kind": "drawing", "bbox": None},
        {"description": "Kleines Bild ohne Art", "bbox": [0.1, 0.1, 0.1, 0.1]},
    ]}]


def test_charts_drawings_and_large_photos_with_a_box_get_a_close_look():
    pages = _chart_pages()
    detail = "Liniendiagramm: x-Achse Lastwechselzahl 10^3 bis 10^7 logarithmisch, y-Achse Druck [bar] 0 bis 200."
    v = _DetailVision(detail)
    assert asyncio.run(pc.refine_details(v, _pdf_bytes(), pages, "German")) == 2
    chart, photo = pages[0]["images"][:2]
    assert chart["description"] == detail and chart["page_description"] == "Wöhler-Diagramm"
    assert photo["page_description"] == "Foto"
    assert v.calls == [("chart", "Wöhler-Diagramm", "5 Diagramme Druck linear"),
                       ("photo", "Foto", "5 Diagramme Druck linear")]
    # a thumbnail-sized photo, a picture without a box, a small one without a kind: as they were
    assert [i["description"] for i in pages[0]["images"][2:]] == [
        "Kleines Foto", "Zeichnung ohne Position", "Kleines Bild ohne Art"]


def test_a_large_picture_without_a_kind_is_judged_like_a_photo():
    # VS 2026/226: the page pass gave the test piece's photo no kind in one run
    big = {"description": "Foto eines Prüflings", "bbox": [0.13, 0.63, 0.81, 0.25]}
    assert pc.wants_close_look(big)
    assert pc.wants_close_look({**big, "kind": ""})
    assert not pc.wants_close_look({**big, "kind": "stamp"})
    assert not pc.wants_close_look({**big, "bbox": [0.1, 0.1, 0.1, 0.1]})


def test_greek_symbols_are_no_drift():
    from services.script_drift import drifted

    assert not drifted("Kennlinie Δp = f(Q, ν) bei ϑ = 23 °C, β-Wert 200, 5 μm")
    assert drifted("Диаграмма давления")
    assert drifted("eine Kurve 压力")
    assert drifted("η καμπύλη πίεσης")


def test_a_close_look_writing_delta_p_is_kept():
    pages = _chart_pages()
    detail = "Liniendiagramm Beta-Wert = f(Δp): x-Achse Element-Differenzdruck Δp / bar logarithmisch, y-Achse beta."
    assert asyncio.run(pc.refine_details(_DetailVision(detail), _pdf_bytes(), pages, "German")) == 2
    assert pages[0]["images"][0]["description"] == detail


def test_a_useless_close_look_keeps_the_first_description():
    for answer in ("zu kurz", "x" * (pc.DETAIL_MAX_CHARS + 1), "Диаграмма " * 20):
        pages = _chart_pages()
        assert asyncio.run(pc.refine_details(_DetailVision(answer), _pdf_bytes(), pages, "German")) == 0
        assert pages[0]["images"][0]["description"] == "Wöhler-Diagramm"


def test_the_close_look_learns_what_the_document_is_about_but_no_value():
    pages = _chart_pages()
    v = _DetailVision("Liniendiagramm: x-Achse Lastwechselzahl logarithmisch, y-Achse Druck [bar], zwei rote Kennlinien.")
    summary = "Wöhler-Prüfung des Kopfteils D 042.0221; Dauerfestigkeit 104,6 bar über dem Freigabedruck von 63 bar."
    asyncio.run(pc.refine_details(v, _pdf_bytes(), pages, "German", summary=summary))
    assert "Wöhler-Prüfung" in v.about and "Freigabedruck" in v.about
    assert not any(c.isdigit() for c in v.about)


# ── A close look that copies its page ────────────────────────────────────────

from services.picture_context import drop_page_echo  # noqa: E402

_PAGE3 = (
    "Betriebsfeste Auslegung von Bauteilen\nErmittlung von Wöhlerlinien\nKR 094/095\n\n5 Diagramme\n\n"
    "Erstellt 02.12.2026 11:18 · Wöhler-Auswertung 0.7 · Seite 2 von 2\nDiagramm 1 und 2 zu VS 2026/226"
)


def test_drop_page_echo_takes_out_the_footer_sentence_only():
    desc = (
        "Wöhlerdiagramm mit dem Titel „Druck logarithmisch“.\n\n"
        "- Grün gepunktete Linie: „Freigabedruck 63 bar“\n\n"
        "**Sonstiges:** Hintergrund mit feinem logarithmischem Raster. Keine weiteren Beschriftungen "
        "im Diagramminneren. Unten im Dokument (außerhalb des Diagramms) steht als Fußzeile: "
        "„Betriebsfeste Auslegung von Bauteilen / Ermittlung von Wöhlerlinien / KR 094/095“, "
        "„5 Diagramme“, „Erstellt 02.12.2026 11:18 · Wöhler‑Auswertung 0.7 · Seite 2 von 2“, "
        "„Diagramm 1 und 2 zu VS 2026/226“."
    )
    out = drop_page_echo(desc, _PAGE3)
    assert "Fußzeile" not in out
    assert out.startswith("Wöhlerdiagramm mit dem Titel")
    assert "„Freigabedruck 63 bar“" in out
    assert out.endswith("Keine weiteren Beschriftungen im Diagramminneren.")


def test_drop_page_echo_keeps_a_description_without_echo():
    desc = "Die rote Linie „1 / 90“ fällt von ≈150 bar bei 10³ auf ≈100 bar bei 10⁷.\n\nLegende unten links."
    assert drop_page_echo(desc, _PAGE3) == desc
    assert drop_page_echo(desc, "") == desc


def test_a_close_look_loses_its_markdown():
    from services.picture_context import plain

    assert plain("**X-Achse (waagerecht):** 0 bis 200.\n\n## Legende\n- vor") == \
        "X-Achse (waagerecht): 0 bis 200.\n\nLegende\n- vor"


def test_a_picture_left_without_context_is_asked_for_once_more():
    """The second round asks only for the pictures the first left out."""

    class _Twice:
        def __init__(self):
            self.prompts = []

        async def text_answer(self, prompt):
            self.prompts.append(prompt)
            return "1: Erstes Bild." if len(self.prompts) == 1 else "1: Zweites Bild."

    pages = [{"page_number": 1, "page_text": "Bericht", "images": [
        {"description": "Foto A", "kind": "photo"}, {"description": "Foto B", "kind": "photo"}]}]
    v = _Twice()
    assert asyncio.run(pc.add_context(v, pages, "", "German")) == 2
    assert [i["context"] for i in pages[0]["images"]] == ["Erstes Bild.", "Zweites Bild."]
    assert "Foto A" not in v.prompts[1] and "Foto B" in v.prompts[1]


def test_batches_are_cut_by_count_and_by_description_length():
    """Twenty pictures per call at most, and no more description text than a
    local model's window takes; a single long one still goes alone."""
    short = [(1, {"description": "x" * 100}) for _ in range(45)]
    assert [len(b) for b in pc.batches(short)] == [20, 20, 5]
    long_ = [(1, {"description": "x" * 4000}) for _ in range(20)]
    sizes = [sum(len(i["description"]) for _, i in b) for b in pc.batches(long_)]
    assert all(s <= pc.MAX_BATCH_DESCRIPTION_CHARS for s in sizes) and sum(sizes) == 80000
    huge = [(1, {"description": "x" * (pc.MAX_BATCH_DESCRIPTION_CHARS + 1)}), (2, {"description": "y"})]
    assert [len(b) for b in pc.batches(huge)] == [1, 1]


def test_a_failed_call_costs_only_its_own_batch():
    """A timeout on one batch of a long book leaves the next batches their call."""

    class _FirstFails:
        def __init__(self):
            self.calls = 0

        async def text_answer(self, prompt):
            self.calls += 1
            if self.calls == 1:
                raise TimeoutError("host asleep")
            return "\n".join(f"{n}: Zum Bericht." for n in range(1, 21))

    pages = [{"page_number": 1, "page_text": "Bericht", "images": [
        {"description": f"Foto {n}", "kind": "photo"} for n in range(25)]}]
    v = _FirstFails()
    # Round 1: batch 1 (20) fails, batch 2 (5) succeeds; round 2 asks for the 20 again.
    assert asyncio.run(pc.add_context(v, pages, "", "German")) == 25
    assert v.calls == 3
