# app_ui/document_dialog.py
"""Shared document detail dialog.

Call ``create_document_dialog()`` once inside any ``@ui.page`` handler to
register the dialog in that page's context.  The returned coroutine
``open_document(result)`` downloads/caches the PDF and opens the dialog.
"""

import asyncio
import html as _html
import json
import os
import re

from nicegui import ui

from app_ui.brand import paperless_leaf_svg
from app_ui.tag_style import tag_chip
from config.settings import settings
from i18n import get_translator
from models.result_document import DocumentResult
from services import doc_image_service, paperless_links
from services.clients import cross_ref_index, paperless, sidecar_service
from services.page_images import page_images
from services.picture_context import plain

_PDF_CACHE = str(settings.app_path / "data" / "pdf_cache")
os.makedirs(_PDF_CACHE, exist_ok=True)


# ── Text highlighting ─────────────────────────────────────────────────────────


def _wrap_pre(html: str) -> str:
    from app_ui.markdown_extras import math_in_html

    # Page text carries formulas as LaTeX (extraction prompt 0.4): shown as maths;
    # crossed-out text as ~~…~~ (0.9): shown struck through.
    html = re.sub(r"~~([^~\n]+)~~", r"<s>\1</s>", html)
    return (
        '<pre style="white-space:pre-wrap;font-family:inherit;font-size:0.875rem;'
        f'color:var(--c-text-2);margin:0;line-height:1.6;">{math_in_html(html)}</pre>'
    )


def _strip_chunk_prefix(chunk: str) -> str:
    """Remove the ingest-time context header (`chunking.strip_context_prefix`)."""
    from services.chunking import strip_context_prefix

    return strip_context_prefix(chunk)


def highlight_text(full_text: str, chunks: list[str], text_query: str = "") -> str:
    """Return an HTML <pre> block with matches highlighted.

    - Semantic chunk matches → accent
    - text_query (Titel/Inhalt) substring matches → amber
    """
    # Collect tagged regions: (start, end, style_key)
    # style_key: "chunk" = accent, "query" = amber
    tagged: list[tuple[int, int, str]] = []

    # ── Semantic chunk regions ────────────────────────────────────────────────
    for raw_chunk in chunks:
        clean = _strip_chunk_prefix(raw_chunk).strip()
        if not clean or len(clean) < 20:
            continue
        words = [w for w in re.split(r"\s+", clean) if w]
        if len(words) < 3:
            continue
        anchor = r"\s+".join(re.escape(w) for w in words[: min(6, len(words))])
        try:
            m = re.search(anchor, full_text, re.IGNORECASE)
        except re.error:
            continue
        if not m:
            continue
        start = m.start()
        if len(words) > 6:
            tail = r"\s+".join(re.escape(w) for w in words[-min(3, len(words)) :])
            try:
                tm = re.search(tail, full_text[start:], re.IGNORECASE)
                end = start + tm.end() if tm else min(start + len(clean) * 2, len(full_text))
            except re.error:
                end = m.end()
        else:
            end = m.end()
        tagged.append((start, min(end, len(full_text)), "chunk"))

    # ── text_query substring regions ──────────────────────────────────────────
    if text_query and len(text_query.strip()) >= 2:
        try:
            for m in re.finditer(re.escape(text_query.strip()), full_text, re.IGNORECASE):
                tagged.append((m.start(), m.end(), "query"))
        except re.error:
            pass

    if not tagged:
        return _wrap_pre(_html.escape(full_text))

    # Merge by priority: chunk (accent) wins over query (amber) on overlap.
    # Strategy: flatten into per-character style, then emit spans.
    style_map: dict[str, str] = {
        "chunk": "background:color-mix(in srgb, var(--c-accent) 26%, transparent);color:inherit;border-radius:3px;padding:0 2px;",
        "query": "background:rgba(251,191,36,0.4);color:inherit;border-radius:3px;padding:0 2px;",
    }
    # Sort: chunks first so they win on overlap
    tagged.sort(key=lambda t: (0 if t[2] == "chunk" else 1, t[0]))

    # Merge per style into non-overlapping intervals, chunk beats query
    covered: list[list[int | str]] = []  # [start, end, style]
    for s, e, style in tagged:
        if covered and s < covered[-1][1]:
            if covered[-1][2] == "chunk":
                continue  # chunk wins
            covered[-1][1] = max(covered[-1][1], e)
        else:
            covered.append([s, e, style])

    parts: list[str] = []
    pos = 0
    for s, e, style in covered:
        parts.append(_html.escape(full_text[pos:s]))
        parts.append(
            f'<mark class="pb-mark-{style}" style="{style_map[style]}">'
            f"{_html.escape(full_text[s:e])}</mark>"
        )
        pos = e
    parts.append(_html.escape(full_text[pos:]))
    return _wrap_pre("".join(parts))


def _scroll_to_first_mark() -> None:
    ui.run_javascript(
        """
        var box = Array.from(document.querySelectorAll('.dl-marked'))
            .filter(function (x) { return x.offsetParent; }).pop();
        var m = box && (box.querySelector('mark.pb-mark-chunk') || box.querySelector('mark'));
        if (m) m.scrollIntoView({block: 'center'});
        """
    )


# ── Dialog factory ────────────────────────────────────────────────────────────


