"""The reading part of the dashboard's documents card and the reading dialog
(docs/hybrid-ingestion-plan.md, "Ingestion control"). "Reading" is the UI's
word for ingestion: what PaperlessBrain does with a document is read it.

It says what waits — in the inbox, in the reading queue, outdated, to be taken
out of the index — and what runs. Its "Overview" opens the dialog at any time:
every document the user can see, new, outdated or read (how, with which version
and profile, when), and — with the re-ingest grant — any read one ticked to be
read again. The user ticks what is
read and with which profile, and sees how long it will take. The run itself is
`pipelines.ingest_job`; this only draws it. Everything listed is the user's own
view of Paperless.
"""

from __future__ import annotations

import asyncio
import html
import logging
import time

from nicegui import ui

log = logging.getLogger(__name__)

_RESIZABLE_CSS = """
@media (hover: hover) and (pointer: fine) {
  .q-dialog__inner--minimized > .pb-resizable { resize: both; overflow: auto; min-width: 560px; min-height: 420px; }
}
"""

#: The size the user dragged the dialog to sticks: any redraw (a tick, a sort)
#: rewrote the card's style and snapped it back. Kept per device.
_RESIZABLE_JS = """<script>
(() => {
  if (window.__pbResizable || !matchMedia('(hover: hover) and (pointer: fine)').matches) return;
  window.__pbResizable = true;
  const KEY = 'pb-reading-dialog-size';
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(KEY) || '{}') || {}; } catch (e) { saved = {}; }
  const seen = new WeakSet();
  function apply(el) {
    if (saved.w && el.style.width !== saved.w) el.style.width = saved.w;
    if (saved.h && el.style.height !== saved.h) el.style.height = saved.h;
  }
  function watch(el) {
    if (seen.has(el)) return;
    seen.add(el);
    apply(el);
    new MutationObserver(() => {
      // A px size is the user's drag; anything else is a redraw resetting it.
      let changed = false;
      for (const [k, prop] of [['w', 'width'], ['h', 'height']]) {
        const v = el.style[prop];
        if (v.endsWith('px')) { if (saved[k] !== v) { saved[k] = v; changed = true; } }
      }
      if (changed) localStorage.setItem(KEY, JSON.stringify(saved));
      apply(el);
    }).observe(el, {attributes: true, attributeFilter: ['style']});
  }
  new MutationObserver(() => document.querySelectorAll('.pb-resizable').forEach(watch))
    .observe(document.body, {childList: true, subtree: true});
})();
</script>"""

_THUMB_SLOT = r"""
<q-td :props="props" style="width:56px">
  <img :src="props.row.thumb" loading="lazy" alt=""
       :data-pb-doc="props.row.id" :data-pb-pages="props.row.pages || 1" :data-pb-title="props.row.title"
       style="height:58px;width:44px;object-fit:cover;border-radius:4px;border:1px solid var(--c-border);display:block"
       onerror="this.style.visibility='hidden'"/>
</q-td>
"""


#: The title opens the document dialog (`data-pb-open`, see `ingestion_section`).
_TITLE_SLOT = r"""
<q-td :props="props" style="white-space:normal;min-width:10rem">
  <a class="pb-doc-link" href="#" :data-pb-open="props.row.id">{{ props.row.title || ('#' + props.row.id) }}</a>
</q-td>
"""

#: A click on any `data-pb-open` link — the overview's titles, the run view's
#: documents — asks the page to open that document (event `pb_ingest_doc`).
_OPEN_DOC_JS = """<script>
(() => {
  if (window.__pbIngestDoc) return;
  window.__pbIngestDoc = true;
  document.addEventListener('click', (e) => {
    const a = e.target.closest && e.target.closest('[data-pb-open]');
    if (!a) return;
    e.preventDefault();
    e.stopPropagation();
    emitEvent('pb_ingest_doc', a.dataset.pbOpen);
  }, true);
})();
</script>"""


