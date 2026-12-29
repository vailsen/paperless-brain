"""/inbox — new documents waiting with the no-ingest tag, one card each
(docs/inbox-triage-plan.md).

A card shows what Paperless, the archive and the ingestion model suggest per
field, with what two of them agree on already chosen. Opening the page starts
nothing: the user looks, throws out what is not worth it, and presses "Start
analysis". "Accept" writes the
fields and takes the tag off: the document joins the reading queue, which the
user starts on the dashboard. The analysis is
`pipelines/inbox.py`, what a card holds is `app_ui/inbox_draft.py`; this draws.
"""

from __future__ import annotations

import asyncio
import html
import logging

from nicegui import app as ng_app
from nicegui import background_tasks, ui

from app_ui.inbox_draft import (NO_ACCESS, Draft, access_pref, clean_permissions, is_new, key_of, option_key,
                                remembered_access)
from app_ui.layout import page_layout, require_auth
from app_ui.multi_pick import MultiPick
from app_ui.tag_style import refresh_tag_colors, tag_colors
from i18n import N_, get_translator
from pipelines import inbox as pipe
from services import inbox_store as store
from services import inbox_triage as tri
from services.session_auth import get_session_token
from services.user_prefs import get_pref, set_pref

log = logging.getLogger(__name__)

FIRST_CARDS = 20
PREF_DOC, PREF_NEW = "inbox_document_access", "inbox_new_object_access"

SOURCE_NAMES = {tri.PAPERLESS: N_("Paperless"), tri.ARCHIVE: N_("Archive"), tri.AI: N_("AI")}
FIELD_NAMES = {"correspondent": N_("Correspondent"), "document_type": N_("Document type"),
               "storage_path": N_("Storage path"), "tags": N_("Tags"), "date": N_("Date")}
STEPS = {"text": N_("reading the first pages…"), "sources": N_("comparing with your archive…"),
         "model": N_("asking the model…")}

_CSS = """
.pbi-wrap { max-width: 1000px; margin: 0 auto; width: 100%; min-width: 0; padding: 20px 16px 48px;
  display: flex; flex-direction: column; gap: 14px; box-sizing: border-box; }
.pbi-card { background: var(--c-surface); border: 1px solid var(--c-border); border-radius: 12px; padding: 16px;
  display: grid; grid-template-columns: 168px minmax(0, 1fr); gap: 18px; width: 100%; box-sizing: border-box; }
.pbi-thumb { width: 100%; border: 1px solid var(--c-border); border-radius: 6px; cursor: zoom-in; display: block;
  max-height: 260px; object-fit: cover; object-position: top; background: #fff; }
.pbi-body { display: flex; flex-direction: column; gap: 14px; min-width: 0; }
.pbi-fields, .pbi-access { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px 16px; width: 100%; }
.pbi-access { gap: 8px 16px; }
.pbi-wide { grid-column: 1 / -1; }
.pbi-title { font-weight: 600; color: var(--c-text); overflow-wrap: anywhere; min-width: 0; }
.pbi-field { display: flex; flex-direction: column; gap: 4px; min-width: 0; width: 100%; }
.pbi-label { font-size: .75rem; font-weight: 600; color: var(--c-text-2); }
.pbi-hint, .pbx-hint { font-size: .75rem; color: var(--c-text-muted); overflow-wrap: anywhere; }
.pbi-chips { display: flex; flex-wrap: wrap; gap: 6px; min-width: 0; }
.pbi-chip { display: inline-flex; align-items: center; gap: 6px; max-width: 100%; box-sizing: border-box;
  border: 1px solid var(--c-border-strong); border-radius: 8px; padding: 3px 4px 3px 9px; font-size: .8rem;
  color: var(--c-text-2); background: var(--c-surface-2); cursor: pointer; min-width: 0; }
.pbi-chip .t { overflow-wrap: anywhere; min-width: 0; }
.pbi-chip.is-on { border-color: var(--c-accent-border); background: var(--c-accent-soft); color: var(--c-text); }
.pbi-chip.is-tag { background: transparent; border-color: var(--tag-c); color: var(--tag-c); }
.pbi-chip.is-tag.is-on { background: var(--tag-b); }
.pbi-chip.is-tag .pbi-badge { color: inherit; border-color: currentColor; opacity: .8; }
.pbi-near { cursor: pointer; text-decoration: underline; text-underline-offset: 2px; }
.pbi-badge { font-size: .66rem; color: var(--c-text-muted); border: 1px solid var(--c-border-strong);
  border-radius: 4px; padding: 0 4px; white-space: nowrap; flex-shrink: 0; }
.pbi-warn { font-size: .75rem; color: var(--c-warn); overflow-wrap: anywhere; }
.pbi-why { font-size: .75rem; color: var(--c-text-2); overflow-wrap: anywhere; border-left: 2px solid var(--c-border);
  padding-left: 8px; }
.pbi-card .q-expansion-item { width: 100%; }
@media (max-width: 700px) {
  .pbi-wrap { padding: 12px 10px 40px; }
  .pbi-card { grid-template-columns: minmax(0, 1fr); padding: 12px; gap: 12px; }
  .pbi-thumb { max-height: 180px; }
  .pbi-fields, .pbi-access { grid-template-columns: minmax(0, 1fr); }
}
"""


