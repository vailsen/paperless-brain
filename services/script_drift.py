# services/script_drift.py

"""Whether a model's answer drifted into another script.

Local models occasionally slip into Russian or Chinese mid-sentence; such an
answer is dropped (and retried where that is cheap). Greek is different: a
technical German or English text is full of Greek *symbols* — Δp, β-Wert,
ν = 35 mm²/s, ϑ in °C, Ω, μm — and the old check, which flagged any Greek
character, threw away every chart close-look, picture context and summary that
wrote one (VS 2026/199: three of six chart close-looks, five of seven picture
contexts and the document summary, all for a "Δp").

So Cyrillic, CJK, kana and Hangul count from the first character; Greek only as
a word — `GREEK_WORD_MIN` Greek letters in a row, which no symbol makes.
"""

from __future__ import annotations

import re

_OTHER_RE = re.compile(r"[Ѐ-ӿ぀-ヿ一-鿿가-힯]")
#: Greek letters in a row that make a word rather than a symbol.
GREEK_WORD_MIN = 3
_GREEK_WORD_RE = re.compile(r"[Ͱ-Ͽἀ-῿]{%d,}" % GREEK_WORD_MIN)


def drifted(text: str | None) -> bool:
    """True when `text` holds a word in a script the archive does not write."""
    t = text or ""
    return bool(_OTHER_RE.search(t) or _GREEK_WORD_RE.search(t))
