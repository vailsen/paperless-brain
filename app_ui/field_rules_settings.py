"""Settings > Documents > Field rules (docs/field-rules-plan.md, Part 2).

A rule fills an existing Paperless custom field from what ingestion extracted,
in code, per user. The editor shows its preview over the user's own archive
while it is edited, so "Save" is the decision: saving an active rule rescans
every document the user can edit and writes. A draft never writes.
"""

from __future__ import annotations

import asyncio
import html

from nicegui import ui

from i18n import get_translator
from pipelines import field_fill as ff
from services import field_rules as fr

#: Rows shown per outcome in the preview.
PREVIEW_ROWS = 40


def _client(token: str):
    return ff.user_client(token)


def _chip_values(values) -> list[str]:
    out: list[str] = []
    for v in values or []:
        v = " ".join(str(v).split())
        if v and v not in out:
            out.append(v)
    return out


def _chip_input(label: str, values: list[str]):
    """Values as chips: typed, then Enter. Text left in the box when it
    loses focus is added too — a chip input that drops a typed label without
    a word looked like it had taken it."""
    el = ui.input_chips(label, value=list(values or []), new_value_mode="add-unique").props(
        "outlined dense hide-dropdown-icon").classes("w-full")
    typed = {"v": ""}

    def _typed(e) -> None:
        typed["v"] = e.args if isinstance(e.args, str) else ""

    def _blur(_e) -> None:
        t = " ".join((typed["v"] or "").split())
        typed["v"] = ""
        if t and t not in (el.value or []):
            el.set_value([*(el.value or []), t])

    el.on("input-value", _typed)
    el.on("blur", _blur)
    return el


def _outcome_labels(_) -> dict[str, str]:
    return {
        ff.WRITE: _("Would write"),
        ff.CHANGE: _("Would change"),
        ff.CLEAR: _("Would clear"),
        ff.SAME: _("Unchanged"),
        ff.AMBIGUOUS: _("Ambiguous — left empty"),
        ff.MANUAL: _("Set by hand — left alone"),
        ff.REMOVED: _("Removed by hand — not written again"),
        ff.UNFIT: _("Does not fit the field"),
        ff.NO_MATCH: _("No match"),
        ff.READ_ONLY: _("No write permission"),
        ff.NO_SIDECAR: _("Not analysed yet"),
    }


def _reason(_, plan: ff.Plan) -> str:
    """Where the value was found, in words."""
    r = plan.reason or ""
    if plan.action == ff.AMBIGUOUS:
        if r == "area":
            return _("different text in the area on several pages")
        if r == "labelled":
            return _("several values next to a label")
        if r == "in the title":
            return _("several values in the title")
        return _("several values in the document")
    if r == "labelled":
        ev = next((c for c in plan.evidence if c.labelled), None)
        if ev is not None:
            where = _("p. {n}").format(n=ev.page) if ev.page else ""
            return (_("after “{label}”").format(label=ev.label) + (f", {where}" if where else "")).strip()
        return _("labelled")
    if r == "in the title":
        return _("in the title")
    return {
        "only value": _("only value in the document"),
        "all values": _("every value"),
        "area": _("printed in the area"),
        "no match": _("pattern not found"),
        "no labelled match": _("found, but never next to a label"),
        "only mentions": _("only mentions (after a not-after word)"),
        "out of scope": _("outside the rule's scope"),
        "set by hand": _("set by hand"),
        "removed by hand": _("removed by hand"),
        "not analysed yet": _("not analysed yet"),
        "no write permission": _("no write permission"),
        "not in the region": _("nothing in the area"),
        "position not found": _("position not found on the page (no text layer?)"),
    }.get(r, r)


def _title_line(_, plan: ff.Plan) -> str:
    if plan.title_action == ff.TITLE_RENAME:
        return "→ " + plan.new_title
    if plan.title_action == ff.TITLE_MANUAL:
        return _("title set by hand — not renamed")
    return ""


