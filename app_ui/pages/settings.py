# app_ui/pages/settings.py
"""User settings page — LLM models, IMAP and CalDAV / iCal configuration."""

import asyncio

from nicegui import app as ng_app, ui

from app_ui.layout import page_layout, require_auth
from app_ui.theme import current_theme, set_device_theme_js
from config.settings import settings
from i18n import DEFAULT_LANG, SUPPORTED_LANGUAGES, get_translator
from services.credential_store import load_credentials, save_credentials
from services.user_prefs import get_pref, set_pref
from services.session_auth import get_session_token


# ── Language selector ───────────────────────────────────────────────────────────


def language_setting() -> None:
    """Render the language selector. Switching = write storage + reload."""
    current = get_pref("language", DEFAULT_LANG)
    if current not in SUPPORTED_LANGUAGES:
        current = DEFAULT_LANG

    def on_change(e) -> None:
        set_pref("language", e.value)
        ui.navigate.reload()

    ui.select(
        options=SUPPORTED_LANGUAGES,
        value=current,
        label="Sprache / Language",
        on_change=on_change,
    ).props("outlined dark dense").classes("w-full")


def theme_setting() -> None:
    """Render the dark/light selector. Per device: a cookie, then reload."""
    _ = get_translator()
    current = current_theme()

    def on_change(e) -> None:
        ui.run_javascript(set_device_theme_js(e.value) + "location.reload();")

    ui.select(
        options={"dark": _("Dark"), "light": _("Light")},
        value=current,
        label=_("Appearance"),
        on_change=on_change,
    ).props("outlined dark dense").classes("w-full")


def chat_on_open_setting() -> None:
    """What the chat shows when it is opened: the last conversation or a new one."""
    _ = get_translator()

    def on_change(e) -> None:
        set_pref("chat_on_open", e.value)

    ui.select(
        options={"last": _("Last conversation"), "new": _("New conversation")},
        value=get_pref("chat_on_open", "last"),
        label=_("When the chat opens"),
        on_change=on_change,
    ).props("outlined dark dense").classes("w-full")


def start_page_setting() -> None:
    """Where the installed app and a fresh login open (`/start`)."""
    from app_ui import modules

    _ = get_translator()
    options = {m.key: _(m.label) for m in modules.visible_modules()}
    options[modules.LAST] = _("The module used last")
    current = get_pref("start_page", "dashboard")
    if current not in options:
        current = "dashboard"

    ui.select(
        options=options, value=current, label=_("Start page"),
        on_change=lambda e: set_pref("start_page", e.value),
    ).props("outlined dark dense").classes("w-full")


def modules_setting() -> None:
    """Hide modules you do not use. Chat and dashboard always stay."""
    from app_ui import modules

    _ = get_translator()
    off = modules.hidden()

    def _toggle(key: str, on: bool) -> None:
        now = modules.hidden()
        modules.set_hidden(now - {key} if on else now | {key})
        ui.navigate.reload()  # the menu, the help and the chat change with it

    for m in modules.MODULES:
        if not modules.available(m):
            continue
        with ui.row().classes("w-full items-center gap-2 no-wrap"):
            ui.icon(m.icon, size="xs").classes("text-gray-400")
            ui.label(_(m.label)).classes("text-sm flex-1 min-w-0")
            ui.switch(
                value=not m.optional or m.key not in off,
                on_change=(lambda e, k=m.key: _toggle(k, bool(e.value))) if m.optional else None,
            ).props("dense" + ("" if m.optional else " disable"))


def push_text_setting() -> None:
    """Render the "push AI text to Paperless" switch. Off by default.

    Per user rather than global: it changes what lands in the shared archive,
    so it stays the explicit choice of whoever runs the sync.
    """
    _ = get_translator()

    def on_change(e) -> None:
        set_pref("push_text_to_paperless", bool(e.value))

    ui.checkbox(
        _("Push AI extracted text to Paperless-ngx"),
        value=bool(get_pref("push_text_to_paperless", False)),
        on_change=on_change,
    ).classes("text-sm text-gray-300")


def voice_memo_setting(username: str = "", token: str = "") -> None:
    """Voice-memo section. Inert with an explanation when no service is set up.

    Greyed out rather than hidden: a user who never sees the section cannot
    discover that the feature exists or what it would take to switch it on.
    """
    _ = get_translator()
    from app_ui.memo_dialog import (
        DICTATION_LANGUAGES,
        chat_mic_engine,
        memo_configured,
        set_chat_mic_engine,
        set_dictation_language,
        set_memo_enabled,
    )

    configured = memo_configured()

    _section_header(
        "mic",
        _("Voice memos"),
        _("Speak a memo; it is filed into your vault as Markdown"),
    )

    if not configured:
        with ui.element("div").style("opacity:.55; pointer-events:none;"):
            ui.checkbox(_("Enable voice memos"), value=False).classes(
                "text-sm text-gray-300"
            )
        _hint(
            _(
                "No transcription service is configured, so this feature is off. "
                "PaperlessBrain does not ship one — point <code>WHISPER_URL</code> in "
                "your <code>.env</code> at any service with an OpenAI-compatible "
                "<code>/v1/audio/transcriptions</code> endpoint (for example a "
                "self-hosted Whisper container), optionally with "
                "<code>WHISPER_API_KEY</code>, <code>WHISPER_MODEL</code> and "
                "<code>WHISPER_LANGUAGE</code>, then restart. "
                "<b>Ollama cannot do transcription</b> — it needs its own service. "
                "Recording also requires the app to be reachable over HTTPS or "
                "localhost; browsers block microphone access otherwise."
            )
        )
        return

    ui.checkbox(
        _("Enable voice memos"),
        value=bool(get_pref("voice_memos_enabled", True)),
        on_change=lambda e: set_memo_enabled(e.value),
    ).classes("text-sm text-gray-300")
    _hint(
        _(
            "A microphone button appears in the header. Hold the record button and "
            "speak — or swipe up while holding to lock the recording and stop it "
            "with a tap. The recording is transcribed and tidied up by your "
            "selected AI model, and you review the text before anything is saved. "
            "Memos are stored as "
            "Markdown files in the <code>{folder}</code> folder of your vault and "
            "are searchable in chat. Reload the page after changing this."
        ).format(folder=settings.memo_subfolder)
    )

    ui.select(
        options={"": _("Server default"), **DICTATION_LANGUAGES},
        value=get_pref("dictation_language", ""),
        label=_("Dictation language"),
        on_change=lambda e: set_dictation_language(e.value),
    ).props("outlined dark dense").classes("w-full mt-3")
    _hint(
        _(
            "The language you <b>speak</b> — independent of the interface "
            "language, since dictating German into an English interface is a "
            "normal combination. Applies to both engines: it is sent to the "
            "transcription service and it sets the browser's recognition "
            "language, which otherwise defaults to English and drops every "
            "German word. <i>Server default</i> uses "
            "<code>WHISPER_LANGUAGE</code> from the installation's "
            "<code>.env</code> (currently: <code>{lang}</code>). "
            "Reload the page after changing this."
        ).format(lang=settings.whisper_language or "auto")
    )

    ui.select(
        options={"whisper": _("Transcription service"), "browser": _("Browser dictation")},
        value=chat_mic_engine(),
        label=_("Microphone in chat"),
        on_change=lambda e: set_chat_mic_engine(e.value),
    ).props("outlined dark dense").classes("w-full mt-3")
    _hint(
        _(
            "Which engine the microphone button in the chat input uses. The "
            "<b>transcription service</b> recognises far better, especially for "
            "names and numbers: press once to record, press again to stop, and "
            "the recognised text is <b>sent to the model straight away</b> — "
            "nothing appears while you are still speaking. <b>Browser "
            "dictation</b> (Web Speech API) writes along as you speak and needs "
            "no round trip, so it leaves the text in the input for you to edit "
            "and send yourself; it is noticeably less accurate, and Firefox "
            "does not offer it at all, in which case the transcription service "
            "is used anyway. Either way the chat mic inserts your words "
            "unchanged; only memos are tidied up by AI. Reload the page after "
            "changing this."
        )
    )

    if not (username and token):
        return

    from services.credential_store import load_credentials as _lc_memo
    from services.credential_store import save_credentials as _sc_memo
    from services.model_registry import get_models as _get_models_memo

    _memo_creds = _lc_memo(username, token)
    _cur_memo_model = _memo_creds.get("memo_model", "")
    from app_ui.model_picker import model_select

    ui.switch(
        _("Tidy memos up with AI"),
        value=bool(get_pref("memo_ai_cleanup", True)),
        on_change=lambda e: set_pref("memo_ai_cleanup", bool(e.value)),
    ).props("dense").classes("mt-3")
    _hint(
        _(
            "On: after transcription the model below rewrites the dictation into "
            "readable Markdown and names it. Off: the memo is the transcript as "
            "spoken, named after its first words — no model is asked."
        )
    )

    _memo_sel = (
        model_select(
            _get_models_memo(username, token),
            _cur_memo_model or None,
            label=_("Model for memo cleanup"),
        )
        .props("outlined dark dense clearable")
        .classes("w-full mt-3")
    )
    from app_ui import model_tasks_settings as _mts_m

    _mts_m.register("memo", _memo_sel)
    _hint(
        _(
            "Rewrites the raw dictation into readable Markdown and names it. "
            "This is a short, strictly formatted job, so a small local model is "
            "usually enough — it does not have to be your chat model. "
            "<b>Without a model here the chat model is used; without that, the raw "
            "transcript is filed and the topic is taken from its first words.</b>"
        )
    )

    def _save_memo_model() -> None:
        c = _lc_memo(username, token)
        c["memo_model"] = _memo_sel.value or ""
        _sc_memo(username, token, c)
        _mts_m.mirror("memo", _memo_sel.value or "", source=_memo_sel)
        ui.notify(_("Saved."), type="positive")

    ui.button(_("Save"), icon="save", on_click=_save_memo_model).props(
        "unelevated dark dense"
    ).classes("bg-primary text-white mt-3")


