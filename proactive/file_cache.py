"""Parsed findings and dossiers, kept while their file is unchanged.

The findings page lists every finding and dossier several times per click
(navigator, viewer, dock, each on its own), and the vault is a network mount:
re-reading and re-parsing every file made each click take seconds. A file is
read again only when its identity changed — inode, size, mtime or ctime. Every
vault write replaces the file (temp + rename: a new inode), and an editor that
writes in place changes mtime and ctime, so a cached parse is never stale.

Callers get a copy: a page may change the object it was handed.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Callable, TypeVar

T = TypeVar("T")

_MAX = 20_000
_cache: dict[tuple[str, str], tuple[tuple[int, int, int, int], object]] = {}


def parsed(path: Path, parse: Callable[[str], T], tag: str = "") -> T:
    """`parse(path.read_text())`, cached by the file's identity. Raises OSError
    as reading the file would."""
    st = os.stat(path)
    ident = (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    key = (str(path), tag)
    hit = _cache.get(key)
    if hit is not None and hit[0] == ident:
        return copy.deepcopy(hit[1])  # type: ignore[return-value]
    value = parse(path.read_text(encoding="utf-8"))
    if len(_cache) >= _MAX:
        _cache.clear()
    _cache[key] = (ident, copy.deepcopy(value))
    return value


def clear() -> None:
    _cache.clear()
