"""Docling: a PDF's pages as a structured document (docs/hybrid-ingestion-plan.md).

Two ways to run it, one result: a docling-serve endpoint (e.g. a GPU host
behind the wake-on-request proxy) or Docling inside the app on this server's
CPU; the admin picks (`services/service_setup.py`), or switches it off: then
every page goes to the vision model. Either way gives a `DoclingDocument` (text items, tables,
pictures with boxes and classes) and Docling's per-page confidence.

Pages are read in runs of consecutive pages of one kind: a born-digital run
reads the PDF's own text (OCR only for bitmaps on the page), a scan run gets
full-page OCR. Page numbers stay the PDF's (1-based) in both ways.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import threading
import time
from dataclasses import dataclass, field

from services import local_install, service_setup

log = logging.getLogger(__name__)

#: docling-core's export of one page: body plus page header and footer — a
#: letter's footer holds its IBAN, register and tax numbers, which the default
#: (body only) leaves out.
_LAYERS = None


def _layers():
    global _LAYERS
    if _LAYERS is None:
        from docling_core.types.doc import ContentLayer

        _LAYERS = {ContentLayer.BODY, ContentLayer.FURNITURE}
    return _LAYERS


@dataclass
class Run:
    """One Docling read of consecutive pages."""

    doc: object  # docling_core DoclingDocument
    #: page number → {"parse", "layout", "table", "ocr"} (None where Docling has none)
    scores: dict[int, dict] = field(default_factory=dict)
    seconds: float = 0.0


def use() -> str:
    """"local", "remote" or "off"."""
    return service_setup.get(service_setup.DOCLING)["use"]


def endpoint() -> str:
    """The docling-serve in use, "" when Docling runs here or not at all."""
    setup = service_setup.get(service_setup.DOCLING)
    return setup["url"] if setup["use"] == "remote" else ""


def where(_) -> str:
    """Where Docling runs, for the pages that say so (`_` = the translator)."""
    return {"off": _("switched off"), "local": _("on this server")}.get(use()) or endpoint()


#: The last conversion that failed, until one works: {"at": time, "text"}. The
#: pages then went to the vision model, which nobody would notice otherwise.
last_failure: dict | None = None


def _note(exc: Exception | None) -> None:
    global last_failure
    last_failure = {"at": time.time(), "text": explain(exc)} if exc else None


def explain(exc: Exception) -> str:
    """Why a conversion failed, short. A refusal says so, not only its number."""
    import httpx

    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return f"HTTP {code}" + (" (the API key was refused)" if code in (401, 403) else "")
    return f"{type(exc).__name__}: {exc}"[:200].rstrip(": ")


def _f(x) -> float | None:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if x != x else round(x, 3)


def _scores(pages: dict) -> dict[int, dict]:
    out = {}
    for k, c in (pages or {}).items():
        get = c.get if isinstance(c, dict) else (lambda n, c=c: getattr(c, n, None))
        out[int(k)] = {
            "parse": _f(get("parse_score")), "layout": _f(get("layout_score")),
            "table": _f(get("table_score")), "ocr": _f(get("ocr_score")),
        }
    return out


# ── docling-serve ─────────────────────────────────────────────────────────────


async def _remote(pdf: bytes, first: int, last: int, scan: bool, lang: str) -> Run:
    import httpx

    from docling_core.types.doc import DoclingDocument
    from services import model_host

    # A dict (lists for repeated fields): httpx 0.29 reads a list of pairs as
    # raw content and refuses it on an async client.
    data: dict[str, str | list[str]] = {
        "to_formats": "json", "do_ocr": "true", "force_ocr": "true" if scan else "false",
        "ocr_engine": "rapidocr", "page_range": [str(first), str(last)],
        "do_table_structure": "true", "do_picture_classification": "true",
        "image_export_mode": "placeholder", "include_images": "false",
        "abort_on_error": "false",
    }
    if lang:
        data["ocr_lang"] = lang
    headers = dict(model_host.headers())
    if key := service_setup.key_of(service_setup.DOCLING):
        headers["X-Api-Key"] = key
    # A held request waits for the host to boot; then ~2 s a page on a desktop CPU.
    timeout = httpx.Timeout(connect=10, write=120, pool=10,
                            read=model_host.READ_TIMEOUT_S + 30 * (last - first + 1))
    async with httpx.AsyncClient(timeout=timeout) as client:
        r = await client.post(f"{endpoint()}/v1/convert/file", data=data, headers=headers,
                              files={"files": ("document.pdf", pdf, "application/pdf")})
        r.raise_for_status()
        body = r.json()
    if body.get("status") not in ("success", "partial_success"):
        raise RuntimeError(f"docling-serve: {body.get('status')} {body.get('errors')}")
    doc = DoclingDocument.model_validate(body["document"]["json_content"])
    return Run(doc, _scores((body.get("confidence") or {}).get("pages")),
               float(body.get("processing_time") or 0))


# ── in the app ────────────────────────────────────────────────────────────────

_CONVERTERS: dict[tuple[bool, str], object] = {}
_LOCK = threading.Lock()


def _build(scan: bool, lang: str):
    from docling.datamodel.accelerator_options import AcceleratorOptions
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    o = PdfPipelineOptions()
    # The server has no GPU; on a machine that has one, the chat model
    # owns it.
    o.accelerator_options = AcceleratorOptions(device="cpu")
    o.do_ocr = True
    o.ocr_options = RapidOcrOptions(**({"lang": [lang]} if lang else {}),
                                    force_full_page_ocr=scan)
    o.do_table_structure = True
    o.do_picture_classification = True
    return DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=o)})


def _converter(scan: bool, lang: str):
    key = (scan, lang)
    with _LOCK:
        if key not in _CONVERTERS:
            _CONVERTERS[key] = _build(scan, lang)
        return _CONVERTERS[key]


#: One of the models Docling loads; the rest arrives in the same step.
_LAYOUT_MODEL = "docling-project/docling-layout-heron"


def install() -> None:
    """Download Docling's models in the background (about 0.5 GB), unless they
    are here. Loads the pipeline once to do it and drops it again."""
    if local_install.snapshot(_LAYOUT_MODEL, "*.safetensors"):
        return

    def _download() -> None:
        from docling.datamodel.base_models import InputFormat

        _build(True, "").initialize_pipeline(InputFormat.PDF)

    local_install.start("docling", _download)


def status() -> dict:
    """Docling's models on this server: {"state": "ready" | "running" |
    "failed" | "missing", "error"}."""
    job = local_install.status("docling")
    if job["state"] in ("running", "failed"):
        return job
    here = job["state"] == "done" or local_install.snapshot(_LAYOUT_MODEL, "*.safetensors")
    return {"state": "ready" if here else "missing", "error": ""}


async def check(url: str, key: str) -> str:
    """The admin's test of a docling-serve: "ok", "asleep" (a wake-on-request
    proxy that took the key; nothing was woken), "key", "other" (something else
    answers there) or "unreachable"."""
    import httpx

    headers = {"X-No-Wake": "1", **({"X-Api-Key": key} if key else {})}
    try:
        async with httpx.AsyncClient(timeout=10, headers=headers) as client:
            # A task nobody has: needs the key like a conversion, costs nothing.
            r = await client.get(f"{url}/v1/status/poll/paperless-brain-test")
            if r.status_code in (401, 403):
                return "key"
            if r.status_code == 503:
                try:
                    return "asleep" if "host" in r.json() else "other"
                except (ValueError, TypeError):
                    return "other"
            health = await client.get(f"{url}/health")
            return "ok" if health.status_code == 200 and r.status_code == 404 else "other"
    except (httpx.HTTPError, httpx.InvalidURL, OSError):
        return "unreachable"


def _local_sync(pdf: bytes, first: int, last: int, scan: bool, lang: str) -> Run:
    from docling.datamodel.base_models import DocumentStream

    t = time.perf_counter()
    res = _converter(scan, lang).convert(
        DocumentStream(name="document.pdf", stream=io.BytesIO(pdf)),
        page_range=(first, last), raises_on_error=False)
    if res.document is None:
        raise RuntimeError(f"docling: {res.status}")
    conf = getattr(res, "confidence", None)
    return Run(res.document, _scores(getattr(conf, "pages", None) or {}), time.perf_counter() - t)


_LOCAL_SEM = asyncio.Semaphore(1)


async def convert(pdf: bytes, first: int, last: int, *, scan: bool, lang: str = "",
                  local: bool = False) -> Run:
    """Pages `first`..`last` (1-based, inclusive). Raises on failure — the
    caller sends the pages to the vision pass instead. `local`: in the app
    even with a docling-serve configured (the inbox: two pages wake no host)."""
    if use() == "off":
        raise RuntimeError("Docling is switched off")
    try:
        if endpoint() and not local:
            run = await _remote(pdf, first, last, scan, lang)
        else:
            async with _LOCAL_SEM:  # one conversion at a time: it takes every core
                run = await asyncio.to_thread(_local_sync, pdf, first, last, scan, lang)
    except Exception as exc:
        if not local:
            _note(exc)
        raise
    if not local:
        _note(None)
    return run


def ocr_lang(code: str) -> str:
    """The archive language as RapidOCR's recognition language (a BCP-47 tag;
    Docling resolves it to a PP-OCR model). "" = Docling's default."""
    return (code or "").split("-")[0].lower()


