"""Logs that survive a deploy.

The containers are recreated on every deploy, and `docker logs` goes with
them: a problem seen before the last deploy left no trace. Each process keeps
a copy of everything it writes to stdout and stderr — print lines, log
records, tracebacks — in `data/logs/<name>.log`, rotated by size, so the
folder never holds more than about `MAX_BYTES * (BACKUPS + 1)` per process.

The files are on the same disk as everything else the app keeps (documents'
sidecars, chats), owner-only like the rest of `data/` (umask 077).
"""

from __future__ import annotations

import io
import logging
import os
import sys
import threading
from pathlib import Path

MAX_BYTES = 10 * 1024 * 1024
BACKUPS = 5


class _RotatingFile:
    """An append-only text file that rotates at `MAX_BYTES` (name.log.1 …)."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.f = open(path, "a", encoding="utf-8", errors="replace")

    def write(self, s: str) -> None:
        with self.lock:
            try:
                self.f.write(s)
                self.f.flush()
                if self.f.tell() >= MAX_BYTES:
                    self._rotate()
            except Exception:  # noqa: BLE001 — logging must never fail the app
                pass

    def _rotate(self) -> None:
        self.f.close()
        for i in range(BACKUPS - 1, 0, -1):
            src = self.path.with_name(f"{self.path.name}.{i}")
            if src.exists():
                os.replace(src, self.path.with_name(f"{self.path.name}.{i + 1}"))
        os.replace(self.path, self.path.with_name(f"{self.path.name}.1"))
        self.f = open(self.path, "a", encoding="utf-8", errors="replace")


class _Tee(io.TextIOBase):
    """A stream that writes to the original stream and to the log file."""

    def __init__(self, stream, file: _RotatingFile):
        self.stream, self.file = stream, file

    def write(self, s: str) -> int:
        n = self.stream.write(s)
        self.file.write(s)
        return n if n is not None else len(s)

    def flush(self) -> None:
        self.stream.flush()

    def isatty(self) -> bool:
        return self.stream.isatty()

    def fileno(self) -> int:
        return self.stream.fileno()

    @property
    def encoding(self):  # noqa: D401
        return getattr(self.stream, "encoding", "utf-8")


def install(name: str, data_dir: Path) -> None:
    """Copy stdout and stderr to `data_dir/logs/<name>.log`, and send log
    records of level INFO and above to stdout with a time stamp. Never fails:
    without a writable folder the process just logs as before."""
    try:
        folder = Path(data_dir) / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        file = _RotatingFile(folder / f"{name}.log")
    except OSError:
        file = None
    if file is not None and not isinstance(sys.stdout, _Tee):
        sys.stdout = _Tee(sys.stdout, file)
        sys.stderr = _Tee(sys.stderr, file)
    root = logging.getLogger()
    if not root.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)
        root.setLevel(logging.INFO)
    # httpx logs every request URL at INFO, and a URL can carry a secret.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