# ── Tiny UI helpers ───────────────────────────────────────────────────────────


def _section_header(icon: str, title: str, subtitle: str) -> None:
    with ui.row().classes("items-center gap-3 mb-1"):
        ui.icon(icon, size="sm").classes("text-gray-400")
        with ui.column().classes("gap-0"):
            ui.label(title).classes("text-base font-semibold text-gray-100")
            ui.label(subtitle).classes("text-xs text-gray-500")
    ui.separator().classes("mb-4")


def _field(label: str, placeholder: str = "", password: bool = False) -> ui.input:
    kw: dict = dict(label=label, placeholder=placeholder)
    if password:
        kw["password"] = True
        kw["password_toggle_button"] = True
    return ui.input(**kw).props("outlined dark dense").classes("w-full")


def _paperless_pick(label: str, current: str, kind: str, creatable: bool = False) -> ui.select:
    """A dropdown of names that exist in Paperless (`kind`: tags, correspondents,
    document_types), filled once the names arrive. The value is the name, as the
    settings store keeps it. A stored name Paperless no longer has stays shown,
    marked; `creatable` also takes a new name (Paperless creates it on upload)."""
    _ = get_translator()
    opts = {current: current} if current else {}
    sel = ui.select(opts, value=current or None, label=label, with_input=True,
                    new_value_mode="add-unique" if creatable else None).props(
        "outlined dark dense").classes("w-full")

    async def _fill() -> None:
        try:
            from services.clients import get_session_paperless

            pl = get_session_paperless()
            getter = {"tags": pl.get_tag_map, "correspondents": pl.get_correspondent_map,
                      "document_types": pl.get_document_types_map}[kind]
            names = sorted({n for n in (await getter()).values() if n}, key=str.casefold)
        except Exception:  # noqa: BLE001 — the stored value stays selectable
            return
        val = sel.value or ""
        new = {n: n for n in names}
        if val and val not in new:
            new = {val: _("{name} (not in Paperless)").format(name=val), **new}
        sel.set_options(new, value=val or None)

    ui.timer(0.05, _fill, once=True)
    return sel


def _hint(html: str) -> None:
    with ui.element("div").classes(
        "bg-gray-900 border border-gray-700 rounded p-3 text-xs text-gray-400 mt-1 mb-3"
    ):
        ui.html(html, sanitize=False)


def _status_row() -> tuple[ui.label, ui.spinner]:
    with ui.row().classes("items-center gap-2 h-6"):
        lbl = ui.label("").classes("text-xs")
        spin = ui.spinner(size="xs").classes("pb-accent-text")
        spin.set_visibility(False)
    return lbl, spin


def _show_status(
    lbl: ui.label, spin: ui.spinner, err: str, ok_text: str | None = None
) -> None:
    _ = get_translator()
    if ok_text is None:
        ok_text = _("Connection successful")
    spin.set_visibility(False)
    if err:
        lbl.set_text(_("Error: {err}").format(err=err))
        lbl.classes(remove="text-green-400", add="text-red-400")
        ui.notify(err, type="negative")
    else:
        lbl.set_text(ok_text)
        lbl.classes(remove="text-red-400", add="text-green-400")
        ui.notify(ok_text, type="positive")


# ── Page ──────────────────────────────────────────────────────────────────────