# ── reading the result ────────────────────────────────────────────────────────


#: Docling's groups of a form's "label: value" fields.
_FIELD_GROUPS = {"key_value_area", "form_area"}


def join_field_rows(doc, page_no: int) -> int:
    """A form's labels and values back on one line each ("Kennz.: KA-AB 123").

    Docling's layout model reads a block of fields as two columns — every
    label, then every value — so the pairs were lost in the text (Tesseract
    kept them). Inside a field group on `page_no`, the text items are sorted
    into rows by their vertical centre, each row joined left to right into its
    first item; the others leave the group, so no export shows them twice.
    Idempotent. Returns how many items were joined into another."""
    from docling_core.types.doc import TextItem

    joined = 0
    for group in getattr(doc, "groups", None) or []:
        label = getattr(group.label, "value", group.label)
        if label not in _FIELD_GROUPS or len(group.children) < 2:
            continue
        items, others = [], []
        for ref in group.children:
            it = ref.resolve(doc)
            prov = it.prov[0] if isinstance(it, TextItem) and it.prov else None
            if prov is None or prov.page_no != page_no:
                others.append(ref)
                continue
            bb = prov.bbox.to_bottom_left_origin(doc.pages[page_no].size.height) \
                if page_no in doc.pages else prov.bbox
            items.append((ref, it, (bb.t + bb.b) / 2, abs(bb.t - bb.b), bb.l))
        if len(items) < 2 or others:
            continue
        items.sort(key=lambda x: -x[2])
        rows: list[list] = []
        for x in items:
            row = rows[-1] if rows else None
            if row and abs(row[0][2] - x[2]) <= 0.5 * min(row[0][3], x[3]):
                row.append(x)
            else:
                rows.append([x])
        if all(len(r) == 1 for r in rows) and [r[0][0] for r in rows] == list(group.children):
            continue
        children = []
        for row in rows:
            row.sort(key=lambda x: x[4])
            head = row[0][1]
            if len(row) > 1:
                head.text = " ".join(x[1].text.strip() for x in row if x[1].text.strip())
                head.orig = head.text
                joined += len(row) - 1
            children.append(row[0][0])
        group.children = children
    return joined


