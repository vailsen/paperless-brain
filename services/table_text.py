# services/table_text.py

"""A page's tables belong in its text, whatever the model did with them.

The extraction prompt asks for every table twice: row by row as
"label: value" lines in `page_text` (what is embedded, cited, fact-checked and
written back to Paperless) and as structured `tables` (what
`get_document_table` serves). A model sometimes writes the structured table
only — VS 2026/226 page 2 came back with "3 Messpunkte" and no row under it, so
"624 800" was in no chunk, no citation could mark it and no fact check could
find it.

`with_tables` repairs that in code: a table whose values are mostly missing
from the page text is appended to it, one line per row in the same form the
prompt asks for. A table that is there already is left alone, so nothing is
doubled. Ingest applies it to every page; `repair_sidecar` applies it to a
sidecar written before (run by the chunk rebuild).
"""

from __future__ import annotations

import re

#: A table counts as present when this share of its values is in the text.
PRESENT_SHARE = 0.6

_SKIP = {"", "-", "--", "—", "–", "x", "[x]", "[ ]"}


def _norm(text: str) -> str:
    # Spaces, separators and case out: "624 800" = "624800", "148,8" = "148.8".
    return re.sub(r"[\s.,;:'’\-–—/|]+", "", (text or "").casefold())


def _rows(table: dict) -> list[dict]:
    return [r for r in (table.get("rows") or []) if isinstance(r, dict)]


def _distinctive(value: str) -> str:
    """A value worth looking for: a number of four or more digits, or a word
    group of four or more letters. "100", "Ausfall" and "1" occur anywhere on a
    test report and prove nothing."""
    v = _norm(value)
    if not v or value.strip().casefold() in _SKIP:
        return ""
    if v.isdigit():
        return v if len(v) >= 4 else ""
    return v if sum(c.isalpha() for c in v) >= 4 else ""


def is_in_text(table: dict, page_text: str) -> bool:
    """Whether the text holds the table: most rows have most of their
    distinctive values in it. A table with nothing distinctive counts as there."""
    text = _norm(page_text)
    rows_checked = rows_found = 0
    for r in _rows(table):
        vals = [d for d in (_distinctive(str(v)) for v in r.values()) if d]
        if not vals:
            continue
        rows_checked += 1
        if sum(1 for v in vals if v in text) >= PRESENT_SHARE * len(vals):
            rows_found += 1
    return rows_checked == 0 or rows_found >= PRESENT_SHARE * rows_checked


def render(table: dict) -> str:
    """The table as page text: its caption, then one line per row."""
    lines = []
    caption = str(table.get("caption") or "").strip()
    if caption:
        lines.append(caption)
    for r in _rows(table):
        cells = [
            f"{k}: {v}" if str(k).strip() else str(v)
            for k, v in r.items()
            if str(v).strip() != ""
        ]
        if cells:
            lines.append(" | ".join(cells))
    return "\n".join(lines)


def with_tables(page_text: str, tables: list[dict]) -> tuple[str, int]:
    """`page_text` with the tables it lacks appended; how many were added."""
    added = []
    for t in tables or []:
        if isinstance(t, dict) and _rows(t) and not is_in_text(t, page_text):
            added.append(render(t))
    if not added:
        return page_text, 0
    base = (page_text or "").rstrip()
    return (base + "\n\n" if base else "") + "\n\n".join(added), len(added)


def repair_sidecar(sidecar: dict) -> bool:
    """Put each missing table into its page's `page_text` (and `full_text`) in
    place. Returns whether anything changed.

    A sidecar's tables are merged across pages (a continued table is stored
    once, under its first page), so a table counts as present when the whole
    document's text holds it — never appended a second time for the rows that
    sit on the next page."""
    whole = "\n".join(p.get("page_text") or "" for p in sidecar.get("pages") or [])
    pages = {p.get("page_number"): p for p in sidecar.get("pages") or []}
    changed = False
    for t in sidecar.get("tables") or []:
        if not isinstance(t, dict) or not _rows(t) or is_in_text(t, whole):
            continue
        page = pages.get(t.get("page_number"))
        if page is None:
            continue
        base = (page.get("page_text") or "").rstrip()
        page["page_text"] = (base + "\n\n" if base else "") + render(t)
        changed = True
    if changed:
        sidecar["full_text"] = "".join("\n" + (p.get("page_text") or "") for p in sidecar.get("pages") or [])
    return changed
