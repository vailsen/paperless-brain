# services/text_layer.py

"""A born-digital PDF's own text, as a spelling reference for the vision model.

The vision model reads the rendered page; a born-digital PDF also *contains*
its text, exact to the letter. That text cannot replace the model's reading:
its order is the producer's drawing order (form fields and columns
interleaved), superscripts are flattened ("2x10⁶" is "2x106"), and it holds
nothing of what the page shows only as pictures. It is exact in what it does
hold, though — where the model wrote "Strebweite" or "doppelloгарithmischer",
the PDF says "Streubreite" and "doppellogarithmischer".

So it is used twice, and never as the page text itself:

1. **In the prompt** (`TEXT_LAYER_REFERENCE`): the model reads the page as
   before and takes its spelling from the reference.
2. **After the answer, in code** (`correct`): a word the reference does not
   contain is replaced by the one reference word it is clearly a misreading of
   — at most two edits apart, long enough not to be chance, no digit in it,
   the same last two letters (an ending that differs is another inflection,
   which the page may show in a picture the PDF has no text for), and only
   when no reference word contains it (the model joining a word the PDF
   hyphenated is not a misreading). A word mixing Latin and Cyrillic
   letters is repaired by the reference, else transliterated.

**Scans are left out** (`page_texts` returns ""): Paperless' archive version of
a scan carries Tesseract's OCR layer, whose spelling is no better than the
model's. A page is a scan when one picture covers it or all its text is
invisible (the OCR layer is drawn with render mode 3).
"""

from __future__ import annotations

import logging
import re
import unicodedata

log = logging.getLogger(__name__)

#: The reference in the prompt is cut here: the prompt is read for every page.
#: The correction in code uses the whole text.
PROMPT_MAX_CHARS = 6000
#: Fewer letters than this is no text layer worth sending (a page number).
MIN_LETTERS = 40
#: A word shorter than this is never corrected — too many neighbours.
MIN_WORD = 7
MAX_EDITS = 2

_WORD_RE = re.compile(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*")
_LATIN_RE = re.compile(r"[A-Za-zÀ-ɏ]")
_CYRILLIC_RE = re.compile(r"[Ѐ-ӿ]")
_GREEK_RE = re.compile(r"[Ͱ-Ͽ]")

# A model drifting into Russian mid-word writes the Russian letters of the
# sounds ("логарифм" → "lo"+"гар"+"ithmisch"), so transliteration — not visual
# look-alikes — undoes it: "р" here is an r, not a p.
_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "c",
    "ч": "ch", "ш": "sh", "щ": "sch", "ы": "y", "э": "e", "ю": "ju", "я": "ja",
    "ь": "", "ъ": "",
}
# …and a look-alike drift ("Cоmpany" with a Cyrillic о) is undone by shape.
_HOMOGLYPH = {
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y", "к": "k",
    "м": "m", "т": "t", "в": "b", "н": "h", "і": "i", "ј": "j", "ѕ": "s",
}

TEXT_LAYER_REFERENCE = """

Spelling reference: the text this page's PDF file itself contains, extracted
by a program. Its spelling of words, names, numbers and symbols is exact. But
its ORDER is often wrong (columns and form fields interleaved), superscripts
are flattened (10⁶ appears as "106"), and it lacks everything the page shows
only as a picture. So: read the page from the image exactly as instructed —
order, structure, superscripts and line breaks from the image — and wherever
the image and this reference show the same word, write it as the reference
spells it. Never add text from the reference that you cannot see on the page.
<<<
{text}
>>>
"""


# ── The PDF's text ────────────────────────────────────────────────────────────


def _is_scan(page) -> bool:
    import pypdfium2.raw as raw

    from services.page_images import SCAN_COVERAGE

    width, height = page.get_size()
    if not width or not height:
        return True
    for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=3):
        try:
            left, bottom, right, top = obj.get_bounds()
        except Exception:  # noqa: BLE001
            continue
        if (right - left) * (top - bottom) / (width * height) >= SCAN_COVERAGE:
            return True
    modes = [
        raw.FPDFTextObj_GetTextRenderMode(o.raw)
        for o in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=3)
    ]
    return bool(modes) and all(m == raw.FPDF_TEXTRENDERMODE_INVISIBLE for m in modes)


