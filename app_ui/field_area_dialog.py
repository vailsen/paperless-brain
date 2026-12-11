"""Draw where a field rule's value is printed (docs/field-rules-plan.md).

The user picks a reference document from the rule's scope, turns to the page
and draws around the value — freehand, any shape. The stroke is kept as a
polygon in page fractions (`field_rules.simplify_shape`), so it fits every
page size; then the user says whether it holds on that page only, the last
page or every page.

Below the page the dialog shows what the area holds on the document in view,
read from the PDF's own text layer — the same reading the rule uses — so the
user can flip through other documents and see the area still fits.

The page is the access-checked render (`/api/doc-image`), the words come
through `doc_image_service.fetch_source` with the user's token: nothing here
reaches a document the user cannot open.
"""

from __future__ import annotations

import asyncio
import html

from nicegui import ui

from i18n import get_translator
from services import field_rules as fr

#: The text layers read in this process: (doc id, page) → [Word].
_WORDS: dict[tuple[int, int], list] = {}
_WORDS_MAX = 48

_JS = """<script>
(function(){
  if(window.__pbFrDraw)return;window.__pbFrDraw=1;
  // One delegated listener: ui.html's sanitizer would strip inline handlers,
  // and the page's content is replaced on every page turn.
  document.addEventListener('pointerdown',function(e){
    var box=e.target.closest&&e.target.closest('.pb-fr-draw');
    if(!box||e.button>0)return;
    var img=box.querySelector('img'), svg=box.querySelector('svg');
    if(!img||!svg)return;
    e.preventDefault();
    try{box.setPointerCapture(e.pointerId);}catch(_){}
    var r=img.getBoundingClientRect(), pts=[];
    var path=svg.querySelector('path.cur');
    function at(ev){return [Math.min(1,Math.max(0,(ev.clientX-r.left)/r.width)),
                            Math.min(1,Math.max(0,(ev.clientY-r.top)/r.height))];}
    function draw(close){path.setAttribute('d','M'+pts.map(function(p){return p[0].toFixed(4)+' '+p[1].toFixed(4);})
      .join(' L')+(close?' Z':''));}
    var old=svg.querySelector('path.shape'); if(old)old.style.display='none';
    pts.push(at(e)); draw(false);
    function move(ev){var p=at(ev),q=pts[pts.length-1];
      if(Math.abs(p[0]-q[0])+Math.abs(p[1]-q[1])>0.003){pts.push(p);draw(false);}}
    function up(){box.removeEventListener('pointermove',move);box.removeEventListener('pointerup',up);
      box.removeEventListener('pointercancel',up);
      if(pts.length<3){path.setAttribute('d','');if(old)old.style.display='';return;}
      draw(true);
      box.dispatchEvent(new CustomEvent('pbshape',{detail:pts}));}
    box.addEventListener('pointermove',move);box.addEventListener('pointerup',up);
    box.addEventListener('pointercancel',up);
  });
})();
</script>"""

_CSS = (
    ".pb-fr-draw{position:relative;width:100%;touch-action:none;user-select:none;cursor:crosshair;"
    "border:1px solid var(--c-border);border-radius:4px;overflow:hidden;background:#fff}"
    ".pb-fr-draw img{display:block;width:100%;height:auto;pointer-events:none;-webkit-user-drag:none}"
    ".pb-fr-draw svg,.pb-fr-thumb svg{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}"
    ".pb-fr-draw path,.pb-fr-thumb path{fill:var(--c-accent-soft,rgba(53,99,217,.12));stroke:var(--c-accent,#3563d9);stroke-width:2px;"
    "vector-effect:non-scaling-stroke;stroke-linejoin:round}"
    ".pb-fr-thumb{position:relative;width:170px;border:1px solid var(--c-border);border-radius:4px;"
    "overflow:hidden;background:#fff;flex-shrink:0}"
    ".pb-fr-thumb img{display:block;width:100%;height:auto}"
    ".pb-fr-area-card{background:var(--c-surface);width:min(96vw,980px);max-width:980px;height:min(94vh,1100px);"
    "display:flex;flex-direction:column;overflow:hidden}"
    ".pb-fr-area-body{flex:1;min-height:0;overflow-y:auto;overflow-x:hidden;width:100%}"
    ".pb-fr-area-text{font-family:ui-monospace,monospace;font-size:12px;white-space:pre-wrap;"
    "overflow-wrap:anywhere;color:var(--c-text);border:1px solid var(--c-border);border-radius:6px;"
    "padding:6px 8px;background:var(--c-bg)}"
)


