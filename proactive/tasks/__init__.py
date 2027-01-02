"""Every job handler of the worker, registered on import.

`attach(worker)` adds the schedules and long-running pollers. Each phase adds
its module here; nothing outside this package registers handlers.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from proactive.tasks import daily, documents, heartbeat, insights, ledger, notify, sweep, topics, vault_sync  # noqa: F401

documents.install()

if TYPE_CHECKING:
    from proactive.worker import Worker


def ensure_daily(cfg) -> None:
    """The daily run at the time set now; an unchanged time keeps its next run."""
    from proactive import scheduler

    scheduler.ensure(daily.DAILY_RUN, f"daily:{cfg.daily_run_time:%H:%M}")


def attach(worker: "Worker") -> None:
    """Schedules and background tasks for this worker."""
    from proactive import jobs, scheduler

    scheduler.ensure(sweep.SWEEP_ROUND, "every:60")
    scheduler.ensure(ledger.LEDGER_SCAN, "every:300", run_now=True)
    scheduler.ensure(documents.NEWDOC_POLL, f"every:{worker.cfg.proactive_newdoc_poll_seconds}", run_now=True)
    ensure_daily(worker.cfg)
    scheduler.ensure(daily.DEADLINE_TICK, f"every:{daily.DEADLINE_TICK_SECONDS}")
    scheduler.ensure(vault_sync.VAULT_SYNC_CHECK, f"every:{vault_sync.CHECK_SECONDS}")
    scheduler.ensure(topics.STALE_CHECK, f"every:{topics.STALE_CHECK_SECONDS}")
    jobs.enqueue(daily.MEND_TITLES, dedupe_key=daily.MEND_TITLES)
    # Findings settled before dossiers recorded it (no model; queues nothing
    # once every one is recorded).
    jobs.enqueue(topics.MARK_BACKFILL, dedupe_key=topics.MARK_BACKFILL)