def create_document_dialog(
    open_cluster_fn=None, pin_fn=None, get_pin_state_fn=None, open_similar_fn=None,
    client_fn=None,
):
    """Create the document detail dialog in the current NiceGUI page context.

    Returns ``(open_document, dlg)``:
    - ``open_document(result)`` — async callable; caches PDF and opens the dialog.
    - ``dlg`` — the raw ``ui.dialog`` element; attach ``dlg.on('hide', cb)`` in the
      calling page to restore any dynamically-rendered content after the dialog closes.
    """
    _ = get_translator()
    # Lookups the user starts from inside the dialog (a cross-reference, the
    # related documents' titles) go through the user's own client — the page's
    # (`client_fn`: the browser's and the chat's apply the source tag), else the
    # session's. Never the superuser's: it named documents the user cannot open.
    if client_fn is None:
        from services.clients import get_session_paperless as client_fn
    _active: list = [None]  # (DocumentResult, file_url, related_refs, related_docs)
    # Where closing the dialog leads back to: the cluster or similar dialog the
    # document was opened from steps aside and returns, timeline tab and all.
    _return_to: list = [None]

    def _on_ref_click(doc_id: int) -> None:
        asyncio.ensure_future(_fetch_and_navigate(doc_id))

    async def _fetch_and_navigate(doc_id: int) -> None:
        try:
            doc = await client_fn().get_document(doc_id)
            await open_document(DocumentResult(document=doc))
        except Exception:
            ui.notify(_("#{id} not found").format(id=doc_id), type="warning")

    ui.add_head_html("""<style>
/* Pictures tab: thumbnail beside its description; on a phone, above it. */
.dl-pic {
    display: flex; flex-wrap: wrap; gap: 10px 14px; align-items: flex-start;
    padding: 10px; border: 1px solid var(--c-border); border-radius: 6px;
    background: var(--c-surface);
}
.dl-pic-thumb {
    flex: 0 0 160px; height: 120px; display: flex; align-items: center;
    justify-content: center; background: #fff; border-radius: 4px; overflow: hidden;
}
.dl-pic-thumb img { max-width: 100%; max-height: 100%; object-fit: contain; display: block; }
.dl-pic-text { flex: 1 1 14em; min-width: 0; font-size: 0.8rem; line-height: 1.5;
    color: var(--c-text-2); overflow-wrap: anywhere; }
.dl-pic-meta { font-size: 0.72rem; color: var(--c-text-muted); margin-bottom: 2px; }
.dl-pic-title { font-weight: 600; color: var(--c-text); }
.dl-pic-desc { white-space: pre-line; }
.dl-pic-ctx { margin-top: 4px; color: var(--c-text-2); }
.dl-pic-ctx b { font-weight: 600; }
.dl-pic-note { margin-top: 4px; font-size: 0.72rem; color: var(--c-text-muted); }
.dl-pic-jump { margin-top: 4px; margin-left: -6px; color: var(--c-text-2) !important; }
.dl-table th {
    background: var(--c-surface) !important;
    color: var(--c-text-muted) !important;
    font-size: 0.75rem !important;
    padding: 6px 10px !important;
    white-space: normal !important;
}
.dl-table td {
    color: var(--c-text-2) !important;
    font-size: 0.75rem !important;
    padding: 4px 10px !important;
    white-space: normal !important;
    word-break: break-word;
    vertical-align: top;
}
.dl-table .q-table { background: transparent !important; }
.dl-table .q-table__container { border: 1px solid var(--c-border); border-radius: 4px; min-width: max-content; }
/* Actions table: fit the panel and wrap long descriptions instead of growing
   to content width (min-width: max-content would force horizontal scroll,
   truncating deadlines visually on mobile). */
.dl-actions .q-table__container { min-width: 0 !important; }
.dl-actions table { table-layout: fixed; width: 100%; }
.dl-actions td:nth-child(2) { white-space: nowrap !important; }
.dl-splitter > .q-splitter__panel {
    position: relative !important;
    overflow: hidden !important;
}
.dl-splitter > .q-splitter__panel:first-child {
    border-right: 1px solid var(--c-border) !important;
}
/* PDF button + thumbnail: hidden on desktop (PDF panel shows the doc there),
   visible on mobile */
.dl-pdf-btn { display: none !important; }
.dl-thumb { display: none; }
@media (max-width: 767px) {
    .dl-pdf-btn { display: flex !important; }
    .dl-thumb { display: block; flex-shrink: 0; }
    /* All tabs at a glance: icons only, the open tab keeps its label. */
    .dl-tabs .q-tab { padding: 0 10px; min-width: 0; }
    .dl-tabs .q-tab:not(.q-tab--active) .q-tab__label { display: none; }
    .dl-tabs .q-tab__label { font-size: .72rem; }
    /* Hide PDF panel on mobile — tabs take full width */
    .dl-splitter > .q-splitter__panel.q-splitter__after { display: none !important; }
    .dl-splitter > .q-splitter__panel.q-splitter__before { width: 100% !important; min-width: 100% !important; }
    .dl-splitter .q-splitter__separator-area { display: none !important; }
    /* Header: full-width title as the real header, buttons row beneath —
       one shared row truncates long filenames */
    .dl-header { flex-direction: column !important; align-items: stretch !important; }
    .dl-header-btns { align-self: flex-end; margin-top: 0 !important; }
    /* Dialog takes the full viewport on mobile — no Quasar inner margins */
    .dl-doc-dialog .q-dialog__inner { padding: 0 !important; }
    .dl-doc-dialog .q-dialog__inner > div { max-height: 100dvh !important; border-radius: 0 !important; }
    .dl-doc-container { height: 100dvh !important; }
}
</style>""")

    # full-width prop lets Quasar stretch the panel to 100 vw.
    # Explicit height on the inner container defines the vertical extent.
    with ui.dialog().props("full-width").classes("dl-doc-dialog") as dlg:
        _container = ui.element("div").classes("dl-doc-container").style(
            "width:100%; height:95vh; overflow:hidden;"
        )

    def _refresh() -> None:
        _container.clear()
        if _active[0] is None:
            return
        result, file_url, related_refs, related_docs = _active[0]
        _is_pinned = get_pin_state_fn(result.document.id) if get_pin_state_fn else False
        with _container:
            _render_content(
                result, file_url, dlg, related_refs, related_docs,
                navigate_fn=_on_ref_click,
                open_cluster_fn=open_cluster_fn,
                open_similar_fn=open_similar_fn,
                pin_fn=pin_fn,
                is_pinned=_is_pinned,
            )

    async def open_document(result: DocumentResult, on_close=None) -> None:
        if on_close is not None:
            _return_to[0] = on_close
        doc_id = result.document.id
        cached = os.path.join(_PDF_CACHE, f"{doc_id}.pdf")
        if not os.path.exists(cached):
            data = await paperless.download_document(doc_id)
            with open(cached, "wb") as f:
                f.write(data)

        # Resolve cross-reference matches using the inverted index
        related_refs = cross_ref_index.get_related(doc_id)
        all_related_ids: set[int] = set()
        for r in related_refs:
            all_related_ids.update(r["matching_ids"])
        related_docs: dict = {}
        if all_related_ids:
            try:
                fetched = await client_fn().list_documents(ids=list(all_related_ids))
                related_docs = {d.id: d for d in fetched}
            except Exception:
                pass

        _active[0] = (result, f"/pdftmp/{doc_id}.pdf", related_refs, related_docs)
        _refresh()
        dlg.open()
        # On mobile: collapse the PDF panel so tabs fill full width.
        # CSS media query already handles this; JS is a belt-and-suspenders tweak
        # and must be best-effort because context may be missing in background tasks.
        try:
            await ui.run_javascript("""
                setTimeout(function() {
                    if (window.innerWidth >= 768) return;
                    var sp = document.querySelector('.dl-splitter');
                    if (!sp) return;
                    var after = sp.querySelector('.q-splitter__after');
                    if (after) after.style.setProperty('display', 'none', 'important');
                    var before = sp.querySelector('.q-splitter__before');
                    if (before) {
                        before.style.setProperty('width', '100%', 'important');
                        before.style.setProperty('min-width', '100%', 'important');
                    }
                    var sep = sp.querySelector('.q-splitter__separator-area');
                    if (sep) sep.style.setProperty('display', 'none', 'important');
                }, 80);
            """)
        except Exception:
            pass

    def _on_hide(*_args) -> None:
        back, _return_to[0] = _return_to[0], None
        if back is not None:
            back()

    dlg.on("hide", _on_hide)

    return open_document, dlg


