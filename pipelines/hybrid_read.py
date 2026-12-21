"""The hybrid reading of a PDF, page by page (docs/hybrid-ingestion-plan.md).

    page
     ├─ pre-check (pypdfium2, ms): digital | scan | empty
     ├─ digital → Docling on the text layer
     │     ├─ text without a Unicode mapping (glyph codes), parse/layout score
     │     │  low, or Docling kept too little of the layer → vision
     │     └─ layer lines Docling dropped → put back from the layer
     ├─ scan → Docling with full-page OCR, scan score measured
     │     ├─ scan score or OCR confidence low, little text → vision
     │     ├─ number check (vision re-reads the numbers, thinking off)
     │     └─ the check changed a large share of the rows (handwriting) → vision
     └─ pictures by Docling's class: charts, drawings, photos, stamps → a vision
        look at the crop; logos, icons, signatures, codes, small ones → none

`read` returns one `HybridPage` per page; the ones routed to vision are read by
the ingest pipeline's page pass, as with the "Vision only" profile. Every
threshold is a setting of the ingestion profile.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import unicodedata
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

#: Version of this reading path. A sidecar read by an older one is outdated
#: (`sidecar_service.is_outdated`) — on its Docling pages only.
#: 2: a form's labels and values on one line (`docling_reader.join_field_rows`).
#: 3: OCR paragraphs that lost words read again (`services/line_check.py`),
#:    tables read as blocks send the page to vision (`collapsed_tables`).
#: 4: a chart's tick labels and marker glyphs dropped
#:    (`docling_reader.prune_chart_labels`); a page whose text has no Unicode
#:    mapping goes to vision (`text_layer.unmapped_share`). Scoped:
#:    `sidecar_service._hybrid_outdated`.
HYBRID_VERSION = "4"

SCAN_COVERAGE = 0.85   # as page_images.SCAN_COVERAGE
MIN_LETTERS = 40
#: In the app, a Docling read holds the pdfium lock (pdfium is not thread-safe
#: and Docling renders with it); runs are cut to this many pages so a page
#: viewer waits seconds, not minutes.
LOCAL_RUN_MAX = 4

#: Pages per docling-serve request. docling-serve tells nothing until a request
#: is done, so a whole document in one request showed no progress for minutes;
#: five pages are a few seconds each and cost one more upload of the PDF.
REMOTE_RUN_MAX = 5


@dataclass
class PageCheck:
    kind: str    # digital | scan | empty
    why: str
    letters: int = 0
    layer: str = ""
    #: share of the characters without a Unicode mapping (`text_layer.unmapped_share`)
    unmapped: float = 0.0


@dataclass
class HybridPage:
    page_number: int
    precheck: str
    route: str = ""          # docling | docling_ocr | vision | empty
    why: str = ""
    page_text: str = ""
    tables: list = field(default_factory=list)
    pictures: list = field(default_factory=list)   # Docling's, before descriptions
    scores: dict = field(default_factory=dict)
    scan_quality: dict | None = None
    number_check: dict | None = None
    line_check: dict | None = None
    lines_restored: int = 0

    def record(self) -> dict:
        """What the sidecar keeps about how this page was read."""
        out = {"extractor": self.route, "route_reason": self.why}
        if self.scores:
            out["docling_scores"] = self.scores
        if self.scan_quality:
            out["scan_quality"] = self.scan_quality
        if self.number_check:
            out["number_check"] = self.number_check
        if self.line_check:
            out["line_check"] = self.line_check
        if self.lines_restored:
            out["lines_restored"] = self.lines_restored
        return out


# ── pre-check ─────────────────────────────────────────────────────────────────


def _letters_and_junk(text: str) -> tuple[int, int]:
    letters = sum(c.isalpha() for c in text)
    junk = sum(c == "\ufffd" or unicodedata.category(c) in ("Co", "Cn") for c in text)
    return letters, junk


def precheck(pdf_bytes: bytes) -> tuple[list[PageCheck], list[tuple[float, float]]]:
    """Per page: digital / scan / empty, from pdfium in milliseconds. Also the
    page sizes in points."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    from services.doc_image_service import pdfium_lock
    from services.text_layer import unmapped_share

    checks, sizes = [], []
    with pdfium_lock:
        pdf = pdfium.PdfDocument(pdf_bytes)
        try:
            for i in range(len(pdf)):
                page = pdf[i]
                w, h = page.get_size()
                sizes.append((w, h))
                biggest = 0.0
                for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=3):
                    try:
                        l, b, r, t = obj.get_bounds()
                    except Exception:  # noqa: BLE001
                        continue
                    biggest = max(biggest, (r - l) * (t - b) / (w * h) if w and h else 1.0)
                modes = [raw.FPDFTextObj_GetTextRenderMode(o.raw)
                         for o in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT], max_depth=3)]
                invisible = bool(modes) and all(m == raw.FPDF_TEXTRENDERMODE_INVISIBLE for m in modes)
                # pdfium marks a soft hyphen as U+FFFE (or U+0002): the word is whole
                textpage = page.get_textpage()
                text = re.sub(r"[\ufffe\u0002\xad]\s*", "", textpage.get_text_range())
                letters, junk = _letters_and_junk(text)
                if biggest >= SCAN_COVERAGE:
                    checks.append(PageCheck("scan", f"image covers {biggest:.0%} of the page"))
                elif invisible:
                    checks.append(PageCheck("scan", "only invisible text (an OCR layer)"))
                elif letters >= MIN_LETTERS and junk <= letters * 0.05:
                    checks.append(PageCheck("digital", f"{letters} letters", letters, text,
                                            round(unmapped_share(textpage), 3)))
                elif letters >= MIN_LETTERS:
                    checks.append(PageCheck("scan", f"broken text encoding ({junk} junk characters)"))
                elif biggest > 0.2:
                    checks.append(PageCheck("scan", f"{letters} letters, image covers {biggest:.0%}"))
                else:
                    checks.append(PageCheck("empty", f"{letters} letters", letters, text))
        finally:
            pdf.close()
    return checks, sizes