#: The run view's document box keeps the newest document in view while the
#: run goes on: sideways the axis' right end, down the last begun row. Each
#: way lets go when the user scrolls away and follows again once the newest
#: is back in view.
_FOLLOW_NEWEST_JS = """<script>
(() => {
  if (window.__pbFollowNewest) return;
  window.__pbFollowNewest = true;
  const seen = new WeakSet();
  const BEGUN = '.pb-rv-row.is-reading,.pb-rv-row.is-embedding,.pb-rv-row.is-queued,.pb-rv-row.is-done,.pb-rv-row.is-failed';
  function newest(el) { const r = el.querySelectorAll(BEGUN); return r.length ? r[r.length - 1] : null; }
  function shown(el, row) {
    const b = el.getBoundingClientRect(), r = row.getBoundingClientRect();
    return r.top >= b.top - 1 && r.bottom <= b.bottom + 1;
  }
  function watch(el) {
    if (seen.has(el)) return;
    seen.add(el);
    let h = true, v = true, autoUntil = 0;
    el.addEventListener('scroll', () => {
      if (performance.now() < autoUntil) return;
      h = el.scrollLeft + el.clientWidth >= el.scrollWidth - 8;
      const row = newest(el);
      v = !row || shown(el, row);
    }, {passive: true});
    new MutationObserver(() => {
      if (h && el.scrollWidth > el.clientWidth) {
        const right = el.scrollWidth - el.clientWidth;
        if (Math.abs(el.scrollLeft - right) > 1) { autoUntil = performance.now() + 150; el.scrollLeft = right; }
      }
      const row = newest(el);
      if (v && row && !shown(el, row)) {
        const b = el.getBoundingClientRect(), r = row.getBoundingClientRect();
        autoUntil = performance.now() + 150;
        el.scrollTop += r.bottom > b.bottom ? r.bottom - b.bottom + 8 : r.top - b.top - 8;
      }
    }).observe(el, {childList: true, subtree: true});
  }
  new MutationObserver(() => document.querySelectorAll('.pb-rv-follow').forEach(watch))
    .observe(document.body, {childList: true, subtree: true});
})();
</script>"""


_PROFILE_SLOT = r"""
<q-td :props="props" style="min-width:9rem">
  <q-select dense borderless options-dense emit-value map-options
            :options="props.row.profile_opts" :model-value="props.row.profile"
            @update:model-value="v => $parent.$emit('pb_profile', {id: props.row.id, profile: v})" />
</q-td>
"""


def _profile_names(_) -> dict[str, str]:
    from services import ingest_profiles as ip

    shipped = {"hybrid": _("Hybrid"), "vision": _("Vision only")}
    return {p.id: (shipped.get(p.id, p.name) if p.builtin else p.name) for p in ip.all_profiles()}


def _read_txt(_, r: dict) -> str:
    """How a document was read, one line: version, path, profile, scan."""
    from services.scan_quality import RESCAN_BELOW

    parts = [f"v{r.get('version', '?')}"]
    if r.get("extractor") == "hybrid":
        vp, pages = r.get("vision_pages") or 0, r.get("pages") or 0
        parts.append(_("Hybrid · {v} of {n} pages by vision").format(v=vp, n=pages) if vp
                     else _("Hybrid"))
    else:
        parts.append(_("Vision only"))
    # The profile only when it says more than the path: "Hybrid · Hybrid" and
    # "Vision only · Default" (the name before profiles had ids) repeated it.
    prof = (r.get("profile_name") or "").strip()
    if prof and prof.casefold() not in {"hybrid", "vision only", "default", _("Vision only").casefold()}:
        parts.append(_("profile {name}").format(name=prof))
    if r.get("outdated"):
        parts.append(_("outdated"))
    sc = r.get("scan_score")
    if isinstance(sc, (int, float)) and sc < RESCAN_BELOW:
        parts.append(_("rescan recommended"))
    return " · ".join(parts)