_SETTINGS_CSS = """
/* Below the header, the page itself never scrolls: the menu stands still and
   only the pane in the middle scrolls (the menu used to move a little with it). */
.pb-set{position:fixed;top:var(--q-header-height,52px);left:0;right:0;bottom:0;display:grid;
  grid-template-columns:minmax(220px,1fr) minmax(0,760px) minmax(0,1fr);background:var(--c-bg)}
.pb-set-nav{grid-column:1;justify-self:end;width:240px;padding:24px 16px;display:flex;flex-direction:column;
  gap:2px;overflow-y:auto;min-height:0;box-sizing:border-box}
.pb-set-nav .pb-set-title{font-size:1.25rem;font-weight:700;color:var(--c-text);padding:0 10px 10px}
.pb-set-item{display:flex;align-items:center;gap:10px;padding:8px 10px;border-radius:8px;cursor:pointer;
  color:var(--c-text-2);font-size:.9rem;min-width:0}
.pb-set-item:hover{background:var(--c-surface-2)}
.pb-set-item.is-active{background:var(--c-accent-soft);color:var(--c-text)}
.pb-set-item .q-icon{font-size:20px;flex-shrink:0}
.pb-set-item .t{flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pb-set-scroll{grid-column:2 / 4;overflow-y:auto;overflow-x:hidden;min-height:0;min-width:0}
.pb-set-main{max-width:760px;width:100%;padding:24px 24px 48px;box-sizing:border-box;min-width:0}
.pb-set-sec{display:flex;flex-direction:column;gap:0;width:100%;min-width:0}
.pb-set-head{margin-bottom:4px}
.pb-set-head .h{font-size:1.15rem;font-weight:700;color:var(--c-text)}
.pb-set-head .s{font-size:.8rem;color:var(--c-text-muted)}
.pb-set-sec > .q-card:first-of-type{margin-top:8px!important}
/* A phone: the menu is a row of tabs above the pane, underlined when active. */
@media (max-width:767px){
  .pb-set{grid-template-columns:minmax(0,1fr);grid-template-rows:auto minmax(0,1fr)}
  .pb-set-nav{grid-column:1;justify-self:stretch;width:auto;flex-direction:row;overflow-x:auto;overflow-y:hidden;
    scrollbar-width:none;gap:0;padding:0 8px;border-bottom:1px solid var(--c-border);background:var(--c-bg)}
  .pb-set-nav::-webkit-scrollbar{display:none}
  .pb-set-nav .pb-set-title{display:none}
  .pb-set-item{flex-shrink:0;border-radius:0;padding:12px 12px 10px;font-size:.85rem;gap:6px;
    border-bottom:2px solid transparent;margin-bottom:-1px}
  .pb-set-item:hover{background:transparent}
  .pb-set-item.is-active{background:transparent;color:var(--c-text);border-bottom-color:var(--c-accent)}
  .pb-set-item .q-icon{font-size:18px}
  .pb-set-item .t{overflow:visible}
  .pb-set-scroll{grid-column:1}
  .pb-set-main{padding:12px 12px 32px}
}
"""