def runs(checks: list[PageCheck], max_len: int) -> list[tuple[bool, int, int]]:
    """(scan, first, last) runs of consecutive pages of one reading kind
    (1-based). Empty pages ride with the digital kind."""
    out: list[tuple[bool, int, int]] = []
    for i, c in enumerate(checks, 1):
        scan = c.kind == "scan"
        if out and out[-1][0] == scan and out[-1][2] == i - 1 and i - out[-1][1] < max_len:
            out[-1] = (scan, out[-1][1], i)
        else:
            out.append((scan, i, i))
    return out


# ── comparing with the text layer ─────────────────────────────────────────────

_TOK = re.compile(r"\d[\d.,/-]*\d|\d|[^\W\d_]{3,}", re.UNICODE)


def _tokens(text: str) -> set[str]:
    text = re.sub(r"[*_#|`>]+", " ", text)
    return {re.sub(r"[.,/-]", "", t.lower()) for t in _TOK.findall(text)}


def restore_lost_lines(md: str, layer: str, max_lines: int = 60,
                       dropped: list[str] | None = None) -> tuple[str, int]:
    """Lines of the PDF's own text whose words Docling's page lacks (text inside
    a region it took for a picture), appended to the page. The layer's
    spelling, its order. `dropped`: text taken out on purpose (a chart's
    ticks, `docling_reader.prune_chart_labels`), never brought back."""
    have = _tokens(md) | _tokens("\n".join(dropped or []))
    lost = []
    for ln in layer.splitlines():
        ln = ln.strip()
        t = _tokens(ln)
        if t and not t <= have:
            lost.append(ln)
            have |= t
    if not lost or len(lost) > max_lines:
        return md, 0
    return (md + "\n\n" + "\n".join(lost)).strip(), len(lost)