#: One plain number, as an axis tick prints it ("250", "0.5", "-10", "100%").
_TICK_RE = re.compile(r"^[-+−]?\d+(?:[.,]\d+)?%?$")


def _tick_label(text: str) -> bool:
    """A chart's axis tick ("250", "0.5"), marker ("△") or a stray OCR glyph of
    a plotted symbol ("中", "□"): one plain number, no letter or digit at all,
    or at most two characters. A date or a value with its unit stays."""
    t = "".join(text.split())
    return (len(t) <= 2 or bool(_TICK_RE.match(t))
            or not any(c.isalnum() for c in t))


def prune_chart_labels(doc, page_no: int) -> list[str]:
    """Drop the tick labels and marker glyphs inside the page's charts.

    `page_markdown` keeps the text inside pictures — a chart's axis titles,
    legend and parameter block are worth having — but a chart's ticks came out
    as a column of bare numbers ("0 50 100 150 200 250 … 0 0.5 1 1.5 2") and
    its markers as OCR'd glyphs ("七 中 日"), noise in every chunk and number
    check. The chart's close look reads the values off the picture. Only
    pictures Docling classes as charts: a drawing's bare numbers are its
    dimensions. Returns the dropped texts (so the text layer does not bring
    them back, `hybrid_read.restore_lost_lines`). Idempotent."""
    from docling_core.types.doc import TextItem

    drop = []
    for pic in getattr(doc, "pictures", []) or []:
        if not pic.prov or pic.prov[0].page_no != page_no:
            continue
        meta = getattr(pic, "meta", None)
        if meta is None or not getattr(meta, "classification", None):
            continue
        cls = (meta.classification.get_main_prediction().class_name or "").lower()
        if _KIND.get(cls) != "chart":
            continue
        for ref in pic.children:
            it = ref.resolve(doc)
            if isinstance(it, TextItem) and not it.children and _tick_label(it.text or ""):
                drop.append(it)
    if not drop:
        return []
    texts = [it.text for it in drop]
    try:
        doc.delete_items(node_items=drop)
    except Exception:  # noqa: BLE001 — the labels stay, as before
        log.warning("[docling] dropping chart labels on page %s failed", page_no, exc_info=True)
        return []
    return texts


