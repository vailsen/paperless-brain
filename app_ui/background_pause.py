"""The dashboard's "Pause background work" switch, under the model host's
compute lines. While it holds, the proactive worker claims no model job
(`services.gpu_yield.pause`); every user shares one model host, so one user's
pause is everyone's, and every dashboard shows it with "Resume now"."""

from __future__ import annotations

from datetime import datetime, timedelta

from nicegui import ui

from services import gpu_yield

#: "Until tomorrow morning" ends at this hour.
MORNING_HOUR = 7


def next_morning(now: datetime) -> datetime:
    """The next MORNING_HOUR:00 after `now` (today's if it is still ahead)."""
    t = now.replace(hour=MORNING_HOUR, minute=0, second=0, microsecond=0)
    return t if t > now else t + timedelta(days=1)


def _when(_, until: datetime, now: datetime) -> str:
    hm = until.strftime("%H:%M")
    if until.date() == now.date():
        return hm
    if until.date() == now.date() + timedelta(days=1):
        return _("tomorrow {time}").format(time=hm)
    return until.strftime("%Y-%m-%d ") + hm


def render(_, username: str) -> None:
    """Draw the switch in the current container; keeps itself up to date."""
    state = {"p": gpu_yield.paused()}

    def _set(until: datetime | None) -> None:
        gpu_yield.pause(until, by=username)
        state["p"] = gpu_yield.paused()
        view.refresh()

    @ui.refreshable
    def view() -> None:
        now = datetime.now()
        p = state["p"]
        with ui.row().classes("items-center gap-1 no-wrap w-full min-w-0"):
            if p:
                until, who = p
                ui.icon("pause_circle").style("font-size:.9rem;color:var(--c-warn)")
                text = _("Background work paused until {time}").format(time=_when(_, until, now))
                if who and who != username:
                    text += " · " + who
                ui.label(text).classes("text-xs min-w-0 flex-1").style(
                    "color:var(--c-text-2);overflow-wrap:anywhere")
                ui.button(_("Resume now"), on_click=lambda: _set(None)).props(
                    "flat dense no-caps size=sm").classes("text-xs")
            else:
                with ui.button(_("Pause background work"), icon="pause").props(
                        "flat dense no-caps size=sm").classes("text-xs").style(
                        "color:var(--c-text-muted)") as btn:
                    btn.tooltip(_("Proactive checks wait and use no model; the job "
                                  "running now finishes. Applies to all users."))
                    with ui.menu():
                        ui.menu_item(_("For 1 hour"),
                                     lambda: _set(datetime.now() + timedelta(hours=1)))
                        ui.menu_item(_("For 3 hours"),
                                     lambda: _set(datetime.now() + timedelta(hours=3)))
                        ui.menu_item(
                            _("Until {time}").format(
                                time=_when(_, next_morning(now), now)),
                            lambda: _set(next_morning(datetime.now())))

    def _poll() -> None:
        # Another user's pause or resume, or the pause running out.
        p = gpu_yield.paused()
        if p != state["p"]:
            state["p"] = p
            view.refresh()

    view()
    ui.timer(15.0, _poll)
