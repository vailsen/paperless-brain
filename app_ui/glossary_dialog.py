"""The glossary dialog: suggestions from the user's documents, their own terms,
and the share switch. Everything it writes goes through `services.glossary`,
which changes one line of `Glossary.md` at a time.

Opened from the dashboard, whose top shows how many suggestions wait.

Layout: a header with the counts, a filter over term and meaning, two tabs.
Suggestions come in two groups — defined in a document (the meaning is there:
one click, or "Add all") and abbreviations still waiting for a meaning. My
glossary is an A–Z list; a meaning is edited in place (saved on Enter or when
the field is left), a term's documents are chips that open the document.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from nicegui import ui

from i18n import get_translator
from services import glossary

log = logging.getLogger(__name__)

#: Suggestion rows drawn at once per group; "Show more" adds the next batch.
PAGE = 40
#: Source chips shown per entry; the rest is "+n".
MAX_SOURCES = 6

_CSS = """<style>
.pb-gl-card { width:min(820px, 96vw); max-width:96vw; height:min(88dvh, 860px);
  display:flex; flex-direction:column; gap:0; padding:0 !important; overflow:hidden; }
.pb-gl-head { display:flex; align-items:center; gap:12px; padding:16px 16px 12px 20px; }
.pb-gl-badge { width:40px; height:40px; border-radius:12px; display:flex; align-items:center;
  justify-content:center; background:var(--c-accent-soft); color:var(--c-accent-text); flex-shrink:0; }
.pb-gl-title { font-size:1.125rem; font-weight:600; color:var(--c-text); line-height:1.2; }
.pb-gl-sub { font-size:.75rem; color:var(--c-text-muted); }
.pb-gl-tools { display:flex; align-items:center; gap:8px; flex-wrap:wrap; padding:0 16px 12px 20px;
  border-bottom:1px solid var(--c-border); }
.pb-gl-filter { flex:1 1 200px; min-width:0; }
.pb-gl-scroll { flex:1; min-height:0; }
.pb-gl-scroll .q-scrollarea__content { max-width:100%; }
.pb-gl-body { padding:8px 20px 20px; display:flex; flex-direction:column; gap:4px; width:100%; }
.pb-gl-group { display:flex; align-items:center; gap:4px 8px; margin:14px 0 4px; flex-wrap:wrap; }
.pb-gl-group .t { font-size:.8rem; font-weight:600; color:var(--c-text); }
.pb-gl-group .n { font-size:.7rem; color:var(--c-text-muted); background:var(--c-surface-2);
  border-radius:999px; padding:0 7px; }
.pb-gl-group .hint { font-size:.75rem; color:var(--c-text-muted); flex:1 1 240px; min-width:0; }
.pb-gl-letter { font-size:.7rem; font-weight:700; color:var(--c-text-muted); letter-spacing:.06em;
  margin:12px 0 2px; padding-bottom:2px; border-bottom:1px solid var(--c-border); }
.pb-gl-item { display:flex; align-items:flex-start; gap:12px; width:100%; padding:8px 10px;
  border-radius:10px; border:1px solid transparent; }
.pb-gl-item:hover { background:var(--c-surface); border-color:var(--c-border); }
.pb-gl-item .main { flex:1; min-width:0; display:flex; flex-direction:column; gap:4px; }
.pb-gl-item .line { display:flex; align-items:center; gap:10px; flex-wrap:wrap; min-width:0; }
.pb-gl-term { font-weight:600; font-size:.85rem; color:var(--c-text); background:var(--c-surface-2);
  border:1px solid var(--c-border); border-radius:6px; padding:1px 8px; overflow-wrap:anywhere;
  max-width:100%; flex-shrink:0; }
.pb-gl-term-in { flex:0 1 150px; min-width:90px; }
.pb-gl-meaning { flex:1 1 220px; min-width:0; }
.pb-gl-meaning .q-field__control, .pb-gl-term-in .q-field__control,
.pb-gl-new .q-field__control { min-height:32px !important; height:32px; }
.pb-gl-meaning .q-field__marginal, .pb-gl-term-in .q-field__marginal { height:32px; }
.pb-gl-term-in input { font-weight:600; font-size:.85rem; }
.pb-gl-meaning .q-field__control:before { border-color:transparent !important; }
.pb-gl-item:hover .pb-gl-meaning .q-field__control:before { border-color:var(--c-border) !important; }
.pb-gl-meaning.q-field--focused .q-field__control:before { border-color:var(--c-accent-border) !important; }
.pb-gl-meaning input { color:var(--c-text-2) !important; font-size:.85rem; }
.pb-gl-src { display:flex; flex-wrap:wrap; align-items:center; gap:4px; font-size:.7rem;
  color:var(--c-text-muted); }