@ui.page("/settings")
async def settings_page(s: str = "") -> None:
    if not require_auth():
        return
    page_layout()
    _ = get_translator()

    username: str = ng_app.storage.user.get("paperless_user", "")
    token: str = get_session_token()
    creds = load_credentials(username, token)
    imap_cfg: dict = creds.get("imap", {})
    cal_cfg: dict = creds.get("calendar", {})
    sender_cfg: dict = creds.get("sender_profile", {})

    # Normalise saved iCal URLs (new list format or legacy single key)
    _saved_ical_urls: list[str] = cal_cfg.get("ical_urls") or []
    if not _saved_ical_urls and cal_cfg.get("ical_url"):
        _saved_ical_urls = [cal_cfg["ical_url"]]
    while len(_saved_ical_urls) < 3:
        _saved_ical_urls.append("")

    saved_cal_mode = "ical" if (_saved_ical_urls[0] or cal_cfg.get("ical_url")) else ("caldav" if cal_cfg.get("url") else "ical")

    ui.add_css(_SETTINGS_CSS)
    _layout = ui.element("div").classes("pb-set")
    with _layout:
        _nav = ui.element("nav").classes("pb-set-nav")
        with _nav:
            ui.label(_("Settings")).classes("pb-set-title")
        with ui.element("div").classes("pb-set-scroll"):
            _main = ui.element("div").classes("pb-set-main")
    with _main:

        # ── Sections ──────────────────────────────────────────────────────────
        # A menu on the left, one group at a time on the right: as expansion
        # panels in one column, the groups had grown into one long scroll.
        # The groups are created here, up front; `_card()` then parents each
        # card into its group. Since a NiceGUI element's parent is fixed when
        # it is created, the sections below keep their original build order
        # and code — only the `with` line changes. The open group is in the
        # URL (`?s=ai`), so a reload or a link lands on it.
        _groups: dict[str, ui.element] = {}
        _items: dict[str, ui.element] = {}
        _cur = {"k": ""}

        def _show(key: str) -> None:
            _cur["k"] = key
            for k, sec in _groups.items():
                sec.set_visibility(k == key)
                _items[k].classes(add="is-active") if k == key else _items[k].classes(remove="is-active")
            # On a phone the menu is a chip row: bring the chosen one into view.
            ui.run_javascript(
                f"history.replaceState(null,'','/settings?s={key}');"
                "var sc=document.querySelector('.pb-set-scroll');if(sc)sc.scrollTop=0;"
                "setTimeout(function(){var a=document.querySelector('.pb-set-item.is-active');"
                "if(a)a.scrollIntoView({inline:'center',block:'nearest'});},50)")

        def _group(key: str, icon: str, title: str, subtitle: str, opened: bool = False) -> None:
            with _nav:
                item = ui.element("div").classes("pb-set-item")
                item.on("click", lambda _e, k=key: _show(k))
                with item:
                    ui.icon(icon)
                    ui.label(title).classes("t")
            _items[key] = item
            with _main:
                sec = ui.element("section").classes("pb-set-sec")
                with sec:
                    with ui.column().classes("pb-set-head gap-0"):
                        ui.label(title).classes("h")
                        ui.label(subtitle).classes("s")
            _groups[key] = sec

        def _card(group: str) -> ui.card:
            with _groups[group]:
                return ui.card().classes(
                    "w-full bg-gray-800 border border-gray-700 p-5 gap-0 mt-3"
                )

        _group("general", "tune", _("General"), _("Language and appearance"), opened=True)
        _group("ai", "smart_toy", _("AI"), _("Models, which model does what, and deep research"))
        _group("docs", "description", _("Documents"), _("Processing, write-back and tags"))
        _group(
            "memory",
            "psychology",
            _("Search & memory"),
            _("Memory maintenance and vault"),
        )
        _group("voice", "mic", _("Voice"), _("Voice memos and dictation"))
        _group("connect", "hub", _("Connections"), _("Email, calendar and sender profile"))
        _group("data", "backup", _("Backup"), _("Import and export your settings"))
        # Only with PROACTIVE_ENABLED=true: no group, no card, no proactive.db.
        from config.proactive import is_enabled as _proactive_enabled

        if _proactive_enabled():
            _group(
                "proactive",
                "notifications_active",
                _("Proactive"),
                _("Reminders, insights and notification channels"),
            )

        _show(s if s in _groups else "general")

        if "proactive" in _groups:
            with _card("proactive"):
                from app_ui.proactive_settings import proactive_setting

                _section_header(
                    "notifications_active",
                    _("Proactive system"),
                    _("Deadline reminders and insights while you are away"),
                )
                proactive_setting(username, token)

        # ── Sprache / Language ─────────────────────────────────────────────────
        with _card("general"):
            _section_header(
                "translate",
                _("Language"),
                _("Display language of the interface"),
            )
            language_setting()

        # ── Erscheinungsbild / Theme ───────────────────────────────────────────
        with _card("general"):
            _section_header(
                "dark_mode",
                _("Appearance"),
                _("Light or dark theme"),
            )
            theme_setting()

        # ── Chat beim Öffnen / chat on open ───────────────────────────────────
        with _card("general"):
            _section_header(
                "forum",
                _("Chat"),
                _("What the chat shows when you open the app or switch to it"),
            )
            chat_on_open_setting()

        # ── Start page and modules ────────────────────────────────────────────
        with _card("general"):
            _section_header(
                "home",
                _("Start page"),
                _("Where the installed app and a new sign-in open"),
            )
            start_page_setting()

        with _card("general"):
            _section_header(
                "view_module",
                _("Modules"),
                _("Hide what you do not use — chat and dashboard always stay"),
            )
            modules_setting()
            _hint(_(
                "A hidden module leaves the menu and the help. Its links still open — from a push "
                "message, a citation, a bookmark — with a way to show it again, and nothing it does "
                "in the background stops: hiding Findings does not stop its messages. Hiding Experts "
                "makes every chat the Universal expert; your experts stay saved."
            ))

        # ── Source tag: only documents with one tag are sources ──────────────
        with _card("docs"):
            _section_header(
                "filter_alt",
                _("Source documents"),
                _("Limit the chat, the Werkbank, the document browser and deadlines to one tag"),
            )
            from app_ui.source_tag_settings import source_tag_setting

            source_tag_setting(token)
            _hint(_(
                "With a tag chosen, only documents carrying it are found, read and cited — for "
                "example to show PaperlessBrain to others while your personal documents stay in "
                "the archive. Your own Paperless permissions still apply on top. Memories taken "
                "from other documents are not shown, and the dashboard lists only the deadlines of "
                "tagged documents. Findings and dossiers keep the whole archive. Empty: every "
                "document you can open is a source."
            ))

        # ── Rückschreiben nach Paperless / push text back ─────────────────────
        with _card("docs"):
            _section_header(
                "sync_alt",
                _("Paperless-ngx write-back"),
                _("What PaperlessBrain may write into your archive"),
            )
            push_text_setting()
            _hint(
                _(
                    "After each sync, documents whose AI-extracted text differs from the "
                    "text in Paperless-ngx are updated there. This improves the Paperless "
                    "full-text search. <b style='color:#f87171'>The previous OCR text is "
                    "overwritten and cannot be restored by Paperless-ngx.</b> Reprocessing "
                    "a document in Paperless-ngx replaces the text with its own OCR again."
                )
            )
            from app_ui.title_rename_settings import title_rename_setting

            title_rename_setting(username, token)
            from app_ui.field_rules_settings import field_rules_setting

            field_rules_setting(username, token)

        # ── Sprachmemos / voice memos ─────────────────────────────────────────
        with _card("voice"):
            voice_memo_setting(username, token)

        # ── KI-Modelle: services and their models ────────────────────────────
        with _card("ai"):
            from app_ui.ai_models_settings import ai_models_setting

            ai_models_setting(username, token)

        # ── Model per task: every model choice side by side ──────────────────
        with _card("ai"):
            from app_ui.model_tasks_settings import model_tasks_setting

            _section_header(
                "alt_route",
                _("Model per task"),
                _("Which model does what — the same choices as in their own sections"),
            )
            model_tasks_setting(username, token)

        # ── Verarbeitung neuer Dokumente ──────────────────────────────────────
        with _card("docs"):
            from werkbank import settings_store as _ws
            from services.model_registry import get_models as _get_models

            _section_header(
                "document_scanner",
                _("Processing new documents"),
                _("Vision model, extraction rules and summary language for newly synced documents"),
            )

            _ingest_models = _get_models(username, token)
            _model_opts = {m["name"]: m["name"] for m in _ingest_models if m.get("enabled", True)}

            _cur_ingest_server = _ws.get_ingest_server()
            _cur_ingest_model  = _ws.get_ingest_model()

            # Pre-select by stored registry name; fall back to matching the model
            # id for installs configured before the name was recorded. Two entries
            # can share a model id with different servers or keys, so the name is
            # the reliable one.
            _cur_ingest_name = _ws.get_ingest_model_name()
            _cur_sel: str | None = next(
                (m["name"] for m in _ingest_models if m["name"] == _cur_ingest_name),
                None,
            ) or next(
                (m["name"] for m in _ingest_models if m.get("model") == _cur_ingest_model),
                None,
            )

            if _model_opts:
                from app_ui.model_picker import model_select

                _ingest_select = model_select(_ingest_models, _cur_sel, label=_("Vision model"))
            else:
                _ingest_select = ui.select(
                    {"": _("— No models configured yet —")}, label=_("Vision model"), value=_cur_sel
                )
            _ingest_select.props("outlined dark dense").classes("w-full")
            from app_ui import model_tasks_settings as _mts

            _mts.register("ingest", _ingest_select)

            with ui.column().classes("gap-0 mt-1 mb-3"):
                _info_server = ui.label(_("Server: {server}").format(server=_cur_ingest_server)).classes(
                    "text-xs text-gray-500 font-mono"
                )
                _info_model = ui.label(_("Model ID: {model}").format(model=_cur_ingest_model)).classes(
                    "text-xs text-gray-500 font-mono"
                )

            def _on_ingest_model_change(e, _models=_ingest_models):
                sel = next((m for m in _models if m["name"] == e.value), None)
                if not sel:
                    return
                base = (sel.get("base_url") or "").rstrip("/")
                server = base.removesuffix("/v1") if base else _cur_ingest_server
                _info_server.set_text(_("Server: {server}").format(server=server))
                _info_model.set_text(_("Model ID: {model}").format(model=sel.get('model', '')))

            _ingest_select.on_value_change(_on_ingest_model_change)

            _hint(
                _(
                    "Any model <b>with image processing</b> from <i>AI models</i> — a local one "
                    "via Ollama (qwen2.5-vl, qwen3.6, llava …) or a cloud one (Claude, GPT, "
                    "MiniMax …). A model without vision will fail on the first page."
                )
            )

            from werkbank.settings_store import get_no_ingest_tag as _get_no_ingest_tag
            _no_ingest_field = _paperless_pick(_("No-ingest tag"), _get_no_ingest_tag(), "tags")
            _hint(
                _("Documents with this Paperless tag are <b>not</b> embedded into ChromaDB during sync.")
            )

            # Extraction profile + summary language. Both used to be .env-only and
            # invisible, so a missing line silently switched a German archive to
            # the generic English rule set with nothing in the UI to show it.
            from config.extraction_rules import (
                AVAILABLE_PROFILES as _PROFILES,
                get_active_profile as _get_active_profile,
            )
            from i18n import SUPPORTED_LANGUAGES as _LANGS
            from werkbank.settings_store import get_archive_language as _get_arch_lang

            _profile_select = ui.select(
                {p: p for p in _PROFILES},
                label=_("Extraction profile"),
                value=_get_active_profile(),
            ).props("outlined dark dense").classes("w-full mt-3")
            _hint(
                _(
                    "Which set of per-document-type extraction prompts to use. This follows the "
                    "<b>names of your document types in Paperless</b>, not the language of the "
                    "documents themselves — an English invoice filed as <i>Rechnung</i> still "
                    "matches the <code>de</code> rules. <code>de</code> covers ~46 German "
                    "legal/administrative types, <code>en</code> ~13 common international ones."
                )
            )

            _arch_lang_select = ui.select(
                dict(_LANGS),
                label=_("Language of generated summaries"),
                value=_get_arch_lang() if _get_arch_lang() in _LANGS else "en",
            ).props("outlined dark dense").classes("w-full mt-3")
            _hint(
                _(
                    "Summaries and image descriptions are written in this language, whatever the "
                    "document's own language is — that keeps every summary searchable with the "
                    "same query language. The extracted page text is always kept verbatim in the "
                    "original language."
                )
            )

            def _save_ingest_cfg():
                # Server, model id and registry name — the same store the
                # "Model per task" card (AI) writes.
                sel = _mts.save_ingest_model(username, token, _ingest_select.value or "")
                if not sel:
                    ui.notify(_("No model selected."), type="warning")
                    return
                _mts.mirror("ingest", sel["name"], source=_ingest_select)
                _ws.set_value(_ws.TAG_NO_INGEST, (_no_ingest_field.value or "").strip())
                _ws.set_value(_ws.EXTRACTION_PROFILE, _profile_select.value or "")
                _ws.set_value(_ws.ARCHIVE_LANGUAGE, _arch_lang_select.value or "")
                ui.notify(_("Processing settings saved."), type="positive")
                # Only affects documents ingested from here on — existing sidecars
                # keep the rules and language they were extracted with.
                ui.notify(
                    _("Applies to newly ingested documents; existing ones keep their extraction."),
                    type="info",
                )

            ui.button(_("Save"), icon="save", on_click=_save_ingest_cfg).props(
                "unelevated dark dense"
            ).classes("bg-primary text-white")

        # Search & memory thresholds moved to the admin area (/admin): they
        # apply to every user, and the hint distances belong to the embedding model.

        # ── Gedächtnis-Pflege (Träumen) ───────────────────────────────────────
        with _card("memory"):
            _section_header(
                "bedtime",
                _("Memory maintenance (dreaming)"),
                _("Model for memory cleanup and for reviewing extracted deadlines"),
            )
            from services.model_registry import get_models as _get_models_dream
            from services.credential_store import load_credentials as _lc_dream, save_credentials as _sc_dream

            _dream_creds = _lc_dream(username, token) if username and token else {}
            _cur_dream_model = _dream_creds.get("dream_model", "")
            _dream_model_opts = {m["name"]: m["name"] for m in _get_models_dream(username, token) if m.get("enabled", True)}
            from app_ui.model_picker import model_select

            _dream_sel = model_select(
                _get_models_dream(username, token),
                _cur_dream_model if _cur_dream_model in _dream_model_opts else next(iter(_dream_model_opts), None),
                label=_("Model for memory cleanup"),
            ).props("outlined dark dense").classes("w-full mt-2")
            from app_ui import model_tasks_settings as _mts_d

            _mts_d.register("dream", _dream_sel)

            # This model has a second job that its name does not suggest: the
            # final step of every sync reviews extracted deadlines with it,
            # dropping content-free entries and cross-document duplicates. Left
            # unset, that step is skipped and only a line in the sync log says so.
            _hint(
                _(
                    "Used for two things: tidying up memory entries, and reviewing the "
                    "deadlines found during sync — junk and duplicates are dropped before "
                    "they reach the dashboard. Can be a local or a cloud model. "
                    "<b>Without a model here, deadline review is skipped.</b>"
                )
            )

            def _save_dream_cfg():
                c = _lc_dream(username, token)
                c["dream_model"] = _dream_sel.value
                _sc_dream(username, token, c)
                _mts_d.mirror("dream", _dream_sel.value or "", source=_dream_sel)
                ui.notify(_("Saved."), type="positive")
                # Verdicts are cached per action, so a model change only affects
                # deadlines that have not been judged yet.
                ui.notify(
                    _("Applies to newly found deadlines; existing verdicts are kept."),
                    type="info",
                )

            ui.button(_("Save"), icon="save", on_click=_save_dream_cfg).props(
                "unelevated dark dense"
            ).classes("bg-primary text-white mt-3")

        # ── IMAP ──────────────────────────────────────────────────────────────
        with _card("connect"):
            _section_header(
                "email",
                _("Email (IMAP)"),
                _("Read-only — no emails are sent or modified"),
            )

            imap_host = _field(_("IMAP server"), "imap.gmail.com")
            imap_host.set_value(imap_cfg.get("host", "imap.gmail.com"))

            with ui.row().classes("w-full gap-3"):
                imap_port = (
                    ui.number(
                        label=_("Port"),
                        value=imap_cfg.get("port", 993),
                        min=1,
                        max=65535,
                        step=1,
                    )
                    .props("outlined dark dense")
                    .classes("w-28")
                )
                imap_ssl = ui.checkbox(
                    "SSL/TLS", value=imap_cfg.get("use_ssl", True)
                ).classes("self-center text-sm text-gray-300")

            imap_user = _field(_("Username / email address"), "vorname@gmail.com")
            imap_user.set_value(imap_cfg.get("username", ""))

            imap_pass = _field(_("Password / app password"), password=True)
            imap_pass.set_value(imap_cfg.get("password", ""))

            _hint(
                _(
                    "<b style='color:var(--c-accent-text)'>Gmail:</b> IMAP must be enabled (Gmail → Settings → Forwarding and POP/IMAP). Password = Google <b>app password</b> (2FA must be active): Google Account → Security → App passwords."
                )
            )

            imap_status_lbl, imap_spin = _status_row()

            with ui.row().classes("gap-3 mt-2"):

                async def _test_imap() -> None:
                    from services.imap_service import test_connection as _t

                    imap_spin.set_visibility(True)
                    imap_status_lbl.set_text("")
                    err = await _t(
                        host=imap_host.value.strip(),
                        port=int(imap_port.value or 993),
                        username=imap_user.value.strip(),
                        password=imap_pass.value,
                        use_ssl=bool(imap_ssl.value),
                    )
                    _show_status(imap_status_lbl, imap_spin, err)

                ui.button(_("Test connection"), icon="wifi", on_click=_test_imap).props(
                    "flat dark dense"
                ).classes("text-gray-300 border border-gray-600")

                async def _save_imap() -> None:
                    nc = load_credentials(username, token)
                    nc["imap"] = {
                        "host": imap_host.value.strip(),
                        "port": int(imap_port.value or 993),
                        "username": imap_user.value.strip(),
                        "password": imap_pass.value,
                        "use_ssl": bool(imap_ssl.value),
                    }
                    await asyncio.to_thread(save_credentials, username, token, nc)
                    ui.notify(_("IMAP settings saved"), type="positive")

                ui.button(_("Save"), icon="save", on_click=_save_imap).props(
                    "unelevated dark dense"
                ).classes("bg-primary text-white")

        # ── Calendar ──────────────────────────────────────────────────────────
        with _card("connect"):
            _section_header(
                "calendar_month",
                _("Calendar"),
                _("Read-only — no events are created or modified"),
            )

            # Mode selector
            cal_mode = ui.select(
                {"ical": _("Google Calendar (iCal URL)"), "caldav": _("CalDAV (Nextcloud, iCloud, …)")},
                value=saved_cal_mode,
                label=_("Connection type"),
            ).props("outlined dark dense").classes("w-full mb-4")

            # ── iCal URL panel ────────────────────────────────────────────────
            with ui.element("div") as ical_panel:
                ical_url1 = _field(_("Calendar 1 – iCal URL"), "https://calendar.google.com/calendar/ical/…/basic.ics")
                ical_url1.set_value(_saved_ical_urls[0])
                ical_url2 = _field(_("Calendar 2 – iCal URL (optional)"), "https://calendar.google.com/calendar/ical/…/basic.ics")
                ical_url2.set_value(_saved_ical_urls[1])
                ical_url3 = _field(_("Calendar 3 – iCal URL (optional)"), "https://calendar.google.com/calendar/ical/…/basic.ics")
                ical_url3.set_value(_saved_ical_urls[2])

                _hint(
                    _(
                        "<b style='color:var(--c-accent-text)'>Google Calendar:</b> Calendar settings &rarr; [select calendar] &rarr; <i>Secret address in iCal format</i> &rarr; copy URL.<br>The URL contains a secret token — it works without a password.<br>Up to 3 calendars are searched in parallel."
                    )
                )

            # ── CalDAV panel ──────────────────────────────────────────────────
            with ui.element("div") as caldav_panel:
                caldav_url = _field(
                    _("CalDAV URL"),
                    "https://nextcloud.example.com/remote.php/dav/calendars/user/personal/",
                )
                caldav_url.set_value(cal_cfg.get("url", ""))

                caldav_user = _field(_("Username"), "vorname@example.com")
                caldav_user.set_value(cal_cfg.get("username", ""))

                caldav_pass = _field(_("Password"), password=True)
                caldav_pass.set_value(cal_cfg.get("password", ""))

                _hint(
                    _(
                        "<b style='color:var(--c-accent-text)'>iCloud:</b> <code>https://caldav.icloud.com/</code>, app-specific password.<br><b style='color:var(--c-accent-text)'>Nextcloud:</b> copy the remote URL from the calendar app."
                    )
                )

            def _update_cal_panels() -> None:
                is_ical = cal_mode.value == "ical"
                ical_panel.set_visibility(is_ical)
                caldav_panel.set_visibility(not is_ical)

            _update_cal_panels()
            cal_mode.on_value_change(lambda _: _update_cal_panels())

            cal_status_lbl, cal_spin = _status_row()

            with ui.row().classes("gap-3 mt-2"):

                async def _test_cal() -> None:
                    cal_spin.set_visibility(True)
                    cal_status_lbl.set_text("")
                    if cal_mode.value == "ical":
                        from services.caldav_service import test_ical_url as _t
                        urls = [u for u in [ical_url1.value.strip(), ical_url2.value.strip(), ical_url3.value.strip()] if u]
                        if not urls:
                            _show_status(cal_status_lbl, cal_spin, _("No URL entered"))
                            return
                        errors = [e for e in await asyncio.gather(*[_t(u) for u in urls]) if e]
                        _show_status(cal_status_lbl, cal_spin, "; ".join(errors) if errors else "",
                                     ok_text=_("{n} calendars reachable").format(n=len(urls)))
                    else:
                        from services.caldav_service import test_caldav_connection as _t  # type: ignore[assignment]
                        err = await _t(
                            url=caldav_url.value.strip(),
                            username=caldav_user.value.strip(),
                            password=caldav_pass.value,
                        )
                        _show_status(cal_status_lbl, cal_spin, err)

                ui.button(_("Test connection"), icon="wifi", on_click=_test_cal).props(
                    "flat dark dense"
                ).classes("text-gray-300 border border-gray-600")

                async def _save_cal() -> None:
                    nc = load_credentials(username, token)
                    if cal_mode.value == "ical":
                        urls = [u for u in [ical_url1.value.strip(), ical_url2.value.strip(), ical_url3.value.strip()] if u]
                        nc["calendar"] = {"ical_urls": urls}
                    else:
                        nc["calendar"] = {
                            "url": caldav_url.value.strip(),
                            "username": caldav_user.value.strip(),
                            "password": caldav_pass.value,
                        }
                    await asyncio.to_thread(save_credentials, username, token, nc)
                    ui.notify(_("Calendar settings saved"), type="positive")

                ui.button(_("Save"), icon="save", on_click=_save_cal).props(
                    "unelevated dark dense"
                ).classes("bg-primary text-white")

        # ── Absender-Profil ───────────────────────────────────────────────────
        with _card("connect"):
            _section_header(
                "person",
                _("Sender profile"),
                _("Used for letter generation (DOCX)"),
            )

            sp_name = _field(_("Full name"), "Max Mustermann")
            sp_name.set_value(sender_cfg.get("name", ""))

            sp_company = _field(_("Company / organization (optional)"), "Muster GmbH")
            sp_company.set_value(sender_cfg.get("company", ""))

            sp_street = _field(_("Street and number"), "Musterstraße 1")
            sp_street.set_value(sender_cfg.get("street", ""))

            with ui.row().classes("w-full gap-3"):
                sp_plz = _field(_("Postcode"), "80331").classes("w-28")
                sp_plz.set_value(sender_cfg.get("plz", ""))
                sp_city = _field(_("City"), "München").classes("flex-1")
                sp_city.set_value(sender_cfg.get("city", ""))

            sp_phone = _field(_("Phone (optional)"), "+49 89 …")
            sp_phone.set_value(sender_cfg.get("phone", ""))

            sp_email = _field(_("Email (optional)"), "name@example.com")
            sp_email.set_value(sender_cfg.get("email", ""))

            sp_closing = _field(_("Default closing"), "Mit freundlichen Grüßen")
            sp_closing.set_value(sender_cfg.get("closing", "Mit freundlichen Grüßen"))

            async def _save_sender() -> None:
                nc = load_credentials(username, token)
                nc["sender_profile"] = {
                    "name":    sp_name.value.strip(),
                    "company": sp_company.value.strip(),
                    "street":  sp_street.value.strip(),
                    "plz":     sp_plz.value.strip(),
                    "city":    sp_city.value.strip(),
                    "phone":   sp_phone.value.strip(),
                    "email":   sp_email.value.strip(),
                    "closing": sp_closing.value.strip() or "Mit freundlichen Grüßen",
                }
                await asyncio.to_thread(save_credentials, username, token, nc)
                ui.notify(_("Sender profile saved"), type="positive")

            ui.button(_("Save"), icon="save", on_click=_save_sender).props(
                "unelevated dark dense"
            ).classes("bg-primary text-white mt-2")

        # ── Re-ingest documents (only once the admin switched it on) ─────────
        with _card("docs"):
            _section_header(
                "replay",
                _("Re-ingest documents"),
                _("Read your documents again, with a profile of your choice"),
            )
            from app_ui.reingest_settings import reingest_section

            reingest_section(_, username)

        # ── PDF → Paperless: Standard-Tags ───────────────────────────────────
        with _card("docs"):
            from werkbank.settings_store import (
                get_tag_inbox as _get_tag_inbox,
                get_tag_ai_generated as _get_tag_ai,
                get_ingest_correspondent as _get_correspondent,
                get_ingest_doc_type as _get_doc_type,
            )
            from werkbank import settings_store as _ws2

            _section_header(
                "label",
                _("PDF → Paperless: default tags"),
                _("Tags, correspondent and document type for AI-generated documents"),
            )

            with ui.row().classes("w-full gap-3 no-wrap"):
                _pt_inbox = _paperless_pick(_("Tag: Inbox"), _get_tag_inbox(), "tags")
                _pt_ai = _paperless_pick(_("Tag: AI-generated"), _get_tag_ai(), "tags")

            with ui.row().classes("w-full gap-3 no-wrap"):
                _pt_correspondent = _paperless_pick(
                    _("Correspondent"), _get_correspondent(), "correspondents", creatable=True)
                _pt_doctype = _paperless_pick(
                    _("Document type"), _get_doc_type(), "document_types", creatable=True)

            _hint(
                _(
                    "Tags are picked from Paperless. Correspondent and document type: pick one, or type a "
                    "new name — it is created in Paperless on the first upload."
                )
            )

            def _save_pdf_tags():
                _ws2.set_value(_ws2.TAG_INBOX, (_pt_inbox.value or "").strip())
                _ws2.set_value(_ws2.TAG_AI_GENERATED, (_pt_ai.value or "").strip())
                _ws2.set_value(_ws2.INGEST_CORRESPONDENT, (_pt_correspondent.value or "").strip())
                _ws2.set_value(_ws2.INGEST_DOC_TYPE, (_pt_doctype.value or "").strip())
                ui.notify(_("Tags saved."), type="positive")

            ui.button(_("Save"), icon="save", on_click=_save_pdf_tags).props(
                "unelevated dark dense"
            ).classes("bg-primary text-white")

        # ── Chat instructions → Experts ───────────────────────────────────────
        # The personality text moved to the Universal expert (services/experts.py,
        # migrated once from chat_settings.custom_instructions).
        with _card("ai"):
            _section_header(
                "psychology",
                _("Chat instructions"),
                _("Personality and standing instructions now live in Experts"),
            )
            _hint(
                _(
                    "Your standing instructions are the personality of the Universal "
                    "expert now. Edit them there — and create experts for single topics, "
                    "with their own instructions, skills and document access."
                )
            )
            _hint(_(
                "To work without experts, hide the Experts module (General > Modules): every chat is "
                "then the Universal expert, and your experts stay saved."
            ))
            with ui.row().classes("w-full justify-end mt-1"):
                ui.button(
                    _("Open Experts"), icon="arrow_forward",
                    on_click=lambda: ui.navigate.to("/experts?e=universal"),
                ).props("unelevated dark dense no-caps").classes("bg-primary text-white")

        # ── KI-Tiefenrecherche ───────────────────────────────────────────────────────
        with _card("ai"):
            _section_header(
                "auto_awesome",
                _("AI deep research"),
                _("System prompts and token limits for the pipeline roles"),
            )

            from werkbank.v2 import prompts as _wb2p

            ui.label(
                _("These prompts change what a role is asked. They cannot change "
                  "what is verified — the evidence checks run in code after the "
                  "model has answered.")
            ).classes("text-xs mb-3").style("color:var(--c-text-muted)")

            _role_labels = {
                "briefer": _("Briefing"),
                "planner": _("Planner"),
                "plan_critic": _("Plan critic"),
                "fact_critic": _("Fact critic"),
                "contradiction_checker": _("Contradiction checker"),
                "writer": _("Writer"),
            }

            ui.label(_("Token limits per role")).classes(
                "text-xs text-gray-500 tracking-wide mt-2 mb-1"
            )
            _token_inputs: dict[str, ui.number] = {}
            with ui.grid(columns=3).classes("w-full gap-2 mb-3"):
                for _role, _rlabel in _role_labels.items():
                    _token_inputs[_role] = ui.number(
                        label=_rlabel, value=_wb2p.token_limit(_role),
                        min=1000, step=1000, format="%.0f",
                    ).props("outlined dark dense").classes("w-full")

            ui.separator().classes("my-2")

            _prompt_inputs: dict[str, ui.textarea] = {}
            for _role, _rlabel in _role_labels.items():
                with ui.expansion(_rlabel).classes("w-full text-gray-300").props("dark"):
                    ta = ui.textarea(
                        label=_("System prompt: {role}").format(role=_rlabel),
                        value=_wb2p.system_prompt(_role),
                    ).classes("w-full").style(
                        "min-height:140px; font-family:monospace; font-size:11px;"
                        " background:var(--c-bg); color:var(--c-text-2);"
                    ).props("dark outlined")
                    _prompt_inputs[_role] = ta

                    def _reset(r=_role, t=ta):
                        t.set_value(_wb2p.default_text(r))
                        _wb2p.set_override(r, "")
                        ui.notify(_("Prompt reset."), type="info")

                    ui.button(_("Reset to default"), icon="refresh", on_click=_reset).props(
                        "flat dark dense"
                    ).classes("text-gray-500 mt-1")

            def _save_werkbank():
                for role, tn in _token_inputs.items():
                    _wb2p.set_token_limit(role, int(tn.value or 12000))
                for role, ta in _prompt_inputs.items():
                    _wb2p.set_override(role, ta.value)
                ui.notify(_("Deep research settings saved."), type="positive")

            with ui.row().classes("gap-2 mt-3"):
                def _reset_all_prompts():
                    for role, ta in _prompt_inputs.items():
                        ta.set_value(_wb2p.default_text(role))
                        _wb2p.set_override(role, "")
                    ui.notify(_("All prompts reset."), type="info")

                ui.button(_("Reset all"), icon="refresh", on_click=_reset_all_prompts).props(
                    "flat dark dense"
                ).classes("text-gray-500")
                ui.button(_("Save"), icon="save", on_click=_save_werkbank).props(
                    "unelevated dark dense"
                ).classes("bg-primary text-white")

        # ── Import / Export ───────────────────────────────────────────────────
        with _card("data"):
            from services import settings_transfer as _st

            _section_header(
                "import_export",
                _("Import / export settings"),
                _("Move your personal settings to another installation"),
            )

            _ta_style = (
                "min-height:150px; font-family:monospace; font-size:11px;"
                " background:var(--c-bg); color:var(--c-text-2);"
            )

            # ── Export ────────────────────────────────────────────────────────
            _export_secrets_cb = ui.checkbox(
                _("Include passwords and API keys"), value=False
            ).classes("text-sm text-gray-300")
            _hint(
                _(
                    "Without this option the export contains no secrets; on import the "
                    "existing passwords and keys are kept. <b style='color:#f87171'>With it, the "
                    "string contains your API keys, IMAP/CalDAV passwords and iCal URLs in "
                    "plain text</b> — treat it like a password."
                )
            )

            _export_out = (
                ui.textarea(label=_("Export string"))
                .props("dark outlined readonly")
                .classes("w-full")
                .style(_ta_style)
            )
            _export_out.set_visibility(False)

            def _do_export() -> None:
                text = _st.build_export(
                    username,
                    token,
                    language=get_pref("language", DEFAULT_LANG),
                    theme=current_theme(),
                    push_text_to_paperless=bool(
                        get_pref("push_text_to_paperless", False)
                    ),
                    voice_memos_enabled=bool(
                        get_pref("voice_memos_enabled", True)
                    ),
                    include_secrets=bool(_export_secrets_cb.value),
                    navigation={k: get_pref(k) for k in _st.NAV_PREFS if get_pref(k) is not None},
                )
                _export_out.set_value(text)
                _export_out.set_visibility(True)

            def _copy_export() -> None:
                if not _export_out.value:
                    return
                ui.clipboard.write(_export_out.value)
                ui.notify(_("Copied to clipboard."), type="positive")

            with ui.row().classes("gap-3 mt-2"):
                ui.button(_("Create export"), icon="download", on_click=_do_export).props(
                    "unelevated dark dense"
                ).classes("bg-primary text-white")
                ui.button(_("Copy"), icon="content_copy", on_click=_copy_export).props(
                    "flat dark dense"
                ).classes("text-gray-300 border border-gray-600")

            _hint(
                _(
                    "The copy button needs HTTPS or localhost. Otherwise select the text in the field and copy it manually."
                )
            )

            ui.separator().classes("my-4")

            # ── Import ────────────────────────────────────────────────────────
            _import_in = (
                ui.textarea(label=_("Paste export string here"))
                .props("dark outlined")
                .classes("w-full")
                .style(_ta_style)
            )

            async def _do_import() -> None:
                try:
                    payload = _st.parse_export(_import_in.value)
                except _st.SettingsImportError as e:
                    ui.notify(_("Import failed: {err}").format(err=e), type="negative")
                    return

                items = _st.describe(payload, list(SUPPORTED_LANGUAGES))
                if not items:
                    ui.notify(_("The string contains no importable settings."), type="warning")
                    return

                with ui.dialog() as _dlg, ui.card().classes("bg-gray-800 border border-gray-700"):
                    ui.label(_("Apply these settings?")).classes(
                        "text-base font-semibold text-gray-100"
                    )
                    with ui.column().classes("gap-0 my-2"):
                        for _it in items:
                            ui.label(f"• {_it}").classes("text-sm text-gray-300")
                    if not payload.get("_secrets"):
                        ui.label(
                            _("The export contains no secrets — existing passwords and API keys are kept.")
                        ).classes("text-xs text-gray-500 mt-1")
                    with ui.row().classes("gap-2 mt-3 justify-end w-full"):
                        ui.button(_("Cancel"), on_click=lambda: _dlg.submit(False)).props(
                            "flat dark dense"
                        ).classes("text-gray-400")
                        ui.button(_("Apply"), icon="check", on_click=lambda: _dlg.submit(True)).props(
                            "unelevated dark dense"
                        ).classes("bg-primary text-white")

                if not await _dlg:
                    return

                try:
                    prefs = await asyncio.to_thread(
                        _st.apply_import, username, token, payload, list(SUPPORTED_LANGUAGES)
                    )
                except Exception as e:  # noqa: BLE001 — surfaced to the user
                    ui.notify(_("Import failed: {err}").format(err=e), type="negative")
                    return

                for k, v in prefs.items():
                    if k == "hidden_modules":
                        from app_ui.modules import set_hidden

                        set_hidden(v)  # validates the keys, keeps the experts switch in step
                        continue
                    set_pref(k, v)
                ui.notify(_("Settings imported."), type="positive")
                # The imported theme is the default for new devices and
                # applies to this one; other devices keep their own.
                if "theme" in prefs:
                    ui.run_javascript(set_device_theme_js(prefs["theme"]) + "location.reload();")
                else:
                    ui.navigate.reload()

            ui.button(_("Import"), icon="upload", on_click=_do_import).props(
                "unelevated dark dense"
            ).classes("bg-primary text-white mt-2")

            _hint(
                _(
                    "Import overwrites the sections contained in the string. Global settings "
                    "(processing, tags, search, deep research) are <b>not</b> part of the export — "
                    "they apply to all users."
                )
            )

        # ── Vault / Obsidian ──────────────────────────────────────────────────
        with _card("memory"):
            from vault.paths import vault_path as _vault_path, brain_path as _brain_path

            _section_header(
                "folder_open",
                _("Vault / Obsidian synchronization"),
                _("Where PaperlessBrain expects memory files and your notes"),
            )

            _vp = str(_vault_path(username)) if username else str(settings.vault_root / "<username>")
            _bp = str(_brain_path(username)) if username else str(settings.vault_root / "<username>" / settings.brain_subfolder)

            with ui.column().classes("gap-1 mb-3"):
                # `break-all`: a path has no spaces, so without it the label is
                # one unbreakable word that pushes the card off a phone screen.
                ui.label(_("Vault directory (Obsidian vault root)")).classes("text-xs text-gray-500 tracking-wide mt-1")
                ui.label(_vp).classes("w-full break-all text-sm font-mono text-gray-300 bg-gray-900 rounded px-3 py-1.5 select-all")

                ui.label(_("Memory subfolder (Brain)")).classes("text-xs text-gray-500 tracking-wide mt-2")
                ui.label(_bp).classes("w-full break-all text-sm font-mono text-gray-300 bg-gray-900 rounded px-3 py-1.5 select-all")

            _hint(
                _(
                    "<b>Obsidian / Remotely Save:</b> point synchronization at the vault directory above.<br>Exclude <code>.git/</code> client-side in Remotely Save (Settings → Remotely Save → exclude list: <code>.git</code>) so the server-side Git repo is not propagated to devices."
                )
            )

            # ── Force reindex ─────────────────────────────────────────────────
            # A schema change reindexes on its own; this is for the other case —
            # an index that is suspect and needs to be rebuilt on demand.
            reindex_status = ui.label("").classes("text-xs text-gray-400 mt-2")

            async def _force_reindex() -> None:
                if not username:
                    ui.notify(_("Not signed in."), type="negative")
                    return
                from vault.sync import reindex_user

                reindex_btn.disable()
                reindex_status.set_text(_("Reindexing vault …"))

                def _progress(done: int, total: int) -> None:
                    reindex_status.set_text(
                        _("Reindexing vault … {done} of {total} files").format(
                            done=done, total=total
                        )
                    )

                try:
                    count = await reindex_user(username, progress=_progress)
                except Exception as exc:
                    reindex_status.set_text("")
                    ui.notify(
                        _("Reindexing failed: {err}").format(err=exc), type="negative"
                    )
                    return
                finally:
                    reindex_btn.enable()
                # TODO i18n-plural
                reindex_status.set_text(
                    _("{n} files reindexed.").format(n=count)
                )
                ui.notify(_("Vault reindexed."), type="positive")

            with ui.row().classes("items-center gap-2 mt-2"):
                reindex_btn = ui.button(
                    _("Reindex vault"), icon="refresh", on_click=_force_reindex
                ).props("flat dense")
            _hint(
                _(
                    "Deletes this user's entries in both collections and embeds every Markdown file again. Runs automatically after an update that changes the embedding format; use it manually when search results look wrong."
                )
            )

        # ── Info footer ───────────────────────────────────────────────────────
        with ui.row().classes("items-start gap-2"):
            ui.icon("lock", size="xs").classes("text-gray-700 flex-shrink-0 mt-0.5")
            ui.label(
                _(
                    "Credentials are stored encrypted and are accessible only to your Paperless user account. The key is your current Paperless token — if you regenerate it in Paperless, you must re-enter the settings."
                )
            ).classes("text-xs text-gray-600 leading-relaxed")
