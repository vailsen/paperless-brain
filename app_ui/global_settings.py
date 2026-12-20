"""Settings that apply to every user — edited in the admin area, shown read-only
in Settings.

Ingestion (vision model, no-ingest tag, extraction profile, summary language),
the defaults for PDFs PaperlessBrain files into Paperless, and the deep
research roles' prompts and token limits live in the global
`werkbank_settings` store. They used to be editable by every user in Settings,
where one user's change silently changed everyone's. Now each section has two
faces: `editable=True` in /admin, `editable=False` in Settings (what is set,
and for an admin a link to change it).

Saving follows the settings' rule: a single choice saves the moment it
changes; a group of fields (the token limits) and a long text (a prompt) have
a Save button.
"""

from __future__ import annotations

from nicegui import ui

from i18n import get_translator


def _header(icon: str, title: str, subtitle: str) -> None:
    with ui.row().classes("items-center gap-3 mb-1 no-wrap"):
        ui.icon(icon, size="sm").classes("text-gray-400")
        with ui.column().classes("gap-0 min-w-0"):
            ui.label(title).classes("text-base font-semibold text-gray-100")
            ui.label(subtitle).classes("text-xs text-gray-500")


def _hint(text: str) -> None:
    ui.label(text).classes("text-xs mt-1").style("color:var(--c-text-muted)")


def _readonly_rows(rows: list[tuple[str, str]]) -> None:
    with ui.element("div").classes("w-full").style(
        "display:grid;grid-template-columns:minmax(0,auto) minmax(0,1fr);gap:4px 16px;margin-top:6px"):
        for label, value in rows:
            ui.label(label).classes("text-xs").style("color:var(--c-text-muted)")
            ui.label(value or "—").classes("text-sm").style("color:var(--c-text);overflow-wrap:anywhere")


def admin_note(_, group: str = "") -> None:
    """Under a read-only section: who changes it, and for an admin where
    (`group`: the admin area's group, `/admin?s=<group>`)."""
    from services.admin import current_is_admin

    with ui.row().classes("items-center gap-2 mt-2 no-wrap"):
        ui.icon("admin_panel_settings", size="xs").style("color:var(--c-text-muted)")
        ui.label(_("Applies to every user; set by the admin.")).classes("text-xs").style(
            "color:var(--c-text-muted)")
        if current_is_admin():
            ui.link(_("Change in the admin area"), f"/admin?s={group}" if group else "/admin").classes("text-xs pb-accent-text")


def _full_read_label(_) -> str:
    from pipelines.doc_reading import DEFAULT_FULL_READ_PAGES
    from werkbank import settings_store as ws

    pages = ws.get_full_read_pages()
    pages = DEFAULT_FULL_READ_PAGES if pages is None else pages
    return _("every document whole") if pages == 0 else _("{n} pages of full text").format(n=pages)


def _saved(_) -> None:
    ui.notify(_("Saved."), type="positive")


# ── Ingestion ────────────────────────────────────────────────────────────────


