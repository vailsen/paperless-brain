"""Admin area: the proactive worker's queue — what waits, what runs, what failed.

Only with `PROACTIVE_ENABLED`. Read from `proactive.db` (`jobs.overview`): kind,
user, timing, attempts, the last error — never a job's payload, which names a
user's topics and findings. The worker needs no "start": it looks at the queue
every `TICK_SECONDS` and runs what is due; a model job also waits for a chat, a
pause, the model host and — outside a sweep window — a host that is awake.
That is why the page says *why* a job waits, and offers only what helps:
make a waiting job due now, retry a failed one, and queue the dossier-mark
check (no model) at once.
"""

from __future__ import annotations

from datetime import datetime

from nicegui import ui

from i18n import N_

#: What a job kind is, for a person. Unknown kinds show their name.
KIND_LABELS = {
    "doc_new": N_("Analyse a new document"),
    "doc_reprocess": N_("Analyse a document again"),
    "sweep_round": N_("Plan the night's analysis"),
    "sweep_doc": N_("Analyse an existing document"),
    "sweep_now": N_("Analyse now (user request)"),
    "deep_dive": N_("Deep dive (research)"),
    "deep_dive_poll": N_("Wait for a deep dive's result"),
    "dossier_update": N_("Update a dossier with a new document"),
    "dossier_relook": N_("Rescan a dossier"),
    "dossier_build": N_("Build a dossier"),
    "dossier_revisit": N_("Revisit a dossier"),
    "dossier_mark": N_("Note a settled finding in its dossier"),
    "dossier_mark_backfill": N_("Check dossiers for settled findings"),
    "dossier_stale_check": N_("Queue pending dossier rescans"),
    "folder_overview": N_("Write a folder overview"),
    "ledger_scan": N_("Turn analyses into findings"),
    "newdoc_poll": N_("Look for new documents"),
    "deadline_tick": N_("Send due reminders"),
    "daily_run": N_("Daily run"),
    "notify_channel": N_("Send a message"),
    "push_event": N_("Send a push message"),
    "send_test": N_("Send a test message"),
    "email_verify": N_("Send an email confirmation code"),
    "quiet_flush": N_("Send what waited out quiet hours"),
    "vault_sync_check": N_("Index changed notes"),
    "heartbeat": N_("Heartbeat"),
}

CSS = """
.wk-table { width: 100%; border-collapse: collapse; font-size: .78rem; }
.wk-table th { text-align: left; font-weight: 600; color: var(--c-text-muted); padding: 4px 8px 4px 0;
               border-bottom: 1px solid var(--c-border); white-space: nowrap; }
.wk-table td { padding: 4px 8px 4px 0; color: var(--c-text-2); border-bottom: 1px solid var(--c-border);
               vertical-align: top; }
.wk-table th.num { text-align: right; }
.wk-table td.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.wk-table td.err { color: var(--c-text-muted); overflow-wrap: anywhere; max-width: 28rem; }
.wk-wrap { overflow-x: auto; max-width: 100%; }
.wk-kind .wk-id { color: var(--c-text-muted); font-family: monospace; font-size: .68rem; }
"""


