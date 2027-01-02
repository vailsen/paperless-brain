# pipelines/ingest.py
import asyncio
import io
import re
from typing import Callable

from PIL import Image

# Trivial references: lone § / $ followed by only a number (+ optional single letter).
_TRIVIAL_REF_RE = re.compile(r"^[§$]\s*\d+[a-zA-Z]?\s*$")


def _is_trivial_ref(ref: dict) -> bool:
    """A bare paragraph sign, or a value no other document can share — a
    measurement, a part of this document, a dated stamp
    (`cross_ref_index.is_noise`)."""
    from services.cross_ref_index import is_noise

    value = str(ref.get("value", "") or "").strip()
    return bool(_TRIVIAL_REF_RE.match(value)) or is_noise(value)


def _is_specific_value(val: str) -> bool:
    """True when value has at least one non-digit non-space char AND at least one digit.

    Specific values are deduplicated across 'type' labels.
    Pure numbers (e.g. year "2024") are NOT specific — same year can appear under
    different types and must not be collapsed.
    """
    return any(c.isdigit() for c in val) and any(
        not c.isdigit() and not c.isspace() for c in val
    )


from config.extraction_rules import PROMPT_VERSION
from models.extraction import ExtractedContent, JsonSidecar
from services.chroma import ChromaClient
from services import ingest_hints, table_text, text_layer
from pipelines.rechunk import build_chunks, page_texts, write_chunks
from services.chunking import context_line
from services.page_images import build_page_images, pdf_boxes_per_page
from services.paperless import PaperlessClient
from services.pdf_extractor import PDFExtractor
from services.sidecar_service import SidecarService
from services.thumbnail_service import ThumbnailService
from services.vision import VisionClient


def _hybrid_fields(hybrid) -> dict:
    """What a sidecar of the hybrid path records beyond the page entries."""
    from config.extraction_rules import DOCUMENT_PROMPT_VERSION
    from pipelines.hybrid_read import HYBRID_VERSION

    scores = [hp.scan_quality["score"] for hp in hybrid
              if hp.scan_quality and hp.scan_quality.get("score") is not None]
    return {
        "extractor": "hybrid",
        "hybrid_version": HYBRID_VERSION,
        "document_prompt_version": DOCUMENT_PROMPT_VERSION,
        # A document's scan score is its worst page's.
        "scan_score": min(scores) if scores else None,
    }


def png_to_jpeg(data: bytes) -> list[bytes]:
    img = Image.open(io.BytesIO(data))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG")
    return [buf.getvalue()]


