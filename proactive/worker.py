"""`paperlessbrain-worker` — the proactive system's one background process.

Owns all background work: the tick loop (schedules → jobs), the job runner,
and the Paperless new-document poller.

- Switched off → one log line, then it waits for an admin to switch the
  proactive system on, touching nothing (no DB); without an admin it exits 0.
  Switched off while it runs → the running job finishes, then the same.
- SIGTERM / SIGINT → the running job finishes, then the worker exits 0. A
  second signal stops it immediately.
- Never imports `services.clients` (embedding model + Chroma); `main()` refuses
  to run if anything pulled it in.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
import time
from pathlib import Path
from typing import Awaitable

log = logging.getLogger("proactive.worker")

TICK_SECONDS = 60
#: How often a worker that is switched off looks at the switch.
WAIT_SECONDS = 10
#: `_amain`'s result when an admin switched the proactive system off.
SWITCHED_OFF = -1
HEARTBEAT_SCHEDULE = "heartbeat"


def heartbeat_path() -> Path:
    from config.settings import settings

    return Path(settings.app_path) / "data" / "proactive_worker.heartbeat"


class Worker:
    """Tick loop + sequential job runner. One job at a time: the limiting
    resource is the one inference host, and nothing else here is heavy."""

    def __init__(self, *, tick_seconds: float = TICK_SECONDS, gate=None) -> None:
        from config.proactive import proactive_settings

        self.cfg = proactive_settings()
        self.tick_seconds = tick_seconds
        self.stopping = asyncio.Event()
        #: `proactive.gate.InferenceGate` or None (= no local LLM jobs run).
        self.gate = gate
        self._background: list[asyncio.Task] = []
        self.current_job_id: int | None = None
        #: Grouping key of the model the last LLM job ran on.
        self.current_model = ""
        self.model_swaps = 0
        self._yielding = False
        self._paused = False
        self._may_wake = True  # set per job: may its requests wake a sleeping host
        #: The admin switched the proactive system off while this worker ran.
        self.switched_off = False

    # ── lifecycle ────────────────────────────────────────────────────────────

    def request_stop(self) -> None:
        if not self.stopping.is_set():
            log.info("stop requested — finishing the running job, then exiting")
        self.stopping.set()

    def add_background(self, coro: Awaitable[None], name: str) -> None:
        """Long-running companions (pollers). Cancelled when the loop exits."""
        self._background.append(asyncio.create_task(coro, name=name))

    async def startup(self) -> None:
        from proactive import jobs, scheduler

        n = jobs.requeue_running()
        if n:
            log.info("re-queued %d job(s) left running by the previous process", n)
        scheduler.ensure(HEARTBEAT_SCHEDULE, f"every:{int(self.tick_seconds) or 60}", run_now=True)

    async def run(self) -> None:
        from proactive.db import ProactiveDisabled

        await self.startup()
        log.info("worker started (tick %ss)", self.tick_seconds)
        try:
            while not self.stopping.is_set():
                self._beat()
                try:
                    if self._follow_settings():
                        await self.tick_once()
                except ProactiveDisabled:  # switched off while a job ran: re-queued when it is on again
                    self._follow_settings()
                if self.stopping.is_set():
                    break
                try:
                    await asyncio.wait_for(self.stopping.wait(), timeout=self.tick_seconds)
                except asyncio.TimeoutError:
                    pass
        finally:
            for t in self._background:
                t.cancel()
            await asyncio.gather(*self._background, return_exceptions=True)
            log.info("worker stopped")

    # ── one tick ─────────────────────────────────────────────────────────────

    def _follow_settings(self) -> bool:
        """Take over what an admin changed. False = switched off, the loop ends."""
        from config.proactive import proactive_settings
        from proactive import tasks

        cfg = proactive_settings()
        if not cfg.proactive_enabled:
            log.info("the proactive system was switched off")
            self.switched_off = True
            self.stopping.set()
            return False
        if cfg is not self.cfg:
            self.cfg = cfg
            tasks.ensure_daily(cfg)
        return True

    async def tick_once(self) -> int:
        """Fire due schedules, then run due jobs until none is left or a stop
        was requested. Returns the number of jobs run."""
        from config.proactive import is_enabled
        from proactive import jobs, scheduler, windows
        from services import model_host

        scheduler.tick()
        ran = 0
        while not self.stopping.is_set() and is_enabled():
            in_window = windows.current() is not None
            if not in_window:
                self._drop_stale_backlog()
            # Backlog jobs are invisible outside a window: not claimed, and —
            # above all — never a reason to wake the host.
            outside = frozenset() if in_window else windows.WINDOWED_KINDS
            self._may_wake = in_window
            # A user paused background work: no model job, local or cloud,
            # until the pause ends. Jobs stay queued; reminders still run.
            paused = self._pause_holds()
            job = jobs.claim_next(
                llm_ok=False if paused else await self._local_ok(in_window, outside),
                cloud_ok=not paused,  # resolution never yields a cloud model unless allowed
                prefer_model=self.current_model,
                exclude_kinds=outside,
            )
            if job is None:
                break
            if job.needs_llm and job.model_key and job.model_key != self.current_model:
                self._note_swap(job.model_key)
            self.current_job_id = job.id
            try:
                # Outside a window, nothing the user just asked for: a proxy in
                # front of a sleeping host must not wake it for these requests.
                with model_host.no_wake(not self._may_wake):
                    await jobs.run_one(
                        job,
                        max_attempts=self.cfg.proactive_job_max_attempts,
                        base_seconds=self.cfg.proactive_job_backoff_seconds,
                    )
            finally:
                self.current_job_id = None
            ran += 1
        return ran

    def _drop_stale_backlog(self) -> None:
        """Backlog documents queued for a window that has closed: dropped
        without running (cursor not advanced — next window starts there)."""
        from proactive import jobs, windows

        for job in jobs.drop_queued({"sweep_doc"}, "its sweep window has ended"):
            start = job.payload.get("window_start")
            if start:
                windows.close(start, "window_end")
            log.info("%s: doc %s dropped — its window has ended", job.user, job.payload.get("doc_id"))

    def _pause_holds(self) -> bool:
        from services import gpu_yield

        p = gpu_yield.paused()
        if p and not self._paused:
            log.info("background work paused until %s (by %s) — LLM jobs wait", p[0], p[1] or "?")
        elif self._paused and not p:
            log.info("background pause over")
        self._paused = bool(p)
        return self._paused

    async def _local_ok(self, in_window: bool = True, outside=frozenset()) -> bool:
        """Ask the gate only when a local LLM job is actually due — the gate may
        wake the host, which must never happen for nothing.

        Waking is for the sweep windows. Outside them the host is only used if
        it is already on — except for what the user asked for minutes ago
        ("Analyse now", a deep dive after "Interesting")."""
        from proactive import clock, jobs, windows

        if self.gate is None:
            return False
        if not jobs.pending_count(needs_llm=True, lane="local", due_only=True, exclude_kinds=outside):
            return False
        from services import gpu_yield

        if gpu_yield.app_busy():
            # A user is chatting: their answer comes first. Jobs stay queued.
            if not self._yielding:
                log.info("the app is using the model — LLM jobs wait")
            self._yielding = True
            return False
        self._yielding = False
        may_wake = in_window or bool(jobs.pending_count(
            needs_llm=True, lane="local", due_only=True, kinds=windows.USER_REQUESTED_KINDS,
            created_since=clock.iso(clock.utcnow() - windows.USER_WAKE_FRESH),
        ))
        self._may_wake = may_wake
        return await self.gate.local_ready(may_wake=may_wake)

    def _note_swap(self, key: str) -> None:
        from proactive import windows

        if self.current_model:
            self.model_swaps += 1
        log.info("model %s → %s", self.current_model or "(none)", key)
        self.current_model = key
        win = windows.current()
        if win is not None:
            windows.note_model(
                win.start_iso, key, woke_host=bool(self.gate and self.gate.woke_host)
            )

    def _beat(self) -> None:
        """mtime = liveness, for the container health check."""
        try:
            p = heartbeat_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.touch()
        except OSError:
            pass


# ── entrypoint ──────────────────────────────────────────────────────────────


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )
    # httpx logs every request URL at INFO — one line per poll and per push,
    # and a URL can carry a secret (a push endpoint is a bearer address).
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def _install_signals(loop: asyncio.AbstractEventLoop, worker: Worker, main_task: asyncio.Task) -> None:
    def _on_signal(sig: signal.Signals) -> None:
        if worker.stopping.is_set():
            log.warning("second %s — stopping now", sig.name)
            main_task.cancel()
        else:
            worker.request_stop()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _on_signal, sig)
        except (NotImplementedError, RuntimeError):  # pragma: no cover — non-POSIX
            pass


async def _amain() -> int:
    import proactive.tasks  # noqa: F401 — registers every job handler

    if "services.clients" in sys.modules:
        log.critical(
            "services.clients was imported into the worker — it loads the embedding "
            "model and opens Chroma, which must stay in the app process"
        )
        return 3

    from config.proactive import proactive_settings
    from proactive import llm
    from services import gpu_yield

    gpu_yield.set_role("worker")
    from config.deprecations import warn_removed_settings_once

    warn_removed_settings_once()
    from proactive.gate import InferenceGate, OperatorModelMissing, probe

    from werkbank.settings_store import get_model_host

    cfg = proactive_settings()
    host = get_model_host()
    if (cfg.proactive_model_fixed or cfg.proactive_model_default) and not host:
        log.critical(
            "PROACTIVE_MODEL_FIXED / PROACTIVE_MODEL_DEFAULT name models on the local model "
            "host, and there is none: set OLLAMA_SERVER"
        )
        return 2
    gate = InferenceGate.from_settings()
    llm.gate = gate
    if host and await probe(host):
        try:
            await gate.verify()
        except OperatorModelMissing as exc:
            log.critical("refusing to start: %s", exc)
            return 2

    worker = Worker(gate=gate)
    proactive.tasks.attach(worker)
    main_task = asyncio.current_task()
    assert main_task is not None
    _install_signals(asyncio.get_running_loop(), worker, main_task)
    try:
        await worker.run()
    except asyncio.CancelledError:
        return 1
    except OperatorModelMissing as exc:
        # Found on the first wake instead of at start (the host was asleep).
        log.critical("stopping: %s", exc)
        return 2
    return SWITCHED_OFF if worker.switched_off else 0


def _wait_until_enabled() -> bool:
    """Nothing to do while the proactive system is off: look at the switch now
    and then. False = nobody could switch it on (no admin), so exit."""
    from config.proactive import is_enabled
    from config.settings import settings

    if is_enabled():
        return True
    if not (settings.admin_users or "").strip():
        log.info("PROACTIVE_ENABLED=false — the proactive worker has nothing to do, exiting")
        return False
    log.info("the proactive system is off — waiting until an admin switches it on")
    while not is_enabled():
        try:
            heartbeat_path().touch()  # the container is healthy, it just waits
        except OSError:
            pass
        time.sleep(WAIT_SECONDS)
    return True


def main() -> int:
    from config.logfile import install
    from config.settings import settings as _settings

    install("worker", Path(_settings.app_path) / "data")  # survives a deploy
    _setup_logging()
    try:
        from config.proactive import proactive_settings

        proactive_settings()
    except Exception as exc:  # pydantic ValidationError: say which key, then stop
        log.critical("invalid proactive configuration: %s", exc)
        return 2
    while _wait_until_enabled():
        try:
            code = asyncio.run(_amain())
        except SystemExit as exc:
            return int(exc.code or 0)
        if code != SWITCHED_OFF:
            return code
    return 0


if __name__ == "__main__":
    sys.exit(main())
