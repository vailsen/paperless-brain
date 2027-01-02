"""Admin area: the proactive system for everyone (`config/proactive.py`,
`ADMIN_FIELDS`): on or off, when the night's work runs, the reminder defaults,
the default model and whether cloud models may be used.

The switches and the model save at once; the times have a Save button. The app
and the worker follow without a restart.
"""

from __future__ import annotations

from nicegui import ui

from app_ui.global_settings import _header, _hint, _saved
from app_ui.service_settings import _WARN, _use_toggle
from config import proactive as cfgmod


def proactive_section(_, username: str, token: str) -> None:
    _header("notifications_active", _("Reminders and insights"),
            _("Reminds of deadlines, analyses new documents and finds connections in the background. "
              "Each user switches it on for themselves in Settings > Proactive."))
    cfg = cfgmod.proactive_settings()

    def _switch(use: str) -> None:
        from proactive.app import register

        cfgmod.save(proactive_enabled=use == "on")
        register()
        ui.navigate.to("/admin?s=proactive")  # the menu, the queue below: all depend on it

    _use_toggle({"off": _("Off"), "on": _("On")}, "on" if cfg.proactive_enabled else "off", _switch)
    if not cfg.proactive_enabled:
        _hint(_("No reminders, no insights, no Findings page. What was found so far is kept."))
        return
    if not cfg.proactive_app_base_url:
        ui.label(_("Messages cannot link to the app: PROACTIVE_APP_BASE_URL is missing in .env.")).classes(_WARN)
    _model_part(_, username, token)
    _times_part(_, cfg)


def _model_part(_, username: str, token: str) -> None:
    from app_ui.model_picker import model_select
    from proactive.models import allowed_registry_models

    @ui.refreshable
    def body() -> None:
        cfg = cfgmod.proactive_settings()
        if cfg.proactive_model_fixed:
            _hint(_("PROACTIVE_MODEL_FIXED in .env makes every user use {model}.").format(
                model=cfg.proactive_model_fixed))
        else:
            models = allowed_registry_models(username, token)
            legacy = cfg.proactive_model_default
            model_select(
                models, cfg.proactive_default_name, label=_("Default model"), allow_empty=True,
                empty_label=legacy or _("Each user's chat model"), on_change=lambda e: _pick(e.value or ""),
            ).props("outlined dark dense").classes("w-full mt-2")
            _hint(_("For users who pick none themselves. It counts for everyone who has a model of this name."))
        ui.switch(_("Cloud models allowed"), value=cfg.proactive_cloud_allowed, on_change=_cloud).classes("mt-2")
        _hint(_("The text of documents then goes to the provider of the chosen model, "
                "at most {n} documents a day per user.").format(n=cfg.proactive_cloud_max_docs_per_user_day))

    def _pick(name: str) -> None:
        if name == cfgmod.proactive_settings().proactive_default_name:
            return
        # A pick replaces a model id that came from .env.
        cfgmod.save(proactive_default_name=name, **({"proactive_model_default": ""} if name else {}))
        _saved(_)

    def _cloud(e) -> None:
        cfgmod.save(proactive_cloud_allowed=bool(e.value))
        _saved(_)
        body.refresh()

    body()


def _times_part(_, cfg) -> None:
    rows = [{"start": f"{w.start:%H:%M}", "end": f"{w.end:%H:%M}", "docs": w.max_docs} for w in cfg.sweep_windows]

    ui.label(_("Work on existing documents")).classes("text-sm font-semibold text-gray-200 mt-4")
    _hint(_("Only in these times, and at most this many documents each time. A model host that sleeps is "
            "woken for it. No times = existing documents are only analysed when a user asks."))

    @ui.refreshable
    def windows() -> None:
        for row in rows:
            with ui.row().classes("items-center gap-2 w-full no-wrap mt-2"):
                ui.input(_("From")).bind_value(row, "start").props("outlined dark dense type=time").classes(
                    "flex-1 min-w-0")
                ui.input(_("Until")).bind_value(row, "end").props("outlined dark dense type=time").classes(
                    "flex-1 min-w-0")
                ui.number(_("Documents"), min=1, precision=0).bind_value(row, "docs").props(
                    "outlined dark dense").classes("flex-1 min-w-0")
                ui.button(icon="delete", on_click=lambda _e, r=row: _drop(r)).props(
                    f'flat dense round aria-label="{_("Remove")}"')
        ui.button(_("Add a time"), icon="add", on_click=_add).props("flat dark dense no-caps")

    def _drop(row: dict) -> None:
        rows[:] = [r for r in rows if r is not row]
        windows.refresh()

    def _add() -> None:
        rows.append({"start": "01:00", "end": "05:00", "docs": 200})
        windows.refresh()

    windows()

    ui.label(_("Deadline reminders")).classes("text-sm font-semibold text-gray-200 mt-4")
    _hint(_("The defaults; each user can choose their own."))
    days = ui.input(_("Days before a deadline"), value=", ".join(str(n) for n in cfg.deadline_offsets)).props(
        "outlined dark dense").classes("w-full mt-2")
    at = ui.input(_("Reminder time"), value=f"{cfg.daily_run_time:%H:%M}").props(
        "outlined dark dense type=time").classes("w-full mt-2")

    def _save() -> None:
        try:
            cfgmod.parse_offsets(days.value or "")
        except ValueError:
            ui.notify(_("Enter whole numbers of days, separated by commas."), type="warning")
            return
        spec = ",".join(f"{(r['start'] or '')[:5]}-{(r['end'] or '')[:5]}/{int(r['docs'] or 0)}" for r in rows)
        if any(int(r["docs"] or 0) < 1 for r in rows):
            ui.notify(_("Enter how many documents at most."), type="warning")
            return
        try:
            cfgmod.save(proactive_sweep_windows=spec, proactive_deadline_offsets_days=days.value.strip(),
                        proactive_daily_run_time=(at.value or "")[:5])
        except ValueError:
            ui.notify(_("Enter times as HH:MM; a start and an end must differ."), type="warning")
            return
        _saved(_)

    ui.button(_("Save"), icon="save", on_click=_save).props("unelevated dark dense").classes(
        "bg-primary text-white self-start mt-2")