#: Above this share of a page's characters without a Unicode mapping, its text
#: layer is the font's glyph codes, not its text.
UNMAPPED_MAX = 0.3


def unmapped_share(textpage) -> float:
    """The share of the page's visible characters pdfium could not map to
    Unicode — drawn in a font without a ToUnicode table and with a custom
    encoding (a Type 3 font, typical of charts exported by measuring
    software). Such text comes out as glyph codes: "0121341 567 910111213",
    "$0(! %" for a chart's labels (VS 2026/22, #993). 0.0 when pdfium cannot
    say."""
    try:
        import pypdfium2.raw as raw

        n = textpage.count_chars()
        seen = bad = 0
        for i in range(n):
            ch = raw.FPDFText_GetUnicode(textpage.raw, i)
            if ch and chr(ch).isspace():
                continue
            seen += 1
            if raw.FPDFText_HasUnicodeMapError(textpage.raw, i) == 1:
                bad += 1
        return bad / seen if seen else 0.0
    except Exception:  # noqa: BLE001 — an older pdfium: no measure
        return 0.0


def _usable(text: str) -> bool:
    letters = sum(c.isalpha() for c in text)
    if letters < MIN_LETTERS:
        return False
    # A broken font encoding yields replacement and private-use characters.
    junk = sum(c == "�" or unicodedata.category(c) in ("Co", "Cn") for c in text)
    return junk <= letters * 0.05


# Adobe's Symbol font draws Greek at the code points of Latin letters, and a
# PDF whose font carries no ToUnicode table hands out those letters: "Dp" for
# Δp, "n = 35 mm²/s" for ν, "J in °C" for ϑ. As a spelling reference that
# taught the model to write "Dp" (VS 2026/230). The font's name gives it away.
_SYMBOL_GREEK = dict(zip(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
    "ΑΒΧΔΕΦΓΗΙϑΚΛΜΝΟΠΘΡΣΤΥςΩΞΨΖαβχδεφγηιϕκλμνοπθρστυϖωξψζ",
))


def symbol_to_greek(textpage, text: str) -> str:
    """`text` (the whole text of `textpage`, one character per index) with the
    letters drawn in a Symbol font turned into the Greek they show. Unchanged
    when the indices do not line up or pdfium cannot say the font."""
    try:
        import ctypes

        import pypdfium2.raw as raw

        if not text or textpage.count_chars() != len(text):
            return text
        buf = ctypes.create_string_buffer(128)
        flags = ctypes.c_int()
        chars = list(text)
        changed = False
        cache: dict[int, bool] = {}
        for i, ch in enumerate(chars):
            if ch not in _SYMBOL_GREEK:
                continue
            raw.FPDFText_GetFontInfo(textpage.raw, i, buf, len(buf), ctypes.byref(flags))
            name = buf.value
            key = hash(name)
            if key not in cache:
                low = name.decode("latin-1", "ignore").lower()
                cache[key] = "symbol" in low and "wingding" not in low
            if cache[key]:
                chars[i] = _SYMBOL_GREEK[ch]
                changed = True
        return "".join(chars) if changed else text
    except Exception:  # noqa: BLE001 — a reference without Greek is still a reference
        return text


def page_texts(pdf_bytes: bytes) -> list[str]:
    """Per page: its own text if the page is born-digital, else "".

    Never raises — a PDF pdfium cannot read gives no reference, not a failed
    ingest.
    """
    try:
        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument(pdf_bytes)
    except Exception:  # noqa: BLE001
        return []
    out: list[str] = []
    try:
        for i in range(len(doc)):
            try:
                page = doc[i]
                if _is_scan(page):
                    out.append("")
                    continue
                textpage = page.get_textpage()
                if unmapped_share(textpage) > UNMAPPED_MAX:
                    out.append("")
                    continue
                text = symbol_to_greek(textpage, textpage.get_text_range())
                text = text.replace("\r\n", "\n").replace("￾", "-").replace("\x02", "-")
                out.append(text.strip() if _usable(text) else "")
            except Exception:  # noqa: BLE001
                out.append("")
    finally:
        doc.close()
    return out