# ── Dialog content ────────────────────────────────────────────────────────────

_TABS_H = "48px"


def _reading_block(_, sidecar: dict | None) -> None:
    """How the document was read (docs/hybrid-ingestion-plan.md), for every
    read document: the reading path page by page, version and profile, and —
    where pages are scans read the hybrid way — the scan score of each with its
    weak parts and a hint to scan it again when a page scores low."""
    from services.scan_quality import RESCAN_BELOW

    if not sidecar:
        return
    pages = [p for p in sidecar.get("pages") or [] if isinstance(p, dict)]
    scored = [(p.get("page_number"), p["scan_quality"]) for p in pages
              if isinstance(p.get("scan_quality"), dict) and p["scan_quality"].get("score") is not None]
    hybrid = sidecar.get("extractor") == "hybrid"
    parts = {"resolution": _("resolution"), "sharpness": _("sharpness"), "contrast": _("contrast"),
             "lighting": _("lighting"), "straightness": _("straightness"), "ocr": _("OCR confidence")}
    ui.separator().classes("my-1")
    ui.label(_("Reading")).classes("text-xs font-semibold text-gray-500")
    if hybrid:
        routes: dict[str, int] = {}
        for p in pages:
            routes[p.get("extractor") or "vision"] = routes.get(p.get("extractor") or "vision", 0) + 1
        # One line in words: "Hybrid · 3 pages from the PDF text · 0 by the
        # vision model" — the vision count always, the others when there are any.
        # TODO i18n-plural
        line = [_("Hybrid")]
        if routes.get("docling"):
            line.append(_("{n} pages from the PDF text").format(n=routes["docling"]))
        if routes.get("docling_ocr"):
            line.append(_("{n} by OCR + number check").format(n=routes["docling_ocr"]))
        line.append(_("{n} by the vision model").format(n=routes.get("vision", 0)))
        if routes.get("empty"):
            line.append(_("{n} blank").format(n=routes["empty"]))
    else:
        line = [_("Vision only"), _("{n} pages by the vision model").format(n=len(pages))]  # TODO i18n-plural
    ui.label(" · ".join(line)).classes("text-sm text-gray-300")
    prof = (sidecar.get("ingest_profile") or {}).get("name") or ""
    meta = [_("reading version {v}").format(v=sidecar.get("prompt_version") or "?")]
    if prof:
        meta.append(_("profile {name}").format(name=prof))
    ui.label(" · ".join(meta)).classes("text-xs text-gray-500")
    if scored:
        worst = min(q["score"] for _n, q in scored)
        with ui.row().classes("items-center gap-2"):
            ui.icon("document_scanner", size="xs").classes("text-gray-400")
            ui.label(_("Scan score {score} / 100").format(score=worst)).classes("text-sm text-gray-300")
            if worst < RESCAN_BELOW:
                ui.label(_("rescan recommended")).classes("text-xs").style(
                    "color:var(--c-warn);background:var(--c-warn-bg);padding:1px 6px;border-radius:4px")
        if len(scored) > 1 or scored[0][1].get("issues"):
            # Page by page, folded: the document's score says enough at first.
            with ui.expansion(_("By page")).props("dense dense-toggle").classes(
                    "w-full text-xs text-gray-500").style("margin-left:-8px"):
                for n, q in scored:
                    weak = ", ".join(parts.get(i, i) for i in q.get("issues") or [])
                    ui.label(_("Page {n}: {score}").format(n=n, score=q["score"])
                             + (f" — {weak}" if weak else "")).classes("text-xs text-gray-500")
    elif hybrid:
        ui.label(_("No scan score: the pages carry their own text.")).classes("text-xs text-gray-500")
    else:
        ui.label(_("No scan score: it is measured when a document is read the hybrid way.")).classes(
            "text-xs text-gray-500")


def _pictures(sidecar: dict | None) -> list[tuple[int, int, dict]]:
    """``(page number, index on the page, picture)`` for every picture found."""
    return [
        (page.get("page_number") or n, i, img)
        for n, page in enumerate((sidecar or {}).get("pages") or [], 1)
        for i, img in enumerate(page_images(page))
    ]


def _page_heights(doc_id: int) -> list[float]:
    """Page heights in PDF points of the file the viewer shows, [] if unreadable."""
    import pypdfium2 as pdfium

    try:
        pdf = pdfium.PdfDocument(os.path.join(_PDF_CACHE, f"{doc_id}.pdf"))
    except Exception:
        return []
    try:
        return [pdf[i].get_height() for i in range(len(pdf))]
    finally:
        pdf.close()


def _pdf_anchor(file_url: str, page: int, bbox, heights: list[float]) -> str:
    """Viewer URL that opens ``page`` scrolled to the picture's top edge.

    Chrome reads ``view=FitH,top``, pdf.js (Firefox) ``zoom=FitH,top``; each
    ignores the other. ``top`` counts PDF points from the page's bottom.
    """
    url = f"{file_url}#page={page}"
    if bbox and 0 < page <= len(heights):
        h = heights[page - 1]
        top = round(min(h, h * (1 - bbox[1]) + 0.02 * h))
        url += f"&zoom=FitH,{top}&view=FitH,{top}"
    return url


