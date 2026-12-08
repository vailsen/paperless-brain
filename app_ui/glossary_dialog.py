"""The glossary dialog: suggestions from the user's documents, their own terms,
and the share switch. Everything it writes goes through `services.glossary`,
which changes one line of `Glossary.md` at a time.

Opened from the dashboard, whose top shows how many suggestions wait.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from nicegui import ui

from i18n import get_translator
from services import glossary

log = logging.getLogger(__name__)

#: Suggestion rows drawn at once; "Show more" adds the next batch.
PAGE = 40

_CSS = """<style>
.pb-gl-row { display:flex; gap:8px; align-items:flex-start; flex-wrap:wrap; width:100%;
  padding:8px 0; border-bottom:1px solid var(--c-border); }
.pb-gl-row .fields { display:flex; gap:8px; flex:1 1 260px; min-width:0; flex-wrap:wrap; }
.pb-gl-row .term { flex:0 1 140px; min-width:90px; }
.pb-gl-row .meaning { flex:1 1 200px; min-width:0; }
.pb-gl-src { font-size:0.75rem; color:var(--c-text-muted); width:100%; }
.pb-gl-src .lnk { display:inline; color:var(--c-text-2); cursor:pointer; text-decoration:underline;
  text-underline-offset:2px; margin-right:6px; }