# ── Correcting the model's answer ─────────────────────────────────────────────


#: A decimal number standing alone (not part of a date, a version or a longer number).
_DECIMAL_RE = re.compile(r"(?<![\d.,])\d+[.,]\d+(?![\d.,]?\d)")


def _fix_decimal(num: str, ref: "Reference") -> str | None:
    """The page's own decimal separator for `num`: a model that writes
    "31.0" or "148.8" for a German "31,0" / "148,8" changes how the number
    reads and what a literal search finds. Only when the PDF prints the
    number the other way and never this way."""
    if num in ref.decimals:
        return None
    other = num.translate(str.maketrans(".,", ",."))
    return other if other in ref.decimals else None


class Reference:
    """The words of a page's text layer, for `correct`."""

    def __init__(self, text: str, max_edits: int | None = None):
        # Edits a correction may make: the text layer's own words allow
        # MAX_EDITS; OCR's words (a scan's `spelling_ref`) only one — at two,
        # the model's right "Bezeichnung" became OCR's "Berechnung" (#731).
        self.max_edits = MAX_EDITS if max_edits is None else max_edits
        self.words: dict[str, str] = {}  # casefolded → as written
        for m in _WORD_RE.finditer(text or ""):
            w = m.group(0)
            self.words.setdefault(w.casefold(), w)
        # Hyphens and spaces out: "Wöhler-\nlinie" holds "wöhlerlinie".
        self.squashed = re.sub(r"[\W_]+", "", (text or "").casefold())
        # Decimal numbers as printed: "31,0" on a German form stays "31,0".
        self.decimals = set(_DECIMAL_RE.findall(text or ""))

    def __bool__(self) -> bool:
        return bool(self.words)