.pb-gl-chip { display:inline-flex; align-items:center; gap:2px; border:1px solid var(--c-border);
  border-radius:999px; padding:0 7px; color:var(--c-text-2); cursor:pointer; background:var(--c-bg); }
.pb-gl-chip:hover { border-color:var(--c-border-strong); color:var(--c-text); }
.pb-gl-acts { display:flex; align-items:center; gap:2px; flex-shrink:0; padding-top:1px; }
.pb-gl-item .pb-gl-hover { opacity:0; transition:opacity .12s; }
.pb-gl-item:hover .pb-gl-hover, .pb-gl-item:focus-within .pb-gl-hover { opacity:1; }
@media (hover: none) { .pb-gl-item .pb-gl-hover { opacity:1; } }
.pb-gl-explain-in textarea { font-size:.8rem !important; color:var(--c-text-2) !important; line-height:1.45; }
.pb-gl-explain-in .q-field__control { min-height:0 !important; padding:0 8px; }
.pb-gl-explain-in .q-field__control:before { border-color:transparent !important; }
.pb-gl-item:hover .pb-gl-explain-in .q-field__control:before { border-color:var(--c-border) !important; }
.pb-gl-explain-in.q-field--focused .q-field__control:before { border-color:var(--c-accent-border) !important; }
.pb-gl-explain-text { font-size:.8rem; color:var(--c-text-muted); overflow-wrap:anywhere; }
.pb-gl-new { display:flex; align-items:center; gap:8px; flex-wrap:wrap; padding:10px;
  border:1px dashed var(--c-border-strong); border-radius:10px; margin-top:8px; }
.pb-gl-empty { display:flex; flex-direction:column; align-items:center; gap:6px; padding:40px 16px;
  text-align:center; color:var(--c-text-muted); font-size:.85rem; }
.pb-gl-empty .material-icons { font-size:36px; opacity:.6; }
.pb-gl-owner { font-size:.7rem; color:var(--c-text-muted); border:1px solid var(--c-border);
  border-radius:999px; padding:0 7px; flex-shrink:0; }
.pb-gl-foot { display:flex; align-items:center; gap:12px; flex-wrap:wrap; padding:10px 20px;
  border-top:1px solid var(--c-border); background:var(--c-surface); }
.pb-gl-foot .note { font-size:.7rem; color:var(--c-text-muted); flex:1 1 260px; min-width:0;
  overflow-wrap:anywhere; }
