# services/action_dedupe.py
"""Deduplication of extracted document actions/deadlines.

The vision model extracts page by page and frequently reports the same
real-world deadline several times with different wording ("Überweisung des
1. Zahlungsbetrags" vs "Überweisung des ersten Zahlungsbetrags"), with or
without a time part, or with a literal "null" deadline. An exact-match key
cannot catch paraphrases — but one entry per due date merged two different
obligations that share a date ("Pay ZAN: 933.82 PLN" and "Pay ZAR: 507.81 PLN",
issue #111). So two dated actions are one only when they are on the same day
*and* read alike: no distinctive number (an amount, an id) on one side that the
other lacks, and most of their words shared. Semantic duplicates beyond that are
the post-sync review's (`services/action_review.py`).

A deadline is a real calendar date or nothing (`normalize_deadline`): "P14D",
"23:59:59 today" and "2026-02-30" never reach the dashboard. The model's own
words are kept in `deadline_text`, so a relative deadline stays readable.

Used by pipelines/ingest.py (new extractions) and
services/sidecar_service.create_index_file (index rebuild over old sidecars).
"""

from __future__ import annotations

import re
from datetime import date

_NULLISH = {"", "null", "none", "nil", "-", "n/a", "unbekannt", "unknown"}
_ISO_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})(?:$|[T ])")
#: Distinctive tokens: an amount or id (two digits or more, grouping and
#: decimals included — "1." as an ordinal is not one) or a code in capitals
#: ("ZAN", "BK2"). Two actions naming different ones are two obligations.
_NUM_RE = re.compile(r"\d[\d.,']*\d")
_CODE_RE = re.compile(r"\b[A-ZÄÖÜ]{2,6}\d*\b")
#: A currency is how an amount is written ("EUR" here, "€" there), not a code.
_CURRENCIES = {"EUR", "USD", "CHF", "GBP", "PLN", "CZK", "SEK", "NOK", "DKK", "JPY"}
_WORD_RE = re.compile(r"[^\W\d_]{3,}", re.UNICODE)
#: Share of the shorter description's words the other must hold to be a
#: paraphrase ("Einspruch gegen den Bescheid innerhalb eines Monats einlegen" /
#: "Ggf. Einspruch gegen den Steuerbescheid einlegen …" share exactly half).
_SAME_WORDS = 0.5


def normalize_deadline(value) -> str:
    """Return YYYY-MM-DD for a real calendar date, else "".

    A time part is dropped ("2022-02-23T12:00:00" → "2022-02-23"); anything that
    is not a valid date — None, "P14D", "23:59:59 today", "2026-02-30" — is "".
    """
    if not isinstance(value, str):
        return ""
    s = value.strip()
    if s.lower() in _NULLISH:
        return ""
    m = _ISO_RE.match(s)
    if not m:
        return ""
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return ""


def _value(token: str) -> str:
    """A number by its value, so "1189.00", "1.189,00" and "1189" are one:
    the last separator followed by one or two digits is the decimal mark,
    every other separator groups."""
    t = token.replace("'", "")
    m = re.match(r"^(.*?)[.,](\d{1,2})$", t)
    whole, frac = (m.group(1), m.group(2)) if m else (t, "0")
    whole = re.sub(r"[.,]", "", whole)
    if not whole.isdigit():
        return token
    return f"{int(whole)}.{int(frac.ljust(2, '0')):02d}"


def _is_year(v: str) -> bool:
    return v.endswith(".00") and 1900 <= float(v) <= 2099


def _distinctive(text: str) -> set[str]:
    return ({_value(n) for n in _NUM_RE.findall(text)}
            | {c for c in _CODE_RE.findall(text) if c not in _CURRENCIES})


def _amounts(text: str) -> set[str]:
    """The numbers of a description that are no year: amounts, ids."""
    return {v for v in (_value(n) for n in _NUM_RE.findall(text)) if not _is_year(v)}