def _ago(_, when: datetime, now: datetime) -> str:
    secs = int((when - now).total_seconds())
    if abs(secs) < 60:
        return _("now")
    mins = abs(secs) // 60
    text = _("{n} min").format(n=mins) if mins < 120 else _("{n} h").format(n=mins // 60)
    return _("in {t}").format(t=text) if secs > 0 else _("{t} ago").format(t=text)


def _kind(_, kind: str) -> str:
    label = KIND_LABELS.get(kind)
    return _(label) if label else kind


def worker_section(_) -> None:
    from config.proactive import is_enabled

    if not is_enabled():
        return
    from proactive import clock, jobs, windows
    from proactive.tasks import topics
    from proactive.worker import TICK_SECONDS
    from services import gpu_yield, service_status

    ui.add_css(CSS)
    ui.separator().classes("mt-2")
    with ui.row().classes("items-center gap-3 no-wrap w-full"):
        ui.icon("pending_actions", size="sm").classes("text-gray-400")
        with ui.column().classes("gap-0 min-w-0 flex-1"):
            ui.label(_("Background worker")).classes("text-base font-semibold text-gray-100")
            ui.label(_("Its queue: what waits, what runs, what failed — for every user. Topics and "
                       "documents of a job are not shown.")).classes("text-xs text-gray-500")

    @ui.refreshable
    def body() -> None:
        now = clock.utcnow()
        try:
            data = jobs.overview()
        except Exception as exc:  # noqa: BLE001 — a locked or missing db must not break the page
            ui.label(_("The queue could not be read: {err}").format(err=exc)).classes("text-xs")
            return

        # ── Why nothing moves, if nothing does ───────────────────────────────
        hb = service_status.worker()
        pause = gpu_yield.paused()
        win = windows.current()
        facts = []
        if hb is None or not hb[0]:
            facts.append(("error_outline", _("The worker shows no sign of life — nothing runs until it "
                                             "is started again.")))
        else:
            facts.append(("check_circle", _("Worker running — it looks at the queue every {s} s "
                                            "(last sign {age} s ago).").format(s=TICK_SECONDS, age=hb[1])))
        if pause:
            facts.append(("pause_circle", _("Model jobs paused by {who} until {until}; jobs without a "
                                            "model still run.").format(
                who=pause[1] or "?", until=pause[0].strftime("%d.%m. %H:%M"))))
        if gpu_yield.app_busy():
            facts.append(("forum", _("Someone is using the model in the app — model jobs wait for it.")))
        facts.append(("bedtime", _("Sweep window open until {end}.").format(end=win.end.strftime("%H:%M"))
                      if win else _("No sweep window open: model jobs run only while the model host "
                                    "is awake, or when a user asked for them.")))
        with ui.column().classes("gap-1 w-full"):
            for icon, text in facts:
                with ui.row().classes("items-start gap-2 no-wrap"):
                    ui.icon(icon, size="xs").style("color:var(--c-text-muted);margin-top:2px")
                    ui.label(text).classes("text-xs").style("color:var(--c-text-2)")

        # ── Counts ───────────────────────────────────────────────────────────
        open_rows, failed = data["open"], data["failed"]
        due = sum(1 for r in open_rows if r["status"] == "queued" and clock.parse(r["run_after"]) <= now)
        running = sum(1 for r in open_rows if r["status"] == "running")
        ui.label(_("{open} open — {running} running, {due} due, {later} waiting · {failed} failed in "
                   "7 days").format(open=len(open_rows), running=running, due=due,
                                    later=len(open_rows) - running - due, failed=len(failed))).classes(
            "text-sm mt-2").style("color:var(--c-text)")

        # ── Open jobs ────────────────────────────────────────────────────────
        if open_rows:
            with ui.element("div").classes("wk-wrap w-full"):
                with ui.element("table").classes("wk-table"):
                    with ui.element("tr"):
                        for h, c in ((_("Job"), ""), (_("User"), ""), (_("State"), ""), (_("Due"), "num"),
                                     (_("Tries"), "num"), (_("Note"), ""), ("", "")):
                            _th(h, c)
                    for r in open_rows[:60]:
                        when = clock.parse(r["run_after"])
                        state = (_("running") if r["status"] == "running"
                                 else _("due") if when <= now else _("waiting"))
                        if r["needs_llm"]:
                            state += " · " + _("model")
                        with ui.element("tr"):
                            _td_kind(_, r["kind"])
                            _td(r["user"] or "—")
                            _td(state)
                            _td(_ago(_, when, now), "num")
                            _td(str(r["attempts"] or 0), "num")
                            _td((r["last_error"] or "")[:160], "err")
                            with ui.element("td"):
                                if r["status"] == "queued" and when > now:
                                    ui.button(_("Due now"), on_click=lambda _e, i=r["id"]: _act(jobs.due_now, i)).props(
                                        "flat dense size=sm no-caps")
            if len(open_rows) > 60:
                ui.label(_("… and {n} more.").format(n=len(open_rows) - 60)).classes("text-xs").style(
                    "color:var(--c-text-muted)")
        else:
            ui.label(_("Nothing in the queue.")).classes("text-xs").style("color:var(--c-text-muted)")

        # ── Failed ───────────────────────────────────────────────────────────
        if failed:
            ui.label(_("Failed (last 7 days)")).classes("text-sm font-semibold mt-3").style("color:var(--c-text)")
            with ui.element("div").classes("wk-wrap w-full"):
                with ui.element("table").classes("wk-table"):
                    with ui.element("tr"):
                        for h, c in ((_("Job"), ""), (_("User"), ""), (_("When"), "num"), (_("Tries"), "num"),
                                     (_("Error"), ""), ("", "")):
                            _th(h, c)
                    for r in failed[:40]:
                        with ui.element("tr"):
                            _td_kind(_, r["kind"])
                            _td(r["user"] or "—")
                            _td(_ago(_, clock.parse(r["finished_at"]), now) if r["finished_at"] else "—", "num")
                            _td(str(r["attempts"] or 0), "num")
                            _td((r["last_error"] or "")[:300], "err")
                            with ui.element("td"):
                                ui.button(_("Retry"), on_click=lambda _e, i=r["id"]: _act(jobs.retry, i)).props(
                                    "flat dense size=sm no-caps")

    def _act(fn, job_id: int) -> None:
        ui.notify(_("Done — the worker picks it up within a minute.") if fn(job_id)
                  else _("This job has changed meanwhile."), type="positive")
        body.refresh()

    def _marks_now() -> None:
        queued = jobs.enqueue(topics.MARK_BACKFILL, dedupe_key=topics.MARK_BACKFILL)
        ui.notify(_("Queued — the worker checks every dossier within a minute.") if queued
                  else _("Already queued."), type="positive")
        body.refresh()

    with ui.row().classes("items-center gap-2 mt-1"):
        ui.button(_("Refresh"), icon="refresh", on_click=body.refresh).props("flat dense no-caps")
        ui.button(_("Check dossiers for settled findings now"), icon="task_alt", on_click=_marks_now).props(
            "flat dense no-caps").tooltip(_("Queues the check the worker runs at every start: each finding "
                                           "marked done or dismissed whose dossier does not say so yet "
                                           "gets its note. No model."))
    body()
    ui.timer(15.0, body.refresh)


def _th(text: str, cls: str = "") -> None:
    with ui.element("th").classes(cls):
        ui.label(text)


def _td(text: str, cls: str = "") -> None:
    with ui.element("td").classes(cls):
        ui.label(text)


def _td_kind(_, kind: str) -> None:
    with ui.element("td").classes("wk-kind"):
        ui.label(_kind(_, kind))
        ui.label(kind).classes("wk-id")
