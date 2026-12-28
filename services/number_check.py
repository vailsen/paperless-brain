"""Number check: an OCR page's numbers read again by the vision model.

OCR misreads digits in a way its confidence does not show: a slash read as 1 or
7 ("35813/60237" → "35813760237"), handwriting. On a scan page Docling read
with OCR, every text item and table cell holding a number (>= 3 digits, or
digit/digit) is cut from a 300 dpi render, labelled [n] and stacked into one
strip image; one vision call (thinking off — a narrow reading task) writes each
row as it stands. Code takes only the number-bearing tokens from that reading:
words stay as OCR read them, since the model "corrects" words and picks up
neighbouring lines the crop touched. A group is replaced only when its text is
close to OCR's (a misread, not another number).

Hand check 2026-12-18 (36 numbers on 9 scanned documents): OCR 14 right, OCR +
check 26, full page vision 27; with handwritten pages sent to full vision (they
show themselves by the share of rows the check changes, `needs_full_vision`)
31. docs/hybrid-ingestion-plan.md.
"""

from __future__ import annotations

import difflib
import io
import json
import logging
import re
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

DPI = 300
STRIP_MAX_H = 2400   # px per call; more rows → another call
ROW_MAX_W = 1500
LABEL_W = 90
MERGE_MIN_RATIO = 0.6

_NUM_RE = re.compile(r"\d[\d\s./,:\-|]*\d")

PROMPT = """The picture shows {n} rows. Each row starts with a grey label like [3]; right of it is a snippet cut from a scanned document.

For every row write exactly what the snippet shows, character for character, as printed or handwritten. Keep slashes, dots, commas, colons, hyphens and spaces where they are. Do not correct, complete, translate or reformat anything; a vertical table line is not a character. If a character cannot be read, write ? for it.

Answer with JSON only, no prose and no code fence: {{"1": "...", "2": "...", ...}} with one key per row label."""


def has_number(text: str) -> bool:
    for m in _NUM_RE.finditer(text or ""):
        if sum(c.isdigit() for c in m.group(0)) >= 3 or re.search(r"\d\s*/\s*\d", m.group(0)):
            return True
    return False


def merge(ocr: str, vision: str) -> tuple[str, list[tuple[str, str]], int]:
    """OCR text with only its number-bearing tokens taken from the vision reading.

    Returns (text, taken, differing): `differing` counts every number group the
    reading writes otherwise, spacing too ("143/88" vs "143 / 88") — the share
    of such rows is what the 25 % rule was measured on — while a group that
    differs only in spacing keeps OCR's text."""
    a, b = ocr.split(), vision.split()
    out, taken, differing = [], [], 0
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if (op == "replace" and any(re.search(r"\d", t) for t in a[i1:i2] + b[j1:j2])
                and difflib.SequenceMatcher(None, " ".join(a[i1:i2]), " ".join(b[j1:j2])).ratio()
                >= MERGE_MIN_RATIO):
            old_t, new = a[i1:i2], b[j1:j2]
            differing += 1
            if any("?" in t for t in new) or "".join(new) == "".join(old_t):
                out += old_t   # unreadable for the model too, or only spacing
                continue
            if re.sub(r"\D", "", "".join(new)) == re.sub(r"\D", "", "".join(old_t)):
                # Same digits, other punctuation or letters: the reading is asked
                # for numbers, and it read "0076*27-..;" as "0076*27--;" (952 p3).
                out += old_t
                continue
            if len(old_t) == len(new):
                # Token for token: a word beside the number stays OCR's —
                # the reading is asked for numbers, not words.
                pick = [n if re.search(r"\d", o + n) else o for o, n in zip(old_t, new)]
                if pick == old_t:
                    out += old_t
                    continue
                new = pick
            out += new
            taken.append((" ".join(old_t), " ".join(new)))
        else:
            out += a[i1:i2]   # equal, delete, insert, word-only replace: keep OCR
    return " ".join(out), taken, differing


@dataclass
class Item:
    text: str
    box: tuple[float, float, float, float]   # points, top-left origin
    setter: object = None


def number_items(doc, page_no: int, page_h: float) -> list[Item]:
    """Every text item and table cell of the page holding a number."""
    out = []
    for it in getattr(doc, "texts", []) or []:
        if not it.prov or it.prov[0].page_no != page_no or not has_number(it.text):
            continue
        bb = it.prov[0].bbox.to_top_left_origin(page_height=page_h)
        out.append(Item(it.text, (bb.l, bb.t, bb.r, bb.b), lambda v, it=it: setattr(it, "text", v)))
    for tb in getattr(doc, "tables", []) or []:
        if not tb.prov or tb.prov[0].page_no != page_no:
            continue
        for c in tb.data.table_cells:
            if c.bbox is None or not has_number(c.text):
                continue
            bb = c.bbox.to_top_left_origin(page_height=page_h)
            out.append(Item(c.text, (bb.l, bb.t, bb.r, bb.b), lambda v, c=c: setattr(c, "text", v)))
    return out


