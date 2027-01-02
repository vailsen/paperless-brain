"""Settings > AI > "Model per task": every model choice in one place.

The choices stay where they belong as well (ingestion read-only, set in /admin,
dreaming under Search & memory, memo cleanup under Voice, proactive under
Proactive) — this card shows them side by side and changes them in place, in
the same stores. Both pickers live on one settings page, so each place registers
its select here (`register`) and a change from either side is shown in the
other (`mirror`) without saving twice.

Stores, unchanged: chat = pref `chat_model_name`; ingestion = the global
`werkbank.settings_store` INGEST_* keys (also the AI titles' model) — shown
here read-only, set in the admin area (`app_ui/global_settings.py`);
memory maintenance and memo cleanup = `services/model_choices.py` (the user's
preferences on the server); proactive = `proactive.prefs` (operator rules apply).
"""

from __future__ import annotations

import weakref

from nicegui import ui

from i18n import get_translator
from services.user_prefs import get_pref, set_pref

#: client → task → selects showing that task's model (this card and the
#: section where the choice also lives).
_SELECTS: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
_GUARD: set[int] = set()


def register(task: str, sel: ui.select) -> ui.select:
    """Let `mirror` keep `sel` in step with the other pickers of `task`."""
    try:
        client = sel.client
    except Exception:  # noqa: BLE001
        return sel
    _SELECTS.setdefault(client, {}).setdefault(task, []).append(sel)
    return sel


def mirror(task: str, value: str, source: ui.select | None = None) -> None:
    """Show `value` in every other registered picker of `task` (no save)."""
    for client, tasks in list(_SELECTS.items()):
        for sel in tasks.get(task, []):
            if sel is source or sel.is_deleted or sel.value == value:
                continue
            if value not in (sel.options or {}) and value != "":
                continue
            _GUARD.add(id(sel))
            try:
                sel.set_value(value)
            finally:
                _GUARD.discard(id(sel))


def mirrored(sel: ui.select) -> bool:
    """True while `mirror` is setting `sel` — its change handler must not save."""
    return id(sel) in _GUARD


def save_ingest_model(username: str, token: str, name: str) -> dict | None:
    """Store the registry entry `name` as the ingestion model (global)."""
    from config.settings import settings
    from services.model_registry import get_models
    from werkbank import settings_store as ws

    sel = next((m for m in get_models(username, token) if m["name"] == name), None)
    if not sel:
        return None
    base = (sel.get("base_url") or "").rstrip("/")
    server = base.removesuffix("/v1") if base else settings.ollama_server
    ws.set_value(ws.INGEST_SERVER, server)
    ws.set_value(ws.INGEST_MODEL, sel.get("model", ""))
    # The registry NAME as well: transport and key live on the user's entry
    # and are re-resolved at ingest time (build_vision_client).
    ws.set_value(ws.INGEST_MODEL_NAME, sel.get("name", ""))
    return sel


def _current_ingest(models: list[dict]) -> str | None:
    from werkbank import settings_store as ws

    name = ws.get_ingest_model_name()
    model_id = ws.get_ingest_model()
    return next((m["name"] for m in models if m["name"] == name), None) or next(
        (m["name"] for m in models if m.get("model") == model_id), None)


def model_tasks_setting(username: str, token: str) -> None:
    _ = get_translator()
    from app_ui.model_picker import model_select
    from config.settings import settings
    from services.model_registry import get_models

    models = [m for m in get_models(username, token) if m.get("enabled", True)]
    if not models:
        ui.label(_("Add a model under AI models first.")).classes("text-sm").style(
            "color:var(--c-text-2)")
        return
    names = {m["name"] for m in models}

    def row(task: str, title: str, hint: str, value: str | None, on_save, *,
            allow_empty: bool = False, empty_label: str = "") -> None:
        with ui.column().classes("w-full gap-0 mt-3"):
            sel = model_select(models, value, label=title, allow_empty=allow_empty,
                               empty_label=empty_label)
            sel.props("outlined dark dense").classes("w-full")
            ui.label(hint).classes("text-xs mt-1").style("color:var(--c-text-muted)")

            def changed(e, s=sel) -> None:
                if mirrored(s):
                    return
                on_save(e.value or "")
                mirror(task, e.value or "", source=s)
                ui.notify(_("Saved."), type="positive")

            sel.on_value_change(changed)
            register(task, sel)

    chat_cur = get_pref("chat_model_name", "")
    row("chat", _("Chat"),
        _("The model a new conversation starts with. The chat's own picker changes it too."),
        chat_cur if chat_cur in names else models[0]["name"],
        lambda v: set_pref("chat_model_name", v) if v else None)

    # Ingestion is one model for the whole installation: the admin's (/admin).
    from werkbank import settings_store as ws

    with ui.column().classes("w-full gap-0 mt-3"):
        cur = _current_ingest(models) or ws.get_ingest_model_name() or ws.get_ingest_model() or "—"
        ui.input(_("Reading new documents"), value=cur).props("outlined dark dense readonly").classes("w-full")
        ui.label(_("Vision model for page extraction, picture descriptions and AI titles — one for the "
                   "whole installation. Needs image input.")).classes("text-xs mt-1").style(
            "color:var(--c-text-muted)")
        from app_ui.global_settings import admin_note

        admin_note(_)

    from services import model_choices

    dream = model_choices.get(username, "dream_model", token)
    row("dream", _("Memory maintenance and deadline review"),
        _("Tidies memory entries and drops junk and duplicate deadlines after a sync. "
          "Empty: deadline review is skipped."),
        dream if dream in names else "", lambda v: model_choices.set(username, "dream_model", v),
        allow_empty=True, empty_label=_("None"))

    from services import transcription

    if transcription.is_configured():
        memo = model_choices.get(username, "memo_model", token)
        row("memo", _("Voice memo cleanup"),
            _("Rewrites a dictation into readable Markdown and names it. A small model is enough."),
            memo if memo in names else "", lambda v: model_choices.set(username, "memo_model", v),
            allow_empty=True, empty_label=_("Chat model"))

    from config.proactive import is_enabled

    if is_enabled():
        from app_ui.proactive_settings import _model_section
        from proactive import prefs as pprefs

        with ui.column().classes("w-full gap-1 mt-4"):
            _model_section(username, token, pprefs.get(username))
    ui.label(_("Briefings, dossier merges and the skill wizard remember the model picked in "
               "their own dialog; the benchmark tests the models you tick there.")).classes(
        "text-xs mt-4").style("color:var(--c-text-muted)")