class AccessEditor:
    """Owner, view and change rights — for the document, or for new objects.
    `value` is {"owner", "permissions"}; users and groups are offered only
    when Paperless lets the user list them, ids it did not name are kept.
    A superuser may do everything anyway and is no choice for a right."""

    def __init__(self, page: "InboxPage", value: dict, *, pref: str, on_change=None):
        self.value = value
        self.on_change = on_change or (lambda: None)
        _ = page._
        me = page.account["id"]
        owners = {"me": _("Me"), "none": _("Nobody (every user sees it)")}
        for i, n in (page.users or {}).items():
            if i != me:
                owners[str(i)] = n
        owner = value["owner"]
        now = "none" if owner is None else "me" if owner == me else str(owner)
        owners.setdefault(now, f"#{now}")

        def set_owner(e) -> None:
            v = e.value
            self.value["owner"] = None if v == "none" else me if v == "me" else int(v)
            self.on_change()

        ui.select(owners, value=now, label=_("Owner"), on_change=set_owner).props("outlined dense").classes("w-full")
        titles = {("view", "users"): _("Users who may view"), ("view", "groups"): _("Groups that may view"),
                  ("change", "users"): _("Users who may change"), ("change", "groups"): _("Groups that may change")}
        with ui.element("div").classes("pbi-access"):
            for (kind, who), title in titles.items():
                names = page.groups if who == "groups" else {
                    i: n for i, n in (page.users or {}).items() if i not in page.superusers}
                if names:
                    with ui.element("div").classes("min-w-0"):
                        self._pick(kind, who, names, title, _("Nobody else"))
        self.remember = ui.checkbox(_("Remember these settings"), value=bool(get_pref(pref, None))).props("dense")

    def _pick(self, kind: str, who: str, names: dict, title: str, empty: str) -> None:
        ids = self.value["permissions"][kind][who]
        hidden = [i for i in ids if i not in names]

        def changed(v: list) -> None:
            self.value["permissions"][kind][who] = sorted([*v, *hidden])
            self.on_change()

        ui.label(title).classes("pbi-hint")
        MultiPick(names, ids, title=title, empty=empty, on_change=changed)