def field_rules_setting(username: str, token: str) -> None:
    _ = get_translator()
    ui.separator().classes("my-4")
    ui.label(_("Field rules")).classes("text-sm font-semibold").style("color:var(--c-text)")
    ui.label(_(
        "Fill a Paperless custom field from what the analysis found — a report "
        "number, an order number, a date. Code finds the value by its shape and "
        "the label next to it; no AI model is asked. A value you set or removed "
        "in Paperless is never changed."
    )).classes("text-xs w-full").style("color:var(--c-text-muted)")

    page_client = ui.context.client
    from app_ui.field_area_dialog import install as _install_area

    _install_area()
    # A document from the preview opens in the document dialog on top of the
    # rule editor — a new tab or a navigation lost the half-built rule.
    from app_ui.document_dialog import create_document_dialog

    open_document, _doc_dlg = create_document_dialog(client_fn=lambda: _client(token))
    _docs_by_id: dict[int, object] = {}

    async def _open_doc(e) -> None:
        from models.result_document import DocumentResult

        try:
            doc_id = int(e.args)
        except (TypeError, ValueError):
            return
        doc = _docs_by_id.get(doc_id)
        if doc is None:
            try:
                found = await _client(token).list_documents(ids=[doc_id])
            except Exception:  # noqa: BLE001
                found = []
            if not found:
                return
            doc = found[0]
        await open_document(DocumentResult(document=doc))

    ui.on("pb_fr_doc", _open_doc)
    ui.add_body_html(
        "<script>(function(){if(window.__pbFrDoc)return;window.__pbFrDoc=1;"
        "document.addEventListener('click',function(e){var a=e.target.closest&&e.target.closest('[data-fr-doc]');"
        "if(!a)return;e.preventDefault();emitEvent('pb_fr_doc',a.dataset.frDoc);});})();</script>"
    )

    @ui.refreshable
    def rule_list() -> None:
        rules = ff.rules(username)
        j = ff.job(username)
        if j.running:
            with ui.row().classes("w-full items-center gap-2"):
                ui.spinner(size="sm")
                ui.label(_("Applying field rules … {done} of {total}").format(
                    done=j.done, total=j.total or "?")).classes("text-xs").style("color:var(--c-text-2)")
                ui.button(_("Stop"), on_click=lambda: (setattr(j, "stop", True))).props("flat dense size=sm")
        elif j.result is not None or j.error:
            msg = (_("Last run failed: {e}").format(e=j.error) if j.error else
                   _("Last run: {n} value(s) written, {m} document(s) renamed.").format(
                       n=j.result.written, m=j.result.renamed))
            ui.label(msg).classes("text-xs w-full").style(
                "color:var(--c-warn)" if j.error else "color:var(--c-text-muted)")
        if not rules:
            ui.label(_("No rules yet.")).classes("text-xs").style("color:var(--c-text-muted)")
        for rule in rules:
            with ui.row().classes("w-full items-center gap-2 no-wrap").style(
                "border:1px solid var(--c-border); border-radius:6px; padding:6px 10px"
            ):
                with ui.column().classes("gap-0 flex-1 min-w-0"):
                    ui.label(rule.field_name or f"#{rule.field_id}").classes("text-sm w-full").style(
                        "color:var(--c-text)")
                    ui.label(", ".join(rule.examples[:3])).classes("text-xs w-full ellipsis").style(
                        "color:var(--c-text-muted); font-family:ui-monospace,monospace")
                state = {fr.ACTIVE: _("active"), fr.PAUSED: _("paused"), fr.DRAFT: _("draft")}[rule.state]
                ui.label(state).classes("text-xs shrink-0").style(
                    "color:var(--c-text-2)" if rule.state == fr.ACTIVE else "color:var(--c-text-muted)")
                with ui.button(icon="more_vert").props("flat dense round size=sm"):
                    with ui.menu():
                        ui.menu_item(_("Edit"), on_click=lambda r=rule: open_editor(r))
                        if rule.state == fr.ACTIVE:
                            ui.menu_item(_("Rescan now"), on_click=lambda r=rule: _rescan([r.id]))
                            ui.menu_item(_("Pause"), on_click=lambda r=rule: _set_state(r, fr.PAUSED))
                        else:
                            ui.menu_item(_("Activate"), on_click=lambda r=rule: _set_state(r, fr.ACTIVE))
                        ui.menu_item(_("Fill removed values again"), on_click=lambda r=rule: _reset(r))
                        ui.menu_item(_("Delete…"), on_click=lambda r=rule: _delete(r))
        with ui.row().classes("w-full gap-2 mt-1"):
            ui.button(_("New rule"), icon="add", on_click=lambda: open_editor(None)).props("flat dense size=sm")
            if any(r.state == fr.ACTIVE for r in rules):
                ui.button(_("Rescan all"), icon="refresh", on_click=lambda: _rescan(None)).props(
                    "flat dense size=sm")

    def _watch() -> None:
        if ff.job(username).running or getattr(_watch, "was", False):
            _watch.was = ff.job(username).running
            rule_list.refresh()

    rule_list()
    ui.timer(1.5, _watch)

    def _rescan(rule_ids: list[str] | None) -> None:
        ff.start(username, _client(token), rule_ids=rule_ids)
        _watch.was = True
        rule_list.refresh()

    async def _set_state(rule: fr.Rule, state: str) -> None:
        await ff.set_state(username, rule.id, state)
        if state == fr.ACTIVE:
            _rescan([rule.id])
        rule_list.refresh()

    async def _reset(rule: fr.Rule) -> None:
        n = await ff.reset_cleared(username, rule.id)
        ui.notify(_("{n} document(s) will be filled again.").format(n=n))
        if rule.state == fr.ACTIVE:
            _rescan([rule.id])

    async def _delete(rule: fr.Rule) -> None:
        with page_client.content, ui.dialog() as dlg, ui.card().style(
            "background:var(--c-surface); width:min(94vw,480px)"
        ):
            ui.label(_("Delete the rule for “{f}”?").format(f=rule.field_name)).classes(
                "text-base font-semibold").style("color:var(--c-text)")
            ui.label(_(
                "The values it wrote can stay in Paperless as ordinary values, or be "
                "removed. A value you changed by hand stays either way."
            )).classes("text-sm w-full").style("color:var(--c-text-2)")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button(_("Cancel"), on_click=lambda: dlg.submit(None)).props("flat dense")
                ui.button(_("Remove its values"), on_click=lambda: dlg.submit("clear")).props("flat dense")
                ui.button(_("Keep the values"), on_click=lambda: dlg.submit("keep")).props(
                    "unelevated dense color=primary")
        choice = await dlg
        dlg.delete()
        if not choice:
            return
        if choice == "clear":
            n = await ff.clear_rule_values(username, _client(token), rule.id)
            ui.notify(_("{n} value(s) removed.").format(n=n))
        await ff.delete_rule(username, rule.id)
        rule_list.refresh()

    async def open_editor(rule: fr.Rule | None, prefill: dict | None = None) -> None:
        await _editor(username, token, rule, prefill, page_client, on_saved=lambda: (
            setattr(_watch, "was", True), rule_list.refresh()), docs_by_id=_docs_by_id)

    # "Make a field rule" from a reference (Library, browser): ?rule_from=<value>
    try:
        from nicegui import context

        q = context.client.request.query_params if context.client.request else {}
        seed = q.get("rule_from") if q else None
    except Exception:  # noqa: BLE001
        seed = None
    if seed:
        ui.timer(0.3, lambda: open_editor(None, prefill=prefill_from_reference(seed)), once=True)