@media (max-width: 600px) {
  .pb-gl-head, .pb-gl-tools, .pb-gl-foot { padding-left:14px; padding-right:10px; }
  .pb-gl-body { padding:4px 10px 16px; }
  .pb-gl-item { padding:8px 4px; }
  .pb-gl-foot .note { display:none; }
}
</style>"""


def _matches(q: str, *texts: str) -> bool:
    return not q or any(q in (t or "").lower() for t in texts)


def open_glossary(user: str, open_document: Callable[[int], Awaitable[None]],
                  on_change: Callable[[], None] | None = None) -> None:
    """Build and open the dialog. `open_document` opens a source by id;
    `on_change` lets the page update its suggestion count."""
    _ = get_translator()
    ui.add_head_html(_CSS)
    st = {"tab": "suggestions" if glossary.pending(user) else "mine", "q": "",
          "shown": {"defined": PAGE, "open": PAGE}}

    def _changed() -> None:
        body.refresh()
        head.refresh()
        tabs.refresh()
        if on_change:
            on_change()

    async def _add(term: str, meaning: str, sources: list[int] | None,
                   explanation: str | None = None) -> bool:
        try:
            await glossary.set_term(user, term, meaning, sources, explanation)
        except ValueError:
            ui.notify(_("Enter the term and what it stands for."), type="warning")
            return False
        except Exception as exc:  # noqa: BLE001 — a conflict or an unwritable vault
            log.warning("glossary write failed", exc_info=True)
            ui.notify(_("Could not save the glossary: {err}").format(err=exc), type="negative")
            return False
        return True

    async def _accept(term_in, meaning_in, s: glossary.Suggestion) -> None:
        if await _add(term_in.value or "", meaning_in.value or "", s.sources):
            if glossary.key(term_in.value or "") != glossary.key(s.term):
                glossary.reject(user, s.term)  # renamed on the way in: the original is done
            _changed()

    async def _accept_all(items: list[glossary.Suggestion]) -> None:
        added = 0
        for s in items:
            if await _add(s.term, s.meaning, s.sources):
                added += 1
            else:
                break
        if added:
            ui.notify(_("{n} terms added").format(n=added), type="positive", timeout=1800)  # TODO i18n-plural
        _changed()

    def _reject(s: glossary.Suggestion) -> None:
        glossary.reject(user, s.term)
        _changed()

    async def _remove(term: str) -> None:
        try:
            await glossary.remove_term(user, term)
        except Exception as exc:  # noqa: BLE001
            ui.notify(_("Could not save the glossary: {err}").format(err=exc), type="negative")
        _changed()

    async def _share(e) -> None:
        try:
            await glossary.set_shared(user, bool(e.value))
        except Exception as exc:  # noqa: BLE001
            ui.notify(_("Could not save the glossary: {err}").format(err=exc), type="negative")
        head.refresh()

    def _sources(ids: list[int], docs: int) -> None:
        if not ids:
            return
        with ui.element("div").classes("pb-gl-src"):
            if docs > 1:
                ui.label(_("in {n} documents").format(n=docs))  # TODO i18n-plural
            for doc_id in ids[:MAX_SOURCES]:
                with ui.element("span").classes("pb-gl-chip").on(
                    "click", lambda _e, d=doc_id: open_document(d)
                ).tooltip(_("Open document")):
                    ui.icon("description").style("font-size:12px")
                    ui.label(f"#{doc_id}")
            if len(ids) > MAX_SOURCES:
                ui.label(f"+{len(ids) - MAX_SOURCES}")

    def _empty(icon: str, text: str) -> None:
        with ui.element("div").classes("pb-gl-empty"):
            ui.icon(icon)
            ui.label(text)

    def _group(title: str, n: int, hint: str = "") -> ui.element:
        row = ui.element("div").classes("pb-gl-group")
        with row:
            ui.label(title).classes("t")
            ui.label(str(n)).classes("n")
            ui.label(hint).classes("hint")
        return row

    # ── header ────────────────────────────────────────────────────────────────
    @ui.refreshable
    def head() -> None:
        own, shared_on = glossary.read(user)
        with ui.element("div").classes("pb-gl-badge"):
            ui.icon("menu_book")
        with ui.column().classes("gap-0 min-w-0").style("flex:1"):
            ui.label(_("Glossary")).classes("pb-gl-title")
            ui.label(
                (_("{n} terms · shared with other users") if shared_on else _("{n} terms · private")).format(
                    n=len(own))  # TODO i18n-plural
            ).classes("pb-gl-sub")

    @ui.refreshable
    def tabs() -> None:
        own = glossary.read(user)[0]
        options = {
            "suggestions": _("Suggestions ({n})").format(n=len(glossary.pending(user))),
            "mine": _("My glossary ({n})").format(n=len(own)),
        }
        ui.toggle(options, value=st["tab"], on_change=lambda e: (st.update(tab=e.value), body.refresh())).props(
            "dense no-caps unelevated toggle-color=primary").style("flex-wrap:wrap; min-width:0;")

    # ── suggestions ──────────────────────────────────────────────────────────
    def _suggestion(s: glossary.Suggestion) -> None:
        with ui.element("div").classes("pb-gl-item"):
            with ui.element("div").classes("main"):
                with ui.element("div").classes("line"):
                    term_in = ui.input(value=s.term).props("dense outlined").classes("pb-gl-term-in")
                    meaning_in = ui.input(
                        value=s.meaning, placeholder=_("What does it stand for?")
                    ).props("dense outlined").classes("pb-gl-meaning")
                    meaning_in.on("keydown.enter", lambda _e, t=term_in, m=meaning_in, s=s: _accept(t, m, s))
                _sources(s.sources, s.docs)
            with ui.element("div").classes("pb-gl-acts"):
                ui.button(_("Add"), icon="add", on_click=lambda _e, t=term_in, m=meaning_in, s=s: _accept(t, m, s)).props(
                    "unelevated dense no-caps color=primary size=sm").tooltip(_("Add to my glossary"))
                ui.button(icon="block", on_click=lambda _e, s=s: _reject(s)).props(
                    "flat dense round size=sm").classes("card-action-btn").tooltip(_("Not a term — never suggest again"))

    def _suggestions() -> None:
        q = st["q"]
        items = [s for s in glossary.pending(user) if _matches(q, s.term, s.meaning)]
        if not items:
            if q:
                _empty("search_off", _("No suggestion matches."))
            else:
                _empty("auto_awesome", _("No suggestions. New ones appear when documents define or repeat an abbreviation."))
            return
        defined = [s for s in items if s.meaning]
        open_ = [s for s in items if not s.meaning]
        for kind, group, title, hint in (
            ("defined", defined, _("Defined in your documents"), _("The document spells it out — check and add.")),
            ("open", open_, _("Needs a meaning"), _("Recurring abbreviations nothing defines — fill in what they stand for.")),
        ):
            if not group:
                continue
            row = _group(title, len(group), hint)
            if kind == "defined" and len(group) > 1:
                with row:
                    ui.button(_("Add all"), icon="done_all", on_click=lambda _e, g=group: _accept_all(g)).props(
                        "flat dense no-caps size=sm color=primary")
            shown = st["shown"][kind]
            for s in group[:shown]:
                _suggestion(s)
            if len(group) > shown:
                ui.button(_("Show {n} more").format(n=min(PAGE, len(group) - shown)),
                          on_click=lambda _e, k=kind: (st["shown"].update({k: st["shown"][k] + PAGE}), body.refresh())
                          ).props("flat no-caps dense")

    # ── my glossary ──────────────────────────────────────────────────────────
    def _explanation(t: glossary.Term):
        """The explanation under a term, edited in place. Returns the function
        that opens the field — the "Add explanation" button of a term without one."""
        box = ui.element("div").classes("pb-gl-explain")

        async def _save(_e, field) -> None:
            text = " ".join((field.value or "").split())
            if text != t.explanation and await _add(t.term, t.meaning, None, text):
                t.explanation = text
                ui.notify(_("Saved"), timeout=1200)
            if not text:
                draw(False)

        def draw(editing: bool) -> None:
            box.clear()
            with box:
                if editing or t.explanation:
                    field = ui.textarea(
                        value=t.explanation,
                        placeholder=_("What it is, how to read it — the model gets this with the term"),
                    ).props(f"dense outlined autogrow maxlength={glossary.MAX_EXPLANATION}").classes(
                        "pb-gl-explain-in w-full")
                    field.on("blur", lambda e, f=field: _save(e, f))
                    if editing:
                        field.run_method("focus")

        draw(False)
        return lambda: draw(True)

    def _own_item(t: glossary.Term) -> None:
        with ui.element("div").classes("pb-gl-item"):
            with ui.element("div").classes("main"):
                with ui.element("div").classes("line"):
                    ui.label(t.term).classes("pb-gl-term")
                    m_in = ui.input(value=t.meaning).props("dense outlined").classes("pb-gl-meaning")

                    async def _save(_e, t=t, m_in=m_in) -> None:
                        if (m_in.value or "").strip() and m_in.value.strip() != t.meaning:
                            if await _add(t.term, m_in.value, None):
                                t.meaning = m_in.value.strip()
                                ui.notify(_("Saved"), timeout=1200)

                    m_in.on("blur", _save)
                    m_in.on("keydown.enter", lambda _e, m=m_in: m.run_method("blur"))
                open_explanation = _explanation(t)
                _sources(t.sources, len(t.sources))
            with ui.element("div").classes("pb-gl-acts pb-gl-hover"):
                if not t.explanation:
                    ui.button(icon="notes", on_click=open_explanation).props(
                        "flat dense round size=sm").classes("card-action-btn").tooltip(_("Add explanation"))
                ui.button(icon="delete_outline", on_click=lambda _e, t=t: _remove(t.term)).props(
                    "flat dense round size=sm").classes("card-action-btn").tooltip(_("Remove"))

    def _mine() -> None:
        q = st["q"]
        own = glossary.read(user)[0]
        with ui.element("div").classes("pb-gl-new"):
            ui.icon("add_circle_outline").style("color:var(--c-text-muted)")
            new_term = ui.input(placeholder=_("Term")).props("dense outlined").classes("pb-gl-term-in")
            new_meaning = ui.input(placeholder=_("Meaning")).props("dense outlined").classes("pb-gl-meaning")

            async def _add_new() -> None:
                if await _add(new_term.value or "", new_meaning.value or "", []):
                    _changed()

            new_meaning.on("keydown.enter", _add_new)
            ui.button(_("Add"), on_click=_add_new).props("unelevated dense no-caps color=primary size=sm")

        shown = sorted((t for t in own if _matches(q, t.term, t.meaning, t.explanation)),
                       key=lambda t: t.term.casefold())
        if not own:
            _empty("menu_book", _("Your glossary is empty. Add a term above, or take one from the suggestions."))
        elif not shown:
            _empty("search_off", _("No term matches."))
        letter = None
        for t in shown:
            first = (t.term[:1] or "#").upper()
            first = first if first.isalpha() else "#"
            if first != letter:
                letter = first
                ui.label(letter).classes("pb-gl-letter")
            _own_item(t)

        mine = {glossary.key(t.term) for t in own}
        shared = [s for s in glossary.shared_terms(exclude=user)
                  if glossary.key(s.term) not in mine and _matches(q, s.term, s.meaning)]
        if shared:
            _group(_("Shared by others"), len(shared), _("Read-only — your own term wins."))
            for s in sorted(shared, key=lambda s: s.term.casefold()):
                with ui.element("div").classes("pb-gl-item"):
                    with ui.element("div").classes("main"):
                        with ui.element("div").classes("line"):
                            ui.label(s.term).classes("pb-gl-term")
                            ui.label(s.meaning).classes("text-sm").style(
                                "flex:1 1 200px; min-width:0; color:var(--c-text-2); overflow-wrap:anywhere")
                            ui.label(s.owner).classes("pb-gl-owner")
                        if s.explanation:
                            ui.label(s.explanation).classes("pb-gl-explain-text")

    @ui.refreshable
    def body() -> None:
        with ui.element("div").classes("pb-gl-body"):
            if st["tab"] == "suggestions":
                _suggestions()
            else:
                _mine()

    def _filter(e) -> None:
        st["q"] = (e.value or "").strip().lower()
        body.refresh()

    # A child of the page, never of the element that opened it: "Review" sits
    # in the dashboard's banner, and the banner is redrawn after every accept or
    # reject — taking a dialog created there with it (the dialog closed itself).
    with ui.context.client.content:
        dialog = ui.dialog()
    with dialog, ui.card().classes("pb-gl-card"):
        with ui.element("div").classes("pb-gl-head w-full"):
            head()
            ui.button(icon="close", on_click=dialog.close).props("flat dense round").classes("card-action-btn")
        with ui.element("div").classes("pb-gl-tools w-full"):
            tabs()
            flt = ui.input(placeholder=_("Filter terms"), on_change=_filter).props(
                "dense outlined clearable debounce=200").classes("pb-gl-filter")
            with flt.add_slot("prepend"):
                ui.icon("search").style("font-size:18px")
        # Quasar's scroll area fills its box; the card is a flex column with a
        # fixed height, so the area takes what header and footer leave.
        with ui.scroll_area().classes("w-full pb-gl-scroll"):
            body()
        with ui.element("div").classes("pb-gl-foot w-full"):
            ui.switch(_("Share with other users"), value=glossary.read(user)[1], on_change=_share).props("dense")
            ui.label(_("Terms from {file} are explained to the model wherever a document uses them. "
                       "Shared terms reach other users' lookups, without their source documents.").format(
                           file=glossary.rel_path())).classes("note")
    dialog.on("hide", lambda: dialog.delete())
    dialog.open()
