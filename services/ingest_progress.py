"""Where a document's reading stands, for the run view (app_ui/ingest_run_view.py).

The reading run (`pipelines.ingest_job`) sets a reporter for the task that
reads or embeds one document; the steps report into it — Docling's pages, the
model's pages, parts and pictures, the embedded chunks. A context variable, so
no signature changes, and a step outside a run (the document dialog's
re-ingest, a sync) reports into nothing.
"""

from __future__ import annotations

import contextvars
from typing import Callable

_REPORTER: contextvars.ContextVar[Callable | None] = contextvars.ContextVar("ingest_progress", default=None)


def bind(fn: Callable[[dict], None] | None) -> contextvars.Token:
    """Report into `fn(step)` in this task from now on."""
    return _REPORTER.set(fn)


def report(kind: str, step: str, done: int = 0, total: int = 0, **info) -> None:
    """kind: "docling" | "llm" | "embed" (the lane); `step` a key the run view
    names in the user's language (`ingest_run_view.STEP_NAMES`); `done` of
    `total` (0 = no count); `info` the step's details (pages, page). Never raises."""
    fn = _REPORTER.get()
    if fn is None:
        return
    try:
        fn({"kind": kind, "step": step, "done": int(done), "total": int(total), **info})
    except Exception:  # noqa: BLE001
        pass
