"""Speech to text on this server's CPU (faster-whisper), when the admin picks
"On this server" for voice memos.

The model is downloaded when it is picked (`install`), loaded at the first
recording and dropped from memory after `IDLE_S` without one. One recording at
a time: a transcription takes every core it is given.
"""

from __future__ import annotations

import gc
import io
import logging
import os
import threading
import time

from services import local_install

log = logging.getLogger(__name__)

#: id → (Hugging Face repository, download in GB). Multilingual only.
MODELS: dict[str, tuple[str, float]] = {
    "large-v3-turbo": ("mobiuslabsgmbh/faster-whisper-large-v3-turbo", 1.6),
    "small": ("Systran/faster-whisper-small", 0.5),
    "base": ("Systran/faster-whisper-base", 0.15),
}
DEFAULT_MODEL = "large-v3-turbo"
IDLE_S = 600
#: A recording that takes longer than this is given up.
MAX_WORK_S = 600

_lock = threading.Lock()
_model: tuple[str, object] | None = None
_timer: threading.Timer | None = None


class NotReady(RuntimeError):
    """The model is not on this server yet."""


def _name(model: str) -> str:
    return model if model in MODELS else DEFAULT_MODEL


def _path(model: str):
    return local_install.snapshot(MODELS[_name(model)][0], "model.bin", "config.json", "tokenizer.json")


def installed(model: str) -> bool:
    return _path(model) is not None


def install(model: str) -> None:
    """Download `model` in the background, unless it is here."""
    name = _name(model)
    if installed(name):
        return

    def _download() -> None:
        from faster_whisper import download_model

        download_model(MODELS[name][0])
        if not installed(name):
            raise RuntimeError("the download is incomplete")

    local_install.start(f"whisper:{name}", _download)


def status(model: str) -> dict:
    """{"state": "ready" | "running" | "failed" | "missing", "error", "gb", "total_gb"}"""
    name = _name(model)
    repo, total = MODELS[name]
    if installed(name):
        return {"state": "ready", "error": "", "gb": total, "total_gb": total}
    job = local_install.status(f"whisper:{name}")
    state = job["state"] if job["state"] in ("running", "failed") else "missing"
    return {"state": state, "error": job["error"], "total_gb": total,
            "gb": min(total, local_install.downloaded_bytes(repo) / 1e9)}


def _load(name: str):
    global _model
    if _model and _model[0] == name:
        return _model[1]
    path = _path(name)
    if path is None:
        install(name)
        raise NotReady(name)
    from faster_whisper import WhisperModel

    _model = None
    t = time.perf_counter()
    loaded = WhisperModel(str(path), device="cpu", compute_type="int8",
                          cpu_threads=max(1, min(8, os.cpu_count() or 4)))
    log.info("[whisper] loaded %s in %.1f s", name, time.perf_counter() - t)
    _model = (name, loaded)
    return loaded


def unload() -> None:
    global _model
    with _lock:
        _model = None
        gc.collect()


def _unload_later() -> None:
    global _timer
    if _timer:
        _timer.cancel()
    _timer = threading.Timer(IDLE_S, unload)
    _timer.daemon = True
    _timer.start()


def transcribe(audio: bytes, model: str, language: str = "") -> str:
    """Blocking; call it in a thread. `language` "" = detect. Raises `NotReady`
    (and starts the download) without the model, TimeoutError when it takes
    too long, ValueError when the audio cannot be read."""
    with _lock:
        engine = _load(_name(model))
        try:
            started = time.monotonic()
            try:
                # Beam 1: about twice as fast, no noticeable loss on dictation.
                segments, _info = engine.transcribe(io.BytesIO(audio), language=language or None,
                                                    beam_size=1, vad_filter=True)
            except (OSError, IndexError) as exc:  # PyAV: no audio in it
                raise ValueError(f"unreadable audio: {exc}") from exc
            out = []
            for seg in segments:
                out.append(seg.text)
                if time.monotonic() - started > MAX_WORK_S:
                    raise TimeoutError
            return "".join(out).strip()
        finally:
            _unload_later()