def _words(text: str) -> set[str]:
    return {w.casefold() for w in _WORD_RE.findall(text)}


def same_obligation(a: str, b: str) -> bool:
    """Two descriptions of actions due on the same day name the same obligation.

    Different distinctive tokens (an amount, an account, a code) on both sides →
    two obligations. Otherwise they are one when more than half of the shorter
    one's words are in the other (a paraphrase); with no words to compare, only
    when the texts are equal.
    """
    da, db = _distinctive(a), _distinctive(b)
    if not _amounts(a) or not _amounts(b):
        # One side names no amount: a year is then context ("Vorauszahlung 2026
        # entrichten" beside "Vorauszahlung 1.189,00 € … entrichten"), not
        # another obligation — the day already is the year.
        da = {t for t in da if not (t[0].isdigit() and _is_year(t))}
        db = {t for t in db if not (t[0].isdigit() and _is_year(t))}
    if da and db and not (da <= db or db <= da):
        return False
    # The same amount on the same day, one side naming nothing the other does
    # not: one obligation, however differently worded ("Einkommensteuer-
    # Vorauszahlung 2026 (1189.00 EUR)" / "Zahlung der Jahresvorauszahlung 2026
    # in Höhe von 1.189,00 €", #731).
    aa, ab = _amounts(a), _amounts(b)
    if aa and ab and (aa <= ab or ab <= aa):
        return True
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()
    return len(wa & wb) / min(len(wa), len(wb)) >= _SAME_WORDS


def dedupe_actions(actions: list[dict]) -> list[dict]:
    """Collapse duplicate actions within ONE document.

    - Dated actions: one entry per obligation and due date (`same_obligation`);
      the variant with the longest description wins (most informative).
    - Undated actions: deduped by their whitespace-normalised description.
    - The normalised date is written back to 'deadline' (None if there is no
      real date); a non-date the model wrote is kept as 'deadline_text'.

    Order of first occurrence is preserved.
    """
    result: list[dict] = []
    by_date: dict[str, list[dict]] = {}
    seen_undated: set[str] = set()

    for action in actions:
        a = dict(action)
        raw = a.get("deadline")
        day = normalize_deadline(raw)
        a["deadline"] = day or None
        if not day and isinstance(raw, str) and raw.strip().lower() not in _NULLISH:
            a.setdefault("deadline_text", raw.strip())
        desc = str(a.get("description") or "")

        if day:
            kept_list = by_date.setdefault(day, [])
            kept = next(
                (k for k in kept_list if same_obligation(str(k.get("description") or ""), desc)),
                None,
            )
            if kept is None:
                kept_list.append(a)
                result.append(a)
            elif len(desc) > len(str(kept.get("description") or "")):
                kept["description"] = desc
        else:
            key = " ".join(desc.split()).casefold()
            if not key or key in seen_undated:
                continue
            seen_undated.add(key)
            result.append(a)

    # One action that names several amounts due that day ("297,00 € Einkommen-
    # steuer und 20,00 € Solidaritätszuschlag") stands for the single ones it
    # covers — they would show the same payment twice.
    drop: set[int] = set()
    for day, kept_list in by_date.items():
        for x in kept_list:
            dx = str(x.get("description") or "")
            ax = _amounts(dx)
            for y in kept_list:
                if y is x or id(y) in drop:
                    continue
                dy = str(y.get("description") or "")
                ay = _amounts(dy)
                if ay and ay < ax and _distinctive(dy) <= _distinctive(dx):
                    drop.add(id(x if id(x) in drop else y))
    return [a for a in result if id(a) not in drop]


def before_document(action: dict, created) -> bool:
    """The action's deadline lies before the document's own date — nothing a
    document asks can be due before it was written. False without either."""
    day = normalize_deadline(action.get("deadline"))
    if not day or created is None:
        return False
    try:
        c = created.date() if hasattr(created, "date") else created
        return date.fromisoformat(day) < c
    except (TypeError, ValueError):
        return False