def shape_path(shape) -> str:
    """An SVG path (viewBox 0 0 1 1) for a stored shape."""
    pts = fr.region_shape(fr.Rule(region={"shape": shape})) if shape else None
    if not pts:
        return ""
    return "M" + " L".join(f"{x:.4f} {y:.4f}" for x, y in pts) + " Z"


def region_path(region: dict) -> str:
    """The area of a region (drawn, or an older band) as an SVG path."""
    pts = fr.region_shape(fr.Rule(region=region or {}))
    if not pts:
        return ""
    return "M" + " L".join(f"{x:.4f} {y:.4f}" for x, y in pts) + " Z"


def thumb_html(doc_id: int, page: int, path: str) -> str:
    """A small page with the area on it, for the rule editor."""
    return (f'<div class="pb-fr-thumb"><img src="/api/doc-image/{int(doc_id)}/{int(page)}?s=1" alt="">'
            f'<svg viewBox="0 0 1 1" preserveAspectRatio="none"><path d="{html.escape(path)}"/></svg></div>')


def _page_html(doc_id: int, page: int, path: str) -> str:
    return (f'<img src="/api/doc-image/{int(doc_id)}/{int(page)}" alt="" draggable="false">'
            f'<svg viewBox="0 0 1 1" preserveAspectRatio="none">'
            f'<path class="shape" d="{html.escape(path)}"/><path class="cur" d=""/></svg>')


def install() -> None:
    """The drawing script and styles — call while the page is built: a
    script added from an event handler later never runs."""
    ui.add_head_html(_JS)
    ui.add_css(_CSS)


async def page_words(doc_id: int, page: int, token: str) -> list | None:
    """The text layer of one page for the user behind `token`; None when the
    user cannot open the document, [] for a page without a layer."""
    from services import citations, doc_image_service

    key = (doc_id, page)
    src = await doc_image_service.fetch_source(doc_id, token)  # the access check, every time
    if src is None:
        return None
    if key in _WORDS:
        return _WORDS[key]
    pdf = src[1]

    def read() -> list:
        with doc_image_service.pdfium_lock:
            return citations.pdf_words(pdf, page)

    try:
        words = await asyncio.to_thread(read) if pdf else []
    except Exception:  # noqa: BLE001 — unreadable layer: the picture alone
        words = []
    if len(_WORDS) >= _WORDS_MAX:
        _WORDS.pop(next(iter(_WORDS)))
    _WORDS[key] = words
    return words


