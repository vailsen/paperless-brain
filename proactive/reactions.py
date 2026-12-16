"""Reactions — from the finding page in the app (push and email only link there) —
and the system events that move a finding (surface, snooze wake-up).

One entry point, so the rules are the same whichever channel a reaction comes
from. The caller has already established that `user` owns the finding (the
linked chat / linked address / the signed-in user's own ledger); this module
only ever touches that user's files.

Effects of a reaction (architecture §4.3, §8):

- `interested` → status `interested`, count, enqueue `deep_dive`
- `later`      → status `snoozed` for `SNOOZE_DAYS`
- `dismiss`    → status `dismissed`, counted against the topic, not muted
- `never`      → status `dismissed`, count, topic muted
- `done`       → status `done`
- `wrong`      → status `dismissed` (deadline misread), logged for prompt tuning
- `restore`    → a dismissed or done finding is open again (`surfaced`), no
                 new push; a topic muted with "never" is unmuted

Done or dismissed — or open again after either — the finding's dossier is
brought up to date by the worker (`DOSSIER_MARK`, no model): a line under the
paragraph of its state the finding concerns (`dossiers.sync_marks`).

A reaction that does not apply to the current status (the same button pressed
twice, or the second of two channels) changes nothing and says so.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from proactive import clock, findings, interests
from proactive.states import REACTIONS, transition

log = logging.getLogger("proactive.reactions")

SNOOZE_DAYS = 7
#: The job that brings a dossier's mark for one finding up to date
#: (`proactive/tasks/topics.py`), and the statuses a dossier records.
DOSSIER_MARK = "dossier_mark"
MARKED = frozenset({"done", "dismissed"})


def owner_of(finding_id: str) -> str | None:
    f = findings.locate(finding_id)
    return f.user if f else None


def _message(lang: str, outcome: str) -> str:
    from i18n import translator_for

    _ = translator_for(lang)
    return {
        "interested": _("Noted — a closer look is being prepared."),
        "later": _("Snoozed for a week."),
        "relevant": _("Kept in view — a reminder will bring it back."),
        "dismiss": _("Dismissed."),
        "never": _("Understood — no more messages on this topic."),
        "done": _("Marked as done."),
        "wrong": _("Thanks — marked as wrongly detected."),
        "restore": _("Restored — open again."),
        "ignored": _("Already handled."),
        "missing": _("This item no longer exists."),
    }[outcome]


async def react(user: str, finding_id: str, action: str, *, channel: str) -> str:
    """Apply a reaction. Returns a short message in the user's language."""
    if action not in REACTIONS:
        raise ValueError(f"unknown reaction {action!r}")
    before: dict = {}

    def mutate(f: findings.Finding) -> dict | None:
        before["status"], before["f"] = f.status, f
        nxt = transition(f.status, action)
        if nxt is None:
            return None
        changes: dict = {"status": nxt}
        if nxt != f.status:
            changes["status_changed"] = clock.local_now().isoformat(timespec="minutes")
        if action == "relevant":
            changes["marked_relevant"] = True
        elif action in ("dismiss", "never", "wrong", "done"):
            changes["marked_relevant"] = False
            changes["pressing"] = False
            changes["remind_on"] = None
        if action == "later":
            changes["snoozed_until"] = (clock.local_now().date() + timedelta(days=SNOOZE_DAYS)).isoformat()
        if action == "interested":
            # A new "Interesting" is a new research. The previous run may be
            # deleted; reused, the deep dive polled a run that no longer
            # existed and never started one.
            changes["research_run"] = None
            changes["research_note"] = None
        if action == "restore":
            changes["snoozed_until"] = None
            if not f.surfaced_at:
                changes["surfaced_at"] = clock.local_now().isoformat(timespec="seconds")
        return changes

    f = await findings.update(user, finding_id, mutate)
    if f is None:
        return _message("en", "missing")
    if transition(before["status"], action) is None:
        log.info("%s: %s on finding %s (%s) via %s ignored", user, action, finding_id, before["status"], channel)
        return _message(f.lang, "ignored")
    log.info("%s: %s on finding %s via %s → %s", user, action, finding_id, channel, f.status)

    if f.topic:
        if action in ("interested", "relevant"):
            # "It matters to me" — the same signal for the topic's weight.
            await interests.record(user, f.topic, "interested")
        elif action == "never":
            await interests.record(user, f.topic, "never", "dismissed", mute=True)
        elif action in ("wrong", "dismiss"):
            await interests.record(user, f.topic, "dismissed")
        elif action == "restore" and interests.slugify(f.topic) in interests.load(user).muted:
            await interests.record(user, f.topic, unmute=True)
    if action == "interested":
        from proactive import jobs

        jobs.enqueue("deep_dive", user, {"finding_id": finding_id}, dedupe_key=f"deep_dive:{finding_id}")
    if f.topic and before["status"] != f.status and (
            f.status in MARKED or before["status"] in MARKED):
        # Its dossier says what the user did (or no longer does): a deadline
        # paid is no longer "still to pay" there. The worker writes it.
        from proactive import jobs

        jobs.enqueue(DOSSIER_MARK, user, {"finding_id": finding_id},
                     dedupe_key=f"{DOSSIER_MARK}:{user}:{finding_id}:{f.status}")
    if action == "wrong":
        # Prompt tuning material: which extraction was wrong, nothing else.
        log.warning(
            "deadline marked wrong: user=%s finding=%s docs=%s deadline=%s kind=%s",
            user, finding_id, f.doc_ids, f.deadline, f.deadline_kind,
        )
    return _message(f.lang, action)