class Card:
    def __init__(self, page: "InboxPage", doc) -> None:
        self.page, self.doc = page, doc
        self._ = page._
        rec = store.record(page.user, doc.id, pipe.stamp(doc))
        self.draft = Draft(doc, page.skip_tags, rec=self._without_rejected(rec))
        self.draft.new_access = (remembered_access(get_pref(PREF_NEW, None), page.account["id"])
                                 or {"owner": page.account["id"], "permissions": clean_permissions(NO_ACCESS)})
        self.signature = self._signature(rec)
        self.busy = False
        self.why_open = self.rules_open = False   # kept over a redraw
        self.focus_tags = False
        self.access_seen = False   # the user opened owner and permissions, or they are remembered
        self.access_drawn = False
        self.doc_access: AccessEditor | None = None
        self.new_editor: AccessEditor | None = None
        self.element = ui.element("div").classes("pbi-card").props(f'data-inbox-doc="{doc.id}"')
        with self.element:
            self._draw()

    def _without_rejected(self, rec: dict | None) -> dict | None:
        if rec is None:
            return None
        for fld, keys in store.rejected(self.page.user, self.doc.id).items():
            f = (rec.get("fields") or {}).get(fld)
            if f:
                f["options"] = [o for o in f["options"] if o["key"] not in keys]
                f["pick"] = "" if f["pick"] in keys else f["pick"]
                f["picks"] = [p for p in f["picks"] if p not in keys]
        return rec

    def _signature(self, rec: dict | None) -> tuple:
        run = pipe.run_of(self.page.user)
        return ((rec or {}).get("stage"), (rec or {}).get("ai_error"),
                run.step if run.current == self.doc.id else "", run.error.get(self.doc.id, ""),
                any(d.id == self.doc.id for d in run.queue))

    def poll(self, recs: dict) -> None:
        rec = recs.get(str(self.doc.id))
        if rec is not None and rec.get("modified") != pipe.stamp(self.doc):
            rec = None
        sig = self._signature(rec)
        if sig == self.signature or self.busy:
            return
        redraw = sig[:2] != self.signature[:2]
        self.signature = sig
        if redraw:
            self.draft.fill(self._without_rejected(rec))
            self.fields.refresh()
        self.status.refresh()

    # ── drawing ───────────────────────────────────────────────────────────────

    def _draw(self) -> None:
        _, d = self._, self.doc
        pages = max(d.page_count or 1, 1)
        with ui.element("div").classes("min-w-0"):
            ui.html(
                f'<img class="pbi-thumb" src="/api/doc-thumb/{d.id}" loading="lazy" alt="{html.escape(_("First page"))}" '
                f'data-pb-doc="{d.id}" data-pb-pages="{pages}" data-pb-title="{html.escape(d.title or "", quote=True)}" '
                f'onclick="window.__pbViewer.openDoc({d.id},{pages},0)">', sanitize=False)
        with ui.element("div").classes("pbi-body"):
            with ui.column().classes("gap-0 w-full"):
                ui.label(d.title or f"#{d.id}").classes("pbi-title w-full")
                ui.label(" · ".join([f"#{d.id}", _("{n} pages").format(n=pages),  # TODO i18n-plural
                                     _("added {date}").format(date=d.added.date().isoformat())])).classes("pbi-hint")
            self.status = ui.refreshable(self._status)
            self.status()
            self.fields = ui.refreshable(self._fields)
            self.fields()
            with ui.expansion(_("Owner and permissions"), icon="lock_open").props("dense") as exp:
                box = ui.column().classes("w-full gap-2 pt-2")
            exp.on_value_change(lambda e: self._open_access(box) if e.value else None)
            if get_pref(PREF_DOC, None):
                # Remembered settings are part of what Accept writes: shown, not hidden in a fold.
                ui.timer(0.1, lambda: exp.set_value(True), once=True)
            self.access_warn = ui.label("").classes("pbi-warn")
            self.access_warn.set_visibility(False)
            with ui.row().classes("w-full items-center gap-2"):
                self.accept_btn = ui.button(_("Accept"), icon="check", on_click=lambda: self.accept()).props(
                    "unelevated dense no-caps color=primary")
                ui.button(_("Leave"), on_click=self._leave).props("flat dense no-caps").classes(
                    "card-action-btn").tooltip(_("Nothing is written. The document stays in the inbox."))
                ui.space()
                ui.button(icon="refresh", on_click=self._retry).props(
                    f'flat dense round aria-label="{html.escape(_("Analyse again"), quote=True)}"').classes(
                    "card-action-btn").tooltip(_("Analyse again"))
                if pipe.may_delete(self.page.account, d.owner):
                    ui.button(icon="delete", on_click=self._delete).props(
                        f'flat dense round color=negative aria-label="{html.escape(_("Delete document"), quote=True)}"'
                    ).tooltip(_("Delete document"))

    def _status(self) -> None:
        _, rec = self._, self.draft.rec
        run = pipe.run_of(self.page.user)
        if run.current == self.doc.id:
            with ui.row().classes("items-center gap-2 no-wrap"):
                ui.spinner(size="xs").style("color:var(--c-text-muted)")
                ui.label(_(STEPS.get(run.step, STEPS["text"]))).classes("pbi-hint")
            return
        err = run.error.get(self.doc.id) or (rec or {}).get("ai_error")
        if err:
            with ui.row().classes("items-center gap-2 w-full"):
                ui.label(_("The AI part failed; the other suggestions are shown.") if rec else
                         _("The analysis failed.")).classes("pbi-warn").tooltip(err)
                ui.button(_("Try again"), icon="refresh", on_click=self._retry).props("flat dense no-caps size=sm")
        elif rec is None or rec.get("stage") != "done":
            queued = any(d.id == self.doc.id for d in run.queue)
            ui.label(_("Waiting for its analysis.") if queued else _("Not analysed yet.")).classes("pbi-hint")
        elif rec.get("text_source") == "paperless":
            ui.label(_("Analysed from Paperless' own text.")).classes("pbi-hint")

    def _fields(self) -> None:
        with ui.element("div").classes("pbi-fields"):
            for fld in tri.SINGLE:
                if fld != "storage_path" or self.page.names["storage_path"]:
                    self._single(fld)
            self._date()
            self._tags()
        self._rules()
        self._why()
        if self.draft.new_names():
            self._new_objects()
        else:
            self.new_editor = None

    def _changed(self, fld: str) -> None:
        self.draft.touched.add(fld)
        self.fields.refresh()

    def _names(self, fld: str) -> dict[str, str]:
        """Every choice of a field: what exists, and the new names proposed or typed."""
        _ = self._
        out = {key_of(i): n for i, n in sorted(self.page.names[fld].items(), key=lambda x: x[1].casefold())}
        chosen = self.draft.tags if fld == "tags" else [self.draft.values[fld]]
        for k in [option_key(o) for o in self.draft.options(fld)] + chosen:
            if is_new(k):
                out[k] = _("{name} (new)").format(name=k[4:])
            elif k:
                out.setdefault(k, "#" + k[3:])   # set, but not visible to this user
        return out

    def _single(self, fld: str) -> None:
        _, dr = self._, self.draft

        def pick(key: str) -> None:
            dr.values[fld] = key or ""
            self._changed(fld)

        with ui.element("div").classes("pbi-field"):
            names = self._names(fld)
            self._head(fld, names.get(dr.current[fld], "") if dr.values[fld] != dr.current[fld] else None)
            with ui.row().classes("w-full no-wrap items-center gap-1"):
                ui.select(names, value=dr.values[fld] or None, with_input=True, clearable=True,
                          on_change=lambda e: pick(e.value)).props("outlined dense").classes("flex-1 min-w-0")
                if fld in self.page.can_add:
                    self._new_button(fld, pick)
            self._chips(fld, lambda o: dr.values[fld] == option_key(o), lambda o: pick(option_key(o)))
            self._similar(fld, lambda k: dr.values[fld] == k, pick)

    def _head(self, fld: str, was: str | None) -> None:
        _ = self._
        with ui.row().classes("w-full items-baseline gap-2"):
            ui.label(_(FIELD_NAMES[fld])).classes("pbi-label")
            if was is not None:
                ui.label(_("now: {value}").format(value=was or _("empty"))).classes("pbi-hint")

    def _date(self) -> None:
        _, dr = self._, self.draft

        def pick(v: str) -> None:
            dr.date = v
            self._changed("date")

        with ui.element("div").classes("pbi-field"):
            self._head("date", dr.current_date if dr.date != dr.current_date else None)
            ui.input(value=dr.date).props("outlined dense type=date").classes("w-full").on(
                "change", lambda e: pick(tri.iso_date(e.sender.value) or dr.current_date))
            self._chips("date", lambda o: dr.date == o["name"], lambda o: pick(o["name"]))

    def _tags(self) -> None:
        _, dr = self._, self.draft

        def put(keys: list[str]) -> None:
            dr.tags = list(dict.fromkeys(keys))
            self._changed("tags")

        def toggle(key: str) -> None:
            put([t for t in dr.tags if t != key] if key in dr.tags else [*dr.tags, key])

        with ui.element("div").classes("pbi-field pbi-wide"):
            self._head("tags", None)
            with ui.row().classes("w-full no-wrap items-center gap-1"):
                with ui.element("div").classes("flex-1 min-w-0"):
                    MultiPick(self._names("tags"), dr.tags, title=_("Tags"), empty=_("No tags"), on_change=put,
                              colors=self._tag_colors)
                if "tags" in self.page.can_add:
                    self._new_button("tags", lambda k: put([*dr.tags, k]))
            self._tag_input(lambda k: put([*dr.tags, k]))
            self._chips("tags", lambda o: option_key(o) in dr.tags, lambda o: toggle(option_key(o)))
            self._similar("tags", lambda k: k in dr.tags, toggle)

    def _tag_input(self, add) -> None:
        """Type a tag: the existing ones are offered, Enter takes the first."""
        _, tags = self._, self.draft.tags
        left = {key_of(i): n for i, n in sorted(self.page.names["tags"].items(), key=lambda x: x[1].casefold())
                if key_of(i) not in tags}
        if not left:
            return

        def picked(e) -> None:
            if e.value:
                self.focus_tags = True
                add(e.value)

        sel = ui.select(left, with_input=True, on_change=picked).props(
            f'outlined dense hide-dropdown-icon placeholder="{html.escape(_("Add a tag…"), quote=True)}"').classes(
            "w-full").style("max-width:280px")
        # Quasar marks no option by itself, and Enter would do nothing.
        sel.on("input-value", js_handler=(
            f"(v) => setTimeout(() => {{ const q = getElement({sel.id})?.$refs.qRef; if (!q || !v) return;"
            " q.setOptionIndex(-1); q.moveOptionSelection(1, true); }, 60)"))
        with sel.add_slot("no-option"):
            ui.label(_("Nothing matches.")).classes("pbi-hint").style("padding:8px 12px")
        if self.focus_tags:   # the redraw after a pick: ready for the next one
            self.focus_tags = False
            sel.run_method("focus")

    def _tag_colors(self, key: str) -> tuple[str, str] | None:
        """An existing tag's colours as everywhere in the app; a new one has none yet."""
        name = self.page.names["tags"].get(int(key[3:])) if key.startswith("id:") else None
        return tag_colors(name) if name else None

    def _chip(self, fld: str, key: str, on: bool):
        c = self._tag_colors(key) if fld == "tags" else None
        chip = ui.element("div").classes("pbi-chip" + (" is-on" if on else "") + (" is-tag" if c else ""))
        return chip.style(f"--tag-b:{c[0]};--tag-c:{c[1]}") if c else chip

    def _source_tip(self, o: dict, source: str) -> str:
        _ = self._
        if source == tri.ARCHIVE and "/" in o["reasons"].get(source, ""):
            n, of = o["reasons"][source].split("/")
            return _("{n} of the {total} most similar documents have it.").format(n=n, total=of)
        if source == tri.PAPERLESS:
            return _("Paperless' own suggestion: its matching rules and what it learned from your filing.")
        return o["reasons"].get(source, "")

    def _chips(self, fld: str, chosen, pick) -> None:
        """The suggestions, each with who says so; × turns one down for good."""
        _, options = self._, self.draft.options(fld)
        if not options:
            return
        with ui.element("div").classes("pbi-chips"):
            for o in options:
                with self._chip(fld, option_key(o), chosen(o)).props('role=button tabindex=0').on(
                        "click", lambda _e, o=o: pick(o)):
                    ui.label(o["name"]).classes("t")
                    if o["id"] is None and fld != "date":
                        ui.label(_("new")).classes("pbi-badge")
                    for s in o["sources"]:
                        badge = ui.label(_(SOURCE_NAMES[s])).classes("pbi-badge")
                        if tip := self._source_tip(o, s):
                            badge.tooltip(tip)
                    ui.button(icon="close").props("flat dense round size=xs").classes("card-action-btn").on(
                        "click.stop", lambda _e, o=o: self._reject(fld, o)).tooltip(_("Do not suggest this again"))
        if any(o["unchecked"] for o in options):
            ui.label(_("Not found in the text: {values}").format(
                values=", ".join(o["name"] for o in options if o["unchecked"]))).classes("pbi-hint")

    def _why(self) -> None:
        """Each suggestion's reasons and where the text says so, in one fold."""
        _, rows = self._, []
        for fld in FIELD_NAMES:
            for o in self.draft.options(fld):
                lines = [o["reasons"][tri.AI]] if o["reasons"].get(tri.AI) else []
                if tri.ARCHIVE in o["reasons"]:
                    lines.append(self._source_tip(o, tri.ARCHIVE))
                if o["passage"]:
                    lines.append(_("In the text: “{passage}”").format(passage=o["passage"]))
                if lines:
                    rows.append((f"{_(FIELD_NAMES[fld])} – {o['name']}: ", lines))
        near = (self.draft.rec or {}).get("near") or []
        if not rows and not near:
            return
        with ui.expansion(_("Why these suggestions"), icon="help_outline", value=self.why_open,
                          on_value_change=lambda e: setattr(self, "why_open", e.value)).props("dense"):
            with ui.column().classes("w-full gap-2 pt-1"):
                for name, lines in rows:
                    ui.label(name + " ".join(lines)).classes("pbi-why w-full")
                if near:
                    with ui.column().classes("pbi-why w-full gap-1"):
                        ui.label(_("“Archive” compared the text of the first pages with everything already read. "
                                   "These documents are the most similar; what at least half of them have is "
                                   "suggested:"))
                        for d in near:
                            ui.label(f"#{d['id']} {d['title']}").classes("pbi-near").on("click", js_handler=(
                                f"() => window.__pbViewer.openDoc({int(d['id'])}, {int(d['pages'])}, 0)"))

    def _similar(self, fld: str, chosen, pick) -> None:
        """Existing objects a proposed new name may mean."""
        _, names = self._, self.page.names[fld]
        shown = {option_key(o) for o in self.draft.options(fld)}
        ids = [i for i in self.draft.similar(fld) if i in names and key_of(i) not in shown]
        if not ids:
            return
        with ui.element("div").classes("pbi-chips items-center"):
            ui.label(_("Similar, already there:")).classes("pbi-hint")
            for i in ids:
                with self._chip(fld, key_of(i), chosen(key_of(i))).style("padding-right:9px").on("click", lambda _e, i=i: pick(key_of(i))):
                    ui.label(names[i]).classes("t")

    def _reject(self, fld: str, o: dict) -> None:
        store.reject(self.page.user, self.doc.id, fld, o["key"])
        self.draft.drop_option(fld, o["key"])
        self.fields.refresh()

    def _new_button(self, fld: str, pick) -> None:
        _ = self._

        def ask() -> None:
            with self.page.root, ui.dialog() as dlg, ui.card().classes("gap-3").style(
                    "background:var(--c-surface); width:min(420px,94vw);"):
                ui.label(_("New entry: {field}").format(field=_(FIELD_NAMES[fld]))).classes("pbi-title")
                name = ui.input(_("Name")).props(f"outlined dense autofocus maxlength={tri.NAME_MAX}").classes("w-full")

                def ok() -> None:
                    text = " ".join((name.value or "").split())
                    if not tri.norm(text):
                        return
                    # The same name in another spelling is the existing one.
                    oid = tri.exact(text, self.page.names[fld])
                    dlg.close()
                    pick(key_of(oid) if oid is not None else f"new:{text}")

                name.on("keydown.enter", ok)
                ui.label(_("It is created when you accept the document.")).classes("pbi-hint")
                with ui.row().classes("w-full justify-end gap-2"):
                    ui.button(_("Cancel"), on_click=dlg.close).props("flat dense no-caps")
                    ui.button(_("Use"), on_click=ok).props("unelevated dense no-caps color=primary")
            dlg.on("hide", dlg.delete)
            dlg.open()

        ui.button(icon="add", on_click=ask).props("flat dense round size=sm").classes(
            "card-action-btn flex-shrink-0").tooltip(_("New entry"))

    def _rules(self) -> None:
        _, dr = self._, self.draft
        rows = dr.active_rows()
        if not rows:
            return
        shown, rest = dr.split_rows(rows)
        if shown:
            with ui.element("div").classes("pbi-field").style("gap:10px"):
                ui.label(_("Custom fields")).classes("pbi-label")
                self._rule_rows(shown)
        if rest:
            with ui.expansion(_("Custom fields without a value ({n})").format(n=len(rest)), icon="edit_note",
                              value=self.rules_open,
                              on_value_change=lambda e: setattr(self, "rules_open", e.value)).props("dense"):
                with ui.element("div").classes("pbi-field pt-2").style("gap:10px"):
                    self._rule_rows(rest)

    def _rule_rows(self, rows: list[dict]) -> None:
        for r in rows:
            with ui.element("div").classes("pbi-field"):
                self._rule(r)

    def _rule(self, r: dict) -> None:
        _, dr, fid = self._, self.draft, r["field"]
        if r["status"] == pipe.SET:
            ui.label(f"{r['name']}: {r['display']}").classes("pbi-hint").style("color:var(--c-text-2)")
            return
        if r["status"] == pipe.LATER:
            ui.label(_("{field}: will be found when the document is read").format(field=r["name"])).classes("pbi-hint")
            return

        def put(v: str) -> None:
            dr.rules[fid] = v or ""
            dr.touched.add(f"rule:{fid}")

        fdef = self.page.defs.get(fid)
        kind = getattr(fdef, "data_type", "string")
        text = dr.rules.get(fid, "")
        if kind == "select":
            labels = [lab for _i, lab in fdef.options]
            ui.select(labels, value=text if text in labels else None, label=r["name"], clearable=True,
                      on_change=lambda e: put(e.value)).props("outlined dense").classes("w-full")
        elif kind == "longtext":
            ui.textarea(r["name"], value=text, on_change=lambda e: put(e.value)).props(
                "outlined dense autogrow").classes("w-full")
        else:
            ui.input(r["name"], value=text, on_change=lambda e: put(e.value)).props(
                "outlined dense clearable" + (" type=date stack-label" if kind == "date" else "")).classes("w-full")
        if r["status"] == pipe.AMBIGUOUS:
            ui.label(_("The rule found several values. Choose one, or leave it empty.")).classes("pbi-hint")
            with ui.element("div").classes("pbi-chips"):
                for v in r["values"]:
                    with ui.element("div").classes("pbi-chip" + (" is-on" if text == v["display"] else "")).style(
                            "padding-right:9px").on(
                            "click", lambda _e, v=v: (put(v["display"]), self.fields.refresh())):
                        ui.label(v["display"]).classes("t")
        elif r["status"] == pipe.UNFIT:
            ui.label(_("Found “{value}”, which does not fit this field.").format(value=r["display"])).classes("pbi-hint")
        elif r["status"] == pipe.NONE:
            ui.label(_("The rule found nothing.")).classes("pbi-hint")
        else:
            place = next((p for p in r["places"] if p["page"]), None)
            parts = [_("Found by your field rule")]
            if place:
                parts.append(_("page {n}: “{passage}”").format(n=place["page"], passage=place["context"]))
            if r["ocr"]:
                parts.append(_("OCR had read “{value}”").format(value=r["ocr"]))
            elif self._from_ocr(r) and not r["checked"]:
                parts.append(_("read by OCR, not checked"))
            ui.label(" · ".join(parts)).classes("pbi-hint")

    def _from_ocr(self, r: dict) -> bool:
        scans = set((self.draft.rec or {}).get("scan_pages") or [])
        return any(p["page"] in scans for p in r["places"])

    def _new_objects(self) -> None:
        _ = self._
        with ui.element("div").classes("pbi-field").style("gap:8px"):
            ui.label(_("New entries: {names}").format(names=", ".join(self.draft.new_names()))).classes("pbi-label")
            ui.label(_("Created in Paperless when you accept, with these owner and permissions.")).classes("pbi-hint")
            self.new_editor = AccessEditor(self.page, self.draft.new_access, pref=PREF_NEW)

    # ── owner and permissions ─────────────────────────────────────────────────

    async def _open_access(self, box) -> None:
        self.access_seen = True
        if self.access_drawn:
            return
        self.access_drawn = True
        _, page, dr = self._, self.page, self.draft
        try:
            await self.load_access()
        except Exception as exc:  # noqa: BLE001
            self.access_seen = self.access_drawn = False
            box.clear()
            with box:
                ui.label(_("Paperless did not answer.")).classes("pbi-warn").tooltip(str(exc))
            return
        box.clear()
        with box:
            if pipe.may_set_access(page.account, dr.access_now["owner"]):
                self.doc_access = AccessEditor(page, dr.access, pref=PREF_DOC, on_change=self._warn_access)
            else:
                owner = (page.users or {}).get(dr.access_now["owner"], f"#{dr.access_now['owner']}")
                ui.label(_("Owner: {name}. Only the owner may change this.").format(name=owner)).classes("pbi-hint")
        self._warn_access()

    async def load_access(self) -> None:
        """The document's owner and permissions now, and what the card starts
        from: the remembered setting where the user may change them."""
        dr = self.draft
        if dr.access_now is not None:
            return
        raw = await self.page.client.document_state(self.doc.id)
        dr.access_now = {"owner": raw.get("owner"), "permissions": clean_permissions(raw.get("permissions"))}
        saved = remembered_access(get_pref(PREF_DOC, None), self.page.account["id"])
        start = saved if saved and pipe.may_set_access(self.page.account, dr.access_now["owner"]) else dr.access_now
        dr.access = {"owner": start["owner"], "permissions": clean_permissions(start["permissions"])}

    def _warn_access(self) -> None:
        dr = self.draft
        lost = dr.access_changed() and not pipe.still_visible(self.page.account, dr.access)
        if lost:
            self.access_warn.set_text(self._("You would no longer see this document, and it would not be read."))
        self.access_warn.set_visibility(lost)

    # ── actions ───────────────────────────────────────────────────────────────

    def _retry(self) -> None:
        p = self.page
        pipe.retry(p.user, p.token, p.client, p.account, self.doc)
        self.poll(store.load(p.user)["docs"])

    async def _delete(self) -> None:
        with self.page.root:   # the card, and the button's slot with it, is gone at the end
            await self._ask_delete()

    async def _ask_delete(self) -> None:
        from services.paperless import DocumentChanged, PaperlessRefused

        if self.busy:
            return
        _, page, d = self._, self.page, self.doc
        self.busy = True
        try:
            if not await page.ask(_("Delete “{title}” (#{id})?").format(title=d.title or "", id=d.id),
                                  _("It goes to the trash in Paperless and can be restored there until the trash is "
                                    "emptied."), _("Delete"), color="negative"):
                return
            await pipe.delete(page.user, page.client, d)
        except DocumentChanged:
            ui.notify(_("#{id} was changed in Paperless meanwhile. It was not deleted; the card is loaded again.")
                      .format(id=d.id), type="warning")
            await page.reload()
            return
        except PaperlessRefused as exc:
            ui.notify(_("Paperless refused: {err}").format(err=exc), type="negative", multi_line=True)
            return
        except Exception as exc:  # noqa: BLE001
            log.warning("[inbox] deleting #%s failed", d.id, exc_info=True)
            ui.notify(_("Could not delete the document: {err}").format(err=exc), type="negative")
            return
        finally:
            self.busy = False
        page.docs = [x for x in page.docs if x.id != d.id]
        page.remove(self)
        ui.notify(_("#{id} is in Paperless' trash.").format(id=d.id), type="positive")

    def _leave(self) -> None:
        self.page.remove(self)

    def _remember(self) -> None:
        me = self.page.account["id"]
        for editor, pref in ((self.doc_access, PREF_DOC), (self.new_editor, PREF_NEW)):
            if editor is not None:
                if editor.remember.value:
                    set_pref(pref, access_pref(editor.value, me))
                elif get_pref(pref, None):
                    set_pref(pref, None)

    async def _confirm_lost(self) -> bool:
        _ = self._
        return await self.page.ask(_("You would no longer see this document, and it would not be read."), "",
                                   _("Accept anyway"))

    async def _confirm_access(self) -> bool:
        """Owner and permissions in a dialog, for a user who never opened them
        on the card. Nothing to ask where only the owner may change them."""
        await self.load_access()
        page, dr, _ = self.page, self.draft, self._
        if not pipe.may_set_access(page.account, dr.access_now["owner"]):
            return True

        def editor() -> None:
            self.doc_access = AccessEditor(page, dr.access, pref=PREF_DOC, on_change=self._warn_access)

        ok = await page.ask(_("Who may see this document?"), _("You have not looked at owner and permissions yet."),
                            _("Accept"), body=editor)
        if not ok:
            self.doc_access = None   # its "Remember" counts only with Accept
        return ok

    async def accept(self, quiet: bool = False) -> str | None:
        """File it. The outcome, or None when nothing was written."""
        with self.page.root:   # the card, and the button's slot with it, may be gone by the end
            return await self._accept(quiet)

    async def _accept(self, quiet: bool) -> str | None:
        from services.field_rules import Unfit
        from services.paperless import DocumentChanged, FieldConflict, PaperlessRefused

        if self.busy:
            return None
        _, page, dr = self._, self.page, self.draft
        self.busy = True
        self.accept_btn.props("loading")
        try:
            if get_pref(PREF_DOC, None):
                await self.load_access()   # remembered, and not opened yet
            if quiet and not dr.agreed():
                return None
            if not quiet and not self.access_seen and not get_pref(PREF_DOC, None) and not await self._confirm_access():
                return None
            if dr.access_changed() and not pipe.still_visible(page.account, dr.access) and not await self._confirm_lost():
                return None
            out = await pipe.accept(page.user, page.client, self.doc, dr.choice(page.defs))
        except Unfit as exc:
            ui.notify(_("This value does not fit its field — {err}").format(err=exc), type="warning")
            return None
        except (DocumentChanged, FieldConflict):
            ui.notify(_("#{id} was changed in Paperless meanwhile. Nothing was written; the card is loaded again.")
                      .format(id=self.doc.id), type="warning")
            await page.reload()
            return None
        except PaperlessRefused as exc:
            ui.notify(_("Paperless refused: {err}").format(err=exc), type="negative", multi_line=True)
            await page.load_names()   # an object created before the refusal exists now
            return None
        except Exception as exc:  # noqa: BLE001 — Paperless away: the card stays as it is
            log.warning("[inbox] accepting #%s failed", self.doc.id, exc_info=True)
            ui.notify(_("Could not file the document: {err}").format(err=exc), type="negative")
            return None
        finally:
            self.busy = False
            if not self.accept_btn.is_deleted:
                self.accept_btn.props(remove="loading")
        self._remember()
        if dr.new_names():
            await page.load_names()
        page.remove(self)
        if not quiet:
            ui.notify({
                pipe.QUEUED: _("Filed. It waits in the reading queue; start the reading on the dashboard."),
                pipe.UNREADABLE: _("Filed. You can no longer see it, so it is not read."),
                pipe.TAG_KEPT: _("Filed, but Paperless kept the inbox tag, so it is not read."),
            }[out], type="positive" if out == pipe.QUEUED else "warning")
        return out