def ingestion_section(username: str, token: str, *, editable: bool) -> None:
    """Vision model, no-ingest tag, extraction profile, summary language."""
    _ = get_translator()
    from config.extraction_rules import AVAILABLE_PROFILES, get_active_profile
    from i18n import SUPPORTED_LANGUAGES
    from services.model_registry import get_models
    from werkbank import settings_store as ws

    _header("document_scanner", _("Processing new documents"),
            _("Vision model, extraction rules and summary language for newly synced documents"))
    langs = dict(SUPPORTED_LANGUAGES)
    lang = ws.get_archive_language()
    model_name = ws.get_ingest_model_name()
    model_id = ws.get_ingest_model()

    if not editable:
        _readonly_rows([
            (_("Vision model"), f"{model_name} ({model_id})" if model_name and model_id else (model_name or model_id)),
            (_("No-ingest tag"), ws.get_no_ingest_tag()),
            (_("Extraction profile"), get_active_profile()),
            (_("Language of generated summaries"), langs.get(lang, lang or "English")),
            (_("Read in full up to"), _full_read_label(_)),
            (_("Docling reads ahead"), _("on") if ws.get_docling_ahead() else _("off")),
        ])
        admin_note(_, "reading")
        return

    from app_ui import model_tasks_settings as mts
    from app_ui.model_picker import model_select
    from app_ui.pages.settings import _paperless_pick

    models = [m for m in get_models(username, token) if m.get("enabled", True)]
    current = mts._current_ingest(models)
    sel = model_select(models, current, label=_("Vision model")).props("outlined dark dense").classes(
        "w-full mt-2")
    info = ui.label(_("Server: {server}").format(server=ws.get_ingest_server()) + " · "
                    + _("Model ID: {model}").format(model=model_id)).classes("text-xs text-gray-500 font-mono")
    _hint(_("Any model with image input from your AI models — a model without vision fails on the "
            "first page. It also names documents for AI titles. Picked from your own model list; "
            "ingestion uses the entry of that name of whoever's sync runs."))

    def _on_model(e) -> None:
        picked = mts.save_ingest_model(username, token, e.value or "") if e.value else None
        if not picked:
            return
        info.set_text(_("Server: {server}").format(server=ws.get_ingest_server()) + " · "
                      + _("Model ID: {model}").format(model=picked.get("model", "")))
        _saved(_)

    sel.on_value_change(_on_model)

    tag = _paperless_pick(_("No-ingest tag"), ws.get_no_ingest_tag(), "tags")
    tag.classes("mt-3")
    tag.on_value_change(lambda e: (ws.set_value(ws.TAG_NO_INGEST, (e.value or "").strip()), _saved(_)))
    _hint(_("Documents with this Paperless tag are not embedded during sync."))

    prof = ui.select({p: p for p in AVAILABLE_PROFILES}, label=_("Extraction profile"),
                     value=get_active_profile()).props("outlined dark dense").classes("w-full mt-3")
    prof.on_value_change(lambda e: (ws.set_value(ws.EXTRACTION_PROFILE, e.value or ""), _saved(_)))
    _hint(_("Which set of per-document-type extraction prompts to use. It follows the names of the "
            "document types in Paperless, not the documents' language."))

    lsel = ui.select(langs, label=_("Language of generated summaries"),
                     value=lang if lang in langs else "en").props("outlined dark dense").classes("w-full mt-3")
    lsel.on_value_change(lambda e: (ws.set_value(ws.ARCHIVE_LANGUAGE, e.value or ""), _saved(_)))
    _hint(_("Summaries and picture descriptions are written in this language, whatever the document's "
            "own; the page text is always kept verbatim. Applies to newly ingested documents."))

    from pipelines.doc_reading import DEFAULT_FULL_READ_PAGES

    stored = ws.get_full_read_pages()
    full = ui.number(_("Read in full up to (pages)"), min=0, step=5, format="%d",
                     value=DEFAULT_FULL_READ_PAGES if stored is None else stored).props(
        "outlined dark dense").classes("w-full mt-3")

    def _on_full(_e=None) -> None:
        try:
            v = max(0, int(full.value))
        except (TypeError, ValueError):
            return
        if v != ws.get_full_read_pages():
            ws.set_value(ws.FULL_READ_PAGES, str(v))
            _saved(_)

    full.on("blur", _on_full)
    full.on("keydown.enter", _on_full)
    _hint(_("Up to this many pages of full text, the model reads a document whole for its summary, "
            "deadlines and references. A longer one — a manual, a book — it reads at its beginning "
            "and its end, and writes the summary from those and the headings of all pages. Every page "
            "is still read and searchable. Measured in text, not sheets: a page of full text is about "
            "2,500 characters. 0 reads every document whole."))

    ahead = ui.switch(_("Docling reads ahead"), value=ws.get_docling_ahead()).classes("mt-3")
    ahead.on_value_change(lambda e: (ws.set_value(ws.DOCLING_AHEAD, "1" if e.value else "0"), _saved(_)))
    _hint(_("While the model reads one document, Docling already converts the next. Faster when "
            "Docling and the model do not share a graphics card — Docling on its own server, or on "
            "the model host's processor. Leave it off when both run on the same card: together they "
            "may need more memory than it has. Only with a Docling server (DOCLING_URL)."))


# ── PDF → Paperless defaults ────────────────────────────────────────────────


