# services/picture_context.py

"""Tie each picture's description to the rest of its document.

A picture is described while its page is read — from that page alone. The
photo on page 1 of a test report shows a cracked part marked "5/120"; that it
is test piece 5 at 120 bar, which failed after 624 800 cycles at the first
thread, is on page 2. One text-only call after all pages are read
(`add_context`) gives every picture a ``context``: a sentence or two on what
it shows *in this document*. It goes into the embedding with the description
(`page_images.embedding_lines`) and into the tool output; the description
itself is never changed.

**A context is a claim, checked in code** (`numbers_supported`): every number
in it must be in the document's text or the picture's own description, else
the context is dropped. A picture's text is citation evidence
(`citations.best_pictures`), and a made-up link would be a confident false
statement. A context in another script is dropped too. Never fatal: a failed
call leaves the pictures as they were.

Signatures get no context (`page_images.is_signature`), and a document without
other pictures costs no call.

**Charts, diagrams and drawings get a close look first** (`refine_details`):
the page pass saw them at page resolution, where a curve's bend or a drawing's
dimension is a few pixels. The picture is cut out of the PDF at high resolution
and described again, with its own page's text and the document's summary with every
number masked (`masked_summary`) — so the model knows what the document is
about (a page that is only a chart says nothing on its own), yet a value in the
description was read from the picture, not copied from page 1. Large photos get
the same close look (`wants_close_look`: markings on a test piece, where a crack
runs); stamps and small photos keep their first description. The tie-in for all
of them is the context pass after it.
"""

from __future__ import annotations

import logging
import re

from services.page_images import DETAIL_KINDS, crop_box, is_signature, render_page_jpeg
from services.script_drift import drifted

log = logging.getLogger(__name__)

#: The close look's crop, long side in pixels. Its kinds are
#: `page_images.DETAIL_KINDS`; the crop is `page_images.crop_box` (axis titles
#: and dimensions outside the plot come along).
DETAIL_LONG_SIDE = 2000
#: A close look shorter than this is no improvement on the first; one longer is
#: a runaway answer.
DETAIL_MIN_CHARS, DETAIL_MAX_CHARS = 80, 4000

#: Document text sent along, at most. Pages with pictures and their neighbours
#: come first, so the long document's relevant part is not cut off.
MAX_DOC_CHARS = 12000
#: Pictures per call; a picture book's 80 photos are not one prompt.
MAX_PICTURES = 20
#: Description characters per call, at most (a close look runs to 4000, so 20
#: of them were 80 000 characters next to the document text — past a local
#: model's window). A single picture longer than this still goes alone.
MAX_BATCH_DESCRIPTION_CHARS = 24000
#: Two sentences naming item, test piece and values run 300–450 characters.
MAX_CONTEXT_CHARS = 600

PICTURE_CONTEXT_PROMPT = """\
You receive the text of a document and descriptions of the pictures in it.
Each description was written from its own page alone, without the rest of the
document.

For each picture, write one or two sentences that tie it to the document: what
it shows in terms of this document — which item, test piece, person, place,
event or result it belongs to, and which values from the document it shows or
confirms. A value counts as shown by the picture only when its description
shows it too; otherwise name it as the document's, not the picture's. A
marking on a photographed part (such as "5/120") identifies the test piece:
say which one, when the document lists it. Use only what the document text
and the description say. Do not invent values, do not guess, and do not
repeat the description.
If the document adds nothing to a picture, answer "-" for it.

Answer with exactly one line per picture, "<number>: <sentences>", and nothing
else. Write in {language}.
"""

_NUM_RE = re.compile(r"\d+(?:[ .,'’]\d+)*")
_LINE_RE = re.compile(r"^\s*\[?(\d+)\]?\s*[:.)-]\s*(.+?)\s*$")


def _numbers(text: str) -> set[str]:
    """Every number of `text`, separators removed ("624 800" = "624800"),
    and each of its groups on its own ("2x10⁶" or "5/120" give 5 and 120)."""
    out: set[str] = set()
    for m in _NUM_RE.finditer(text or ""):
        tok = m.group(0)
        out.add(re.sub(r"[ .,'’]", "", tok))
        out.update(re.split(r"[ .,'’]", tok))
    return {n for n in out if n}


def numbers_supported(context: str, sources: str) -> bool:
    """Whether every number the context names is in `sources`."""
    have = _numbers(sources)
    for m in _NUM_RE.finditer(context or ""):
        if re.sub(r"[ .,'’]", "", m.group(0)) not in have and not all(
            part in have for part in re.split(r"[ .,'’]", m.group(0)) if part
        ):
            return False
    return True