# ── routing ───────────────────────────────────────────────────────────────────


def route_digital(p: HybridPage, check: PageCheck, profile) -> None:
    sc = p.scores
    chars = len(re.sub(r"\s+", "", p.page_text))
    from services.text_layer import UNMAPPED_MAX

    if check.unmapped > UNMAPPED_MAX:
        # Docling's text is the font's glyph codes too; its scores say 1.0.
        p.route, p.why = "vision", f"{check.unmapped:.0%} of the text has no Unicode mapping"
    elif check.letters and chars < check.letters * profile.min_cover:
        p.route, p.why = "vision", f"Docling kept {chars} of ~{check.letters} characters"
    elif sc.get("parse") is not None and sc["parse"] < profile.min_parse:
        p.route, p.why = "vision", f"parse score {sc['parse']} < {profile.min_parse}"
    elif sc.get("layout") is not None and sc["layout"] < profile.min_layout:
        p.route, p.why = "vision", f"layout score {sc['layout']} < {profile.min_layout}"
    else:
        p.route, p.why = "docling", f"parse {sc.get('parse')}, layout {sc.get('layout')}"


def route_scan(p: HybridPage, profile) -> None:
    sc, q = p.scores, p.scan_quality or {}
    ocr = sc.get("ocr")
    chars = len(re.sub(r"\s+", "", p.page_text))
    if ocr is None:
        p.route, p.why = "vision", "OCR read nothing"
    elif q.get("score") is not None and q["score"] < profile.min_scan_score:
        p.route, p.why = "vision", f"scan score {q['score']} < {profile.min_scan_score}"
    elif "sharpness" in (q.get("issues") or []):
        p.route, p.why = "vision", "blurred scan"
    elif ocr < profile.min_ocr:
        p.route, p.why = "vision", f"OCR confidence {ocr} < {profile.min_ocr}"
    elif chars < MIN_LETTERS:
        p.route, p.why = "vision", f"OCR found only {chars} characters"
    elif sc.get("layout") is not None and sc["layout"] < profile.min_layout:
        p.route, p.why = "vision", f"layout score {sc['layout']} < {profile.min_layout}"
    else:
        p.route, p.why = "docling_ocr", f"OCR confidence {ocr}, scan score {q.get('score')}"


# ── the whole document ────────────────────────────────────────────────────────


#: Docling runs a `DoclingAhead` keeps converted and not yet taken, at most
#: (a 2 000-page book read ahead whole would sit in memory).
AHEAD_MAX_RUNS = 20