def pdf_defaults_section(*, editable: bool) -> None:
    """Tags, correspondent and document type of the PDFs PaperlessBrain files."""
    _ = get_translator()
    from werkbank import settings_store as ws

    _header("label", _("PDF → Paperless: default tags"),
            _("Tags, correspondent and document type for AI-generated documents"))
    fields = [
        (_("Tag: Inbox"), ws.TAG_INBOX, ws.get_tag_inbox(), "tags", False),
        (_("Tag: AI-generated"), ws.TAG_AI_GENERATED, ws.get_tag_ai_generated(), "tags", False),
        (_("Correspondent"), ws.INGEST_CORRESPONDENT, ws.get_ingest_correspondent(), "correspondents", True),
        (_("Document type"), ws.INGEST_DOC_TYPE, ws.get_ingest_doc_type(), "document_types", True),
    ]
    if not editable:
        _readonly_rows([(label, cur) for label, _k, cur, _kind, _c in fields])
        admin_note(_, "reading")
        return

    from app_ui.pages.settings import _paperless_pick

    for label, key, cur, kind, creatable in fields:
        sel = _paperless_pick(label, cur, kind, creatable=creatable)
        sel.classes("mt-2")
        sel.on_value_change(lambda e, k=key: (ws.set_value(k, (e.value or "").strip()), _saved(_)))
    _hint(_("Tags are picked from Paperless. Correspondent and document type: pick one, or type a "
            "new name — it is created in Paperless on the first upload."))


# ── Deep research roles ─────────────────────────────────────────────────────


def research_section(*, editable: bool) -> None:
    """System prompts and token limits of the Werkbank v2 roles."""
    _ = get_translator()
    from werkbank.v2 import prompts as wb2p

    _header("auto_awesome", _("AI deep research"),
            _("System prompts and token limits for the pipeline roles"))
    roles = {
        "briefer": _("Briefing"),
        "planner": _("Planner"),
        "plan_critic": _("Plan critic"),
        "fact_critic": _("Fact critic"),
        "contradiction_checker": _("Contradiction checker"),
        "writer": _("Writer"),
    }
    if not editable:
        _readonly_rows([
            (label, _("{n} tokens").format(n=wb2p.token_limit(r))
             + (" · " + _("own prompt") if wb2p.is_overridden(r) else ""))
            for r, label in roles.items()
        ])
        admin_note(_, "ai")
        return

    ui.label(_("These prompts change what a role is asked. They cannot change what is verified — the "
               "evidence checks run in code after the model has answered.")).classes("text-xs mb-3").style(
        "color:var(--c-text-muted)")
    ui.label(_("Token limits per role")).classes("text-xs text-gray-500 tracking-wide mt-2 mb-1")
    nums: dict = {}
    with ui.grid(columns=3).classes("w-full gap-2 mb-2"):
        for role, label in roles.items():
            nums[role] = ui.number(label=label, value=wb2p.token_limit(role), min=1000, step=1000,
                                   format="%.0f").props("outlined dark dense").classes("w-full")

    def _save_limits() -> None:
        for r, n in nums.items():
            wb2p.set_token_limit(r, int(n.value or 12000))
        _saved(_)

    ui.button(_("Save"), icon="save", on_click=_save_limits).props("unelevated dark dense").classes(
        "bg-primary text-white mb-3")
    ui.separator().classes("my-2")
    for role, label in roles.items():
        with ui.expansion(label).classes("w-full text-gray-300").props("dark"):
            ta = ui.textarea(label=_("System prompt: {role}").format(role=label),
                             value=wb2p.system_prompt(role)).classes("w-full").style(
                "min-height:140px; font-family:monospace; font-size:11px;"
                " background:var(--c-bg); color:var(--c-text-2);").props("dark outlined")

            def _save(r=role, t=ta) -> None:
                wb2p.set_override(r, t.value)
                _saved(_)

            def _reset(r=role, t=ta) -> None:
                t.set_value(wb2p.default_text(r))
                wb2p.set_override(r, "")
                ui.notify(_("Prompt reset."), type="info")

            with ui.row().classes("gap-2 mt-1"):
                ui.button(_("Save"), icon="save", on_click=_save).props("unelevated dark dense").classes(
                    "bg-primary text-white")
                ui.button(_("Reset to default"), icon="refresh", on_click=_reset).props(
                    "flat dark dense").classes("text-gray-500")