def ingestion_section(_, username: str, token: str, open_doc=None, on_counts=None) -> None:
    """Drawn into the current slot (the dashboard's documents card): one line per
    thing that waits with its number and button, the running run, its log. The
    inbox, the queue, "Overview" and "Reading run" are always there, even when
    empty. `open_doc(id)`
    (async) opens a document's dialog — the titles in the overview and the run
    view are links to it. `on_counts()` is called with every new list."""
    from pipelines import ingest_job, reingest
    from services.clients import get_session_paperless

    granted = reingest.granted(username)
    st: dict = {"cands": None, "loading": False, "seq": -1, "finished": -1}
    ui.add_css(_RESIZABLE_CSS)   # the dialog's resize corner (open_ingest_dialog)
    ui.add_body_html(_RESIZABLE_JS)
    ui.add_body_html(_FOLLOW_NEWEST_JS)
    if open_doc is not None:
        async def _open_doc(e) -> None:
            try:
                doc_id = int(e.args if not isinstance(e.args, (list, tuple)) else e.args[0])
            except (TypeError, ValueError, IndexError):
                return
            await open_doc(doc_id)

        ui.on("pb_ingest_doc", _open_doc)
        ui.add_body_html(_OPEN_DOC_JS)

    # ── run view: the two lanes, the activity, every document; the log below ──
    from app_ui import ingest_run_view as rv

    ui.add_css(rv.RUN_VIEW_CSS)
    with ui.dialog().props("maximized-mobile") as log_dlg, ui.card().classes("pb-resizable").style(
        "width:min(1000px,96vw);max-width:98vw;height:min(840px,92dvh);max-height:96dvh;"
        "background:var(--c-surface);border:1px solid var(--c-border);padding:16px;"
        "display:flex;flex-direction:column;gap:10px;"
    ):
        with ui.row().classes("items-center w-full no-wrap"):
            ui.label(_("Reading run")).classes("text-gray-100 font-semibold")
            rv_summary = ui.label("").classes("text-xs").style("color:var(--c-text-muted);margin-left:8px")
            ui.element("div").style("flex:1")
            ui.button(icon="close", on_click=log_dlg.close).props("flat round dense").classes("text-gray-400")
        rv_lanes = ui.html("", sanitize=False).classes("w-full")
        rv_activity_label = ui.label(_("Activity, last 5 minutes")).classes("text-xs").style(
            "color:var(--c-text-muted)")
        rv_activity = ui.html("", sanitize=False).classes("w-full")
        rv_legend = ui.html("", sanitize=False).classes("w-full")
        # The documents scroll inside their own box, both ways, never the
        # dialog: down through a long run, sideways once its time axis widens
        # (ingest_run_view.WIDE_FROM). Sideways it follows the newest end
        # and the newest row until the user scrolls away (`pb-rv-follow`,
        # _FOLLOW_NEWEST_JS).
        with ui.element("div").classes("w-full pb-rv-follow").style(
                "flex:1 1 0;min-height:120px;overflow:auto"):
            rv_docs = ui.html("", sanitize=False).classes("w-full")
        with ui.expansion(_("Log"), icon="article").props("dense").classes("w-full").style("flex:none") as rv_log:
            log_scroll = ui.scroll_area().style("height:240px;width:100%;max-width:100%;overflow-x:hidden;")
            with log_scroll:
                log_col = ui.column().classes("gap-0 p-1 w-full").style("max-width:100%;")

    from app_ui.modules import BY_KEY, available, is_hidden

    small = "font-size:.75rem;padding:2px 10px"

    def _line(icon: str, label: str, button: str, tip: str = ""):
        """One line: icon, label, number, button. Its cells sit in the grid
        itself (display:contents), so numbers and buttons line up."""
        with ui.element("div").style("display:contents") as line:
            ui.icon(icon).style("color:var(--c-text-2)")
            ui.label(label).classes("text-sm min-w-0").style("color:var(--c-text);overflow-wrap:anywhere")
            number = ui.label("–").classes("text-sm font-semibold").style(
                "color:var(--c-text);text-align:right;font-variant-numeric:tabular-nums")
            btn = ui.button(button).props("outline dense no-caps").classes("w-full").style(small)
            if tip:
                btn.tooltip(tip)
        return line, number, btn

    with ui.column().classes("w-full gap-2").style("margin-top:14px"):
        status = ui.label("").classes("text-xs").style("color:var(--c-warn)")   # only when Paperless is away
        status.set_visibility(False)
        with ui.element("div").classes("w-full").style(
                "display:grid;grid-template-columns:auto minmax(0,1fr) auto auto;align-items:center;gap:8px 10px"):
            inbox_line, inbox_n, inbox_btn = _line("inbox", _("Document inbox"), _("Open"))
            inbox_line.set_visibility(available(BY_KEY["inbox"]) and not is_hidden("inbox"))
            _queue_line, new_n, new_btn = _line("auto_stories", _("Reading queue"), _("Read"))
            old_line, old_n, old_btn = _line("update", _("Read with an older version"), _("Update"))
            old_line.set_visibility(False)
        left_note = ui.label("").classes("text-xs").style("color:var(--c-text-muted)")
        left_note.tooltip(
            _("Deleted in Paperless, or back in the inbox. The documents in Paperless stay as they are."))
        left_note.set_visibility(False)
        with ui.row().classes("w-full items-center gap-2 mt-1"):
            over_btn = ui.button(_("Overview"), icon="fact_check").props("outline dense no-caps").style(small)
            ui.button(_("Reading run"), icon="timeline",
                      on_click=lambda: (log_dlg.open(), _paint_run(force=True))).props(
                "outline dense no-caps").style(small)
            stop_btn = ui.button(_("Stop"), icon="stop").props("flat dense no-caps").style(small)
            stop_btn.set_visibility(False)
        progress = ui.linear_progress(value=0, show_value=False).props("rounded color=primary").classes("mt-2")
        progress.set_visibility(False)
        run_line = ui.label("").classes("text-xs mt-1").style("color:var(--c-text-2)")
        run_line.set_visibility(False)
        # The last two minutes of the three lanes, small, while a run works;
        # a click opens the run view.
        mini = ui.html("", sanitize=False).classes("w-full mt-1").style("cursor:pointer;max-width:520px")
        mini.on("click", lambda: (log_dlg.open(), _paint_run(force=True)))
        mini.tooltip(_("Last 2 minutes, top to bottom: Docling · LLM · embedding"))
        mini.set_visibility(False)

    no_run = _("You have not started a reading run since the app last started. Earlier readings are in the "
               "overview, under “Reading history”.")

    def _paint_run(force: bool = False, j: dict | None = None) -> None:
        """The run view and the card's small activity strip."""
        from services import ingest_stats

        j = j or ingest_job.state(username)
        if not j.get("docs"):
            if force:   # a run is forgotten when the app restarts
                rv_docs.set_content(f'<div class="pb-rv-empty">{html.escape(no_run)}</div>')
                for el in (rv_lanes, rv_activity_label, rv_activity, rv_legend, rv_log):
                    el.set_visibility(False)
            return
        now = time.time()
        if j["running"] and j.get("samples"):
            mini.set_content(rv.activity_svg(_, j["samples"], span=120, width=520, compact=True, now=now))
        mini.set_visibility(bool(j["running"] and j.get("samples")))
        if not (force or log_dlg.value):
            return
        docs = j.get("docs") or []
        done = sum(1 for d in docs if d["state"] == "done")
        parts = [_("{done} of {total}").format(done=done, total=len(docs))]
        if j["running"] and j.get("eta"):
            parts.append(_("about {t} left").format(t=ingest_stats.format_duration(j["eta"], _)))
        if j.get("failed"):
            parts.append(_("{n} failed").format(n=j["failed"]))
        if not j["running"] and docs:
            parts.append(_("finished"))
        rv_summary.set_text(" · ".join(parts))
        rv_lanes.set_content(rv.lanes_html(_, j) if j["running"] else "")
        rv_lanes.set_visibility(bool(j["running"]))
        # Only while the run works: afterwards the document rows tell it all,
        # and five minutes later the chart is empty.
        rv_activity_label.set_visibility(bool(j["running"]))
        rv_activity.set_visibility(bool(j["running"]))
        if j["running"]:
            rv_activity.set_content(rv.activity_svg(_, j.get("samples") or [], span=300, now=now,
                                                    names=rv.lane_names(_, j)))
        rv_legend.set_content(rv.legend_html(_, j))
        rv_legend.set_visibility(True)
        rv_log.set_visibility(True)
        rv_docs.set_content(rv.docs_html(_, docs, now=now))

    def _paint_queue(j: dict) -> None:
        """The queue's number; what the running run has read has left it."""
        if st["cands"] is None:
            return
        done = {d["id"] for d in j.get("docs") or [] if d["state"] == "done"} if j["running"] else set()
        n = sum(1 for r in st["cands"]["new"] if r["id"] not in done)
        new_n.set_text(str(n))
        # The one primary button of the card, and only when there is something to do.
        if n or st["cands"]["leftover"]:
            new_btn.props("unelevated", remove="outline")
        else:
            new_btn.props("outline", remove="unelevated")

    def _paint_counts() -> None:
        c = st["cands"]
        if c is None:
            return
        status.set_visibility(False)
        inbox_n.set_text(str(len(c["inbox"])))
        _paint_queue(ingest_job.state(username))
        old_n.set_text(str(len(c["outdated"])))
        old_line.set_visibility(granted and bool(c["outdated"]))
        left_note.set_text(_("{n} removed documents leave the index with the next reading.")  # TODO i18n-plural
                           .format(n=c["leftover"]))
        left_note.set_visibility(c["leftover"] > 0)
        if on_counts is not None:
            on_counts()

    # The user's client, taken while the page is built: the reloads after a
    # run come from a timer task.
    pl_client = get_session_paperless()

    async def _fetch() -> None:
        try:
            st["cands"] = await ingest_job.candidates(pl_client)
        except Exception as exc:  # noqa: BLE001
            log.warning("[reading] listing documents for %s failed: %s: %s",
                        username, type(exc).__name__, exc)
            if not status.is_deleted:
                status.set_text(_("Paperless did not answer."))
                status.set_visibility(True)
            return
        if not status.is_deleted:
            _paint_counts()

    async def _load() -> None:
        """Fetch the lists; a load already under way is joined, not repeated."""
        task = st.get("task")
        if task is None or task.done():
            task = st["task"] = asyncio.ensure_future(_fetch())
        st["loading"] = True
        try:
            await asyncio.shield(task)
        finally:
            st["loading"] = not task.done()

    async def _open(btn, tab_fn) -> None:
        # Always the current lists: a dialog opened while the first load (or
        # the one after a run) was under way showed nothing but zeros.
        btn.props("loading")
        try:
            await _load()
        finally:
            btn.props(remove="loading")
        if st["cands"] is None:
            ui.notify(_("Paperless did not answer."), type="warning")
            return
        open_ingest_dialog(_, username, token, st, tab_fn(), _load)

    def _poll() -> None:
        from services import ingest_stats

        if status.is_deleted:
            return
        j = ingest_job.state(username)
        if j["mine"] and j["seq"] != st["seq"]:
            log_col.clear()
            with log_col:
                for line in j["log"][-400:]:
                    ui.label(line).classes("text-xs font-mono text-gray-300 leading-5 w-full").style(
                        "white-space:pre-wrap; word-break:break-word;")
            st["seq"] = j["seq"]
            log_scroll.scroll_to(percent=1.0)
        running = j["running"] and j["mine"]
        stop_btn.set_visibility(running)
        stop_btn.set_enabled(running and not j.get("stop"))
        if running:
            _paint_queue(j)
        progress.set_visibility(running)
        run_line.set_visibility(j["busy"])
        if running:
            total = j["total"] or 1
            progress.set_value(j["done"] / total)
            waiting = j.get("embed_waiting") or 0
            cur = (_("reading #{id} {title}").format(id=j["current"], title=j["current_title"]).strip()
                   if j["current"] else
                   _("embedding the last documents…") if waiting else
                   _("finishing (review, titles, index)…"))
            left = (_("about {t} left").format(t=ingest_stats.format_duration(j["eta"], _))
                    if j["eta"] and j["current"] else "")
            run_line.set_text(" · ".join(x for x in (
                _("{done} of {total}").format(done=j["done"], total=j["total"]), cur, left,
                _("{n} waiting for embedding").format(n=waiting) if waiting and j["current"] else "",
                _("{n} failed").format(n=j["failed"]) if j["failed"] else "") if x))
        elif j["busy"]:
            run_line.set_text(_("Another user's reading run is in progress."))
        _paint_run(j=j)
        if j["finished"] != st["finished"]:
            if st["finished"] != -1:
                asyncio.ensure_future(_load())
            st["finished"] = j["finished"]

    def _stop() -> None:
        if ingest_job.request_stop(username):
            stop_btn.disable()
            ui.notify(_("Stopping after the current document…"), type="info")

    stop_btn.on_click(_stop)
    inbox_btn.on_click(lambda: ui.navigate.to("/inbox"))
    new_btn.on_click(lambda: _open(new_btn, lambda: "new"))
    old_btn.on_click(lambda: _open(old_btn, lambda: "outdated"))
    over_btn.on_click(lambda: _open(over_btn, lambda: "new" if (st["cands"] or {}).get("new") else "read"))
    ui.timer(1.0, _poll)
    ui.timer(0.2, _load, once=True)


