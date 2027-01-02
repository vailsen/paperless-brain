"""Downloads of models that run on this server, in the background.

The engines are part of the app; what a service needs on top is its model.
Picking "On this server" in the admin area starts the download here, so the
first use does not wait for it: `start(key, fn)` runs `fn` in a thread,
`status(key)` says how it went. One download per key at a time. Nothing is
kept over a restart: whether a model is there is read from the disk.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

_lock = threading.Lock()
_jobs: dict[str, dict] = {}


def start(key: str, fn: Callable[[], object]) -> None:
    """Run `fn` in the background unless it is running already."""
    with _lock:
        if _jobs.get(key, {}).get("state") == "running":
            return
        _jobs[key] = {"state": "running", "error": ""}

    def _run() -> None:
        log.info("[install] %s: started", key)
        try:
            fn()
            _jobs[key] = {"state": "done", "error": ""}
            log.info("[install] %s: ready", key)
        except Exception as exc:  # noqa: BLE001 — shown in the admin area
            _jobs[key] = {"state": "failed", "error": _short(exc)}
            log.warning("[install] %s failed", key, exc_info=True)

    threading.Thread(target=_run, name=f"install-{key}", daemon=True).start()


def _short(exc: Exception) -> str:
    if type(exc).__name__ in ("RepositoryNotFoundError", "GatedRepoError"):
        return "no public model of this name on Hugging Face"
    return f"{type(exc).__name__}: {(str(exc).strip().splitlines() or [''])[0]}"[:200].rstrip(": ")


def status(key: str) -> dict:
    """{"state": "" | "running" | "done" | "failed", "error"}"""
    return dict(_jobs.get(key) or {"state": "", "error": ""})


def _repo_dir(repo: str) -> Path:
    from huggingface_hub.constants import HF_HUB_CACHE

    return Path(HF_HUB_CACHE) / ("models--" + repo.replace("/", "--"))


def snapshot(repo: str, *files: str) -> Path | None:
    """The newest downloaded copy of a Hugging Face model that holds all of
    `files` (glob patterns), or None. A file shows up there once it is whole."""
    try:
        snaps = sorted((_repo_dir(repo) / "snapshots").iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return None
    return next((s for s in snaps if all(any(p.exists() for p in s.glob(f)) for f in files)), None)


def downloaded_bytes(repo: str) -> int:
    """What is on disk of a model so far, unfinished files included."""
    total = 0
    for p in (_repo_dir(repo) / "blobs").glob("*"):
        try:
            total += p.stat().st_blocks * 512  # not st_size: an unfinished file may be sparse
        except OSError:
            pass
    return total
