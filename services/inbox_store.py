"""What the inbox keeps between visits (docs/inbox-triage-plan.md), in
`data/inbox_triage/`:

- ``text/<doc id>.json`` — the first pages as Docling read them. Document
  content, the same for every user: read only after the user's access check.
- ``<user>.json`` — ``docs``: the analysis per document (one user's, since it
  rests on what that user can see); ``rejected``: ``{doc id: {field: [keys]}}``,
  what the user turned down, not proposed again.

Both carry the document's ``modified``; another one makes them outdated.
Every function reads, changes and writes without an await in between: on the
app's one event loop that needs no lock.

Reads are served from an mtime-keyed cache of the parsed file. The public
functions hand out copies, so callers may mutate what they get.
"""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path


def _dir() -> Path:
    from config.settings import settings

    return Path(settings.app_path) / "data" / "inbox_triage"


def _user_path(user: str) -> Path:
    return _dir() / f"{re.sub(r'[^\w.@-]', '_', user or '_')}.json"


def _text_path(doc_id: int) -> Path:
    return _dir() / "text" / f"{int(doc_id)}.json"


_cache: dict[Path, tuple[int, dict]] = {}


def _read(path: Path) -> dict:
    """The parsed file, cached by mtime. Never mutate what this returns."""
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        mtime = -1
    hit = _cache.get(path)
    if hit is not None and hit[0] == mtime:
        return hit[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    _cache[path] = (mtime, data)
    return data


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    _cache.pop(path, None)   # next read re-parses from disk


# ── the text ──────────────────────────────────────────────────────────────────


def load_text(doc_id: int, modified: str) -> dict | None:
    data = _read(_text_path(doc_id))
    if not data or data.get("modified") != modified:
        return None
    return copy.deepcopy(data)


def save_text(doc_id: int, data: dict) -> None:
    _write(_text_path(doc_id), data)


# ── a user's analyses ─────────────────────────────────────────────────────────


def load(user: str) -> dict:
    data = copy.deepcopy(_read(_user_path(user)))
    data.setdefault("docs", {})
    data.setdefault("rejected", {})
    return data


def record(user: str, doc_id: int, modified: str) -> dict | None:
    """One document's analysis, as a copy."""
    data = _read(_user_path(user))
    rec = (data.get("docs") or {}).get(str(doc_id))
    if not rec or rec.get("modified") != modified:
        return None
    return copy.deepcopy(rec)


def save_record(user: str, doc_id: int, rec: dict) -> None:
    data = load(user)
    data["docs"][str(doc_id)] = rec
    _write(_user_path(user), data)


def rejected(user: str, doc_id: int) -> dict[str, set[str]]:
    data = _read(_user_path(user))
    return {k: set(v) for k, v in (data.get("rejected", {}).get(str(doc_id)) or {}).items()}


def reject(user: str, doc_id: int, field: str, key: str) -> None:
    data = load(user)
    keys = data["rejected"].setdefault(str(doc_id), {}).setdefault(field, [])
    if key not in keys:
        keys.append(key)
        _write(_user_path(user), data)


def forget_text(doc_id: int) -> None:
    path = _text_path(doc_id)
    path.unlink(missing_ok=True)
    _cache.pop(path, None)


def forget(user: str, doc_id: int) -> None:
    """The document left the inbox: its text and this user's records go."""
    forget_text(doc_id)
    data = load(user)
    a = data["docs"].pop(str(doc_id), None)
    b = data["rejected"].pop(str(doc_id), None)
    if a is not None or b is not None:
        _write(_user_path(user), data)


def keep_only(user: str, doc_ids: set[int]) -> None:
    """Forget every document no longer in the user's inbox."""
    data = load(user)
    for key in (set(data["docs"]) | set(data["rejected"])) - {str(i) for i in doc_ids}:
        forget(user, int(key))