# The <object> does not navigate on a fragment-only change, so the jump swaps in
# a copy. Without a visible viewer (phone layout) the PDF opens in a new tab.
_JUMP_JS = """() => {
  const href = %s;
  const o = document.querySelector('.dl-pdf-obj');
  if (!o || !o.offsetParent) { window.open(href, '_blank'); return; }
  const n = o.cloneNode(true);
  n.setAttribute('data', href);
  o.replaceWith(n);
}"""


def _render_pictures(
    doc_id: int, found: list[tuple[int, int, dict]], file_url: str
) -> None:
    """Every picture the extraction found: a thumbnail cropped from its page
    (through the same access-checked route the chat uses) and its description."""
    _ = get_translator()
    heights = _page_heights(doc_id)
    with ui.column().classes("p-4 gap-3 w-full"):
        for page_no, index, img in found:
            url = doc_image_service.image_url(doc_id, page_no, index)
            with ui.element("div").classes("dl-pic w-full"):
                with ui.element("a").classes("dl-pic-thumb") as link:
                    link._props.update(href=url, target="_blank", rel="noopener")
                    thumb = ui.element("img")
                    thumb._props.update(src=url, loading="lazy", alt=img.get("belongs_to") or "")
                with ui.element("div").classes("dl-pic-text"):
                    meta = _("Page {page}").format(page=page_no)
                    if not img.get("bbox"):
                        meta += " · " + _("whole page — position unknown")
                    ui.label(meta).classes("dl-pic-meta")
                    if img.get("belongs_to"):
                        ui.label(img["belongs_to"]).classes("dl-pic-title")
                    ui.label(plain(img["description"])).classes("dl-pic-desc")
                    if img.get("context"):
                        with ui.element("div").classes("dl-pic-ctx"):
                            ui.html(f"<b>{_html.escape(_('In this document:'))}</b> "
                                    f"{_html.escape(img['context'])}", sanitize=False)
                    if img.get("page_description"):
                        # The close look (services/picture_context.refine_details):
                        # say what it saw, and keep the first reading at hand.
                        ui.label(_("Read again from a high-resolution crop, with the page's text and "
                                   "the document's topic as context — its values are read off the "
                                   "picture.")).classes("dl-pic-note")
                        with ui.expansion(_("First reading of the page")).props("dense").classes(
                                "dl-pic-note w-full"):
                            ui.label(plain(img["page_description"])).classes("dl-pic-desc")
                    href = _pdf_anchor(file_url, page_no, img.get("bbox"), heights)
                    ui.button(_("Show in PDF"), icon="my_location").props(
                        "flat dense no-caps size=sm"
                    ).classes("dl-pic-jump").on(
                        "click", js_handler=_JUMP_JS % json.dumps(href)
                    )