def prefill_from_reference(value: str) -> dict:
    """Examples and labels for a draft rule, from the cross-references that
    share `value`'s key: the spellings the documents use and the labels the
    analysis gave them."""
    from services.clients import cross_ref_index
    from services.cross_ref_index import _normalise

    key = _normalise(value)
    spellings: list[str] = []
    labels: list[str] = []
    try:
        entries = cross_ref_index.entries_for(key)
    except Exception:  # noqa: BLE001
        entries = []
    for e in entries:
        v, t = str(e.get("value") or ""), str(e.get("type") or "")
        if v and v not in spellings:
            spellings.append(v)
        if t and t not in labels:
            labels.append(t)
    if not spellings:
        spellings.append(value)
    # Other values under the same labels show the shape's range ("VS 2025/147").
    for t in labels[:2]:
        for v in cross_ref_index.values_with_type(t, limit=5):
            if v not in spellings:
                spellings.append(v)
    return {"examples": spellings[:10], "labels": labels[:6]}


async def _editor(username: str, token: str, rule: fr.Rule | None, prefill: dict | None,
                  page_client, on_saved, docs_by_id: dict | None = None) -> None:
    _ = get_translator()
    client = _client(token)
    try:
        defs, docs, tag_map, corr_map, type_map = await asyncio.gather(
            client.get_custom_fields(), client.list_catalogue(), client.get_tag_map(),
            client.get_correspondent_map(), client.get_document_types_map(),
        )
    except Exception as exc:  # noqa: BLE001
        ui.notify(_("Paperless could not be reached: {e}").format(e=exc), type="negative")
        return
    if docs_by_id is not None:
        docs_by_id.clear()
        docs_by_id.update({d.id: d for d in docs})
    taken = {r.field_id for r in ff.rules(username) if not rule or r.id != rule.id}
    fillable = {fid: d for fid, d in defs.items() if d.data_type in fr.FILLABLE}
    r = fr.Rule.from_dict(rule.to_dict()) if rule else fr.Rule()
    if prefill:
        r.examples = prefill.get("examples") or r.examples
        r.labels = prefill.get("labels") or r.labels
    outcome_labels = _outcome_labels(_)
    st: dict = {"preview": None, "error": "", "busy": False, "pending": False}

    nums: list = []

    def _step(n: int, question: str) -> None:
        with ui.row().classes("w-full items-center gap-2 no-wrap pb-fr-step"):
            nums.append(ui.label(str(n)).classes("pb-fr-num"))
            ui.label(question).classes("text-sm font-semibold").style("color:var(--c-text)")

    def _hint(text: str):
        return ui.label(text).classes("text-xs w-full").style("color:var(--c-text-muted)")

    # Persistent: a click beside it must not throw away a rule half written.
    with page_client.content, ui.dialog().props("persistent") as dlg, ui.card().classes("pb-fr-card"):
        with ui.row().classes("w-full items-center no-wrap"):
            ui.label(_("Edit field rule") if rule else _("New field rule")).classes(
                "text-base font-semibold flex-1").style("color:var(--c-text)")
            ui.button(icon="close", on_click=lambda: dlg.submit(None)).props(
                "flat dense round size=sm").tooltip(_("Close"))
        with ui.element("div").classes("pb-fr-body"):
            with ui.element("div").classes("pb-fr-form"):
                with ui.column().classes("w-full gap-2"):
                    # ── 1 Which field ──────────────────────────────────────
                    _step(1, _("Which field?"))
                    if not fillable:
                        ui.label(_(
                            "No custom field you can see in Paperless can be filled. Create one "
                            "in Paperless-ngx (Custom fields) first."
                        )).classes("text-sm w-full").style("color:var(--c-warn)")
                    opts = {fid: f"{d.name} ({d.data_type})" for fid, d in sorted(
                        fillable.items(), key=lambda kv: kv[1].name.casefold()) if fid not in taken}
                    field_sel = ui.select(opts, value=r.field_id if r.field_id in opts else None,
                                          label=_("Custom field")).props("outlined dense").classes("w-full")
                    _hint(_("Only existing fields — create a field in Paperless-ngx. One rule per field."))

                    # ── 2 Which documents ──────────────────────────────────
                    _step(2, _("Which documents?"))
                    sc = r.scope or {}
                    with ui.element("div").classes("w-full pb-fr-scope"):
                        types_sel = ui.select(dict(sorted(type_map.items(), key=lambda kv: kv[1].casefold())),
                                              value=list(sc.get("document_types") or []), multiple=True,
                                              label=_("Document types")).props(
                            "outlined dense use-chips").classes("w-full")
                        corr_sel = ui.select(dict(sorted(corr_map.items(), key=lambda kv: kv[1].casefold())),
                                             value=list(sc.get("correspondents") or []), multiple=True,
                                             label=_("Correspondents")).props(
                            "outlined dense use-chips use-input").classes("w-full")
                        tags_sel = ui.select(dict(sorted(tag_map.items(), key=lambda kv: kv[1].casefold())),
                                             value=list(sc.get("tags") or []), multiple=True,
                                             label=_("Tags (any of)")).props(
                            "outlined dense use-chips use-input").classes("w-full")
                        fields_sel = ui.select({fid: d.name for fid, d in sorted(
                            defs.items(), key=lambda kv: kv[1].name.casefold())},
                            value=list(sc.get("fields") or []), multiple=True,
                            label=_("Has a value in (any of)")).props(
                            "outlined dense use-chips use-input").classes("w-full")
                    scope_n = ui.label("").classes("text-xs w-full").style("color:var(--c-text-2)")
                    _hint(_("Empty: all your documents. The rule does not look at any other document."))

                    # ── 3 What it takes ────────────────────────────────────
                    _step(3, _("What should it take?"))
                    extract_sel = ui.radio({
                        fr.EXTRACT_PATTERN: _("Values of a pattern — e.g. a report number"),
                        fr.EXTRACT_TEXT: _("Everything in an area, as written"),
                        fr.EXTRACT_TERMS: _("Everything in an area, as separate terms (one per line)"),
                    }, value=r.extract if r.extract in fr.EXTRACTS else fr.EXTRACT_PATTERN).props(
                        "dense").classes("text-sm")
                    extract_hint = ui.label("").classes("text-xs w-full").style("color:var(--c-text-muted)")
                    pat_box = ui.column().classes("w-full gap-2")
                    with pat_box:
                        how_sel = ui.radio({"examples": _("From examples"),
                                            "regex": _("Regular expression")},
                                           value="regex" if r.pattern.regex else "examples").props(
                            "dense inline").classes("text-sm")
                        ex_in = _chip_input(_("Examples"), r.examples)
                        _hint(_(
                            "Type a value as it appears in your documents and press Enter. Add every "
                            "spelling that should be found — with and without a suffix, “26” and "
                            "“2026” — the rule finds exactly the shapes your examples show."
                        ))
                        rx_box = ui.column().classes("w-full gap-1")
                        with rx_box:
                            rx_in = ui.input(_("Regular expression"), value=r.pattern.regex).props(
                                "outlined dense").classes("w-full").style(
                                "font-family:ui-monospace,monospace")
                            _hint(_(
                                "Found anywhere in the text, never inside a longer word or number — "
                                "no ^ or $ needed. A group named “value” is what is written; otherwise "
                                "the whole match. The examples above are checked against it."
                            ))
                        with ui.row().classes("w-full items-start gap-2 no-wrap"):
                            ui.label(_("Recognised:")).classes("text-xs shrink-0 pt-1").style(
                                "color:var(--c-text-muted)")
                            chips = ui.html("").classes("flex-1 min-w-0")
                        spell_row = ui.row().classes("w-full items-center gap-2")
                        with spell_row:
                            ui.label(_("Written as:")).classes("text-xs shrink-0").style(
                                "color:var(--c-text-muted)")
                            written = ui.label("").classes("text-sm").style(
                                "font-family:ui-monospace,monospace; color:var(--c-text); overflow-wrap:anywhere")
                            ui.element("div").style("flex:1")
                            spell = ui.toggle({False: _("unified"), True: _("as on the page")},
                                              value=bool(r.as_found)).props("dense no-caps unelevated size=sm")
                        spell_hint = _hint(_(
                            "Unified: spaces and separators as in your first example, a year with four "
                            "digits — one spelling, so Paperless finds every document by it."
                        ))

                    # ── 4 How the own value is recognised ──────────────────
                    lab_box = ui.column().classes("w-full gap-2")
                    with lab_box:
                        _step(4, _("How is the document's own value recognised?"))
                        lab_in = _chip_input(_("Words before the value"), r.labels)
                        _hint(_(
                            "The label printed next to the value, e.g. “Report No.”. Case, spaces and dots "
                            "do not matter; * stands for any letters (“*number”)."
                        ))
                        mode_sel = ui.radio({
                            fr.LABEL_PREFERRED: _("Prefer these words"),
                            fr.LABEL_REQUIRED: _("Only next to these words"),
                            fr.LABEL_OFF: _("The pattern is enough"),
                        }, value=r.label_mode).props("inline dense").classes("text-sm")
                        mode_hint = ui.label("").classes("text-xs w-full").style("color:var(--c-text-muted)")
                        title_cb = ui.checkbox(_("Also look in the title"), value=r.use_title).classes(
                            "text-sm")
                        neg_in = _chip_input(_("Not when after"), r.not_after)
                        _hint(_(
                            "Words that make a value a mention of another document, e.g. “see”, "
                            "“previous reports”, “replaces”."
                        ))

                    # ── 5 Where on the page ────────────────────────────────
                    where_q = _("Where is it printed?")
                    _step(5, where_q)
                    st["region"] = dict(r.region or {})
                    page_opts = {0: _("Every page"), -1: _("Last page"),
                                 **{n: _("Page {n}").format(n=n) for n in range(1, 6)}}
                    cur_page = int(st["region"].get("page") or 0)
                    if cur_page not in page_opts:
                        page_opts[cur_page] = _("Page {n}").format(n=cur_page)
                    with ui.row().classes("w-full items-start gap-3 no-wrap"):
                        thumb = ui.html("", sanitize=False)
                        with ui.column().classes("gap-2 flex-1 min-w-0"):
                            band_lbl = ui.label("").classes("text-sm w-full").style("color:var(--c-text)")
                            page_sel = ui.select(page_opts, value=cur_page, label=_("Page")).props(
                                "outlined dense").style("min-width:150px")
                            with ui.row().classes("gap-2"):
                                draw_btn = ui.button(_("Draw the area"), icon="gesture").props(
                                    "outline dense no-caps size=sm")
                                rm_btn = ui.button(_("Remove"), icon="close").props("flat dense no-caps size=sm")
                    where_hint = ui.label("").classes("text-xs w-full").style("color:var(--c-text-muted)")

                    # ── 6 Rename ───────────────────────────────────────────
                    _step(6, _("Rename the documents? (optional)"))
                    rename_cb = ui.checkbox(_("Rename the documents this rule fills"),
                                            value=bool(r.rename)).classes("text-sm")
                    from pipelines.title_rename import DEFAULT_TEMPLATE
                    from services.user_prefs import get_pref

                    general = (get_pref("rename_title_template", DEFAULT_TEMPLATE) or "").strip() \
                        or DEFAULT_TEMPLATE
                    tpl_in = ui.input(_("Name template"), value=r.rename_template or general).props(
                        "outlined dense").classes("w-full").style("font-family:ui-monospace,monospace")
                    tpl_note = ui.label("").classes("text-xs w-full").style("color:var(--c-text-2)")
                    _hint(_(
                        "Prefilled with your general template. Only the documents the rule fills are "
                        "renamed, and again whenever their value changes; the rest keep the general "
                        "rename. A title you typed yourself is never changed. In {value}, spaces, "
                        "slashes and the like become “_” (VS 2026/7 → VS_2026_7)."
                    ))

                    # ── More ───────────────────────────────────────────────
                    with ui.expansion(_("More: several values")).classes(
                            "w-full text-sm pb-fr-more"):
                        with ui.column().classes("w-full gap-2"):
                            ui.label(_("Values per document")).classes("text-xs font-semibold").style(
                                "color:var(--c-text-2)")
                            takes_sel = ui.radio({fr.TAKES_OWN: _("One: the document's own value"),
                                                  fr.TAKES_ALL: _("All of them, comma-separated")},
                                                 value=r.takes).props("dense").classes("text-sm")
                            mentions = ui.checkbox(_("Include mentions"), value=r.include_mentions).classes(
                                "text-sm")
                            _hint(_(
                                "“All of them” fills a text field with every value found — e.g. a field "
                                "“Related reports”. With “Include mentions”, values after a not-when-after "
                                "word count too."
                            ))

            # ── Preview ────────────────────────────────────────────────────
            with ui.element("div").classes("pb-fr-side"):
                with ui.column().classes("w-full gap-2"):
                    with ui.row().classes("w-full items-center gap-2 no-wrap"):
                        ui.label(_("Preview on your documents")).classes("text-sm font-semibold").style(
                            "color:var(--c-text)")
                        spin = ui.spinner(size="sm")
                        spin.set_visibility(False)
                    err = ui.label("").classes("text-sm w-full").style("color:var(--c-warn)")
                    summary = ui.row().classes("w-full items-center gap-3")
                    prev_box = ui.column().classes("w-full gap-1")

        with ui.row().classes("w-full justify-end gap-2 pt-2"):
            ui.button(_("Cancel"), on_click=lambda: dlg.submit(None)).props("flat dense")
            ui.button(_("Save as draft"), on_click=lambda: dlg.submit(fr.DRAFT)).props("flat dense")
            save_btn = ui.button(_("Save and apply"), on_click=lambda: dlg.submit(fr.ACTIVE)).props(
                "unelevated dense color=primary")

    mode_hints = {
        fr.LABEL_PREFERRED: _("A value after these words first; else a value in the title; else the "
                              "document's only value."),
        fr.LABEL_REQUIRED: _("Values without these words in front are never taken."),
        fr.LABEL_OFF: _("A value in the title; else the document's only value."),
    }
    mode_hints_no_title = {
        fr.LABEL_PREFERRED: _("A value after these words first; else the document's only value."),
        fr.LABEL_REQUIRED: mode_hints[fr.LABEL_REQUIRED],
        fr.LABEL_OFF: _("The document's only value."),
    }

    def _collect() -> fr.Rule | None:
        """The rule as the form says, or None with the reason in `st['error']`."""
        st["error"] = ""
        r.field_id = int(field_sel.value or 0)
        r.field_name = fillable[r.field_id].name if r.field_id in fillable else ""
        r.examples = _chip_values(ex_in.value)
        r.labels = _chip_values(lab_in.value)
        r.not_after = _chip_values(neg_in.value)
        r.label_mode = mode_sel.value or fr.LABEL_PREFERRED
        r.takes = takes_sel.value or fr.TAKES_OWN
        r.include_mentions = bool(mentions.value)
        r.use_title = bool(title_cb.value)
        r.as_found = bool(spell.value)
        r.extract = extract_sel.value or fr.EXTRACT_PATTERN
        region = dict(st["region"] or {})
        region["page"] = int(page_sel.value or 0)
        r.region = region if fr.has_region(fr.Rule(region=region)) else {}
        r.rename = bool(rename_cb.value)
        r.rename_template = (tpl_in.value or "").strip()
        r.scope = {k: [int(x) for x in (v or [])] for k, v in (
            ("document_types", types_sel.value), ("correspondents", corr_sel.value), ("tags", tags_sel.value),
            ("fields", fields_sel.value)) if v}
        if r.rename and not r.rename_template:
            st["error"] = _("Renaming needs a name template.")
            return None
        if r.by_area:
            # No pattern: what is printed in the area is the value.
            r.pattern = fr.Pattern()
            if fr.region_shape(r) is None:
                st["error"] = _("Draw the area where the value is printed (step {n}).").format(
                    n=st.get("where_n", 5))
                return None
            if (r.extract == fr.EXTRACT_TERMS or r.takes == fr.TAKES_ALL) and r.field_id in fillable \
                    and fillable[r.field_id].data_type not in fr.MULTI:
                st["error"] = _("Several values only fit a text field.")
                return None
            return r
        regex = (rx_in.value or "").strip() if how_sel.value == "regex" else ""
        if how_sel.value == "regex" and not regex:
            st["error"] = _("Type the regular expression.")
            return None
        try:
            r.pattern = fr.pattern_from_examples(r.examples) if r.examples else fr.Pattern()
            if regex:
                r.pattern.regex = regex
            rx = fr.compile_pattern(r.pattern)
        except Exception as exc:  # noqa: BLE001
            st["error"] = _("Pattern: {e}").format(e=exc) if r.examples or regex else _(
                "Type at least one example.")
            return None
        missed = [e for e in r.examples if not rx.search(e)]
        if missed:
            st["error"] = _("These examples do not match: {x}").format(x=", ".join(missed))
            return None
        if r.label_mode == fr.LABEL_REQUIRED and not r.labels:
            st["error"] = _("“Only next to these words” needs at least one word.")
            return None
        if r.takes == fr.TAKES_ALL and r.field_id in fillable and fillable[r.field_id].data_type not in fr.MULTI:
            st["error"] = _("Several values only fit a text field.")
            return None
        return r

    def _chips_html(p: fr.Pattern) -> str:
        if p.regex:
            return (f'<code style="font-size:12px;color:var(--c-text-2);overflow-wrap:anywhere">'
                    f'{html.escape(p.regex)}</code>')
        names = {"lit": "", "letters": _("letters"), "digits": _("digits"), "year": _("year"),
                 "sep": "", "space": _("space")}
        out = []
        for c in fr.describe(p):
            if c["kind"] in ("lit", "sep"):
                text = c["text"]
            elif c["kind"] == "year":
                text = _("year (26 or 2026)")
            elif c["kind"] == "space":
                text = names["space"]
            else:
                text = (f'{names[c["kind"]]} {c["min"]}' if c["min"] == c["max"]
                        else f'{names[c["kind"]]} {c["min"]}–{c["max"]}')
            opt = "?" if c["optional"] else ""
            out.append(f'<span style="display:inline-block;margin:2px;padding:1px 8px;border-radius:10px;'
                       f'border:1px {"dashed" if c["optional"] else "solid"} var(--c-border-strong);'
                       f'font-size:12px;color:var(--c-text)">{html.escape(text)}{opt}</span>')
        return "".join(out)

    async def _run_preview() -> None:
        if st["busy"]:
            st["pending"] = True
            return
        cur = _collect()
        err.set_text(st["error"])
        err.set_visibility(bool(st["error"]))
        hints = mode_hints if title_cb.value else mode_hints_no_title
        mode_hint.set_text(hints.get(mode_sel.value or fr.LABEL_PREFERRED, ""))
        chips.set_content(_chips_html(r.pattern) if r.pattern.slots or r.pattern.regex else "")
        written.set_text(_sample(cur))
        _sync_steps()
        save_btn.set_enabled(cur is not None and bool(r.field_id))
        prev_box.clear()
        summary.clear()
        if cur is None or not r.field_id:
            if cur is not None and not r.field_id:
                with prev_box:
                    ui.label(_("Pick a field to see the preview.")).classes("text-xs").style(
                        "color:var(--c-text-muted)")
            return
        st["busy"] = True
        spin.set_visibility(True)
        try:
            res = await ff.preview(username, cur, docs, fillable[cur.field_id], token=token)
        finally:
            st["busy"] = False
            spin.set_visibility(False)
        _render_preview(res)
        shown = next((p.new_display for p in res.plans if p.action in (ff.WRITE, ff.CHANGE, ff.SAME)
                      and p.new_display), "")
        if shown:
            written.set_text(shown)
        if st["pending"]:
            st["pending"] = False
            await _run_preview()

    def _sync_steps() -> None:
        by_area = (extract_sel.value or fr.EXTRACT_PATTERN) != fr.EXTRACT_PATTERN
        pat_box.set_visibility(not by_area)
        use_rx = how_sel.value == "regex"
        rx_in.set_enabled(use_rx)
        rx_box.style(f"opacity:{1 if use_rx else 0.55}")
        spell_row.set_visibility(not use_rx)
        spell_hint.set_visibility(not use_rx)
        lab_box.set_visibility(not by_area)
        # Steps are numbered as shown: the label step is gone for an area.
        n = 0
        for lbl in nums:
            if lbl is nums[3] and by_area:
                continue
            n += 1
            lbl.set_text(str(n))
            if lbl is nums[4]:
                st["where_n"] = n
        extract_hint.set_text({
            fr.EXTRACT_PATTERN: "",
            fr.EXTRACT_TEXT: _("The text inside the area you draw in step {n}, line breaks kept in a long "
                               "text field.").format(n=st.get("where_n", 5)),
            fr.EXTRACT_TERMS: _("Each line inside the area you draw in step {n} is a value of its own "
                                "(also split at “;” and “|”), written comma-separated.").format(
                n=st.get("where_n", 5)),
        }[extract_sel.value or fr.EXTRACT_PATTERN])
        reg = st["region"] or {}
        shape = fr.region_shape(fr.Rule(region=reg))
        pg = page_opts.get(int(page_sel.value or 0), "")
        if shape is None:
            band_lbl.set_text(_("No area — required for this kind of rule.") if by_area else
                              _("Anywhere on the page"))
            thumb.set_content("")
        else:
            ref = reg.get("ref_doc")
            if reg.get("shape"):
                band_lbl.set_text(_("Area drawn on #{id}, page {p}").format(id=ref, p=reg.get("ref_page") or 1)
                                  if ref else _("Area drawn"))
            else:
                band_lbl.set_text(_("From the top: {a} – {b} %").format(
                    a=int(reg.get("top") or 0), b=int(reg.get("bottom") if reg.get("bottom") is not None else 100)))
            if ref:
                from app_ui.field_area_dialog import region_path, thumb_html

                thumb.set_content(thumb_html(int(ref), int(reg.get("ref_page") or 1), region_path(reg)))
            else:
                thumb.set_content("")
        draw_btn.set_text(_("Change the area") if shape is not None else _("Draw the area"))
        rm_btn.set_visibility(shape is not None)
        page_sel.set_visibility(shape is not None or int(page_sel.value or 0) != 0)
        where_hint.set_text(_(
            "Read from the PDF's own text (a scan's OCR layer). A value whose position is not found there "
            "is not taken, and the title is not looked at. The first preview reads the PDFs and takes a "
            "while — narrow the documents in step 2 first."
        ) + ("" if by_area else " " + _("Optional for a pattern.")))
        in_scope = sum(1 for d in docs if r.in_scope(d))
        scope_n.set_text(_("{n} of {m} documents").format(n=in_scope, m=len(docs)))
        tpl_in.set_visibility(bool(rename_cb.value))
        tpl_note.set_visibility(bool(rename_cb.value))
        sample = written.text or "VS 2026/230"
        if "{value}" in (tpl_in.value or ""):
            tpl_note.set_text(_("{{value}} is the value written into the field — here: {v}").format(v=sample))
        else:
            tpl_note.set_text(_(
                "Add {{value}} where the value written into the field should go — here: {v}"
            ).format(v=sample))

    def _sample(cur: fr.Rule | None) -> str:
        """The first example as the field would get it."""
        if cur is None or not cur.examples:
            return ""
        try:
            m = fr.compile_pattern(cur.pattern).search(cur.examples[0])
        except Exception:  # noqa: BLE001
            return ""
        return fr.canonical(cur.pattern, m, as_found=cur.as_found) if m else ""

    def _render_preview(res: ff.Result) -> None:
        prev_box.clear()
        summary.clear()
        counts = res.counts()
        order = [ff.WRITE, ff.CHANGE, ff.CLEAR, ff.AMBIGUOUS, ff.UNFIT, ff.MANUAL, ff.REMOVED,
                 ff.SAME, ff.NO_MATCH, ff.READ_ONLY, ff.NO_SIDECAR]
        with summary:
            for keys, icon, text, warn in (
                ((ff.WRITE, ff.CHANGE), "check_circle", _("{n} will be filled"), False),
                ((ff.AMBIGUOUS, ff.UNFIT), "warning", _("{n} need a look"), True),
                ((ff.MANUAL, ff.REMOVED), "front_hand", _("{n} set by hand"), False),
                ((ff.NO_MATCH,), "remove", _("{n} without a value"), False),
                (("title:rename",), "drive_file_rename_outline", _("{n} renamed"), False),
            ):
                if keys == ("title:rename",):
                    n = sum(1 for p in res.plans if p.title_action == ff.TITLE_RENAME)
                else:
                    n = sum(counts.get(k, 0) for k in keys)
                if not n:
                    continue
                with ui.row().classes("items-center gap-1 no-wrap"):
                    ui.icon(icon, size="16px").style(
                        "color:var(--c-warn)" if warn else "color:var(--c-text-2)")
                    ui.label(text.format(n=n)).classes("text-xs").style(
                        "color:var(--c-warn)" if warn else "color:var(--c-text-2)")
        with prev_box:
            for k in order:
                plans = [p for p in res.plans if p.action == k]
                if not plans or k == ff.NO_SIDECAR:
                    continue
                with ui.expansion(f"{outcome_labels[k]} ({len(plans)})", value=k in (
                        ff.WRITE, ff.CHANGE, ff.AMBIGUOUS)).classes("w-full text-sm"):
                    rows = []
                    for p in plans[:PREVIEW_ROWS]:
                        if k == ff.AMBIGUOUS:
                            val = " / ".join(p.competitors)
                        elif k in (ff.CHANGE,):
                            val = f"{p.current} → {p.new_display}"
                        elif k in (ff.MANUAL, ff.REMOVED, ff.CLEAR, ff.SAME):
                            val = str(p.current if p.current is not None else "")
                            if k in (ff.MANUAL,) and p.new_display:
                                val += f"  ({p.new_display})"
                        else:
                            val = p.new_display
                        tl = _title_line(_, p)
                        tl_html = f'<div class="nt">{html.escape(tl)}</div>' if tl else ""
                        rows.append(
                            f'<div class="r"><div class="t"><a href="#" data-fr-doc="{p.doc_id}">'
                            f'#{p.doc_id}</a> {html.escape(p.title[:90])}{tl_html}</div>'
                            f'<div class="v">{html.escape(val)}</div>'
                            f'<div class="w">{html.escape(_reason(_, p))}</div></div>')
                    more = (f'<div class="w">'
                            f'{html.escape(_("… and {n} more").format(n=len(plans) - PREVIEW_ROWS))}</div>'
                            if len(plans) > PREVIEW_ROWS else "")
                    ui.html('<div class="pb-fr-prev">' + "".join(rows) + more + "</div>").classes("w-full")

    ui.add_css(".pb-fr-card{background:var(--c-surface);width:min(96vw,1280px);max-width:1280px;"
               "height:min(92vh,1000px);display:flex;flex-direction:column;overflow:hidden}"
               ".pb-fr-body{flex:1;min-height:0;width:100%;overflow-y:auto;overflow-x:hidden}"
               ".pb-fr-side{margin-top:16px;padding-top:12px;border-top:1px solid var(--c-border)}"
               "@media (min-width:1000px){.pb-fr-body{display:grid;grid-template-columns:minmax(0,1fr) "
               "minmax(0,1fr);gap:20px;overflow:hidden}"
               ".pb-fr-form,.pb-fr-side{overflow-y:auto;min-height:0;padding-right:6px}"
               ".pb-fr-side{margin-top:0;padding-top:0;border-top:0;padding-left:20px;"
               "border-left:1px solid var(--c-border)}}"
               ".pb-fr-step{margin-top:10px}"
               ".pb-fr-num{display:inline-flex;align-items:center;justify-content:center;width:22px;height:22px;"
               "border-radius:50%;border:1px solid var(--c-border-strong);font-size:12px;color:var(--c-text-2)}"
               ".pb-fr-more{margin-top:10px}"
               ".pb-fr-scroll .q-scrollarea__content{max-width:100%}"
               ".pb-fr-prev{font-size:12px;width:100%}"
               ".pb-fr-prev .r{padding:4px 2px;border-bottom:1px solid var(--c-border);display:grid;"
               "grid-template-columns:minmax(0,2fr) minmax(0,1.2fr) minmax(0,1fr);gap:8px}"
               "@media (max-width:640px){.pb-fr-prev .r{grid-template-columns:minmax(0,1fr)}}"
               ".pb-fr-prev .t{color:var(--c-text);overflow-wrap:anywhere}"
               ".pb-fr-prev .v{font-family:ui-monospace,monospace;color:var(--c-text);overflow-wrap:anywhere}"
               ".pb-fr-prev .w{color:var(--c-text-muted)}"
               ".pb-fr-prev .nt{font-family:ui-monospace,monospace;color:var(--c-text-2);margin-top:2px}"
               ".pb-fr-scope{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:8px}"
               "@media (max-width:640px){.pb-fr-scope{grid-template-columns:minmax(0,1fr)}}"
               ".pb-fr-prev a{color:var(--c-accent-text)}")

    deb: dict = {"t": None}

    def _changed(*_a) -> None:
        if deb["t"] is not None:
            deb["t"].cancel()
        with page_client.content:
            deb["t"] = ui.timer(0.6, _run_preview, once=True)

    for el in (field_sel, ex_in, how_sel, rx_in, spell, lab_in, neg_in, mode_sel, title_cb, takes_sel, mentions,
               page_sel, rename_cb, tpl_in, extract_sel,
               types_sel, corr_sel, tags_sel, fields_sel):
        el.on_value_change(_changed)

    async def _draw() -> None:
        from app_ui.field_area_dialog import draw_area

        _collect()  # the form's pattern and kind, for what the dialog shows
        probe = fr.Rule.from_dict(r.to_dict())
        scoped = sorted((d for d in docs if probe.in_scope(d)),
                        key=lambda d: getattr(d, "created", None) or 0, reverse=True)
        got = await draw_area(page_client, docs=scoped, token=token, region=st["region"], rule=probe)
        if got is None:
            return
        st["region"] = got
        page_sel.set_value(int(got.get("page") or 0) if got else 0)
        if got and int(got.get("page") or 0) not in page_sel.options:
            page_sel.options[int(got["page"])] = _("Page {n}").format(n=int(got["page"]))
            page_sel.update()
        await _run_preview()

    async def _remove_area() -> None:
        st["region"] = {}
        page_sel.set_value(0)
        await _run_preview()

    draw_btn.on_click(_draw)
    rm_btn.on_click(_remove_area)

    dlg.open()
    await _run_preview()
    choice = await dlg
    try:
        dlg.delete()
    except ValueError:  # the page went away while the dialog was open
        return
    if not choice:
        return
    final = _collect()
    if final is None or not final.field_id:
        ui.notify(st["error"] or _("Pick a field."), type="warning")
        return
    final.state = choice
    try:
        saved = await ff.save_rule(username, final)
    except ValueError:
        ui.notify(_("There is already a rule for this field."), type="warning")
        return
    if saved.state == fr.ACTIVE:
        ff.start(username, _client(token), rule_ids=[saved.id])
    on_saved()
