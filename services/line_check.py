"""Line check: OCR paragraphs that lost words, read again by the vision model.

RapidOCR on a typewriter scan with tight line spacing now and then takes two
lines for one and writes what is left of them: "(Abgeltungsteuer) unterliegen.
Ihre ausländischen Steuern auf Kapitaleinkünfte" came out as "Abn   tr r r
(Rte" (#731, page 4). The page's confidence stays at 0.99, so no threshold
notices, and the number check does not look at lines without numbers. What
gives such a paragraph away is its text: OCR leaves a gap of several spaces
where the words were (`garbled`) — a correctly read paragraph has single
spaces, and letter-spaced headings ("E i n k o m m e n s t e u e r") have
single spaces too.

Each garbled paragraph is cut from a 300 dpi render and read again in one
vision call per strip (the number check's strips, `number_check.strips`); the
reading replaces OCR's text when it keeps OCR's sound words (`accept`). A page
with more garbled paragraphs than `MAX_ITEMS` goes to the vision model whole.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

#: A gap OCR left inside a paragraph: three spaces or more between characters.
_GAP_RE = re.compile(r"\S {3,}\S")
#: More garbled paragraphs than this: the page goes to vision whole.
MAX_ITEMS = 6
#: Share of OCR's sound words (4+ letters) the reading must keep.
KEEP_MIN = 0.6

PROMPT = """The picture shows {n} rows. Each row starts with a grey label like [3]; right of it is a paragraph cut from a scanned document.

For every row write the paragraph's full text exactly as printed, word for word, its lines joined with single spaces. Keep spelling, numbers and punctuation as they stand. Do not correct, complete, translate or summarise anything. If a word cannot be read, write ? for it.

Answer with JSON only, no prose and no code fence: {{"1": "...", "2": "...", ...}} with one key per row label."""


def garbled(text: str) -> bool:
    return bool(_GAP_RE.search(text or ""))


def _sound_words(text: str) -> set[str]:
    return {w.casefold() for w in re.findall(r"[^\W\d_]{4,}", text or "")}


def accept(ocr: str, reading: str) -> bool:
    """The reading is the same paragraph, read whole: it keeps most of OCR's
    sound words, is not shorter than OCR's text without its gaps, and the model
    could read it."""
    r = " ".join((reading or "").split())
    if not r or r.count("?") > 3:
        return False
    if len(r) < 0.9 * len(" ".join(ocr.split())):
        return False
    words = _sound_words(ocr)
    if not words:
        return True
    return len(words & _sound_words(r)) / len(words) >= KEEP_MIN


@dataclass
class Result:
    items: int = 0
    replaced: int = 0
    calls: int = 0
    examples: list = field(default_factory=list)   # [(ocr, reading)] replaced


def garbled_items(doc, page_no: int, page_h: float):
    from services.number_check import Item

    out = []
    for it in getattr(doc, "texts", []) or []:
        if not it.prov or it.prov[0].page_no != page_no or not garbled(it.text):
            continue
        bb = it.prov[0].bbox.to_top_left_origin(page_height=page_h)
        out.append(Item(it.text, (bb.l, bb.t, bb.r, bb.b), lambda v, it=it: setattr(it, "text", v)))
    return out


def count(doc, page_no: int) -> int:
    return sum(1 for it in getattr(doc, "texts", []) or []
               if it.prov and it.prov[0].page_no == page_no and garbled(it.text))


async def check_page(vision, doc, pdf_bytes: bytes, page_no: int) -> Result:
    """Read the page's garbled paragraphs again (in place on `doc`). Never
    raises: a failed call leaves OCR's text."""
    import asyncio

    import pypdfium2 as pdfium

    from services import number_check
    from services.doc_image_service import pdfium_lock

    def _render():
        with pdfium_lock:   # pdfium is not thread-safe
            pdf = pdfium.PdfDocument(pdf_bytes)
            try:
                page = pdf[page_no - 1]
                _, ph = page.get_size()
                return ph, page.render(scale=number_check.DPI / 72).to_pil().convert("RGB")
            finally:
                pdf.close()

    res = Result()
    try:
        page_h, img = await asyncio.to_thread(_render)
    except Exception:  # noqa: BLE001
        log.warning("[line-check] page %s: render failed", page_no, exc_info=True)
        return res
    items = garbled_items(doc, page_no, page_h)
    res.items = len(items)
    if not items:
        return res
    for labels, jpeg in await asyncio.to_thread(number_check.strips, img, items, number_check.DPI / 72):
        try:
            ans = number_check.parse_answer(await vision.read_rows(jpeg, PROMPT.format(n=len(labels))))
        except Exception:  # noqa: BLE001
            log.warning("[line-check] page %s: vision call failed", page_no, exc_info=True)
            continue
        res.calls += 1
        for i in labels:
            v = ans.get(str(i), ans.get(f"[{i}]"))
            if not isinstance(v, str):
                continue
            it = items[i - 1]
            if accept(it.text, v):
                v = " ".join(v.split())
                it.setter(v)
                res.replaced += 1
                res.examples.append((it.text, v))
    return res