class InboxPage:
    def __init__(self) -> None:
        from pipelines.field_fill import user_client

        self._ = get_translator()
        self.user: str = ng_app.storage.user.get("paperless_user", "")
        self.token = get_session_token() or ""
        self.client = user_client(self.token)
        self.docs: list = []
        self.cards: dict[int, Card] = {}
        self.left: set[int] = set()
        self.limit = FIRST_CARDS
        self.names: dict[str, dict[int, str]] = {f: {} for f in tri.KINDS}
        self.users = self.groups = None
        self.superusers: set[int] = set()
        self.account: dict = {}
        self.can_add: set[str] = set()
        self.skip_tags: set[int] = set()
        self.defs: dict = {}
        self.ready = False

    def build(self) -> None:
        _ = self._
        ui.add_css(_CSS)
        self.root = ui.element("div").classes("w-full")   # dialogs outlive a card's redraw here
        with self.root, ui.element("div").classes("pbi-wrap"):
            with ui.row().classes("w-full items-center gap-2"):
                with ui.column().classes("gap-0 flex-1").style("min-width:200px"):
                    ui.label(_("Document inbox")).classes("text-xl font-bold").style("color:var(--c-text)")
                    self.line = ui.label(_("Checking Paperless…")).classes("pbi-hint")
                self.start_btn = ui.button(_("Start analysis"), icon="play_arrow", on_click=self.start).props(
                    "unelevated dense no-caps color=primary")
                self.start_btn.set_visibility(False)
                self.all_btn = ui.button(_("Accept all that agree"), icon="done_all", on_click=self.accept_all).props(
                    "outline dense no-caps")
                self.all_btn.set_visibility(False)
            self.box = ui.element("div").classes("w-full").style("display:flex;flex-direction:column;gap:14px")
            self.more = ui.button(_("Show more"), on_click=self._more).props("flat dense no-caps")
            self.more.set_visibility(False)
        ui.timer(0.1, self.reload, once=True)
        ui.timer(1.5, self.poll)

    async def ask(self, title: str, text: str, yes: str, *, color: str = "primary", body=None) -> bool:
        """A question with Cancel; `body` draws more into it. False when closed."""
        _ = self._
        with self.root, ui.dialog() as dlg, ui.card().classes("gap-3").style(
                f"background:var(--c-surface); width:min({560 if body else 440}px,94vw); max-width:94vw;"):
            ui.label(title).classes("pbi-title")
            if text:
                ui.label(text).classes("pbi-hint")
            if body:
                body()
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button(_("Cancel"), on_click=lambda: dlg.submit(False)).props("flat dense no-caps")
                ui.button(yes, on_click=lambda: dlg.submit(True)).props(f"unelevated dense no-caps color={color}")
        ok = bool(await dlg)
        dlg.delete()
        return ok

    def _open_docs(self) -> list:
        """What would be analysed now: not done, not on its way, not left alone."""
        run = pipe.run_of(self.user)
        busy = {d.id for d in run.queue} | {run.current}
        return [d for d in self.docs if d.id not in self.left and d.id not in busy
                and pipe.needs_analysis(self.user, d)]

    def start(self) -> None:
        todo = self._open_docs()
        if not todo:
            return
        background_tasks.create(pipe.warm_model(self.user, self.token), name="inbox model")
        pipe.ensure(self.user, self.token, self.client, self.account, [*pipe.run_of(self.user).queue, *todo])
        self.poll()

    async def load_names(self) -> None:
        self.client.invalidate_maps()
        self.names["correspondent"] = await self.client.get_correspondent_map()
        self.names["document_type"] = await self.client.get_document_types_map()
        self.names["tags"] = {i: n for i, n in (await self.client.get_tag_map()).items() if i not in self.skip_tags}

    async def reload(self) -> None:
        _ = self._
        try:
            docs, self.account, (self.users, self.superusers), self.groups, paths, self.defs, tid, _c = (
                await asyncio.gather(
                    pipe.list_inbox(self.client), self.client.account(), self.client.users(), self.client.named("groups"),
                    self.client.named("storage_paths"), self.client.get_custom_fields(), pipe.tag_id(self.client),
                    refresh_tag_colors()))
            self.skip_tags = {tid} if tid is not None else set()
            self.names["storage_path"] = paths or {}
            self.can_add = pipe.may_add(self.account)
            await self.load_names()
            may_change = self.account["superuser"] or "change_document" in self.account["permissions"]
            self.docs = docs if may_change else []
        except Exception as exc:  # noqa: BLE001
            log.warning("[inbox] loading for %s failed: %s: %s", self.user, type(exc).__name__, exc)
            self.line.set_text(_("Paperless did not answer."))
            return
        store.keep_only(self.user, {d.id for d in self.docs})
        pipe.refresh(self.user, self.docs)
        self.ready = True
        self.show()

    def show(self) -> None:
        """The cards for the current list; one whose document did not change stays, edits and all."""
        waiting = [d for d in self.docs if d.id not in self.left]
        want = {d.id: d for d in waiting[:self.limit]}
        for i, card in list(self.cards.items()):
            if i not in want or pipe.stamp(want[i]) != pipe.stamp(card.doc):
                card.element.delete()
                del self.cards[i]
        with self.box:
            for pos, (i, d) in enumerate(want.items()):
                if i not in self.cards:
                    self.cards[i] = Card(self, d)
                self.cards[i].element.move(target_index=pos)
        self.more.set_visibility(len(waiting) > self.limit)
        self.poll()

    def _more(self) -> None:
        self.limit += FIRST_CARDS
        self.show()

    def remove(self, card: Card) -> None:
        self.left.add(card.doc.id)
        pipe.skip(self.user, card.doc.id)
        self.show()

    def poll(self) -> None:
        if not self.ready:
            return
        _, recs = self._, store.load(self.user)["docs"]
        for card in list(self.cards.values()):
            card.poll(recs)
        waiting = [d for d in self.docs if d.id not in self.left]
        run = pipe.run_of(self.user)
        todo = len(run.queue) + (run.current is not None)
        parts = [_("{n} documents waiting").format(n=len(waiting)) if waiting else  # TODO i18n-plural
                 _("Nothing is waiting in the inbox.")]
        if todo:
            parts.append(_("{n} still to analyse").format(n=todo))
        self.line.set_text(" · ".join(parts))
        new = len(self._open_docs())
        self.start_btn.set_text(_("Start analysis ({n})").format(n=new))
        self.start_btn.set_visibility(new > 0)
        n = sum(1 for c in self.cards.values() if c.draft.agreed())
        self.all_btn.set_text(_("Accept all that agree ({n})").format(n=n))
        self.all_btn.set_visibility(n > 0)

    async def accept_all(self) -> None:
        """Only cards where two sources stand behind every field, nothing new
        is created and no permission changes; the rest stays for a look."""
        _ = self._
        cards = [c for c in self.cards.values() if c.draft.agreed()]
        unseen = sum(1 for c in cards if not c.access_seen)
        if unseen and not get_pref(PREF_DOC, None) and not await self.ask(
                _("File {n} documents?").format(n=len(cards)),   # TODO i18n-plural
                _("You have not looked at owner and permissions of {n} of them. They stay as they are in Paperless.")
                .format(n=unseen), _("Accept")):
            return
        self.all_btn.props("loading")
        done = 0
        try:
            for card in cards:
                if await card.accept(quiet=True) is not None:
                    done += 1
        finally:
            self.all_btn.props(remove="loading")
        ui.notify(_("{n} documents filed.").format(n=done), type="positive" if done else "warning")  # TODO i18n-plural


@ui.page("/inbox")
def inbox_page() -> None:
    if not require_auth():
        return
    page_layout()
    InboxPage().build()