async def set_pressing(user: str, finding_id: str, on: bool) -> findings.Finding | None:
    """The user marks a finding pressing (or takes their mark back). A flag,
    not a status: it survives reminders and status changes until closed."""
    return await findings.update(user, finding_id, lambda f: (
        {"pressing": bool(on)} if f.pressing != bool(on) else None))


async def set_reminder(user: str, finding_id: str, days: int | None = None, *,
                       at: str | None = None) -> findings.Finding | None:
    """Remind the user of a deadline again — at ``at`` ("YYYY-MM-DDTHH:MM",
    local), or in ``days`` days (a bare date: that day's reminder time).
    Neither takes the reminder back. Only for an open deadline, in the future
    and never after its date: returns None when the finding is gone or the
    request does not fit."""
    from datetime import datetime

    from proactive.states import DISPLAY

    open_ = DISPLAY["open"] | DISPLAY["relevant"]
    now = clock.local_now()
    today = now.date()
    when: str | None = None
    if at:
        try:
            dt = datetime.strptime(at.strip()[:16], "%Y-%m-%dT%H:%M")
        except ValueError:
            return None
        if dt <= now.replace(tzinfo=None):
            return None
        when = dt.strftime("%Y-%m-%dT%H:%M")

    def mutate(f: findings.Finding) -> dict | None:
        if days is None and when is None:
            return {"remind_on": None} if f.remind_on else None
        dd = f.deadline_date
        if f.kind != "deadline" or f.status not in open_ or dd is None:
            return None
        if when is not None:
            return {"remind_on": when} if when[:10] <= dd.isoformat() else None
        if not 1 <= int(days) <= (dd - today).days:
            return None
        return {"remind_on": (today + timedelta(days=int(days))).isoformat()}

    out = await findings.update(user, finding_id, mutate)
    if out is None or ((days is not None or when is not None) and not out.remind_on):
        return None
    return out


async def surface(
    user: str, finding_id: str, *, event: str = "push", counts: bool = True, full_text: str = "", note: str = "",
    quiet: bool = True,
) -> bool:
    """Move a finding to `surfaced` and notify. False if the event does not
    apply (already surfaced, dismissed, …) — then nothing is sent."""
    from proactive import notify
    from proactive.notify import DEADLINE_ACTIONS, INSIGHT_ACTIONS

    moved: dict = {}

    def mutate(f: findings.Finding) -> dict | None:
        nxt = transition(f.status, event)
        moved["ok"] = nxt is not None
        if nxt is None:
            return None
        return {"status": nxt, "surfaced_at": clock.local_now().isoformat(timespec="seconds"), "snoozed_until": None}

    f = await findings.update(user, finding_id, mutate)
    if f is None or not moved.get("ok"):
        return False
    if f.topic:
        await interests.record(user, f.topic, "surfaced")
    n = notify.compose(
        user,
        f.lang,
        finding_id=f.finding_id,
        title=f.title,
        urgency=f.urgency,
        full_text=full_text or _summary(f.body),
        actions=DEADLINE_ACTIONS if f.kind == "deadline" else INSIGHT_ACTIONS,
        counts=counts,
        note=note,
    )
    notify.enqueue(n, quiet=quiet)
    return True


def _summary(body: str) -> str:
    """The first section's text — what "full text" shows in a message."""
    lines, started = [], False
    for line in body.splitlines():
        if line.startswith("## "):
            if started:
                break
            started = True
            continue
        if started:
            lines.append(line)
    return "\n".join(lines).strip()