def render_document_body(
    result: DocumentResult,
    file_url: str,
    outer_style: str = "",
    related_refs: list | None = None,
    related_docs: dict | None = None,
    navigate_fn=None,
) -> None:
    """Render the content splitter: tabs (Volltext / Termine / Tabellen) + PDF viewer.

    ``outer_style`` controls the splitter's CSS. Defaults to flex layout for use inside
    a flex card. Pass absolute-positioning style for in-panel (non-dialog) use.
    """
    _ = get_translator()
    doc = result.document
    sidecar = sidecar_service.load_sidecar(doc.id)
    style = outer_style or "flex:1; min-height:0; overflow:hidden; width:100%;"

    full_text: str = (sidecar or {}).get("full_text") or ""
    marked_html = ""
    if full_text and (result.matched_chunks or result.text_query):
        marked_html = highlight_text(full_text, result.matched_chunks, result.text_query)
    # Always open on the summary, also from a search hit; the full text scrolls
    # to the hit the first time its tab is opened.
    start_tab = "zusammenfassung"
    scrolled = [False]

    def _on_tab(e) -> None:
        if e.value == "volltext" and "<mark" in marked_html and not scrolled[0]:
            scrolled[0] = True
            ui.timer(0.3, _scroll_to_first_mark, once=True)
    # No tab for a document without pictures — most of the archive has none.
    pictures = _pictures(sidecar)

    with ui.splitter(value=50).classes("dl-splitter").style(style) as _splitter:
        # ── Left: tabs ────────────────────────────────────────────────────────
        with _splitter.before:
            with (
                ui.tabs(value=start_tab, on_change=_on_tab)
                .props("dense align='left'")
                .classes("dl-tabs bg-gray-800 text-gray-300")
                .style(
                    f"position:absolute; top:0; left:0; right:0; height:{_TABS_H};"
                ) as tabs
            ):
                ui.tab("zusammenfassung", label=_("Summary"), icon="info")
                ui.tab("volltext", label=_("Full text"), icon="article")
                ui.tab("aktionen", label=_("Dates / References"), icon="event_note")
                ui.tab("tabellen", label=_("Tables"), icon="table_chart")
                if pictures:
                    ui.tab("bilder", label=_("Pictures"), icon="image")

            with (
                ui.tab_panels(tabs, value=start_tab)
                .style(
                    f"position:absolute; top:{_TABS_H}; left:0; right:0; bottom:0;"
                    "overflow:hidden;"
                )
                .classes("bg-transparent")
            ):
                # ── Zusammenfassung & Metadaten ───────────────────────────────
                with ui.tab_panel("zusammenfassung").style(
                    "padding:0; height:100%; overflow:hidden;"
                ):
                    with ui.scroll_area().style("height:100%; width:100%;"):
                        with ui.column().classes("p-4 gap-3"):
                            ui.label(_("Metadata")).classes(
                                "text-xs font-semibold text-gray-500"
                            )
                            # Thumbnail right of the metadata — mobile only
                            # (.dl-thumb); desktop shows the PDF panel instead.
                            with ui.row().classes("w-full no-wrap gap-3 items-start"):
                                with ui.column().classes("flex-1 gap-3 min-w-0"):
                                    if doc.correspondent:
                                        with ui.row().classes("items-center gap-2"):
                                            ui.icon("person", size="xs").classes("text-gray-400")
                                            ui.label(doc.correspondent).classes("text-sm text-gray-300")
                                    if doc.document_type:
                                        with ui.row().classes("items-center gap-2"):
                                            ui.icon("description", size="xs").classes("text-gray-400")
                                            ui.label(doc.document_type).classes("text-sm text-gray-300")
                                    if doc.created:
                                        with ui.row().classes("items-center gap-2"):
                                            ui.icon("calendar_today", size="xs").classes("text-gray-400")
                                            ui.label(doc.created.strftime("%d.%m.%Y")).classes("text-sm text-gray-300")
                                    if doc.page_count:
                                        with ui.row().classes("items-center gap-2"):
                                            ui.icon("pages", size="xs").classes("text-gray-400")
                                            # TODO i18n-plural: two msgids until ngettext exists
                                            pages_label = (
                                                _("1 page") if doc.page_count == 1
                                                else _("{n} pages").format(n=doc.page_count)
                                            )
                                            ui.label(pages_label).classes("text-sm text-gray-300")
                                    if doc.owner_name:
                                        with ui.row().classes("items-center gap-2"):
                                            ui.icon("account_circle", size="xs").classes("text-gray-400")
                                            ui.label(doc.owner_name).classes("text-sm text-gray-300")
                                    if doc.tags:
                                        with ui.row().classes("flex-wrap gap-1 items-center"):
                                            ui.icon("label", size="xs").classes("text-gray-400")
                                            # No cap here: the detail view is where
                                            # the user came to see everything.
                                            for _tag in sorted(doc.tags):
                                                tag_chip(_tag)
                                    # Paperless custom fields — Paperless data,
                                    # so with the metadata, never in the tag row.
                                    for _fv in doc.custom_fields:
                                        if _fv.empty:
                                            continue
                                        with ui.row().classes("items-baseline gap-2 no-wrap min-w-0 w-full"):
                                            ui.icon("short_text", size="xs").classes("text-gray-400 self-center")
                                            ui.label(_fv.name).classes("text-xs text-gray-500 shrink-0")
                                            _shown = (
                                                (_("yes") if _fv.display == "yes" else _("no"))
                                                if _fv.data_type == "boolean" else _fv.display
                                            )
                                            ui.label(_shown).classes(
                                                "text-sm text-gray-300 min-w-0"
                                            ).style("overflow-wrap:anywhere")
                                # Tap: every page full screen, with its own pinch zoom.
                                with ui.element("div").classes("dl-thumb").on(
                                    "click",
                                    js_handler=f"() => window.__pbViewer.openDoc({doc.id}, "
                                    f"{max(doc.page_count or 1, 1)}, 0)",
                                ):
                                    ui.image(f"/thumbnails/{doc.id}.jpg").style(
                                        "width:33vw;max-width:190px;"
                                        "border-radius:4px;"
                                        "border:1px solid var(--c-border);"
                                    )

                            _summary = None
                            if sidecar:
                                _summary = (
                                    sidecar.get("full_summary_summarized")
                                    or sidecar.get("full_summary")
                                )
                            if _summary:
                                ui.separator().classes("my-1")
                                ui.label(_("Summary")).classes(
                                    "text-xs font-semibold text-gray-500"
                                )
                                ui.label(_summary).classes(
                                    "text-sm text-gray-300 leading-relaxed"
                                )

                            if doc.notes:
                                ui.separator().classes("my-1")
                                ui.label(_("Notes")).classes(
                                    "text-xs font-semibold text-gray-500"
                                )
                                for _note in doc.notes:
                                    _note_user = (
                                        _note.user.get("username")
                                        or _note.user.get("display_name")
                                        or "?"
                                    )
                                    _note_date = _note.created.strftime("%d.%m.%Y")
                                    with ui.element("div").classes(
                                        "bg-gray-900 border border-gray-700 rounded p-2 w-full"
                                    ):
                                        ui.label(f"{_note_date} · {_note_user}").classes(
                                            "text-xs text-gray-500 mb-1"
                                        )
                                        ui.label(_note.note).classes(
                                            "text-sm text-gray-300 whitespace-pre-wrap"
                                        )

                            _actions = sidecar.get("actions") if sidecar else None
                            if _actions:
                                ui.separator().classes("my-1")
                                ui.label(_("Deadlines / Actions")).classes(
                                    "text-xs font-semibold text-gray-500"
                                )
                                for _a in _actions[:5]:
                                    _certain = "●" if _a.get("deadline_certain") else "○"
                                    # `or`, not a dict default: action_dedupe writes
                                    # an explicit None for a dateless action, and
                                    # `.get(k, "—")` would render the literal "None".
                                    _dl = _a.get("deadline") or "—"
                                    _desc = _a.get("description") or ""
                                    with ui.row().classes("items-start gap-2 no-wrap"):
                                        ui.label(_certain).classes("text-gray-400 text-xs flex-shrink-0 mt-0.5")
                                        ui.label(f"{_dl} — {_desc}").classes(
                                            "text-xs text-gray-300 whitespace-normal break-words min-w-0"
                                        )
                                if len(_actions) > 5:
                                    ui.label(
                                        _("+{n} more in the \"Dates / References\" tab").format(n=len(_actions) - 5)
                                    ).classes("text-xs text-gray-500 italic")

                            # How it was read comes last: a detail, not content.
                            _reading_block(_, sidecar)

                # ── Volltext ──────────────────────────────────────────────────
                with ui.tab_panel("volltext").style(
                    "padding:0; height:100%; overflow:hidden;"
                ):
                    if full_text:
                        # Search inside the document (app_ui/doc_find.py): marks in
                        # the text, and the pages with hits open in the page viewer.
                        from app_ui.doc_find import panel_html

                        page_texts = [str(p.get("page_text") or "") for p in (sidecar or {}).get("pages") or []]
                        ui.html(
                            panel_html(doc.id, page_texts, marked_html or _wrap_pre(_html.escape(full_text)),
                                       _, marked=bool(marked_html)),
                            sanitize=False,
                        ).classes("w-full h-full")
                    else:
                        ui.label(
                            _("No extracted text available.")
                        ).classes("text-sm text-gray-500 p-4")

                # ── Termine / Aktionen ────────────────────────────────────────
                with ui.tab_panel("aktionen").style(
                    "padding:0; height:100%; overflow:hidden;"
                ):
                    with ui.scroll_area().style("height:100%; width:100%;"):
                        with ui.column().classes("p-4 gap-3"):
                            actions = sidecar.get("actions") if sidecar else None
                            cross_refs = (
                                cross_ref_index.refs_of(doc.id) or sidecar.get("cross_refs")
                                if sidecar else None
                            )
                            if actions:
                                ui.label(_("Actions")).classes(
                                    "text-sm font-semibold text-blue-400"
                                )
                                with ui.element("div").classes("dl-table dl-actions w-full"):
                                    ui.table(
                                        columns=[
                                            {
                                                "name": "desc",
                                                "label": _("Description"),
                                                "field": "desc",
                                                "align": "left",
                                                "style": "width:64%",
                                            },
                                            {
                                                "name": "deadline",
                                                "label": _("Deadline"),
                                                "field": "deadline",
                                                "align": "left",
                                                "style": "width:24%",
                                            },
                                            {
                                                "name": "certain",
                                                "label": _("Certain"),
                                                "field": "certain",
                                                "align": "left",
                                                "style": "width:12%",
                                            },
                                        ],
                                        rows=[
                                            {
                                                "desc": a.get("description") or "",
                                                "deadline": a.get("deadline") or "—",
                                                "certain": _("Yes")
                                                if a.get("deadline_certain")
                                                else _("No"),
                                            }
                                            for a in actions
                                        ],
                                    ).classes("w-full").props("flat dense dark")
                            else:
                                ui.label(_("No actions detected.")).classes(
                                    "text-sm text-gray-500"
                                )
                            if cross_refs:
                                ui.separator().classes("my-2")
                                ui.label(_("Cross-references")).classes(
                                    "text-sm font-semibold text-blue-400"
                                )
                                # Build enriched ref lookup
                                _ref_lookup: dict[str, list[int]] = {}
                                if related_refs:
                                    for _r in related_refs:
                                        _ref_lookup[_r["value"]] = _r["matching_ids"]

                                _seen_ref_keys: set = set()
                                _unique_cross_refs = []
                                for _ref in cross_refs:
                                    _key = (_ref.get("type", ""), (_ref.get("value") or "").strip())
                                    if _key not in _seen_ref_keys:
                                        _seen_ref_keys.add(_key)
                                        _unique_cross_refs.append(_ref)
                                cross_refs = _unique_cross_refs

                                with ui.element("div").classes("w-full mt-1"):
                                    for _ref in cross_refs:
                                        _val = (_ref.get("value") or "").strip()
                                        _rtype = _ref.get("type", "")
                                        _matches = _ref_lookup.get(_val, [])
                                        with ui.element("div").style(
                                            "padding:5px 6px; border-bottom:1px solid var(--c-surface);"
                                        ):
                                            with ui.row().classes("items-center gap-2 flex-wrap"):
                                                if _rtype:
                                                    ui.label(_rtype).style(
                                                        "font-size:10px;background:var(--c-border);"
                                                        "color:var(--c-text-muted);border-radius:3px;"
                                                        "padding:1px 5px;flex-shrink:0;"
                                                    )
                                                ui.label(_val).classes(
                                                    "text-xs text-gray-200 font-medium"
                                                )
                                            if _matches and related_docs:
                                                _related_list(_, _matches, related_docs, _val, navigate_fn)

                # ── Tabellen ──────────────────────────────────────────────────
                with ui.tab_panel("tabellen").style(
                    "padding:0; height:100%; overflow:hidden;"
                ):
                    with ui.scroll_area().style("height:100%; width:100%;"):
                        with ui.column().classes("p-4 gap-4"):
                            tables = sidecar.get("tables") if sidecar else None
                            if tables:
                                for i, tbl in enumerate(tables):
                                    if not tbl:
                                        continue
                                    caption = tbl.get("caption") or tbl.get("title")
                                    page_num = tbl.get("page_number", None)
                                    ui.label(_("Page: {page}").format(page=str(page_num))).classes(
                                        "text-xs font-semibold text-gray-400"
                                    )
                                    ui.label(caption).classes(
                                        "text-xs font-semibold text-gray-400"
                                    )
                                    rows_data = [
                                        r
                                        for r in (tbl.get("rows") or tbl.get("data") or [])
                                        if isinstance(r, dict)
                                    ]
                                    # Union of keys in first-appearance order — the
                                    # extractor sometimes omits keys in single rows;
                                    # first-row-only headers would blank those cells.
                                    headers: list = []
                                    for _r in rows_data:
                                        for _k in _r.keys():
                                            if _k not in headers:
                                                headers.append(_k)
                                    # No key shared by all rows → not a real grid but
                                    # extracted form-field pairs (each "row" = its own
                                    # label/value set). Render as Feld/Wert list.
                                    _is_form_pairs = len(rows_data) > 1 and not set(
                                        rows_data[0].keys()
                                    ).intersection(*[set(r.keys()) for r in rows_data[1:]])
                                    if _is_form_pairs:
                                        with ui.element("div").classes("dl-table dl-actions w-full"):
                                            ui.table(
                                                columns=[
                                                    {"name": "feld", "label": _("Field"), "field": "feld", "align": "left", "style": "width:45%"},
                                                    {"name": "wert", "label": _("Value"), "field": "wert", "align": "left", "style": "width:55%"},
                                                ],
                                                rows=[
                                                    {"feld": str(_k), "wert": str(_v)}
                                                    for _r in rows_data
                                                    for _k, _v in _r.items()
                                                ],
                                            ).classes("w-full").props("flat dense dark")
                                    elif headers and rows_data:
                                        with ui.element("div").style("overflow-x:auto; max-width:100%; display:block"):
                                            with ui.element("div").classes("dl-table"):
                                                ui.table(
                                                    columns=[
                                                        {
                                                            "name": str(h),
                                                            "label": str(h),
                                                            "field": str(h),
                                                            "align": "left",
                                                            "sortable": True,
                                                        }
                                                        for h in headers
                                                    ],
                                                    rows=rows_data,
                                                ).props("flat dense dark")
                                    else:
                                        raw = tbl.get("text") or ""
                                        if raw:
                                            ui.label(raw).classes(
                                                "text-xs text-gray-300 whitespace-pre-wrap"
                                            )
                                        else:
                                            ui.label(_("(empty table)")).classes(
                                                "text-xs text-gray-500 italic"
                                            )
                                    if i < len(tables) - 1:
                                        ui.separator().classes("my-1")
                            else:
                                ui.label(_("No tables detected.")).classes(
                                    "text-sm text-gray-500"
                                )

                # ── Bilder ────────────────────────────────────────────────────
                if pictures:
                    with ui.tab_panel("bilder").style(
                        "padding:0; height:100%; overflow:hidden;"
                    ):
                        with ui.scroll_area().style("height:100%; width:100%;"):
                            _render_pictures(doc.id, pictures, file_url)

        # ── Right: PDF viewer ─────────────────────────────────────────────────
        with _splitter.after:
            ui.html(
                f'<object class="dl-pdf-obj" data="{file_url}" type="application/pdf"'
                f' width="100%" height="100%"'
                f' style="border:none;position:absolute;top:0;left:0;'
                f'width:100%;height:100%;">'
                f'<p style="color:var(--c-text-muted);padding:1rem;">'
                f"{_("PDF cannot be displayed.")}</p>"
                f"</object>",
                sanitize=False,
            )