def strips(page_img, items: list[Item], scale: float) -> list[tuple[list[int], bytes]]:
    """(row labels, JPEG) per strip of at most STRIP_MAX_H pixels."""
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.load_default(size=34)
    rows = []
    for i, it in enumerate(items, 1):
        l, t, r, b = it.box
        box = (max(0, l * scale - 8), max(0, t * scale - 6),
               min(page_img.width, r * scale + 8), min(page_img.height, b * scale + 6))
        if box[2] - box[0] < 4 or box[3] - box[1] < 4:
            continue
        crop = page_img.crop(tuple(int(v) for v in box))
        if crop.width > ROW_MAX_W:
            crop = crop.resize((ROW_MAX_W, max(1, int(crop.height * ROW_MAX_W / crop.width))))
        rows.append((i, crop))
    batches, cur, h = [], [], 0
    for r in rows:
        rh = r[1].height + 14
        if cur and h + rh > STRIP_MAX_H:
            batches.append(cur)
            cur, h = [], 0
        cur.append(r)
        h += rh
    if cur:
        batches.append(cur)
    out = []
    for b in batches:
        w = LABEL_W + max(c.width for _, c in b) + 10
        h = sum(c.height + 14 for _, c in b)
        img = Image.new("RGB", (w, h), "white")
        d = ImageDraw.Draw(img)
        y = 0
        for i, c in b:
            d.rectangle([0, y, LABEL_W - 6, y + c.height + 8], fill=(225, 225, 225))
            d.text((6, y + max(0, (c.height - 34) // 2)), f"[{i}]", fill=(60, 60, 60), font=font)
            img.paste(c, (LABEL_W, y + 4))
            d.line([0, y + c.height + 11, w, y + c.height + 11], fill=(200, 200, 200), width=2)
            y += c.height + 14
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=92)
        out.append(([i for i, _ in b], buf.getvalue()))
    return out


def parse_answer(raw: str) -> dict[str, object]:
    txt = re.sub(r"^```(?:json)?|```$", "", (raw or "").strip()).strip()
    try:
        ans = json.loads(txt)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", txt, re.S)
        try:
            ans = json.loads(m.group(0)) if m else {}
        except json.JSONDecodeError:
            ans = {}
    if isinstance(ans, list):   # rows as a list instead of a labelled object
        ans = {str(i): v for i, v in enumerate(ans, 1)}
    return ans if isinstance(ans, dict) else {}


@dataclass
class Result:
    items: int = 0
    changed: int = 0
    calls: int = 0
    taken: list = field(default_factory=list)   # [(ocr, vision)] number groups taken over
    #: [(ocr row, reading)] rows the reading wrote otherwise and OCR's text was
    #: kept (only spacing, or "?" in the reading) — stored, so "changed 4"
    #: can be traced in the sidecar.
    kept: list = field(default_factory=list)

    @property
    def rate(self) -> float:
        return self.changed / self.items if self.items else 0.0


def needs_full_vision(res: Result, min_items: int, max_rate: float) -> bool:
    """Handwriting shows itself: the check changes a large share of the page's
    number rows (handwritten pages 0.27–0.53, printed ones <= 0.17)."""
    return res.items >= min_items and res.rate >= max_rate


async def check_page(vision, doc, pdf_bytes: bytes, page_no: int, *,
                     items: list[Item] | None = None) -> Result:
    """Re-read the page's numbers (in place on `doc`). Never raises: a failed
    call leaves OCR's reading. `items`: only these, instead of every number on
    the page (`doc` is not looked at then)."""
    import asyncio

    import pypdfium2 as pdfium

    from services.doc_image_service import pdfium_lock

    def _render():
        with pdfium_lock:   # pdfium is not thread-safe
            pdf = pdfium.PdfDocument(pdf_bytes)
            try:
                page = pdf[page_no - 1]
                _, ph = page.get_size()
                img = page.render(scale=DPI / 72).to_pil().convert("RGB")
                return ph, img
            finally:
                pdf.close()

    res = Result()
    try:
        page_h, img = await asyncio.to_thread(_render)
    except Exception:  # noqa: BLE001
        log.warning("[number-check] page %s: render failed", page_no, exc_info=True)
        return res
    if items is None:
        items = number_items(doc, page_no, page_h)
    res.items = len(items)
    if not items:
        return res
    for labels, jpeg in await asyncio.to_thread(strips, img, items, DPI / 72):
        try:
            ans = parse_answer(await vision.read_rows(jpeg, PROMPT.format(n=len(labels))))
        except Exception:  # noqa: BLE001
            log.warning("[number-check] page %s: vision call failed", page_no, exc_info=True)
            continue
        res.calls += 1
        for i in labels:
            v = ans.get(str(i), ans.get(f"[{i}]"))
            if not isinstance(v, str):
                continue
            it = items[i - 1]
            new, taken, differing = merge(it.text, v)
            if differing:
                res.changed += 1
                if not taken:
                    res.kept.append((it.text, v))
            if taken:
                it.setter(new)
                res.taken += taken
    return res