def _edits(a: str, b: str, limit: int) -> int:
    """Levenshtein distance, given up (limit + 1) once it exceeds `limit`."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > limit:
            return limit + 1
        prev = cur
    return prev[-1]


def _match_case(word: str, model: str) -> str:
    if model.isupper():
        return word.upper()
    if model[:1].isupper() and word[:1].islower():
        return word[:1].upper() + word[1:]
    return word


def _mixed_script(word: str) -> bool:
    return bool(_LATIN_RE.search(word)) and bool(_CYRILLIC_RE.search(word) or _GREEK_RE.search(word))


def _fix_mixed(word: str, ref: Reference | None) -> str | None:
    """A mixed-script word's repair: the reference's spelling when either
    reading finds it there, else the transliteration (Cyrillic only)."""
    low = word.casefold()
    candidates = [
        "".join(_TRANSLIT.get(c, c) for c in low),
        "".join(_HOMOGLYPH.get(c, c) for c in low),
    ]
    if ref:
        for c in candidates:
            if c in ref.words:
                return _match_case(ref.words[c], word)
    if _GREEK_RE.search(word):
        return None  # "μm" and its kin: no guess
    fixed = candidates[0]
    return _match_case(fixed, word) if not _CYRILLIC_RE.search(fixed) else None


def prompt_block(text: str) -> str:
    """The reference as appended to a page prompt ("" without one)."""
    text = (text or "").strip()
    return TEXT_LAYER_REFERENCE.format(text=text[:PROMPT_MAX_CHARS]) if text else ""


def _fix_word(word: str, ref: Reference) -> str | None:
    low = word.casefold()
    if len(low) < MIN_WORD or low in ref.words or re.sub(r"[\W_]+", "", low) in ref.squashed:
        return None
    limit = ref.max_edits
    best: list[str] = []
    best_d = limit + 1
    for cand in ref.words:
        if cand[:1] != low[:1] or cand[-2:] != low[-2:] or abs(len(cand) - len(low)) > limit:
            continue
        d = _edits(low, cand, limit)
        if d < best_d:
            best, best_d = [cand], d
        elif d == best_d and d <= limit:
            best.append(cand)
    if best_d > limit or len(best) != 1:
        return None  # nothing close, or two equally close: no guess
    return _match_case(ref.words[best[0]], word)


def correct(text: str, ref: Reference | None) -> tuple[str, list[tuple[str, str]]]:
    """`text` with misread words replaced; the replacements made."""
    if not text:
        return text, []
    changes: list[tuple[str, str]] = []

    def repl(m: re.Match) -> str:
        word = m.group(0)
        if _mixed_script(word):
            fixed = _fix_mixed(word, ref)
        elif ref:
            fixed = _fix_word(word, ref)
        else:
            fixed = None
        if fixed and fixed != word:
            changes.append((word, fixed))
            return fixed
        return word

    text = _WORD_RE.sub(repl, text)
    if ref and ref.decimals:
        def repl_num(m: re.Match) -> str:
            fixed = _fix_decimal(m.group(0), ref)
            if fixed:
                changes.append((m.group(0), fixed))
                return fixed
            return m.group(0)

        text = _DECIMAL_RE.sub(repl_num, text)
    return text, changes


def correct_tables(tables: list, ref: Reference | None) -> list[tuple[str, str]]:
    """The same corrections in table captions, column names and text cells."""
    changes: list[tuple[str, str]] = []

    def fix(value):
        if isinstance(value, str):
            new, ch = correct(value, ref)
            changes.extend(ch)
            return new
        return value

    for t in tables or []:
        if not isinstance(t, dict):
            continue
        if "caption" in t:
            t["caption"] = fix(t["caption"])
        rows = t.get("rows")
        if isinstance(rows, list):
            t["rows"] = [
                {fix(k): fix(v) for k, v in r.items()} if isinstance(r, dict) else r for r in rows
            ]
    return changes


# ── Text the page does not show ───────────────────────────────────────────────

#: A paragraph this long whose words the page's own text mostly lacks was
#: written by the model (VS 2026/226 page 3: a description of two vector charts
#: in page_text, "Wöhlerkurven mit den Linien 1/90 (durchgezogen rot) …").
UNSUPPORTED_MIN_TOKENS = 8
UNSUPPORTED_MAX_SHARE = 0.5

# Words of three letters or more and numbers of three digits or more: "1", "90"
# and "63" are on every page of a test report and would vouch for anything.
_TOKEN_RE = re.compile(r"[^\W\d_]{3,}|\d{3,}(?:[.,]\d+)*|\d+[.,]\d+", re.UNICODE)


def _tokens(text: str) -> list[str]:
    return [t.casefold().replace(",", ".") for t in _TOKEN_RE.findall(text or "")]


#: Raster pictures covering less than this share of the page are logos and
#: icons — the layer still holds every word a reader can see.
RASTER_MAX_SHARE = 0.10


def raster_share(boxes: list) -> float:
    """The share of a page covered by its raster pictures (`pdf_page_boxes`)."""
    return sum(max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1]) for b in boxes or [])


def drop_unsupported(page_text: str, layer: str) -> tuple[str, list[str]]:
    """`page_text` without the paragraphs its page's text layer does not hold.

    Only for a born-digital page **without raster pictures** beyond logos
    (`raster_share` below `RASTER_MAX_SHARE`) — there every visible word is in
    the layer, so a paragraph whose words are mostly not is
    the model's own prose (a chart description that belongs in `images`). A
    page with a photo or a scanned insert may show text the layer lacks; the
    caller does not ask then. Returns the kept text and the dropped paragraphs.
    """
    if not page_text or not (layer or "").strip():
        return page_text, []
    have = set(_tokens(layer))
    kept, dropped = [], []
    for para in re.split(r"\n\s*\n", page_text):
        toks = _tokens(para)
        if len(toks) >= UNSUPPORTED_MIN_TOKENS:
            share = sum(1 for t in toks if t in have) / len(toks)
            if share < UNSUPPORTED_MAX_SHARE:
                dropped.append(para)
                continue
        kept.append(para)
    return "\n\n".join(kept), dropped