def _render_content(
    result: DocumentResult,
    file_url: str,
    dlg,
    related_refs: list | None = None,
    related_docs: dict | None = None,
    navigate_fn=None,
    open_cluster_fn=None,
    open_similar_fn=None,
    pin_fn=None,
    is_pinned: bool = False,
) -> None:
    _ = get_translator()
    doc = result.document

    with (
        ui.card()
        .classes("w-full h-full rounded-none bg-gray-900 p-0 gap-0")
        .style("display:flex; flex-direction:column;")
    ):
        # ── Header ────────────────────────────────────────────────────────────
        with (
            ui.row()
            .classes(
                "dl-header w-full items-start justify-between bg-gray-800"
                " border-b border-gray-700 px-4 py-3 gap-2"
            )
            .style("flex-shrink:0;")
        ):
            with ui.column().classes("flex-1 gap-1 overflow-hidden"):
                with ui.row().classes("items-center gap-2"):
                    ui.label(result.display_title).classes(
                        "text-base font-bold text-gray-100 leading-tight"
                    ).style("word-break:break-word;")
                    ui.label(f"#{doc.id}").classes("text-sm text-gray-500")
                with ui.row().classes("flex-wrap gap-2 items-center"):
                    if doc.correspondent:
                        with ui.row().classes("items-center gap-1"):
                            ui.icon("person", size="xs").classes("text-gray-400")
                            ui.label(doc.correspondent).classes("text-xs text-gray-300")
                    if doc.document_type:
                        with ui.row().classes("items-center gap-1"):
                            ui.icon("description", size="xs").classes("text-gray-400")
                            ui.label(doc.document_type).classes("text-xs text-gray-300")
                    if result.display_date:
                        with ui.row().classes("items-center gap-1"):
                            ui.icon("calendar_today", size="xs").classes(
                                "text-gray-400"
                            )
                            ui.label(result.display_date).classes(
                                "text-xs text-gray-400"
                            )
                    # Score is PaperSage's own number, so it renders as muted
                    # text rather than as another chip competing with the tags.
                    if settings.show_relevance_scores and result.relevance is not None:
                        ui.label(
                            _("Relevance: {score:.0%}").format(score=result.relevance)
                        ).classes("text-xs text-gray-400")
                    for tag in sorted(doc.tags):
                        tag_chip(tag)
            with ui.row().classes(
                "dl-header-btns self-start mt-1 flex-shrink-0 items-center gap-1"
            ):
                # Same treatment as the card action icons: neutral at rest,
                # the accent only for "pinned", which is an active selection.
                if open_cluster_fn and cross_ref_index.has_related(doc.id):
                    ui.button(
                        icon="hub",
                        on_click=lambda _id=doc.id: open_cluster_fn(_id),
                    ).props("flat dark dense").classes("card-action-btn").tooltip(
                        _("Cross-reference cluster")
                    )
                # Always offered, unlike the cluster button: whether neighbours
                # exist is only known after measuring, and hiding the control
                # when the answer is "none" would mean measuring on every open.
                if open_similar_fn:
                    ui.button(
                        icon="travel_explore",
                        on_click=lambda _id=doc.id: open_similar_fn(_id),
                    ).props("flat dark dense").classes("card-action-btn").tooltip(
                        _("Similar documents")
                    )
                if pin_fn:
                    _pin_state = [is_pinned]
                    def _do_pin(ps=_pin_state, r=result):
                        pin_fn(r)
                        ps[0] = not ps[0]
                        _pin_btn.classes(
                            remove="is-pinned",
                            add="is-pinned" if ps[0] else "",
                        )
                    _pin_btn = (
                        ui.button(icon="push_pin", on_click=_do_pin)
                        .props("flat dark dense")
                        .classes("card-action-btn" + (" is-pinned" if is_pinned else ""))
                        .tooltip(_("Pinned — unpin") if is_pinned else _("Pin"))
                    )
                with ui.element("div").classes("dl-pdf-btn"):
                    ui.button(
                        "PDF", icon="picture_as_pdf",
                        on_click=lambda: ui.run_javascript(f"window.open('{file_url}', '_blank')"),
                    ).props("flat dark dense").classes("text-gray-400 text-xs")

                # The document in Paperless itself (edit metadata, notes,
                # permissions) — a real link, so middle-click works too.
                _pl_url = paperless_links.document_url(doc.id)
                if _pl_url:
                    with ui.button(color=None).props(
                        f'flat dark dense href="{_html.escape(_pl_url)}" target="_blank" rel="noopener" '
                        'aria-label="Paperless-ngx"'
                    ).classes("card-action-btn"):
                        ui.html(paperless_leaf_svg(18), sanitize=False)
                        ui.tooltip(_("Open in Paperless-ngx"))

                async def _confirm_reingest() -> str | None:
                    """The reading hint to re-ingest with ("" = none), or None on cancel."""
                    from services import ingest_hints

                    with ui.dialog() as cdlg, ui.card().style(
                        "background:var(--c-surface); width:min(92vw,480px);"
                    ):
                        ui.label(
                            _("Re-ingest document #{id}?").format(id=doc.id)
                        ).classes("text-base font-semibold").style("color:var(--c-text)")
                        ui.label(_(
                            "Its extraction and search index are deleted and built again "
                            "from the PDF. Every page goes through the vision model once "
                            "more, which can take a few minutes."
                        )).classes("text-sm w-full").style("color:var(--c-text-2)")
                        hint_in = (
                            ui.textarea(
                                label=_("Hint for the vision model (optional)"),
                                placeholder=_(
                                    "e.g. The blood pressure values are handwritten; "
                                    "the second one reads 210/80, not 210/180."
                                ),
                                value=ingest_hints.get_hint(doc.id),
                            )
                            .props(f"dark outlined autogrow maxlength={ingest_hints.MAX_CHARS} counter")
                            .classes("w-full")
                        )
                        ui.label(_(
                            "Tell the model what it misread and how to read it. The hint "
                            "stays with the document and is used on every later "
                            "re-ingest too; clear the field to remove it."
                        )).classes("text-xs w-full").style("color:var(--c-text-muted)")
                        with ui.row().classes("w-full justify-end gap-2"):
                            ui.button(_("Cancel"), on_click=lambda: cdlg.submit(None)).props(
                                "flat dense"
                            )
                            ui.button(
                                _("Re-ingest"),
                                on_click=lambda: cdlg.submit((hint_in.value or "").strip()),
                            ).props("unelevated dense color=primary")
                    answer = await cdlg
                    cdlg.delete()
                    return answer

                async def _reingest() -> None:
                    """Re-run extraction+embedding for this document (fix bad ingests)."""
                    hint = await _confirm_reingest()
                    if hint is None:
                        return
                    _id = doc.id
                    from pipelines.delete import delete_document
                    from pipelines.ingest import ingest_document
                    from services import ingest_hints
                    from services.clients import (
                        chroma as _chroma,
                        thumbnail_service as _thumb,
                    )
                    from services.session_auth import get_session_token
                    from services.vision import build_vision_client
                    from nicegui import app as ng_app

                    # Vision client from the signed-in user's model registry.
                    _vision = build_vision_client(
                        ng_app.storage.user.get("paperless_user", ""),
                        get_session_token() or "",
                    )

                    hint = ingest_hints.set_hint(
                        _id, hint, user=ng_app.storage.user.get("paperless_user", "")
                    )
                    _note = ui.notification(
                        _("Re-ingesting document #{id} …").format(id=_id),
                        spinner=True, timeout=None, type="ongoing",
                    )
                    try:
                        await delete_document(_id, _chroma, sidecar_service, _thumb)
                        await ingest_document(
                            _id, paperless, _chroma, _vision, sidecar_service, _thumb,
                            hint=hint,
                        )
                        _note.dismiss()
                        ui.notify(_("#{id} re-ingested.").format(id=_id), type="positive")
                        dlg.close()
                    except Exception as exc:
                        _note.dismiss()
                        ui.notify(
                            _("Error during re-ingest: {err}").format(err=exc),
                            type="negative",
                        )

                # Debug mode (admin area), admins only: everything kept about
                # this document as a zip (`services/doc_debug.py`).
                from services import doc_debug
                from services.admin import current_is_admin

                if current_is_admin() and doc_debug.enabled():
                    ui.button(
                        icon="bug_report",
                        on_click=lambda _id=doc.id: ui.download.from_url(f"/api/admin/doc-debug/{_id}"),
                    ).props("flat dark dense").classes("card-action-btn").tooltip(
                        _("Download debug data (zip)")
                    )

                ui.button(
                    icon="refresh",
                    on_click=_reingest,
                ).props("flat dark dense").classes("text-gray-400").tooltip(
                    _("Re-ingest (extraction + embedding)")
                )
                ui.button(icon="close", on_click=dlg.close).props("flat dark dense").classes("text-gray-400")

        # ── Body ──────────────────────────────────────────────────────────────
        render_document_body(result, file_url, related_refs=related_refs, related_docs=related_docs, navigate_fn=navigate_fn)