.pb-gl-shared { font-size:0.8rem; color:var(--c-text-2); padding:4px 0; overflow-wrap:anywhere; }
</style>"""


def open_glossary(user: str, open_document: Callable[[int], Awaitable[None]],
                  on_change: Callable[[], None] | None = None) -> None:
    """Build and open the dialog. `open_document` opens a source by id;
    `on_change` lets the page update its suggestion count."""
    _ = get_translator()
    ui.add_head_html(_CSS)
    st = {"tab": "suggestions", "shown": PAGE}

    def _changed() -> None:
        body.refresh()
        tabs.refresh()
        if on_change:
            on_change()

    async def _add(term: str, meaning: str, sources: list[int] | None) -> bool:
        try:
            await glossary.set_term(user, term, meaning, sources)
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

    def _sources(ids: list[int], docs: int) -> None:
        with ui.element("div").classes("pb-gl-src"):
            if docs > 1:
                ui.label(_("In {n} documents:").format(n=docs)).style("display:inline; margin-right:6px")  # TODO i18n-plural
            for doc_id in ids:
                ui.label(f"#{doc_id}").classes("lnk").on("click", lambda _e, d=doc_id: open_document(d))

    @ui.refreshable
    def tabs() -> None:
        own = glossary.read(user)[0]
        options = {
            "suggestions": _("Suggestions ({n})").format(n=len(glossary.pending(user))),
            "mine": _("My glossary ({n})").format(n=len(own)),
        }
        ui.toggle(options, value=st["tab"], on_change=lambda e: (st.update(tab=e.value), body.refresh())).props(
            "dense no-caps unelevated toggle-color=primary").style("flex-wrap:wrap; min-width:0;")

    @ui.refreshable
    def body() -> None:
        if st["tab"] == "suggestions":
            items = glossary.pending(user)
            if not items:
                ui.label(_("No suggestions. New ones appear when documents define or repeat an abbreviation.")).classes(
                    "text-sm w-full").style("color:var(--c-text-muted); padding:12px 0")
                return
            ui.label(_("Found in your documents. Abbreviations without a meaning are waiting for you to fill it in.")).classes(
                "text-xs w-full").style("color:var(--c-text-muted)")
            for s in items[: st["shown"]]:
                with ui.element("div").classes("pb-gl-row"):
                    with ui.element("div").classes("fields"):
                        term_in = ui.input(_("Term"), value=s.term).props("dense outlined").classes("term")
                        meaning_in = ui.input(
                            _("Meaning"), value=s.meaning, placeholder=_("What does it stand for?")
                        ).props("dense outlined").classes("meaning")
                    with ui.row().classes("gap-1 no-wrap items-center"):
                        ui.button(icon="check", on_click=lambda _e, t=term_in, m=meaning_in, s=s: _accept(t, m, s)).props(
                            "flat dense round color=primary").tooltip(_("Add to my glossary"))
                        ui.button(icon="close", on_click=lambda _e, s=s: _reject(s)).props(
                            "flat dense round").classes("card-action-btn").tooltip(_("Not a term — never suggest again"))
                    _sources(s.sources, s.docs)
            if len(items) > st["shown"]:
                ui.button(_("Show {n} more").format(n=min(PAGE, len(items) - st["shown"])),
                          on_click=lambda: (st.update(shown=st["shown"] + PAGE), body.refresh())).props("flat no-caps")
            return

        # My glossary
        with ui.element("div").classes("pb-gl-row"):
            with ui.element("div").classes("fields"):
                new_term = ui.input(_("Term")).props("dense outlined").classes("term")
                new_meaning = ui.input(_("Meaning")).props("dense outlined").classes("meaning")

            async def _add_new() -> None:
                if await _add(new_term.value or "", new_meaning.value or "", []):
                    _changed()

            ui.button(icon="add", on_click=_add_new).props("flat dense round color=primary").tooltip(_("Add"))
        own = glossary.read(user)[0]
        for t in own:
            with ui.element("div").classes("pb-gl-row"):
                with ui.element("div").classes("fields"):
                    ui.label(t.term).classes("term text-sm font-semibold").style(
                        "padding-top:8px; overflow-wrap:anywhere; color:var(--c-text)")
                    m_in = ui.input(value=t.meaning).props("dense outlined").classes("meaning")

                    async def _save(_e, t=t, m_in=m_in) -> None:
                        if (m_in.value or "").strip() and m_in.value.strip() != t.meaning:
                            if await _add(t.term, m_in.value, None):
                                ui.notify(_("Saved"), timeout=1200)

                    m_in.on("blur", _save)
                ui.button(icon="delete", on_click=lambda _e, t=t: _remove(t.term)).props(
                    "flat dense round").classes("card-action-btn").tooltip(_("Remove"))
                if t.sources:
                    _sources(t.sources, 1)
        shared = [s for s in glossary.shared_terms(exclude=user)
                  if glossary.key(s.term) not in {glossary.key(t.term) for t in own}]
        if shared:
            ui.label(_("Shared by others")).classes("text-sm font-semibold w-full").style(
                "margin-top:12px; color:var(--c-text)")
            for s in shared:
                ui.label(f"{s.term} — {s.meaning} ({s.owner})").classes("pb-gl-shared w-full")

    # A child of the page, never of the element that opened it: "Review" sits
    # in the dashboard's banner, and the banner is redrawn after every accept or
    # reject — taking a dialog created there with it (the dialog closed itself).
    with ui.context.client.content:
        dialog = ui.dialog()
    with dialog, ui.card().style(
        "width:min(760px, 96vw); max-width:96vw; max-height:88dvh; display:flex; flex-direction:column; gap:8px;"
    ):
        with ui.row().classes("w-full items-center no-wrap gap-2"):
            ui.label(_("Glossary")).classes("text-lg font-semibold").style("color:var(--c-text)")
            ui.element("div").style("flex:1")
            ui.button(icon="close", on_click=dialog.close).props("flat dense round").classes("card-action-btn")
        shared_now = glossary.read(user)[1]
        ui.switch(_("Share my glossary with other users"), value=shared_now, on_change=_share).props("dense")
        ui.label(_("Terms from {file} are explained to the model wherever a document uses them. "
                   "Shared terms reach other users' lookups, without their source documents.").format(
                       file=glossary.rel_path())).classes("text-xs w-full").style(
            "color:var(--c-text-muted); overflow-wrap:anywhere")
        tabs()
        # An explicit height: Quasar's scroll area fills its box, and a box
        # with only a min-height gave it none (the list was there, invisible).
        with ui.scroll_area().classes("w-full pb-gl-scroll").style("height:min(56dvh, 560px);"):
            body()
    ui.add_head_html("<style>.pb-gl-scroll .q-scrollarea__content { max-width: 100%; }</style>")
    dialog.on("hide", lambda: dialog.delete())
    dialog.open()
