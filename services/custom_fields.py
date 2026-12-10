"""Paperless custom fields: definitions, values as people read them, matching.

Paperless keeps a custom field's definition (`/api/custom_fields/`: name,
`data_type`, `extra_data`) apart from its value on a document
(`custom_fields: [{field, value}]`). This module joins the two and turns a
value into text — a select's option id into its label, money "EUR12.50" into
"12.50 EUR" — for every place that shows or searches one: the document
dialog, the browser, the quick switcher, the chat tools and the
cross-reference index (docs/field-rules-plan.md, Part 1).

Field values are compared the way identifiers are everywhere else: case,
spaces and separators ignored (`compact`), so "VS26/111" finds "VS 2026/111"
(`cross_ref_index._normalise` drops the century).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from models.custom_field import FieldValue

#: Paperless' field types (`CustomField.FieldDataType`).
STRING, LONGTEXT, URL = "string", "longtext", "url"
INTEGER, FLOAT, MONETARY = "integer", "float", "monetary"
DATE, BOOLEAN, SELECT, DOCUMENTLINK = "date", "boolean", "select", "documentlink"
TEXT_TYPES = (STRING, LONGTEXT, URL)
#: Paperless' `CustomFieldInstance.value_text` is a CharField(max_length=128).
STRING_MAX = 128

_MONEY_RE = re.compile(r"^([A-Za-z]{3})?(-?\d+(?:\.\d+)?)$")


@dataclass(frozen=True)
class FieldDef:
    id: int
    name: str
    data_type: str = STRING
    #: select: [(option id, label)] — Paperless 2.x ids, or the index on older servers.
    options: tuple[tuple[str, str], ...] = ()
    default_currency: str = ""
    extra: dict = field(default_factory=dict, compare=False, hash=False)

    def option_label(self, value: Any) -> str:
        for oid, label in self.options:
            if str(value) == oid:
                return label
        return "" if value is None else str(value)

    def option_id(self, label: str) -> str | None:
        """The option whose label equals `label`, compared compactly."""
        want = compact(label)
        for oid, lab in self.options:
            if compact(lab) == want:
                return oid
        return None


def parse_def(raw: dict) -> FieldDef:
    extra = raw.get("extra_data") or {}
    opts: list[tuple[str, str]] = []
    for i, o in enumerate(extra.get("select_options") or []):
        if isinstance(o, dict):  # Paperless ≥ 2.14: {id, label}
            opts.append((str(o.get("id")), str(o.get("label") or "")))
        elif o is not None:  # older: the label, referenced by its index
            opts.append((str(i), str(o)))
    return FieldDef(
        id=int(raw["id"]),
        name=str(raw.get("name") or f"#{raw['id']}"),
        data_type=str(raw.get("data_type") or STRING),
        options=tuple(opts),
        default_currency=str(extra.get("default_currency") or ""),
        extra=extra,
    )


def money_parts(value: Any) -> tuple[str, str]:
    """("EUR", "12.50") from Paperless' "EUR12.50"; currency "" when none."""
    m = _MONEY_RE.match(str(value or "").strip())
    if not m:
        return "", str(value or "")
    return (m.group(1) or "").upper(), m.group(2)


def display(fdef: FieldDef | None, value: Any) -> str:
    """The value as a person reads it. "" for an empty value."""
    if value is None or value == "" or value == []:
        return ""
    kind = fdef.data_type if fdef else STRING
    if kind == SELECT and fdef:
        return fdef.option_label(value)
    if kind == MONETARY:
        cur, amount = money_parts(value)
        cur = cur or (fdef.default_currency if fdef else "")
        return f"{amount} {cur}".strip()
    if kind == BOOLEAN:
        return "yes" if value in (True, "true", "True", 1) else "no"
    if kind == DOCUMENTLINK:
        ids = value if isinstance(value, list) else [value]
        return ", ".join(f"#{i}" for i in ids)
    return str(value)


def values_of(raw_fields: list[dict] | None, defs: dict[int, FieldDef]) -> list[FieldValue]:
    """A document's `custom_fields` with their definitions, in definition order.

    A field the token cannot see the definition of (Paperless field
    permissions) is left out: its name would be "#3", which says nothing."""
    out: list[FieldValue] = []
    for item in raw_fields or []:
        try:
            fid = int(item.get("field"))
        except (TypeError, ValueError, AttributeError):
            continue
        fdef = defs.get(fid)
        if fdef is None:
            continue
        value = item.get("value")
        out.append(FieldValue(
            field_id=fid, name=fdef.name, data_type=fdef.data_type,
            value=value, display=display(fdef, value),
        ))
    order = {fid: i for i, fid in enumerate(defs)}
    out.sort(key=lambda f: order.get(f.field_id, 1 << 30))
    return out


_COMPACT_RE = re.compile(r"[\s\-./:_,;]+")


def compact(text: Any) -> str:
    """Case, spaces and separators removed — the comparison form of a value."""
    return _COMPACT_RE.sub("", str(text or "")).casefold()


def match_key(text: Any) -> str:
    """The key two spellings of one identifier share ("VS 2026/111" =
    "vs26/111"): the cross-reference index's own normalisation."""
    from services.cross_ref_index import _normalise

    return _normalise(str(text or ""))


def filled(doc) -> list[FieldValue]:
    """A document's non-empty fields (`PaperlessDocument.custom_fields`)."""
    return [f for f in (getattr(doc, "custom_fields", None) or []) if not f.empty]


def text_line(doc, limit: int = 0) -> str:
    """"Name: value; Name: value" for a tool's metadata line, "" without any."""
    parts = [f"{f.name}: {f.display}" for f in filled(doc) if f.display]
    if limit and len(parts) > limit:
        parts = parts[:limit] + ["…"]
    return "; ".join(parts)


def matches(doc, needle: str, *, field_name: str | None = None) -> bool:
    """Whether a field of `doc` holds `needle` — as an identifier (any
    spelling) or as a part of a longer value, case-insensitive.

    `field_name` limits it to one field (compared case-insensitively); an
    empty `needle` then means "has this field filled"."""
    want_name = (field_name or "").strip().casefold()
    cands = [
        f for f in filled(doc)
        if not want_name or f.name.strip().casefold() == want_name
    ]
    if not needle.strip():
        return bool(cands) and bool(want_name)
    key, small = match_key(needle), compact(needle)
    for f in cands:
        if key and match_key(f.display) == key:
            return True
        if small and small in compact(f.display):
            return True
    return False