class DoclingAhead:
    """Docling's runs of one document, converted in the background in the
    order `read` takes them — while the model works on the pages before, or on
    the document before (`pipelines.ingest_job`, admin setting
    "Docling reads ahead"). Only for docling-serve (`DOCLING_URL`): the app's
    own Docling shares this server's CPU with the embedding and holds
    `pdfium_lock`.

    ``after``: another `DoclingAhead` whose conversions go first, so
    docling-serve converts one document at a time. ``fetch``: a coroutine
    function returning the PDF, when the bytes are not at hand yet."""

    def __init__(self, pdf_bytes: bytes | None = None, *, lang: str = "", fetch=None,
                 after: DoclingAhead | None = None):
        self._pdf = pdf_bytes
        self._fetch = fetch
        self._lang = lang
        self._after = after
        self._futures: dict[tuple[int, int], asyncio.Future] = {}
        self._room = asyncio.Semaphore(AHEAD_MAX_RUNS)
        self._failed: BaseException | None = None
        self._bytes_ready: asyncio.Future = asyncio.get_running_loop().create_future()
        #: A conversion is running now (the reading run's activity chart).
        self.converting = False
        #: [start, end] of each conversion (wall clock; end None while it
        #: runs): the run view draws them in the document's row.
        self.spans: list[list] = []
        self.task = asyncio.create_task(self._run())

    def _future(self, key: tuple[int, int]) -> asyncio.Future:
        if key not in self._futures:
            self._futures[key] = asyncio.get_running_loop().create_future()
        return self._futures[key]

    async def _run(self) -> None:
        from services import docling_reader

        try:
            if self._pdf is None:
                self._pdf = await self._fetch()
            if not self._bytes_ready.done():
                self._bytes_ready.set_result(self._pdf)
            if self._after is not None:
                await asyncio.wait({self._after.task})
            checks, _sizes = await asyncio.to_thread(precheck, self._pdf)
            for scan, first, last in runs(checks, REMOTE_RUN_MAX):
                await self._room.acquire()
                fut = self._future((first, last))
                self.converting = True
                span = [time.time(), None]
                self.spans.append(span)
                try:
                    run = await docling_reader.convert(self._pdf, first, last, scan=scan, lang=self._lang)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 — `read` routes these pages to vision
                    if not fut.done():
                        fut.set_exception(exc)
                    continue
                finally:
                    self.converting = False
                    span[1] = time.time()
                if not fut.done():
                    fut.set_result(run)
            # A run `read` asks for that was not among these (never expected).
            self._fail(LookupError("not read ahead"))
        except asyncio.CancelledError:
            self._fail(asyncio.CancelledError())
            raise
        except Exception as exc:  # noqa: BLE001 — `read` converts what is missing itself
            log.warning("[hybrid] reading ahead failed: %s", exc)
            self._fail(exc)

    def _fail(self, exc: BaseException) -> None:
        """No more conversions: what is done stays to be taken, the rest is
        `read`'s to convert."""
        self._failed = exc
        if not self._bytes_ready.done():
            self._bytes_ready.set_exception(exc if isinstance(exc, Exception) else RuntimeError("cancelled"))
            self._bytes_ready.exception()  # retrieved: no "never retrieved" warning
        for fut in self._futures.values():
            if not fut.done():
                fut.cancel()

    async def pdf_bytes(self) -> bytes:
        return await asyncio.shield(self._bytes_ready)

    async def run(self, first: int, last: int):
        """The conversion of pages `first`..`last`; raises as `convert` would.
        Raises `LookupError` when reading ahead stopped before it — the caller
        converts the pages itself."""
        if self._failed is not None and (first, last) not in self._futures:
            raise LookupError("reading ahead stopped")
        fut = self._future((first, last))
        try:
            return await asyncio.shield(fut)
        except asyncio.CancelledError:
            if fut.cancelled():
                raise LookupError("reading ahead stopped") from None
            raise
        finally:
            if fut.done():
                self._futures.pop((first, last), None)
                self._room.release()

    def cancel(self) -> None:
        # Also here: a task cancelled before it ran never reaches its own
        # handler, and a waiting `run` would wait for good.
        self.task.cancel()
        self._fail(asyncio.CancelledError())