def page_markdown(doc, page_no: int) -> str:
    """One page as Markdown, header and footer included, text inside picture
    regions too (a chart's printed labels, a form drawn as a picture). A form's
    fields come label and value on one line (`join_field_rows`)."""
    import re

    try:
        join_field_rows(doc, page_no)
    except Exception:  # noqa: BLE001 — Docling's own order then
        log.warning("[docling] joining field rows on page %s failed", page_no, exc_info=True)
    md = doc.export_to_markdown(
        page_no=page_no, included_content_layers=_layers(), escape_underscores=False,
        escape_html=False, image_placeholder="", include_annotations=False,
        include_picture_classification=False, traverse_pictures=True,
    )
    return re.sub(r"\n{3,}", "\n\n", md).strip()


#: A number as a table cell holds it: "20.879,00", "1.148", "86.237", "5,5".
_CELL_NUM_RE = re.compile(r"^[-+]?\d[\d.,']*%?$")
_CELL_DATE_RE = re.compile(r"^\d{1,2}[./]\d{1,2}[./]\d{2,4}$")


def collapsed_tables(doc, page_no: int) -> int:
    """Tables on the page that Docling did not read as rows: a scanned form
    without ruling lines comes back with whole blocks in one cell — "Einkünfte
    aus nichtselbständiger Arbeit Bruttoarbeitslohn ab Werbungskosten … |
    61.234 1.230 1.450 480 138 57.123" (#731) — and no value keeps its label.
    A cell holding three numbers, or two cells holding two each, give it away;
    a real cell holds one value."""
    n = 0
    for tb in getattr(doc, "tables", []) or []:
        if not tb.prov or tb.prov[0].page_no != page_no:
            continue
        multi, heavy = 0, False
        for c in tb.data.table_cells:
            k = sum(1 for t in (c.text or "").split()
                    if _CELL_NUM_RE.match(t) and not _CELL_DATE_RE.match(t)
                    and sum(ch.isdigit() for ch in t) >= 2)
            if k >= 3:
                heavy = True
            if k >= 2:
                multi += 1
        if heavy or multi >= 2:
            n += 1
    return n


