"""How long ingesting takes, learned from earlier runs — for the ingest dialog's
estimate (docs/hybrid-ingestion-plan.md, "Time estimate").

Every ingested document appends one line to `data/ingest_stats.jsonl`: pages,
pages per route, profile, mode, model, seconds. The estimate for a selection is
its pages × the median seconds per page of the profile's last documents (else
of its mode's, else the measured defaults), so a slow model or a vision-heavy
archive shows in the number after a few documents. No document content.
"""

from __future__ import annotations

import json
import statistics
import threading
import time
from pathlib import Path

FILENAME = "ingest_stats.jsonl"
#: Lines kept (the file is cut back to this when it grows past twice as many).
KEEP = 2000
#: Documents of history before the estimate counts as learned.
MIN_SAMPLES = 10
#: Seconds per page measured on the test bench (2026-12-18, Qwen3.8 27B):
#: hybrid incl. number check and document reading, the vision pass with thinking on.
DEFAULT_SPP = {"hybrid": 5.0, "vision": 12.0}
#: Pages of a document whose count Paperless does not know.
DEFAULT_PAGES = 3

_LOCK = threading.Lock()


def default_path() -> Path:
    from config.settings import settings

    return Path(settings.app_path) / "data" / FILENAME


def record(doc_id: int, pages: int, seconds: float, *, profile_id: str, mode: str,
           model: str = "", routes: dict | None = None, ok: bool = True,
           path: Path | None = None) -> None:
    """Append one ingested document. Never raises."""
    path = path or default_path()
    line = json.dumps({"ts": int(time.time()), "doc": doc_id, "pages": pages,
                       "seconds": round(seconds, 1), "profile": profile_id, "mode": mode,
                       "model": model, "routes": routes or {}, "ok": ok})
    try:
        with _LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            _trim(path)
    except OSError:
        pass


def _trim(path: Path) -> None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    if len(lines) > 2 * KEEP:
        path.write_text("\n".join(lines[-KEEP:]) + "\n", encoding="utf-8")


def _load(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for ln in lines[-KEEP:]:
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("ok") and (d.get("pages") or 0) > 0 and d.get("seconds"):
            out.append(d)
    return out


def history(path: Path | None = None) -> list[dict]:
    """Every recorded document reading, newest first (failed ones too) — the
    reading dialog's "History" tab. Rows carry document ids only: the caller
    keeps those its user can see."""
    try:
        lines = (path or default_path()).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for ln in lines[-KEEP:]:
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict) and isinstance(d.get("doc"), int):
            out.append(d)
    out.reverse()
    return out


def seconds_per_page(profile_id: str, mode: str, rows: list[dict] | None = None,
                     path: Path | None = None) -> tuple[float, bool]:
    """(median seconds per page, learned) for a profile: its own last documents,
    else its mode's, else `DEFAULT_SPP`."""
    rows = rows if rows is not None else _load(path or default_path())
    for pick in (lambda d: d.get("profile") == profile_id, lambda d: d.get("mode") == mode):
        vals = [d["seconds"] / d["pages"] for d in rows if pick(d)][-200:]
        if len(vals) >= MIN_SAMPLES:
            return statistics.median(vals), True
    return DEFAULT_SPP.get(mode, DEFAULT_SPP["vision"]), False


def estimate(items: list[tuple[int | None, str, str]], path: Path | None = None) -> tuple[float, bool]:
    """(seconds, learned) for documents given as (pages or None, profile id,
    mode). Learned = every profile involved has enough history."""
    rows = _load(path or default_path())
    known = [p for p, _, _ in items if p]
    fallback_pages = statistics.median(known) if known else DEFAULT_PAGES
    total, learned = 0.0, True
    cache: dict[tuple[str, str], tuple[float, bool]] = {}
    for pages, pid, mode in items:
        key = (pid, mode)
        if key not in cache:
            cache[key] = seconds_per_page(pid, mode, rows)
        spp, ok = cache[key]
        learned = learned and ok
        total += spp * (pages or fallback_pages)
    return total, learned


def format_duration(seconds: float, _) -> str:
    """"about 3 min", "about 2 h 10 min" — translated by the caller's `_`."""
    m = max(1, round(seconds / 60))
    if m < 60:
        return _("{m} min").format(m=m)
    h, m = divmod(m, 60)
    return _("{h} h {m} min").format(h=h, m=m) if m else _("{h} h").format(h=h)