#: Related documents shown per reference before "Show all": a direct debit's
#: mandate reference links every invoice of the sender.
RELATED_SHOWN = 5


def _related_list(_, ids: list[int], related_docs: dict, value: str, navigate_fn) -> None:
    """The documents sharing one reference: the newest `RELATED_SHOWN`, the
    rest behind "Show all", and the browser filtered to the reference."""
    from urllib.parse import urlencode

    from services.cross_ref_index import _normalise

    docs = sorted((related_docs[i] for i in ids if related_docs.get(i)),
                  key=lambda d: str(d.created or ""), reverse=True)
    if not docs:
        return

    def _row(d) -> None:
        with ui.row().classes("items-center gap-1 flex-nowrap").style("min-width:0;max-width:100%"):
            lbl = ui.label(f"#{d.id}").style(
                "font-size:11px;color:var(--c-accent-text);font-family:monospace;font-weight:600;"
                "cursor:pointer;text-decoration:underline;flex-shrink:0")
            if navigate_fn:
                lbl.on("click", lambda m=d.id: navigate_fn(m))
            ui.label((d.title or "?")[:40]).style(
                "font-size:11px;color:var(--c-text-muted);white-space:nowrap;overflow:hidden;"
                "text-overflow:ellipsis;min-width:0")

    box_style = "margin-top:4px;margin-left:8px;display:flex;flex-wrap:wrap;gap:6px 16px;"
    with ui.element("div").style(box_style):
        for d in docs[:RELATED_SHOWN]:
            _row(d)
    rest = docs[RELATED_SHOWN:]
    if not rest:
        return
    more = ui.element("div").style(box_style)
    more.set_visibility(False)
    with more:
        for d in rest:
            _row(d)
    with ui.row().classes("items-center gap-3").style("margin:2px 0 0 8px"):
        toggle = ui.label(_("Show all {n}").format(n=len(docs))).style(
            "font-size:11px;color:var(--c-accent-text);cursor:pointer")

        def _flip() -> None:
            more.set_visibility(not more.visible)
            toggle.set_text(_("Show fewer") if more.visible else _("Show all {n}").format(n=len(docs)))

        toggle.on("click", _flip)
        key = _normalise(value)
        if key:
            ui.link(_("Open in the browser"), "/browser?" + urlencode([("r", key)])).style(
                "font-size:11px;color:var(--c-accent-text)")