async def ingest_document(
    doc_id: int,
    paperless: PaperlessClient,
    chroma: ChromaClient,
    vision: VisionClient,
    sidecar_service: SidecarService,
    thumbnail_service: ThumbnailService,
    log: Callable[[str], None] | None = None,
    hint: str | None = None,
    profile=None,
    defer_store: bool = False,
    docling_ahead=None,
):
    """pipeline for ingesting a paperless document by id into the vector database.

    ``log`` receives per-page progress. A long document is minutes of silence
    otherwise, which is indistinguishable from a hung sync.

    ``hint`` is the owner's reading hint for the vision model; ``None`` reads the
    stored one, so a sync re-ingest keeps a correction made by hand earlier.

    ``profile`` is an ingestion profile for this one read (the admin's
    re-ingest picks one); ``None`` = the active profile.

    ``defer_store``: return after the reading — Docling and the model, on the
    model host — with the storing step not yet run: a coroutine function
    (``result["store"]``) that embeds the chunks (on this server), writes them,
    and saves sidecar and thumbnail. The reading run (`pipelines.ingest_job`)
    hands it to its own embedding queue and reads the next document meanwhile.
    Nothing of the document is in the index or on disk before it runs.

    ``docling_ahead``: this document's Docling conversions, started in the
    background by the reading run (`hybrid_read.DoclingAhead`); it holds the
    PDF too. Used by a hybrid profile only.
    """

    def _log(msg: str) -> None:
        if log:
            log(msg)

    import time as _time

    _started = _time.monotonic()
    document = await paperless.get_document(doc_id)
    doc_bytes = None
    if docling_ahead is not None:
        try:
            doc_bytes = await docling_ahead.pdf_bytes()
        except Exception:  # noqa: BLE001 — fetched here instead
            docling_ahead = None
    if doc_bytes is None:
        doc_bytes = await paperless.download_document(doc_id)
    thumb_bytes = await thumbnail_service.get_thumbnail(doc_id)

    doc_type = document.document_type
    if hint is None:
        hint = ingest_hints.get_hint(doc_id)
    if hint:
        _log("    with the reading hint left for this document")

    # How thoroughly: the admin's active profile (services/ingest_profiles.py).
    from services import ingest_profiles

    if profile is None:
        profile = ingest_profiles.active()
    _log(f"    profile: {profile.name}")
    # The hybrid path (pipelines/hybrid_read.py): Docling reads what it can,
    # page by page; only the pages routed to "vision" go through the page pass
    # below. Docling failing altogether leaves every page to the page pass.
    hybrid = None
    from services import docling_reader

    hybrid_profile = getattr(profile, "mode", "vision") == "hybrid"
    if hybrid_profile and docling_reader.use() == "off":
        _log("    Docling is switched off: every page through the vision model")
    elif hybrid_profile:
        from pipelines import hybrid_read
        from werkbank.settings_store import get_archive_language

        try:
            hybrid = await hybrid_read.read(
                doc_bytes, profile, vision,
                lang=docling_reader.ocr_lang(get_archive_language()), log_fn=_log,
                ahead=docling_ahead,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[WARN] doc {doc_id}: hybrid reading failed ({type(exc).__name__}: {exc}) "
                  "— every page through the vision pass")
            hybrid = None
    pdf_extractor = PDFExtractor(long_side=profile.page_long_side)
    if hybrid is None:
        images = pdf_extractor.extract_pages(doc_bytes)
    else:
        images = [img for img in (pdf_extractor.extract_page(doc_bytes, hp.page_number)
                                  for hp in hybrid if hp.route == "vision") if img is not None]
    # Exact picture boxes of born-digital pages; empty lists for scans.
    pdf_boxes = pdf_boxes_per_page(doc_bytes)
    # A born-digital page's own text: the vision model's spelling reference
    # (services/text_layer.py). "" for scans.
    text_layers = text_layer.page_texts(doc_bytes)
    # The owner's glossary and the shared ones (services/glossary.py): reading
    # help where a page's own text holds a term. Never fatal.
    try:
        from services import glossary

        glossary_terms = glossary.terms_for(document.owner_name or None)
    except Exception:  # noqa: BLE001
        glossary_terms = []

    def page_glossary(idx: int) -> dict:
        """The glossary terms on a born-digital page, as the reading-help
        argument — none for a scan, whose text is not known before reading."""
        if not glossary_terms or idx >= len(text_layers):
            return {}
        lines = glossary.lines_for(text_layers[idx], glossary_terms)
        return {"glossary": lines} if lines else {}
    page_pictures: dict[int, list[dict]] = {}

    extracted_pages: list[ExtractedContent] = []
    ai_doc_type = ""
    prev_table: dict | None = None
    total_pages = len(hybrid) if hybrid is not None else len(images)
    from services import ingest_progress

    # A scan read by the vision model gets OCR's spelling as a reference after
    # the answer (`text_layer.correct`): the model wrote "Besteuierungsgrundlagen"
    # and "Bruttoarbeitsloohn" on a blurred page OCR read right (#731). Only
    # words OCR read the same way at least twice in the document: one OCR slip
    # must not "correct" a word the model read right.
    ocr_ref = ""
    if hybrid is not None:
        from collections import Counter

        _ocr_words = Counter(
            w for hp in hybrid if hp.precheck == "scan" and hp.page_text
            for w in re.findall(r"[^\W\d_]{5,}", hp.page_text)
        )
        ocr_ref = " ".join(w for w, c in _ocr_words.items() if c >= 2)

    for k_img, image in enumerate(images):
        # The page's index in the PDF (the hybrid path reads only some pages here).
        idx = image.page_number - 1
        _log(f"    page {idx + 1}/{total_pages}…" + (" (vision)" if hybrid is not None else ""))
        ingest_progress.report("llm", "vision_page", k_img, len(images), page=idx + 1)
        try:
            extracted = await vision.analyze_document(
                page=image,
                document_type=doc_type,
                ai_doc_type=ai_doc_type,
                prev_table=prev_table,
                hint=hint,
                text_layer=text_layers[idx] if idx < len(text_layers) else "",
                **({"spelling_ref": ocr_ref}
                   if ocr_ref and not (idx < len(text_layers) and text_layers[idx]) else {}),
                **page_glossary(idx),
            )
        except Exception as exc:
            print(
                f"[WARN] doc {doc_id} page {image.page_number}: "
                f"vision extraction failed ({type(exc).__name__}: {exc}) — skipping page"
            )
            extracted = ExtractedContent(
                page=image.page_number,
                page_text="",
                tables=[],
                actions=[],
                page_summary="",
                cross_references=[],
                document_type=ai_doc_type,
            )
        if idx == 0 or not ai_doc_type:
            ai_doc_type = extracted.document_type
        try:
            render_w, render_h = Image.open(io.BytesIO(image.image_bytes)).size
        except Exception:
            render_w = render_h = 0
        page_pictures[image.page_number] = build_page_images(
            extracted.images,
            pdf_boxes[idx] if idx < len(pdf_boxes) else [],
            render_w,
            render_h,
        )
        # A born-digital page without raster pictures shows no word its PDF text
        # lacks: a paragraph that text does not hold is the model's own prose
        # (a chart described in page_text). The picture descriptions keep it.
        layer = text_layers[idx] if idx < len(text_layers) else ""
        page_boxes = pdf_boxes[idx] if idx < len(pdf_boxes) else []
        if layer and text_layer.raster_share(page_boxes) < text_layer.RASTER_MAX_SHARE:
            extracted.page_text, _dropped = text_layer.drop_unsupported(extracted.page_text, layer)
            if _dropped:
                print(f"[ingest] doc {doc_id} page {idx + 1}: dropped {len(_dropped)} paragraph(s) "
                      f"the page does not show: {_dropped[0][:80]!r}")
        extracted.tables = [t for t in extracted.tables if t.get("rows")]
        # The rows belong in the page text too (services/table_text.py): a model
        # that wrote a table only as structure left its values out of every
        # chunk, citation and fact check.
        extracted.page_text, _added = table_text.with_tables(extracted.page_text, extracted.tables)
        if _added:
            _log(f"    page {idx + 1}: {_added} table(s) added to the page text")
        prev_table = extracted.tables[-1] if extracted.tables else None
        extracted_pages.append(extracted)

    # The pages Docling read: its text and tables, its pictures described from
    # their crops; summaries, actions and cross-references come from the
    # document reading below.
    page_records: dict[int, dict] = {}
    if hybrid is not None:
        from pipelines import hybrid_read
        from services.vision import _archive_language_name

        for hp in hybrid:
            page_records[hp.page_number] = hp.record()
            if hp.route == "vision":
                continue
            hp.tables = [t for t in hp.tables if t.get("rows")]
            text, _added = table_text.with_tables(hp.page_text, hp.tables)
            if hp.pictures:
                _log(f"    page {hp.page_number}: {len(hp.pictures)} picture(s)…")
                ingest_progress.report("llm", "pictures", page=hp.page_number, n=len(hp.pictures))
            page_pictures[hp.page_number] = await hybrid_read.describe_pictures(
                vision, doc_bytes, hp, _archive_language_name(), glossary_terms, profile, doc_id,
            ) if hp.pictures else []
            extracted_pages.append(ExtractedContent(
                page=hp.page_number, page_text=text, tables=hp.tables, actions=[],
                page_summary="", cross_references=[], document_type="",
            ))
        extracted_pages.sort(key=lambda e: e.page)

    # Building data pieces for embedding and json sidecar
    doc_full_text = ""
    all_tables = []
    all_pages = []
    all_actions = []
    all_cross_references = []
    full_summary = ""
    for extr_page in extracted_pages:
        page_num = extr_page.page
        ai_doc_type = extr_page.document_type or ai_doc_type
        doc_full_text += "\n"
        doc_full_text += extr_page.page_text
        # Merge tables that overflow from the previous page: the model marks the
        # continuation via "continued_from_previous_page"; its rows are appended
        # to the previously collected table instead of forming a new entry.
        # Only the first table of a page can be a continuation.
        for t_idx, table in enumerate(extr_page.tables):
            continued = bool(table.pop("continued_from_previous_page", False))
            if continued and t_idx == 0 and all_tables:
                all_tables[-1]["rows"].extend(table.get("rows", []))
            else:
                all_tables.append({"page_number": page_num, **table})
        page_dict = {
            "page_number": page_num,
            "page_text": extr_page.page_text,
            "page_summary": extr_page.page_summary,
            "images": page_pictures.get(page_num, []),
            **page_records.get(page_num, {}),
        }
        all_pages.append(page_dict)
        all_actions.extend(extr_page.actions)
        all_cross_references.extend(extr_page.cross_references)
        full_summary += "\n"
        full_summary += extr_page.page_summary

    # A document longer than the admin's limit is read as an excerpt — its
    # beginning and its end — plus the headings of all its pages
    # (pipelines/doc_reading.py). Actions and references the page pass found
    # between them are left out: in a manual or a compendium those are section
    # numbers, norms and statutes; the form's "label: value" identifiers of
    # every page still join in code (cross_ref_index.complete, below).
    from pipelines import doc_reading as _doc_reading

    read_plan = _doc_reading.plan(all_pages)
    doc_outline: list[dict] = []
    if read_plan.long:
        _keep = read_plan.pages
        all_actions = [a for e in extracted_pages if e.page in _keep for a in e.actions]
        all_cross_references = [r for e in extracted_pages if e.page in _keep for r in e.cross_references]
        doc_outline = _doc_reading.outline(all_pages)
        _log(f"    long document ({len(all_pages)} pages): reading pages "
             f"{read_plan.head[0]}–{read_plan.head[-1]}"
             + (f" and {read_plan.tail[0]}–{read_plan.tail[-1]}" if read_plan.tail else "")
             + f", outline of {len(doc_outline)} heading(s)")

    # The hybrid path: one text-only call over the whole document writes what
    # the page pass writes per page — page summaries, actions, cross-references,
    # the document type, and (one part) the summary (pipelines/doc_reading.py).
    reading = None
    if hybrid is not None and any(hp.route != "vision" for hp in hybrid):
        from pipelines import doc_reading
        from services.vision import _archive_language_name
        from config.extraction_rules import BASE_INSTRUCTIONS, get_extraction_rules

        _log("    reading the document (summary, actions, references)…")
        _rules_map = get_extraction_rules()
        _type_rules = (_rules_map.get(doc_type) or _rules_map["_default"])["prompt"]
        _type_rules = _type_rules.removeprefix(BASE_INSTRUCTIONS).strip()
        reading = await doc_reading.read(
            vision, all_pages, language=_archive_language_name(), rules=_type_rules,
            glossary=glossary.lines_for(doc_full_text, glossary_terms) if glossary_terms else "",
            read_plan=read_plan,
        )
        vision_pages = {hp.page_number for hp in hybrid if hp.route == "vision"}
        for pd in all_pages:
            if pd["page_number"] not in vision_pages and not pd.get("page_summary"):
                pd["page_summary"] = reading.page_summaries.get(pd["page_number"], "")
        full_summary = "\n".join(pd.get("page_summary") or "" for pd in all_pages)
        all_actions.extend(reading.actions)
        all_cross_references.extend(reading.cross_references)
        if not ai_doc_type:
            ai_doc_type = reading.document_type

    # Deduplicate actions — the same deadline/action mentioned on several pages
    # (often paraphrased) would otherwise show up multiple times in the
    # dashboard / get_actions.
    from services.action_dedupe import dedupe_actions

    all_actions = dedupe_actions(all_actions)
    # A document cannot ask for something by a day before it was written: such a
    # "deadline" is a misread table cell (#731: the vision model filled the
    # prepayment table's empty 2026 cells with the 2027 amounts, giving
    # payments "due" in March 2026 in a letter of October 2026).
    from services.action_dedupe import before_document

    _created = getattr(document, "created", None)
    _dropped = [a for a in all_actions if before_document(a, _created)]
    if _dropped:
        _log(f"    {len(_dropped)} action(s) due before the document's date left out")
        all_actions = [a for a in all_actions if not before_document(a, _created)]

    # Deduplicate and filter cross-references.
    # 1. Drop trivial bare-paragraph refs like "§1", "$ 3".
    # 2. For specific values (mixed letters/symbols + digits): dedupe by value alone
    #    so that the same ref listed under different type labels is collapsed.
    # 3. For plain numbers (e.g. years): keep (type, value) dedup — same year can
    #    legitimately appear under different types.
    _seen_pair: set = set()
    _seen_val: set = set()
    _unique_refs: list = []
    for _ref in all_cross_references:
        if _is_trivial_ref(_ref):
            continue
        _val = _ref.get("value", "")
        _typ = _ref.get("type", "")
        if _is_specific_value(_val):
            if _val in _seen_val:
                continue
            _seen_val.add(_val)
        else:
            _key = (_typ, _val)
            if _key in _seen_pair:
                continue
            _seen_pair.add(_key)
        _unique_refs.append(_ref)
    # The form's own "label: value" identifiers the model left out
    # ("Gehäuse: D 014.0101"), found in code (`cross_ref_index.complete`).
    from services.cross_ref_index import complete as _complete_refs

    all_cross_references = _complete_refs(_unique_refs, all_pages)

    # condense page-by-page summaries into one document-level summary
    _log("    summarizing…")
    ingest_progress.report("llm", "summary")
    # The summary is written knowing the glossary terms the document uses — it
    # is embedded in every chunk's header, so "Druckwechselprüfung" finds a
    # report that only says "DWP".
    summary_terms = glossary.lines_for(doc_full_text, glossary_terms) if glossary_terms else ""
    if reading is not None and reading.summary and not read_plan.long:
        full_summary_summarized = reading.summary
    elif read_plan.long:
        # The beginning's and the end's page summaries, and what lies between
        # as its headings — not 2 000 page summaries in one prompt.
        _summary_input = "\n".join(
            pd.get("page_summary") or "" for pd in all_pages if pd["page_number"] in read_plan.pages)
        _outline = _doc_reading.outline_text(doc_outline)
        if _outline:
            _summary_input += ("\n\nHeadings of the whole document "
                               f"({len(all_pages)} pages; page: heading):\n{_outline}")
        full_summary_summarized = await vision.summarize_document(
            _summary_input, **({"glossary": summary_terms} if summary_terms else {})
        )
    else:
        full_summary_summarized = await vision.summarize_document(
            full_summary, **({"glossary": summary_terms} if summary_terms else {})
        )

    # Each picture was described from its page alone; one text-only call ties
    # it to the rest of the document (services/picture_context.py, numbers
    # checked in code). Never fatal.
    if any(p["images"] for p in all_pages):
        from services import picture_context
        from services.vision import _archive_language_name

        # Charts, diagrams, drawings and large photos first get a close look at
        # high resolution.
        def _want(img: dict) -> bool:
            return ingest_profiles.wants_close_look(img, profile)

        if any(_want(i) for p in all_pages for i in p["images"]):
            _log("    a closer look at charts, drawings and photos…")
            ingest_progress.report("llm", "close_look")
            await picture_context.refine_details(
                vision, doc_bytes, all_pages, _archive_language_name(),
                summary=full_summary_summarized or full_summary,
                glossary_terms=glossary_terms, doc_id=doc_id, want=_want,
            )
        if profile.picture_context:
            _log("    linking pictures to the document…")
            ingest_progress.report("llm", "picture_context")
            try:
                await picture_context.add_context(
                    vision, all_pages, full_summary_summarized or full_summary, _archive_language_name()
                )
            except Exception as exc:  # noqa: BLE001
                print(f"[WARN] doc {doc_id}: picture context skipped ({type(exc).__name__}: {exc})")

    # chunking and embedding — the same builder a rebuild uses
    # (`pipelines.rechunk`): header v2 (title, context, summary sentence),
    # chunks fitted to the embedding model's window.
    context = context_line(ai_doc_type, document.correspondent, document.created)
    # Picture descriptions and table captions are embedded with their page so a
    # search for "the lasagna photo" lands on it — but only there: page_text /
    # full_text go back into Paperless via the text write-back and must stay the
    # document's text. The same function a rebuild uses (`rechunk.page_texts`).
    chunks = await asyncio.to_thread(
        build_chunks, page_texts(all_pages, all_tables), context, document.title,
        # A dropped condensed summary must not leave every chunk without its
        # "Inhalt:" line — the page summaries' first sentence stands in, as in
        # a rebuild (`rechunk.rechunk_document`).
        full_summary_summarized or full_summary,
    )

    sidecar = JsonSidecar(
        paperless_id=doc_id,
        full_text=doc_full_text,
        full_summary=full_summary,
        full_summary_summarized=full_summary_summarized,
        pages=all_pages,
        tables=all_tables,
        actions=all_actions,
        cross_refs=all_cross_references,
        chunks=len(chunks),
        prompt_version=PROMPT_VERSION,
        ingest_profile=ingest_profiles.summary(profile),
        excerpt=read_plan.record(len(all_pages)) if read_plan.long else {},
        outline=doc_outline,
        **(_hybrid_fields(hybrid) if hybrid is not None else {}),
    )

    # How long the reading took (the embedding is added when it ran), for the
    # dialog's estimate (services/ingest_stats.py).
    read_secs = _time.monotonic() - _started
    routes: dict[str, int] = {}
    for pd in all_pages:
        r = pd.get("extractor") or "vision"
        routes[r] = routes.get(r, 0) + 1

    async def _store() -> None:
        # → ready for ChromaDB (embedding runs on this server, not the model host)
        t0 = _time.monotonic()
        _log(f"    embedding {len(chunks)} chunk(s) of #{doc_id}…")
        await write_chunks(chroma, doc_id, chunks, context, document.title)
        sidecar_service.save_sidecar(sidecar)
        thumbnail_service.save_thumbnail(thumb_bytes, doc_id)

        from services.clients import cross_ref_index as _idx

        _idx.add_document(doc_id, all_cross_references)

        from services import ingest_stats

        ingest_stats.record(
            doc_id, len(all_pages), read_secs + (_time.monotonic() - t0), profile_id=profile.id,
            mode=getattr(profile, "mode", "vision"), model=getattr(vision, "model", "") or "",
            routes=routes,
        )

    result = {"pages": len(all_pages), "routes": routes, "profile": profile.id, "chunks": len(chunks)}
    if defer_store:
        return {**result, "store": _store}
    await _store()
    return result