async def draw_area(page_client, *, docs: list, token: str, region: dict,
                    rule: fr.Rule) -> dict | None:
    """Open the drawing dialog. `docs`: the documents of the rule's scope,
    newest first. Returns the new region, {} when the user removed it, None
    on cancel. `rule` is the rule as the form says (pattern, extract) — the
    dialog shows what it would take from the area."""
    _ = get_translator()
    by_id = {d.id: d for d in docs}
    region = dict(region or {})
    start_doc = int(region.get("ref_doc") or 0)
    if start_doc not in by_id:
        start_doc = docs[0].id if docs else 0
    start_page = int(region.get("ref_page") or 0) or (int(region.get("page") or 0) if int(
        region.get("page") or 0) > 0 else 1)
    st = {"doc": start_doc, "page": max(1, start_page),
          "shape": list(region.get("shape") or []),
          "drawn_page": int(region.get("ref_page") or 0) or None,
          "band": None if region.get("shape") else ({k: region[k] for k in ("top", "bottom") if k in region} or None)}

    def _pages() -> int:
        d = by_id.get(st["doc"])
        return int(getattr(d, "page_count", 0) or 0) or 1

    def _path() -> str:
        if st["shape"]:
            return shape_path(st["shape"])
        if st["band"]:
            return region_path(st["band"])
        return ""

    with page_client.content, ui.dialog().props("persistent") as dlg, ui.card().classes("pb-fr-area-card"):
        with ui.row().classes("w-full items-center no-wrap"):
            ui.label(_("Where is the value printed?")).classes("text-base font-semibold flex-1").style(
                "color:var(--c-text)")
            ui.button(icon="close", on_click=lambda: dlg.submit(None)).props("flat dense round size=sm")
        with ui.element("div").classes("pb-fr-area-body"):
            with ui.column().classes("w-full gap-2"):
                if not docs:
                    ui.label(_("No document in the rule's scope. Widen “Which documents?” first.")).classes(
                        "text-sm").style("color:var(--c-warn)")
                opts = {d.id: f"{d.title} (#{d.id})" for d in docs}
                doc_sel = ui.select(opts, value=st["doc"] or None, with_input=True,
                                    label=_("Reference document")).props(
                    "outlined dense input-debounce=150").classes("w-full")
                ui.label(_(
                    "Pick a document that shows the value, then draw around it with the mouse or a finger. "
                    "Turn to other documents to check that the area fits them too."
                )).classes("text-xs w-full").style("color:var(--c-text-muted)")
                with ui.row().classes("w-full items-center gap-2 no-wrap"):
                    prev_btn = ui.button(icon="chevron_left").props("flat dense round size=sm")
                    page_lbl = ui.label("").classes("text-sm").style("color:var(--c-text-2)")
                    next_btn = ui.button(icon="chevron_right").props("flat dense round size=sm")
                    ui.element("div").style("flex:1")
                    clear_btn = ui.button(_("Clear drawing"), icon="backspace").props("flat dense no-caps size=sm")
                with ui.row().classes("w-full gap-3 items-start").style("flex-wrap:wrap"):
                    with ui.element("div").style("flex:1 1 420px;min-width:0;max-width:640px"):
                        draw = ui.element("div").classes("pb-fr-draw")
                        with draw:
                            page_view = ui.html("", sanitize=False)
                    with ui.column().classes("gap-2").style("flex:1 1 240px;min-width:0"):
                        ui.label(_("Applies to")).classes("text-xs font-semibold").style("color:var(--c-text-2)")
                        scope_radio = ui.radio({}, value=None).props("dense").classes("text-sm")
                        ui.label(_("In this area on this page")).classes("text-xs font-semibold mt-2").style(
                            "color:var(--c-text-2)")
                        area_box = ui.html("", sanitize=False).classes("w-full")
        with ui.row().classes("w-full justify-end gap-2 pt-2"):
            ui.button(_("Cancel"), on_click=lambda: dlg.submit(None)).props("flat dense")
            if region:
                ui.button(_("Remove area"), on_click=lambda: dlg.submit({})).props("flat dense")
            use_btn = ui.button(_("Use this area"), on_click=lambda: dlg.submit("use")).props(
                "unelevated dense color=primary")

    def _scope_opts() -> None:
        n = st["drawn_page"] or st["page"]
        opts = {n: _("Only on page {n}").format(n=n)}
        if n == _pages() and n > 1:
            opts[fr.REGION_LAST] = _("Only on the last page")
        opts[fr.REGION_ANY] = _("On every page")
        cur = scope_radio.value
        scope_radio.options = opts
        if cur not in opts:
            old = int(region.get("page") or 0)
            cur = old if old in opts and region.get("shape") else n
        scope_radio.set_value(cur)
        scope_radio.update()
        has = bool(st["shape"] or st["band"])
        scope_radio.set_enabled(has)
        use_btn.set_enabled(bool(st["shape"] or st["band"]))
        clear_btn.set_visibility(bool(st["shape"] or st["band"]))

    async def _area_text() -> None:
        if not st["doc"]:
            area_box.set_content("")
            return
        words = await page_words(st["doc"], st["page"], token)
        if words is None:
            msg = _("This document cannot be opened.")
        elif not words:
            msg = _("This page has no text layer — the rule cannot read it here.")
        elif not (st["shape"] or st["band"]):
            msg = _("Draw around the value.")
        else:
            probe = fr.Rule.from_dict(rule.to_dict())
            probe.region = {"page": 0, "shape": st["shape"]} if st["shape"] else {"page": 0, **(st["band"] or {})}
            lines = fr.area_lines(words, fr.region_shape(probe))
            if not lines:
                msg = _("No text inside the area on this page.")
            elif probe.by_area:
                vals = fr.area_terms(lines) if probe.extract == fr.EXTRACT_TERMS else ["\n".join(lines)]
                return area_box.set_content("".join(
                    f'<div class="pb-fr-area-text" style="margin-bottom:4px">{html.escape(v)}</div>'
                    for v in vals))
            else:
                found: list[str] = []
                try:
                    rx = fr.compile_pattern(probe.pattern)
                    for m in rx.finditer(" ".join(lines)):
                        v = fr.canonical(probe.pattern, m, as_found=probe.as_found)
                        if v not in found:
                            found.append(v)
                except Exception:  # noqa: BLE001 — no pattern yet
                    found = []
                head = (f'<div class="text-xs" style="color:var(--c-text-2);margin-bottom:4px">'
                        f'{html.escape(_("Pattern found: {v}").format(v=", ".join(found)) if found else _("The pattern is not in the area here."))}'
                        f'</div>') if probe.pattern.slots or probe.pattern.regex else ""
                return area_box.set_content(
                    head + f'<div class="pb-fr-area-text">{html.escape(chr(10).join(lines))}</div>')
        area_box.set_content(f'<div class="text-xs" style="color:var(--c-text-muted)">{html.escape(msg)}</div>')

    async def _show() -> None:
        n = _pages()
        st["page"] = min(max(1, st["page"]), n)
        page_lbl.set_text(_("Page {p} of {n}").format(p=st["page"], n=n))
        prev_btn.set_enabled(st["page"] > 1)
        next_btn.set_enabled(st["page"] < n)
        page_view.set_content(_page_html(st["doc"], st["page"], _path()) if st["doc"] else "")
        _scope_opts()
        await _area_text()

    async def _turn(delta: int) -> None:
        st["page"] += delta
        await _show()

    async def _pick(e) -> None:
        if e.value:
            st["doc"] = int(e.value)
            await _show()

    async def _shape(e) -> None:
        pts = (e.args or {}).get("detail") if isinstance(e.args, dict) else e.args
        shape = fr.simplify_shape(pts or [])
        if not shape:
            return
        st["shape"], st["band"] = shape, None
        st["drawn_page"] = st["page"]
        page_view.set_content(_page_html(st["doc"], st["page"], _path()))
        scope_radio.set_value(None)  # the new page's default
        _scope_opts()
        await _area_text()

    async def _clear() -> None:
        st["shape"], st["band"], st["drawn_page"] = [], None, None
        await _show()

    prev_btn.on_click(lambda: _turn(-1))
    next_btn.on_click(lambda: _turn(1))
    clear_btn.on_click(_clear)
    doc_sel.on_value_change(_pick)
    draw.on("pbshape", _shape, ["detail"])

    dlg.open()
    await _show()
    choice = await dlg
    out_page = scope_radio.value
    try:
        dlg.delete()
    except ValueError:
        return None
    if choice is None:
        return None
    if choice == {}:
        return {}
    if not (st["shape"] or st["band"]):
        return {}
    out: dict = {"page": int(out_page if out_page is not None else 0)}
    if st["shape"]:
        out["shape"] = st["shape"]
        out["ref_doc"] = st["doc"]
        out["ref_page"] = st["drawn_page"] or st["page"]
    else:
        out.update(st["band"] or {})
        if region.get("ref_doc"):
            out["ref_doc"], out["ref_page"] = region["ref_doc"], region.get("ref_page") or st["page"]
    return out