async def read(pdf_bytes: bytes, profile, vision, *, lang: str = "", log_fn=None,
               ahead: DoclingAhead | None = None) -> list[HybridPage]:
    """Read every page the hybrid way. A page Docling could not read (a
    failed request, an exception) is routed to vision — never lost.

    ``ahead``: the document's conversions, already running in the background
    (`DoclingAhead`); a run it does not have is converted here as before."""
    from services import docling_reader, line_check, number_check, scan_quality
    from services.doc_image_service import pdfium_lock

    def _log(msg: str) -> None:
        if log_fn:
            log_fn(msg)

    checks, sizes = await asyncio.to_thread(precheck, pdf_bytes)
    pages = [HybridPage(i, c.kind) for i, c in enumerate(checks, 1)]

    # Scan quality from the page itself, before Docling: no model.
    def _measure() -> dict[int, dict]:
        import pypdfium2 as pdfium

        out = {}
        with pdfium_lock:
            pdf = pdfium.PdfDocument(pdf_bytes)
            try:
                for i, c in enumerate(checks):
                    if c.kind == "scan":
                        try:
                            out[i + 1] = scan_quality.measure(pdf, i)
                        except Exception:  # noqa: BLE001
                            log.warning("[hybrid] scan quality of page %s failed", i + 1, exc_info=True)
            finally:
                pdf.close()
        return out

    raw_quality = await asyncio.to_thread(_measure)

    from services import ingest_progress

    remote = bool(docling_reader.endpoint())
    n_pages = len(pages)
    n_check = sum(1 for c in checks if c.kind == "scan") if profile.number_check else 0
    checked = 0
    for scan, first, last in runs(checks, REMOTE_RUN_MAX if remote else LOCAL_RUN_MAX):
        _log(f"    Docling, pages {first}–{last} ({'OCR' if scan else 'text layer'})…")
        ingest_progress.report("docling", "docling", first - 1, n_pages, first=first, last=last,
                               ocr=bool(scan))
        try:
            run = None
            if ahead is not None and remote:
                try:
                    run = await ahead.run(first, last)
                except LookupError:
                    run = None
            if run is not None:
                pass
            elif remote:
                run = await docling_reader.convert(pdf_bytes, first, last, scan=scan, lang=lang)
            else:
                # pdfium is not thread-safe; Docling renders with it.
                async with _AsyncLock(pdfium_lock):
                    run = await docling_reader.convert(pdf_bytes, first, last, scan=scan, lang=lang)
        except Exception as exc:  # noqa: BLE001
            log.warning("[hybrid] Docling failed on pages %s-%s: %s", first, last, exc)
            for n in range(first, last + 1):
                pages[n - 1].route, pages[n - 1].why = "vision", f"Docling failed ({type(exc).__name__})"
            continue
        for n in range(first, last + 1):
            p, c = pages[n - 1], checks[n - 1]
            p.scores = run.scores.get(n, {})
            try:
                dropped = docling_reader.prune_chart_labels(run.doc, n)
                p.page_text = docling_reader.page_markdown(run.doc, n)
            except Exception:  # noqa: BLE001
                p.route, p.why = "vision", "Docling export failed"
                continue
            if c.kind == "empty":
                if len(p.page_text) < 20:
                    p.route, p.why = "empty", "blank page"
                    continue
                route_digital(p, c, profile)
            elif c.kind == "digital":
                p.page_text, p.lines_restored = restore_lost_lines(p.page_text, c.layer,
                                                                   dropped=dropped)
                route_digital(p, c, profile)
            else:
                m = raw_quality.get(n)
                if m:
                    total, parts, issues = scan_quality.score(m, p.scores.get("ocr"))
                    p.scan_quality = {"score": total, "parts": parts, "issues": issues,
                                      "dpi": m.get("dpi")}
                route_scan(p, profile)
                if p.route == "docling_ocr":
                    # Two ways OCR's page can fail without its confidence
                    # showing it (#731): tables read as blocks, and paragraphs
                    # that lost words. Too much of either: vision reads it.
                    n_tab = docling_reader.collapsed_tables(run.doc, n)
                    n_gar = line_check.count(run.doc, n)
                    if n_tab:
                        p.route, p.why = "vision", f"{n_tab} table(s) not read as rows"
                    elif n_gar > line_check.MAX_ITEMS:
                        p.route, p.why = "vision", f"OCR lost words in {n_gar} paragraphs"
                    if p.route == "vision":
                        continue
                if p.route == "docling_ocr" and profile.number_check:
                    ingest_progress.report("llm", "number_check", checked, max(n_check, checked + 1), page=n)
                    checked += 1
                    res = await number_check.check_page(vision, run.doc, pdf_bytes, n)
                    p.number_check = {
                        "items": res.items, "changed": res.changed, "calls": res.calls,
                        # What differed, for tracing: taken over / OCR's kept.
                        "taken": [[a[:160], b[:160]] for a, b in res.taken[:20]],
                        "kept": [[a[:160], b[:160]] for a, b in res.kept[:20]],
                    }
                    if res.taken:
                        log.info("[number-check] page %s: %s", n,
                                 ", ".join(f"{a!r} → {b!r}" for a, b in res.taken[:12]))
                    if number_check.needs_full_vision(res, profile.check_min_items, profile.check_max_rate):
                        p.route = "vision"
                        p.why = (f"number check changed {res.changed} of {res.items} rows "
                                 "(handwriting?)")
                        continue
                    p.page_text = docling_reader.page_markdown(run.doc, n)
                if p.route == "docling_ocr" and line_check.count(run.doc, n):
                    ingest_progress.report("llm", "line_check", page=n)
                    lres = await line_check.check_page(vision, run.doc, pdf_bytes, n)
                    p.line_check = {
                        "items": lres.items, "replaced": lres.replaced, "calls": lres.calls,
                        "examples": [[a[:200], b[:200]] for a, b in lres.examples[:10]],
                    }
                    if lres.replaced:
                        p.page_text = docling_reader.page_markdown(run.doc, n)
            if p.route in ("docling", "docling_ocr"):
                w, h = sizes[n - 1]
                p.tables = docling_reader.page_tables(run.doc, n)
                p.pictures = docling_reader.page_pictures(run.doc, n, w, h, profile.figure_min_pct / 100)
    for p in pages:
        if not p.route:
            p.route, p.why = "vision", "not read by Docling"
    counts: dict[str, int] = {}
    for p in pages:
        counts[p.route] = counts.get(p.route, 0) + 1
    _log("    routes: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    return pages


class _AsyncLock:
    """A threading.Lock taken in a worker thread, so the event loop never blocks
    on it."""

    def __init__(self, lock):
        self._lock = lock

    async def __aenter__(self):
        await asyncio.to_thread(self._lock.acquire)

    async def __aexit__(self, *exc):
        self._lock.release()


# ── pictures ──────────────────────────────────────────────────────────────────


async def describe_pictures(vision, pdf_bytes: bytes, page: HybridPage, language: str,
                            glossary_terms: list | None, profile, doc_id: int) -> list[dict]:
    """The sidecar's picture entries of a Docling page: each picture Docling
    found and classified gets a vision look at its high-resolution crop (when
    the profile says so), else its caption. Never raises."""
    from services import picture_context as pc
    from services.page_images import crop_box

    out = []
    for n, pic in enumerate(page.pictures):
        entry = {"bbox": pic["bbox"], "description": "", "belongs_to": "", "source": "docling",
                 "kind": pic["kind"], "docling_class": pic.get("docling_class", "")}
        if profile.figure_vision:
            terms = ""
            if glossary_terms:
                try:
                    from services import glossary

                    terms = glossary.lines_for(page.page_text, glossary_terms)
                except Exception:  # noqa: BLE001
                    terms = ""
            try:
                jpeg = await asyncio.to_thread(pc._render, pdf_bytes, page.page_number, crop_box(entry))
                if jpeg:
                    first = pic.get("caption") or "(not described yet — describe it from scratch)"
                    text = await vision.describe_detail(
                        jpeg, pic["kind"], first, page.page_text, language,
                        **({"glossary": terms} if terms else {}))
                    text = pc.drop_page_echo(pc.plain((text or "").strip()), page.page_text)
                    if pc.DETAIL_MIN_CHARS <= len(text) <= pc.DETAIL_MAX_CHARS and not pc.drifted(text):
                        entry["description"] = text
                        entry["close_look"] = True
            except Exception:  # noqa: BLE001
                log.warning("[hybrid] doc %s p%s [%s]: picture description failed",
                            doc_id, page.page_number, n, exc_info=True)
        if not entry["description"] and pic.get("caption"):
            entry["description"] = pic["caption"]
        if entry["description"]:
            out.append(entry)
    return out