def _document_text(pages: list[dict], picture_pages: set[int]) -> str:
    """The pages' text, those with pictures and their neighbours first."""
    near = {p + d for p in picture_pages for d in (-1, 0, 1)}
    ordered = [p for p in pages if p.get("page_number") in near] + [
        p for p in pages if p.get("page_number") not in near
    ]
    parts, total = [], 0
    for p in ordered:
        text = (p.get("page_text") or "").strip()
        if not text:
            continue
        block = f"[Page {p.get('page_number')}]\n{text}"
        if total + len(block) > MAX_DOC_CHARS:
            block = block[: max(0, MAX_DOC_CHARS - total)]
        if block:
            parts.append(block)
            total += len(block)
        if total >= MAX_DOC_CHARS:
            break
    return "\n\n".join(parts)


def build_prompt(pages: list[dict], pictures: list[tuple[int, dict]], summary: str, language: str) -> str:
    listing = []
    for n, (page_no, img) in enumerate(pictures, 1):
        head = f"{n} (page {page_no}" + (f", {img['belongs_to']}" if img.get("belongs_to") else "") + ")"
        listing.append(f"{head}: {img.get('description', '')}")
    return (
        PICTURE_CONTEXT_PROMPT.format(language=language)
        + (f"\nDocument summary: {summary.strip()}\n" if summary and summary.strip() else "")
        + "\nDocument text:\n<<<\n"
        + _document_text(pages, {p for p, _ in pictures})
        + "\n>>>\n\nPictures:\n"
        + "\n".join(listing)
    )


def batches(pictures: list[tuple[int, dict]]) -> list[list[tuple[int, dict]]]:
    """`pictures` in order, cut into calls of at most `MAX_PICTURES` pictures
    and `MAX_BATCH_DESCRIPTION_CHARS` description characters."""
    out: list[list[tuple[int, dict]]] = []
    cur: list[tuple[int, dict]] = []
    size = 0
    for pic in pictures:
        n = len(pic[1].get("description") or "")
        if cur and (len(cur) >= MAX_PICTURES or size + n > MAX_BATCH_DESCRIPTION_CHARS):
            out.append(cur)
            cur, size = [], 0
        cur.append(pic)
        size += n
    if cur:
        out.append(cur)
    return out


def parse_answer(raw: str, count: int) -> dict[int, str]:
    """{picture number (1-based): context} from the model's lines."""
    out: dict[int, str] = {}
    for line in (raw or "").splitlines():
        m = _LINE_RE.match(line.replace("**", "").strip())
        if not m:
            continue
        n, text = int(m.group(1)), m.group(2).strip().strip("*_ ")
        if 1 <= n <= count and text and text not in ("-", "—", "–"):
            out.setdefault(n, text)
    return out


#: Rounds of the context pass: the second asks again only for the pictures
#: the first left without one (an answer too long, a number not in the
#: document, a missing line) — on VS 2026/199 that was three of seven.
CONTEXT_ROUNDS = 2


async def add_context(vision, pages: list[dict], summary: str, language: str) -> int:
    """Set ``context`` on the pictures of `pages` (sidecar page dicts, changed
    in place). Returns the number of pictures that got one."""
    pictures = [
        (p.get("page_number"), img)
        for p in pages
        for img in (p.get("images") or [])
        if isinstance(img, dict) and img.get("description") and not is_signature(img)
    ]
    sources = "\n".join(p.get("page_text") or "" for p in pages) + "\n" + (summary or "")
    added = 0
    for _round in range(CONTEXT_ROUNDS):
        todo = [pic for pic in pictures if not pic[1].get("context")]
        for batch in batches(todo):
            prompt = build_prompt(pages, batch, summary, language)
            try:
                raw = await vision.text_answer(prompt)
            except Exception:  # noqa: BLE001 — these pictures keep their descriptions
                # One failed call costs its own batch only: a book's 30 batches
                # must not all end at the first timeout.
                log.warning("[picture-context] call failed (pages %s–%s)",
                            batch[0][0], batch[-1][0], exc_info=True)
                continue
            for n, context in parse_answer(raw, len(batch)).items():
                img = batch[n - 1][1]
                if len(context) > MAX_CONTEXT_CHARS or drifted(context):
                    log.info("[picture-context] dropped (too long or another script): %s", context)
                    continue
                if not numbers_supported(context, sources + "\n" + img.get("description", "")):
                    log.info("[picture-context] dropped (a number not in the document): %s", context)
                    continue
                img["context"] = context
                added += 1
    return added


def _render(pdf_bytes: bytes, page: int, bbox: list[float]) -> bytes | None:
    # pdfium is not thread-safe: the same lock as every other render.
    from services.doc_image_service import pdfium_lock

    with pdfium_lock:
        return render_page_jpeg(pdf_bytes, page, bbox, long_side=DETAIL_LONG_SIDE)


def masked_summary(summary: str) -> str:
    """The summary with every number replaced by "…": what the document is
    about, without a value the close look could repeat as if it had read it."""
    return " ".join(_NUM_RE.sub("…", summary or "").split())


