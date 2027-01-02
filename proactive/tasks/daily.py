"""Deadline reminders — from the ledger only, no LLM: `deadline_tick` every 5
minutes, at each user's own reminder time (Settings, else
`PROACTIVE_DAILY_RUN_TIME`) and at the day and time of a reminder they set.
The daily run (`PROACTIVE_DAILY_RUN_TIME`) does the same, plus the
quiet-period digest and the dossier revisits."""

from __future__ import annotations

import logging

from proactive import deadlines, prefs, users
from proactive.jobs import Job, handler

log = logging.getLogger("proactive.daily")

DAILY_RUN = "daily_run"

#: Phase 7 adds the digest check here.
_extra: list = []


def also(fn):
    _extra.append(fn)
    return fn


DEADLINE_TICK = "deadline_tick"
DEADLINE_TICK_SECONDS = 300


async def _remind(user: str) -> None:
    """The user's due reminders: the offsets from their reminder time on,
    their own timed reminders from the minute they set. Idempotent — what was
    sent is in the finding (`reminders_sent`, `remind_on` cleared)."""
    from config.proactive import proactive_settings

    from proactive import clock

    offsets = prefs.get(user).deadline_offsets or proactive_settings().deadline_offsets
    offsets_due = clock.local_now().time().replace(tzinfo=None) >= deadlines.reminder_time(user)
    n = await deadlines.remind(user, offsets, offsets_due=offsets_due)
    if n:
        log.info("%s: %d deadline reminder(s)", user, n)


@handler(DEADLINE_TICK)
async def deadline_tick(job: Job) -> None:
    """Every 5 minutes: reminders at each user's own reminder time, and the
    reminders they set for a day and time (no LLM — reads the ledger)."""
    for user, _tok in users.eligible():
        await _remind(user)


MEND_TITLES = "mend_deadline_titles"


@handler(MEND_TITLES)
async def mend_deadline_titles(job: Job) -> None:
    """At every worker start: titles an abbreviation once cut off. Once all
    are whole it changes nothing."""
    for user, _tok in users.eligible():
        try:
            n = await deadlines.mend_titles(user)
        except Exception:  # noqa: BLE001 — one user's broken folder must not stop the rest
            log.warning("%s: deadline titles not checked", user, exc_info=True)
            continue
        if n:
            log.info("%s: %d cut deadline title(s) made whole", user, n)


@handler(DAILY_RUN)
async def daily_run(job: Job) -> None:
    for user, _tok in users.eligible():
        await _remind(user)
        for fn in _extra:
            await fn(user)
