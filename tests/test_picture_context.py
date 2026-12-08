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
