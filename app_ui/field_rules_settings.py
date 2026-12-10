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


def _lines(text: str) -> list[str]:
    return [x.strip() for x in (text or "").replace(",", "\n").splitlines() if x.strip()]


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
        if r == "labelled":
            return _("several values next to a label")
        if r.startswith("page "):
            return _("several values on p. {n}, none next to a label").format(n=r[5:])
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
    if r.startswith("page "):
        return _("only value on p. {n}").format(n=r[5:])
    return {
        "only value": _("only value in the document"),
        "all values": _("every value"),
        "no match": _("pattern not found"),
        "no labelled match": _("found, but never next to a label"),
        "only mentions": _("only mentions (after a not-after word)"),
        "out of scope": _("outside the rule's scope"),
        "set by hand": _("set by hand"),
        "removed by hand": _("removed by hand"),
        "not analysed yet": _("not analysed yet"),
        "no write permission": _("no write permission"),
    }.get(r, r)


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
                   _("Last run: {n} value(s) written.").format(n=j.result.written))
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

    # Persistent: a click beside it must not throw away a rule half written.
    with page_client.content, ui.dialog().props("persistent") as dlg, ui.card().style(
        "background:var(--c-surface); width:min(96vw,980px); max-width:980px; height:min(92vh,1000px);"
        "display:flex; flex-direction:column; overflow:hidden"
    ):
        with ui.row().classes("w-full items-center no-wrap"):
            ui.label(_("Edit field rule") if rule else _("New field rule")).classes(
                "text-base font-semibold flex-1").style("color:var(--c-text)")
            ui.button(icon="close", on_click=lambda: dlg.submit(None)).props(
                "flat dense round size=sm").tooltip(_("Close"))
        with ui.scroll_area().classes("pb-fr-scroll").style("flex:1; min-height:0; width:100%"):
            with ui.column().classes("w-full gap-3"):
                if not fillable:
                    ui.label(_(
                        "No custom field you can see in Paperless can be filled. Create one "
                        "in Paperless-ngx (Custom fields) first."
                    )).classes("text-sm w-full").style("color:var(--c-warn)")
                opts = {fid: f"{d.name} ({d.data_type})" for fid, d in sorted(
                    fillable.items(), key=lambda kv: kv[1].name.casefold()) if fid not in taken}
                field_sel = ui.select(opts, value=r.field_id if r.field_id in opts else None,
                                      label=_("Custom field")).props("outlined dense").classes("w-full")
                ui.label(_(
                    "Only existing fields — create a field in Paperless-ngx. One rule per field."
                )).classes("text-xs w-full").style("color:var(--c-text-muted)")

                ex_in = ui.textarea(_("Examples, one per line"), value="\n".join(r.examples)).props(
                    "outlined dense autogrow").classes("w-full")
                chips = ui.html("").classes("w-full")
                with ui.expansion(_("Pattern as a regular expression (experts)")).classes("w-full text-sm"):
                    rx_in = ui.input(_("Regular expression — replaces the pattern above when filled"),
                                     value=r.pattern.regex).props("outlined dense").classes("w-full").style(
                        "font-family:ui-monospace,monospace")
                    ui.label(_(
                        "A group named “value” is what is written; otherwise the whole match."
                    )).classes("text-xs").style("color:var(--c-text-muted)")
                as_found = ui.checkbox(_("Write the value as the page spells it"), value=r.as_found).classes(
                    "text-sm")

                with ui.row().classes("w-full gap-3 items-start"):
                    lab_in = ui.textarea(_("Labels — words before the value, one per line"),
                                         value="\n".join(r.labels)).props("outlined dense autogrow").classes(
                        "flex-1").style("min-width:min(240px,100%)")
                    neg_in = ui.textarea(_("Not after — words that make it a mention"),
                                         value="\n".join(r.not_after)).props("outlined dense autogrow").classes(
                        "flex-1").style("min-width:min(240px,100%)")
                ui.label(_(
                    "Case, spaces and dots do not matter. * stands for any letters "
                    "(“*nummer” = “Versuchsnummer”). Not-after words: “see”, “reference”, “replaces”."
                )).classes("text-xs w-full").style("color:var(--c-text-muted)")

                mode_sel = ui.select({
                    fr.LABEL_REQUIRED: _("Only values next to a label"),
                    fr.LABEL_PREFERRED: _("Labelled first; else the title, else the first page"),
                    fr.LABEL_OFF: _("Pattern alone is enough"),
                }, value=r.label_mode, label=_("Label")).props("outlined dense").classes("w-full")
                with ui.row().classes("w-full items-center gap-3"):
                    takes_sel = ui.select({fr.TAKES_OWN: _("The document's own value"),
                                           fr.TAKES_ALL: _("Every value, comma-separated")},
                                          value=r.takes, label=_("Takes")).props("outlined dense").style(
                        "min-width:min(260px,100%)")
                    mentions = ui.checkbox(_("Include mentions"), value=r.include_mentions).classes("text-sm")

                with ui.expansion(_("Only for some documents")).classes("w-full text-sm"):
                    sc = r.scope or {}
                    types_sel = ui.select(dict(sorted(type_map.items(), key=lambda kv: kv[1].casefold())),
                                          value=list(sc.get("document_types") or []), multiple=True,
                                          label=_("Document types")).props("outlined dense use-chips").classes("w-full")
                    corr_sel = ui.select(dict(sorted(corr_map.items(), key=lambda kv: kv[1].casefold())),
                                         value=list(sc.get("correspondents") or []), multiple=True,
                                         label=_("Correspondents")).props(
                        "outlined dense use-chips use-input").classes("w-full")
                    tags_sel = ui.select(dict(sorted(tag_map.items(), key=lambda kv: kv[1].casefold())),
                                         value=list(sc.get("tags") or []), multiple=True,
                                         label=_("Tags (any of)")).props("outlined dense use-chips use-input").classes("w-full")

                ui.separator()
                with ui.row().classes("w-full items-center gap-2"):
                    ui.label(_("Preview on your documents")).classes("text-sm font-semibold").style(
                        "color:var(--c-text)")
                    spin = ui.spinner(size="sm")
                    spin.set_visibility(False)
                err = ui.label("").classes("text-sm w-full").style("color:var(--c-warn)")
                prev_box = ui.column().classes("w-full gap-1")

        with ui.row().classes("w-full justify-end gap-2 pt-2"):
            ui.button(_("Cancel"), on_click=lambda: dlg.submit(None)).props("flat dense")
            ui.button(_("Save as draft"), on_click=lambda: dlg.submit(fr.DRAFT)).props("flat dense")
            save_btn = ui.button(_("Save and apply"), on_click=lambda: dlg.submit(fr.ACTIVE)).props(
                "unelevated dense color=primary")

    def _collect() -> fr.Rule | None:
        """The rule as the form says, or None with the reason in `st['error']`."""
        st["error"] = ""
        r.field_id = int(field_sel.value or 0)
        r.field_name = fillable[r.field_id].name if r.field_id in fillable else ""
        r.examples = _lines(ex_in.value)
        r.labels = _lines(lab_in.value)
        r.not_after = _lines(neg_in.value)
        r.label_mode = mode_sel.value or fr.LABEL_REQUIRED
        r.takes = takes_sel.value or fr.TAKES_OWN
        r.include_mentions = bool(mentions.value)
        r.as_found = bool(as_found.value)
        r.scope = {k: [int(x) for x in (v or [])] for k, v in (
            ("document_types", types_sel.value), ("correspondents", corr_sel.value), ("tags", tags_sel.value))
            if v}
        regex = (rx_in.value or "").strip()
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
            st["error"] = _("Add a label — or choose “Pattern alone is enough” under Label.")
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
                text = _("year (written with 4 digits)")
            elif c["kind"] == "space":
                text = names["space"]
            else:
                text = f'{names[c["kind"]]} {c["min"]}–{c["max"]}'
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
        chips.set_content(_chips_html(r.pattern) if r.pattern.slots or r.pattern.regex else "")
        save_btn.set_enabled(cur is not None and bool(r.field_id))
        prev_box.clear()
        if cur is None or not r.field_id:
            if cur is not None and not r.field_id:
                with prev_box:
                    ui.label(_("Pick a field to see the preview.")).classes("text-xs").style(
                        "color:var(--c-text-muted)")
            return
        st["busy"] = True
        spin.set_visibility(True)
        try:
            res = await ff.preview(username, cur, docs, fillable[cur.field_id])
        finally:
            st["busy"] = False
            spin.set_visibility(False)
        _render_preview(res)
        if st["pending"]:
            st["pending"] = False
            await _run_preview()

    def _render_preview(res: ff.Result) -> None:
        prev_box.clear()
        counts = res.counts()
        order = [ff.WRITE, ff.CHANGE, ff.CLEAR, ff.AMBIGUOUS, ff.UNFIT, ff.MANUAL, ff.REMOVED,
                 ff.SAME, ff.NO_MATCH, ff.READ_ONLY, ff.NO_SIDECAR]
        with prev_box:
            ui.label(" · ".join(f"{outcome_labels[k]}: {counts[k]}" for k in order if counts.get(k))).classes(
                "text-xs w-full").style("color:var(--c-text-2)")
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
                        rows.append(
                            f'<div class="r"><div class="t"><a href="#" data-fr-doc="{p.doc_id}">'
                            f'#{p.doc_id}</a> {html.escape(p.title[:90])}</div>'
                            f'<div class="v">{html.escape(val)}</div>'
                            f'<div class="w">{html.escape(_reason(_, p))}</div></div>')
                    more = (f'<div class="w">'
                            f'{html.escape(_("… and {n} more").format(n=len(plans) - PREVIEW_ROWS))}</div>'
                            if len(plans) > PREVIEW_ROWS else "")
                    ui.html('<div class="pb-fr-prev">' + "".join(rows) + more + "</div>").classes("w-full")

    ui.add_css(".pb-fr-scroll .q-scrollarea__content{max-width:100%}"
               ".pb-fr-prev{font-size:12px;width:100%}"
               ".pb-fr-prev .r{padding:4px 2px;border-bottom:1px solid var(--c-border);display:grid;"
               "grid-template-columns:minmax(0,2fr) minmax(0,1.2fr) minmax(0,1fr);gap:8px}"
               "@media (max-width:640px){.pb-fr-prev .r{grid-template-columns:minmax(0,1fr)}}"
               ".pb-fr-prev .t{color:var(--c-text);overflow-wrap:anywhere}"
               ".pb-fr-prev .v{font-family:ui-monospace,monospace;color:var(--c-text);overflow-wrap:anywhere}"
               ".pb-fr-prev .w{color:var(--c-text-muted)}"
               ".pb-fr-prev a{color:var(--c-accent-text)}")

    deb: dict = {"t": None}

    def _changed(*_a) -> None:
        if deb["t"] is not None:
            deb["t"].cancel()
        with page_client.content:
            deb["t"] = ui.timer(0.6, _run_preview, once=True)

    for el in (field_sel, ex_in, rx_in, as_found, lab_in, neg_in, mode_sel, takes_sel, mentions,
               types_sel, corr_sel, tags_sel):
        el.on_value_change(_changed)

    dlg.open()
    await _run_preview()
    choice = await dlg
    dlg.delete()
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