#: A sentence of a close-look description made mostly of its page's printed
#: words copies the page, not the picture (VS 2026/226 chart 2 listed the
#: footer: share 0.73, its other sentences at most 0.4).
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[^\W\d_a-zäöüß])")
ECHO_MIN_TOKENS = 8
ECHO_MIN_SHARE = 0.6


def drop_page_echo(description: str, page_text: str) -> str:
    """`description` without the sentences that repeat its page's text — that
    text is in page_text and the chunks already, and a picture's description
    holds what only the picture shows."""
    from services.text_layer import _tokens

    have = set(_tokens(page_text))
    if not have:
        return description
    lines = []
    for line in (description or "").split("\n"):
        kept = []
        for sent in _SENTENCE_RE.split(line):
            toks = _tokens(sent)
            if len(toks) >= ECHO_MIN_TOKENS and sum(t in have for t in toks) / len(toks) >= ECHO_MIN_SHARE:
                continue
            kept.append(sent)
        if kept or not line.strip():
            lines.append(" ".join(kept))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


#: A photo this large (share of the page) gets a close look too: a test
#: piece's marking ("5/120", read as "51420" at page resolution) and where its
#: crack runs are a few pixels on the page. A thumbnail-sized photo is decoration.
PHOTO_MIN_AREA = 0.04


def wants_close_look(img: dict, photo_min_area: float = PHOTO_MIN_AREA) -> bool:
    """Charts, diagrams and drawings (`DETAIL_KINDS`), and photos of at least
    `PHOTO_MIN_AREA` of the page — never a signature. A picture the model gave
    no kind is judged by its size like a photo: the page pass leaves `kind` out
    now and then (VS 2026/226's test piece, marking "5/120", once a photo, once
    nothing)."""
    box = img.get("bbox")
    if not box or len(box) != 4 or is_signature(img):
        return False
    if img.get("kind") in DETAIL_KINDS:
        return True
    try:
        return img.get("kind") in ("photo", None, "") and float(box[2]) * float(box[3]) >= photo_min_area
    except (TypeError, ValueError):
        return False


def plain(text: str) -> str:
    """A close look without Markdown: the prompt asks for plain text, and a
    model writes **bold** headings anyway — shown as asterisks in the document
    dialog."""
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text or "")
    text = re.sub(r"(?m)^[ \t]*#{1,6}[ \t]+", "", text)
    return text.replace("**", "")


async def refine_details(
    vision, pdf_bytes: bytes, pages: list[dict], language: str, summary: str = "",
    *, glossary_terms: list | None = None, doc_id: int | None = None,
    want=None,
) -> int:
    """Describe the charts, diagrams, drawings and large photos of `pages` again from a
    high-resolution crop (in place). Returns how many got a new description;
    the first one is kept as ``page_description``. Never raises.

    A picture that keeps its first description says why in the log
    (`[picture-detail]`): a failed call, or an answer too short, too long or
    in another script.

    ``want`` picks the pictures (default `wants_close_look`); ingestion passes
    the active profile's choice (`ingest_profiles.wants_close_look`)."""
    import asyncio

    want = want or wants_close_look

    about = masked_summary(summary)
    done = 0
    for p in pages:
        for n, img in enumerate(p.get("images") or []):
            if not isinstance(img, dict) or not want(img):
                continue
            where = f"doc {doc_id} p{p.get('page_number')} [{n}]"
            page_text = p.get("page_text") or ""
            terms = ""
            if glossary_terms:
                try:
                    from services import glossary

                    terms = glossary.lines_for(page_text, glossary_terms)
                except Exception:  # noqa: BLE001 — reading help only
                    terms = ""
            try:
                jpeg = await asyncio.to_thread(_render, pdf_bytes, p.get("page_number"), crop_box(img))
                if not jpeg:
                    log.info("[picture-detail] %s: no crop rendered, first description kept", where)
                    continue
                text = await vision.describe_detail(
                    jpeg, img["kind"], img.get("description", ""), page_text, language,
                    about=about, **({"glossary": terms} if terms else {}),
                )
            except Exception:  # noqa: BLE001 — the first description stays
                log.warning("[picture-detail] %s: close look failed", where, exc_info=True)
                continue
            text = drop_page_echo(plain((text or "").strip()), page_text)
            if not DETAIL_MIN_CHARS <= len(text) <= DETAIL_MAX_CHARS or drifted(text):
                why = ("too short" if len(text) < DETAIL_MIN_CHARS else "too long" if len(text) > DETAIL_MAX_CHARS
                       else "another script")
                log.info("[picture-detail] %s: answer %s (%d chars), first description kept", where, why, len(text))
                continue
            img["page_description"] = img.get("description", "")
            img["description"] = text
            done += 1
    return done
