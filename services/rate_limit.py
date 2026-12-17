"""In-memory sliding-window limits for the sign-in paths.

Process-local on purpose: the sign-in runs in the app process only, a restart
forgetting the counts costs nothing, and a file or table for them would be one
more thing to clean up. Keys are free text ("code:user:alice", "token:ip:…").
"""

from __future__ import annotations

import threading
import time
from collections import deque

_hits: dict[str, deque[float]] = {}
_lock = threading.Lock()


def allow(key: str, limit: int, window_s: float) -> bool:
    """Count one attempt under `key`; False once `limit` attempts fell within
    the last `window_s` seconds (the refused attempt is not counted)."""
    now = time.monotonic()
    with _lock:
        q = _hits.setdefault(key, deque())
        while q and now - q[0] >= window_s:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        if len(_hits) > 10_000:  # a flood of distinct keys: drop the idle ones
            for k in [k for k, v in _hits.items() if not v or now - v[-1] >= 3600]:
                _hits.pop(k, None)
        return True


def reset(prefix: str = "") -> None:
    """Forget counts (all, or the keys starting with `prefix`) — tests."""
    with _lock:
        for k in [k for k in _hits if k.startswith(prefix)]:
            _hits.pop(k, None)