def page_tables(doc, page_no: int) -> list[dict]:
    """The page's tables in the sidecar's shape: caption + rows keyed by header."""
    out = []
    for tb in getattr(doc, "tables", []) or []:
        if not tb.prov or tb.prov[0].page_no != page_no:
            continue
        try:
            df = tb.export_to_dataframe(doc=doc)
        except Exception:  # noqa: BLE001
            continue
        cols = [str(c).strip() or f"Column {i + 1}" for i, c in enumerate(df.columns)]
        seen: dict[str, int] = {}
        for i, c in enumerate(cols):  # duplicate headers would merge two cells
            if c in seen:
                seen[c] += 1
                cols[i] = f"{c} ({seen[c]})"
            else:
                seen[c] = 1
        rows = []
        for rec in df.itertuples(index=False):
            row = {c: ("" if v is None else str(v).strip()) for c, v in zip(cols, rec)}
            if any(row.values()):
                rows.append(row)
        if rows:
            try:
                caption = tb.caption_text(doc) or ""
            except Exception:  # noqa: BLE001
                caption = ""
            out.append({"caption": caption, "rows": rows})
    return out


#: Docling's picture classes → the sidecar's picture kinds. None = not a picture
#: in PaperlessBrain's sense (logos, icons, signatures, codes: on every letter).
_KIND = {
    "photograph": "photo", "natural_image": "photo", "screenshot": "photo",
    "bar_chart": "chart", "line_chart": "chart", "pie_chart": "chart", "scatter_chart": "chart",
    "stacked_bar_chart": "chart", "chart": "chart", "heatmap": "chart", "box_plot": "chart",
    "area_chart": "chart", "radar_chart": "chart",
    "flow_chart": "diagram", "diagram": "diagram", "chemistry_structure": "diagram",
    "chemistry_molecular_structure": "diagram", "map": "diagram",
    "engineering_drawing": "drawing", "stamp": "stamp", "table": "other",
    "logo": None, "icon": None, "signature": None, "qr_code": None, "bar_code": None,
    "barcode": None, "page_thumbnail": None, "picture_group": None,
}


def page_pictures(doc, page_no: int, page_w: float, page_h: float, min_area: float) -> list[dict]:
    """Pictures on the page worth a description: kind, box (page fractions,
    top-left origin), class and its confidence, caption. Logos, icons,
    signatures, codes and anything below `min_area` of the page are left out."""
    out = []
    for pic in getattr(doc, "pictures", []) or []:
        if not pic.prov or pic.prov[0].page_no != page_no or not page_w or not page_h:
            continue
        bb = pic.prov[0].bbox.to_top_left_origin(page_height=page_h)
        box = [max(0.0, bb.l / page_w), max(0.0, bb.t / page_h),
               (bb.r - bb.l) / page_w, (bb.b - bb.t) / page_h]
        box = [round(min(1.0, v), 4) for v in box]
        if box[2] * box[3] < min_area:
            continue
        cls, conf = "", None
        meta = getattr(pic, "meta", None)
        if meta is not None and getattr(meta, "classification", None):
            mp = meta.classification.get_main_prediction()
            cls, conf = (mp.class_name or "").lower(), _f(mp.confidence)
        kind = _KIND.get(cls, "other")
        if kind is None:
            continue
        try:
            caption = pic.caption_text(doc) or ""
        except Exception:  # noqa: BLE001
            caption = ""
        out.append({"bbox": box, "kind": kind, "docling_class": cls,
                    "class_confidence": conf, "caption": caption.strip()})
    return out