def _overview_line(_, cands: dict) -> str:
    """The archive's reading state in one line: counts by state and path."""
    from services.scan_quality import RESCAN_BELOW

    read = cands.get("read") or []
    hyb = sum(1 for r in read if r.get("extractor") == "hybrid")
    rescan = sum(1 for r in read if isinstance(r.get("scan_score"), (int, float))
                 and r["scan_score"] < RESCAN_BELOW)
    parts = [
        _("{n} read").format(n=len(read)),
        _("{n} new").format(n=len(cands.get("new") or [])),
        _("{n} outdated").format(n=len(cands.get("outdated") or [])),
        _("{n} hybrid").format(n=hyb),
        _("{n} vision only").format(n=len(read) - hyb),
    ]
    if rescan:
        parts.append(_("{n} rescan recommended").format(n=rescan))
    return " · ".join(parts)


def open_ingest_dialog(_, username: str, token: str, st: dict, tab: str, reload) -> None:
    """The overview, and what is read: tab "new" (all ticked), "outdated" (none
    ticked, with the re-ingest grant) and "read" (every document already read,
    how and when; tickable with the grant), a profile per document, the time
    it takes."""
    from pipelines import ingest_job, reingest
    from services import ingest_profiles as ip
    from services import ingest_stats
    from app_ui.ingest_run_view import _fmt_s
    from services.clients import get_session_paperless

    cands = st.get("cands") or {"new": [], "outdated": [], "read": []}
    cands.setdefault("read", [])
    granted = reingest.granted(username)
    names = _profile_names(_)
    active = ip.active_id()
    modes = {p.id: p.mode for p in ip.all_profiles()}
    # Per document: its profile (the active one until changed).
    chosen: dict[int, str] = {}
    sel: dict[str, set[int]] = {"new": {r["id"] for r in cands["new"]}, "outdated": set(), "read": set()}
    view = {"tab": tab if (tab in ("new", "read", "history") or granted) else "new", "q": ""}

    opts = [{"label": v, "value": k} for k, v in names.items()]

    def _rows(kind: str) -> list[dict]:
        out = []
        q = view["q"].strip().lower()
        for r in cands[kind]:
            pid = chosen.get(r["id"], active)
            read_txt = _read_txt(_, r) if kind != "new" else ""
            if q and q not in " ".join((str(r["id"]), r.get("title", ""), r.get("correspondent", ""),
                                        read_txt, r.get("read_on", ""))).lower():
                continue
            out.append({
                **r,
                "key": r["id"],
                # Paperless' own thumbnail (access-checked) for every tab.
                "thumb": f"/api/doc-thumb/{r['id']}",
                "pages_txt": str(r.get("pages") or "–"),
                "profile": pid,
                "profile_txt": names.get(pid, pid),
                "profile_opts": opts,
                "read_txt": read_txt,
                "read_on": r.get("read_on", ""),
            })
        return out

    visible = {r["id"]: r for kind in ("new", "read") for r in cands[kind]}
    route_names = {"docling": _("PDF text"), "docling_ocr": _("OCR"), "vision": _("vision"),
                   "empty": _("blank")}

    def _history_rows() -> list[dict]:
        """Every recorded reading of a document the user can see, newest first."""
        import datetime as _dt

        out = []
        q = view["q"].strip().lower()
        for i, h in enumerate(ingest_stats.history()):
            r = visible.get(h["doc"])
            if r is None:   # not the user's to see, or gone from Paperless
                continue
            routes = h.get("routes") or {}
            how = ", ".join(f"{route_names.get(k, k)} {v}" for k, v in sorted(routes.items()))
            prof = names.get(h.get("profile") or "", h.get("profile") or "")
            when = _dt.datetime.fromtimestamp(h.get("ts") or 0).strftime("%Y-%m-%d %H:%M")
            row = {
                "key": f"h{i}", "id": h["doc"], "title": r.get("title", ""),
                "correspondent": r.get("correspondent", ""),
                "thumb": f"/api/doc-thumb/{h['doc']}", "pages": h.get("pages") or r.get("pages"),
                "when": when, "secs": h.get("seconds") or 0,
                "secs_txt": _fmt_s(h.get("seconds") or 0),
                "how": " · ".join(x for x in (prof, how, h.get("model") or "") if x),
                "ok_txt": "" if h.get("ok", True) else _("failed"),
            }
            if q and q not in " ".join(str(v) for v in (row["id"], row["title"], row["correspondent"],
                                                        row["how"], row["when"], row["ok_txt"])).lower():
                continue
            out.append(row)
        return out

    # With a mouse the dialog is resizable at its lower right corner
    # (`pb-resizable`); a phone shows it maximized.
    with ui.dialog().props("maximized-mobile") as dlg, ui.card().classes("pb-resizable").style(
        "width:min(980px,96vw);max-width:98vw;height:min(820px,92dvh);max-height:96dvh;"
        "background:var(--c-surface);display:flex;flex-direction:column;padding:16px;gap:8px;"
    ):
        with ui.row().classes("w-full items-center no-wrap"):
            ui.label(_("Document reading")).classes("text-base font-semibold text-gray-100")
            ui.element("div").style("flex:1")
            ui.button(icon="close", on_click=dlg.close).props("flat round dense").classes("text-gray-400")
        ui.label(_overview_line(_, cands)).classes("text-xs").style("color:var(--c-text-2)")
        tabs = {"new": _("New ({n})").format(n=len(cands["new"]))}
        if granted:
            tabs["outdated"] = _("Outdated ({n})").format(n=len(cands["outdated"]))
        tabs["read"] = _("Read ({n})").format(n=len(cands["read"]))
        tabs["history"] = _("Reading history")
        toggle = ui.toggle(tabs, value=view["tab"]).props("dense no-caps")
        hint = ui.label("").classes("text-xs").style("color:var(--c-text-muted)")
        filt = ui.input(placeholder=_("Filter: title, correspondent, Hybrid, Vision only, v0.7, rescan …")).props(
            "outlined dark dense clearable debounce=250").classes("w-full")

        with ui.row().classes("w-full items-center gap-2").style("flex-wrap:wrap") as pick_row:
            prof_sel = ui.select(names, value=active, label=_("Profile for the ticked documents")).props(
                "outlined dark dense options-dense").classes("w-72")
            ui.button(_("Apply"), icon="done_all",
                      on_click=lambda: _apply_profile()).props("flat dense no-caps")
            ui.element("div").style("flex:1")
            ui.label(_("Tick:")).classes("text-xs").style("color:var(--c-text-muted)")
            ui.button(_("This page"), on_click=lambda: _select_page()).props("flat dense no-caps")
            all_btn = ui.button(_("All"), on_click=lambda: _select(True)).props("flat dense no-caps")
            ui.button(_("None"), on_click=lambda: _select(False)).props("flat dense no-caps")

        columns = [
            {"name": "thumb", "label": "", "field": "thumb", "align": "left"},
            {"name": "id", "label": _("ID"), "field": "id", "align": "right", "sortable": True},
            {"name": "title", "label": _("Title"), "field": "title", "align": "left", "sortable": True,
             "style": "white-space:normal;min-width:10rem"},
            # Narrow screens: title, pages, version and profile only (gt-xs).
            {"name": "correspondent", "label": _("Correspondent"), "field": "correspondent",
             "align": "left", "sortable": True, "classes": "gt-xs", "headerClasses": "gt-xs"},
            {"name": "created", "label": _("Date"), "field": "created", "align": "left", "sortable": True,
             "classes": "gt-xs", "headerClasses": "gt-xs"},
            {"name": "pages", "label": _("Pages"), "field": "pages", "align": "right", "sortable": True},
            {"name": "read", "label": _("Read with"), "field": "read_txt", "align": "left", "sortable": True,
             "style": "white-space:normal;min-width:9rem"},
            {"name": "read_on", "label": _("Read on"), "field": "read_on", "align": "left", "sortable": True,
             "classes": "gt-xs", "headerClasses": "gt-xs"},
            {"name": "profile", "label": _("Profile"), "field": "profile_txt", "align": "left", "sortable": True},
        ]
        hist_columns = [
            {"name": "thumb", "label": "", "field": "thumb", "align": "left"},
            {"name": "when", "label": _("Read on"), "field": "when", "align": "left", "sortable": True},
            {"name": "id", "label": _("ID"), "field": "id", "align": "right", "sortable": True},
            {"name": "title", "label": _("Title"), "field": "title", "align": "left", "sortable": True,
             "style": "white-space:normal;min-width:10rem"},
            {"name": "pages", "label": _("Pages"), "field": "pages", "align": "right", "sortable": True},
            {"name": "secs", "label": _("Duration"), "field": "secs_txt", "align": "right",
             "classes": "gt-xs", "headerClasses": "gt-xs"},
            {"name": "how", "label": _("Read with"), "field": "how", "align": "left",
             "style": "white-space:normal;min-width:9rem", "classes": "gt-xs", "headerClasses": "gt-xs"},
            {"name": "ok", "label": "", "field": "ok_txt", "align": "left"},
        ]
        table = ui.table(columns=columns, rows=[], row_key="key", selection="multiple",
                         pagination={"rowsPerPage": 50, "sortBy": "created", "descending": True}).props(
            "dense flat dark").classes("w-full").style("flex:1 1 auto;min-height:0;overflow:auto;")
        table.add_slot("body-cell-thumb", _THUMB_SLOT)
        table.add_slot("body-cell-profile", _PROFILE_SLOT)
        table.add_slot("body-cell-title", _TITLE_SLOT)

        with ui.row().classes("w-full items-center gap-2 no-wrap"):
            est = ui.label("").classes("text-sm").style("color:var(--c-text-2);flex:1;min-width:0")
            ui.button(_("Cancel"), on_click=dlg.close).props("flat dense no-caps")
            go = ui.button(_("Start"), icon="play_arrow").props("unelevated dense no-caps color=primary")
        if not granted:
            ui.label(_("Reading documents again needs the admin's permission.")).classes(
                "text-xs").style("color:var(--c-text-muted)")

    def _items() -> list[ingest_job.Item]:
        out, seen = [], set()
        for kind in ("new", "outdated", "read"):
            if kind != "new" and not granted:
                continue
            by = {r["id"]: r for r in cands[kind]}
            for i in sorted(sel[kind], key=lambda x: -x):
                r = by.get(i)
                if r and i not in seen:
                    seen.add(i)
                    out.append(ingest_job.Item(i, chosen.get(i, active), redo=(kind != "new"),
                                               pages=r.get("pages"), title=r.get("title", "")))
        return out

    leftover = cands.get("leftover") or 0
    gone_txt = _("{n} to remove from the index").format(n=leftover)

    def _paint_estimate() -> None:
        items = _items()
        # Every run first takes out what left Paperless; with nothing ticked
        # that is all it does.
        go.set_text(_("Start") if items or not leftover else _("Clean up"))
        n_new = sum(1 for i in items if not i.redo)
        n_old = len(items) - n_new
        if not items:
            est.set_text(_("Nothing ticked.") if not leftover else gone_txt)
            go.set_enabled(leftover > 0)
            return
        secs, learned = ingest_stats.estimate([(i.pages, i.profile_id, modes.get(i.profile_id, "vision"))
                                               for i in items])
        what = _("{new} new, {old} read again").format(new=n_new, old=n_old) if n_old else \
            _("{n} documents").format(n=n_new)  # TODO i18n-plural
        dur = ingest_stats.format_duration(secs, _)
        txt = (_("{what} · about {t}").format(what=what, t=dur) if learned else
               _("{what} · roughly {t} (learned from your next runs)").format(what=what, t=dur))
        est.set_text(f"{txt} · {gone_txt}" if leftover else txt)
        go.enable()

    def _show() -> None:
        kind = view["tab"]
        if kind == "history":
            table.rows = _history_rows()
            table.columns = hist_columns
            table.set_selection("none")
            table.selected = []
            table.update()
            pick_row.set_visibility(False)
            hint.set_text(_("Every reading of a document you can see, newest first. A title opens "
                            "the document."))
            _paint_estimate()
            return
        rows = _rows(kind)
        table.rows = rows
        # "All" is every row the filter lets through, on every page of the table.
        all_btn.set_text(_("All {n}").format(n=len(rows)))
        tickable = kind == "new" or granted
        table.columns = [c for c in columns if (kind != "new" or c["name"] not in ("read", "read_on"))
                         and (tickable or c["name"] != "profile")]
        table.set_selection("multiple" if tickable else "none")
        table.selected = [r for r in rows if r["id"] in sel[kind]] if tickable else []
        table.update()
        pick_row.set_visibility(tickable)
        hint.set_text({
            "new": _("Documents you can see that are not in the index yet. Unticked ones stay new for a "
                     "later run."),
            "outdated": _("Documents read with an older version of the reading. Each is removed from the "
                          "index and read again."),
            "read": (_("Every document you can see that is read: how, with which version and when. Tick any "
                       "to read it again — it is removed from the index and read with the profile chosen.")
                     if granted else
                     _("Every document you can see that is read: how, with which version and when.")),
        }[kind])
        _paint_estimate()

    def _on_select(_e=None) -> None:
        # Rows the filter hides keep their tick.
        kind = view["tab"]
        if kind == "history":
            return
        shown = {int(r["id"]) for r in table.rows}
        sel[kind] = (sel[kind] - shown) | {int(r["id"]) for r in table.selected}
        _paint_estimate()

    def _select(on: bool) -> None:
        kind = view["tab"]
        if kind == "history":
            return
        # "All": what the filter lets through, every page, on top of what is ticked.
        sel[kind] = (sel[kind] | {r["id"] for r in _rows(kind)}) if on else set()
        _show()

    async def _select_page() -> None:
        """Tick the rows on the table's current page, as sorted and filtered
        (Quasar's own `computedRows`), on top of what is ticked."""
        kind = view["tab"]
        if kind == "history":
            return
        try:
            keys = await ui.run_javascript(
                f"return getElement({table.id}).$refs.qRef.computedRows.map(r => r.key)", timeout=5)
        except Exception:  # noqa: BLE001 — the browser did not answer: nothing changes
            log.warning("[ingest] reading the table's page failed", exc_info=True)
            return
        sel[kind] |= {int(k) for k in keys or []}
        _show()

    def _filter(e) -> None:
        view["q"] = e.value or ""
        _show()

    def _apply_profile() -> None:
        kind = view["tab"]
        if kind == "history":
            return
        for i in sel[kind]:
            chosen[i] = prof_sel.value or active
        _show()

    def _row_profile(e) -> None:
        a = e.args or {}
        try:
            chosen[int(a["id"])] = str(a["profile"])
        except (KeyError, TypeError, ValueError):
            return
        _show()

    def _tab(e) -> None:
        # The history sorts by when it was read, the lists by the document's date;
        # a tick or a filter within a tab keeps the user's sort and page.
        if (e.value == "history") != (view["tab"] == "history"):
            table.pagination = {"rowsPerPage": 50, "descending": True,
                                "sortBy": "when" if e.value == "history" else "created"}
        view["tab"] = e.value
        _show()

    async def _clean_up() -> None:
        go.props("loading")
        try:
            n = await ingest_job.remove_leftovers()
        except Exception as exc:  # noqa: BLE001 — Paperless or the index away
            log.warning("[reading] removing leftover documents failed", exc_info=True)
            ui.notify(_("Could not remove them: {err}").format(err=exc), type="negative")
            return
        finally:
            go.props(remove="loading")
        if n is None:
            ui.notify(_("A reading run is already in progress. Try again when it is done."), type="warning")
            return
        ui.notify(_("{n} documents removed from the index.").format(n=n), type="positive")  # TODO i18n-plural
        dlg.close()
        await reload()

    async def _go() -> None:
        items = _items()
        if not items:
            if leftover:
                await _clean_up()
            return
        go.props("loading")
        # New or recoloured tags show up with new documents: drop the colour cache.
        from app_ui.tag_style import invalidate_tag_colors, refresh_tag_colors

        invalidate_tag_colors()
        asyncio.ensure_future(refresh_tag_colors())
        why = await ingest_job.start(items, username, token, get_session_paperless())
        go.props(remove="loading")
        if why == "running":
            ui.notify(_("A reading run is already in progress. Try again when it is done."), type="warning")
            return
        if why == "denied":
            ui.notify(_("Re-ingesting is not switched on for you."), type="warning")
            return
        if why == "empty":
            ui.notify(_("None of these documents can be opened by you."), type="warning")
            return
        dlg.close()
        ui.notify(_("Reading started — it runs in the background; you may leave this page."),
                  type="positive")

    table.on_select(_on_select)
    table.on("pb_profile", _row_profile)
    toggle.on_value_change(_tab)
    filt.on_value_change(_filter)
    go.on_click(_go)
    _show()
    dlg.open()
