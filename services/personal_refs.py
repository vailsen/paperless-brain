"""Emails and calendar entries as sources: `[^mail-k2q7ab]`, `[^cal-x3fd9a]`.

A Paperless document is cited `[^241-p3]` because a tool result prints that
marker next to its content; the model copies it. An email or a calendar entry
had nothing to copy (`search_emails` said "[E3]", which meant only "third hit
of this search"), so an answer resting on the user's mail had no references.

- **A stable reference per item.** An email's comes from its `Message-ID`
  (the same email in Inbox and All Mail is one source), a calendar entry's
  from its iCal `UID` and start. The same item always has the same reference,
  in every search and every turn (`mail_ref` / `cal_ref`).
- **Only what a tool returned may be cited** (`resolve`): a marker stays in the
  stored answer when a tool returned that item this turn, or the conversation
  already cited it; anything else — a model-made reference — is removed. The
  turn keeps a small record per cited item: where to find it again (folder +
  Message-ID, iCal UID + start) and its heading. **Never the text**: the
  viewer fetches the email or entry live, with the user's own credentials.
- **The text the model read stays in memory** (`remember`, bounded, this
  process), for the fact check at store time (`verify_facts`): an amount in
  the answer found in a cited email gets the same green check as one found in
  a document. The checks are stored with the turn as positions in the answer
  — the text itself is never stored.
"""

from __future__ import annotations

import base64
import hashlib
import re
from collections import OrderedDict

#: The marker the model copies. Case is forgiven; the id is lower-case base32.
REF_RE = re.compile(r"\[\^\s*((?:mail|cal)-[a-z2-7]{6})\s*\]", re.I)
#: A label that is a personal reference (for `web_citations`, which would
#: otherwise read "mail-k2q7ab" as a web site's name).
LABEL_RE = re.compile(r"^(?:mail|cal)-[a-z2-7]{6}$", re.I)


def _short(seed: str) -> str:
    digest = hashlib.sha1(seed.encode("utf-8", "replace")).digest()
    return base64.b32encode(digest).decode("ascii").lower()[:6]


def mail_ref(message_id: str, fallback: str = "") -> str:
    """`mail-xxxxxx` for an email: its Message-ID, else what identifies it."""
    seed = (message_id or "").strip().strip("<>").lower() or fallback
    return "mail-" + _short("m:" + seed)


def cal_ref(uid: str, start_raw: str, fallback: str = "") -> str:
    """`cal-xxxxxx` for one calendar entry: its UID and start (a recurring
    series shares the UID)."""
    seed = f"{(uid or '').strip()}|{start_raw or ''}" if uid else fallback
    return "cal-" + _short("c:" + seed)


def marker(ref: str) -> str:
    return f"[^{ref}]"


def kind_of(ref: str) -> str:
    return "mail" if ref.startswith("mail-") else "cal"


# ── What a tool returned this process (memory only) ─────────────────────────

_MAX = 4000
_RECENT: OrderedDict[tuple[str, str], dict] = OrderedDict()


def remember(user: str, ref: str, record: dict, text: str) -> None:
    """A tool returned this item to ``user``: its record and the text it showed."""
    key = (user, ref)
    _RECENT[key] = {"record": dict(record), "text": text or ""}
    _RECENT.move_to_end(key)
    while len(_RECENT) > _MAX:
        _RECENT.popitem(last=False)


def recalled(user: str, ref: str) -> dict | None:
    hit = _RECENT.get((user, ref))
    return dict(hit["record"]) if hit else None


def recalled_text(user: str, ref: str) -> str:
    hit = _RECENT.get((user, ref))
    return hit["text"] if hit else ""


def refs_in(text: str) -> list[str]:
    out: list[str] = []
    for m in REF_RE.finditer(text or ""):
        ref = m.group(1).lower()
        if ref not in out:
            out.append(ref)
    return out


def returned_in(trace: list[dict]) -> set[str]:
    """References a tool printed this turn (the trace's whole output)."""
    out: set[str] = set()
    for t in trace or []:
        out.update(refs_in(str(t.get("output_full") or t.get("output") or "")))
    return out


def resolve(text: str, user: str, trace: list[dict], earlier: dict | None = None) -> tuple[str, dict]:
    """Store time: keep markers of items a tool returned this turn (or the
    conversation already cited — ``earlier``: ref → record), drop the rest.
    Returns the text and ``{ref: record}`` of what it cites."""
    if not text or "[^" not in text:
        return text, {}
    earlier = earlier or {}
    returned = returned_in(trace)
    records: dict[str, dict] = {}

    def sub(m: re.Match) -> str:
        ref = m.group(1).lower()
        rec = None
        if ref in returned:
            rec = recalled(user, ref)
        if rec is None:
            rec = earlier.get(ref)
        if rec is None:
            return ""  # a reference no tool gave: no source
        records[ref] = rec
        return marker(ref)

    out = REF_RE.sub(sub, text)
    out = re.sub(r"[ \t]+([.,;:!?])", r"\1", out) if len(out) != len(text) else out
    return out, records


# ── Hard facts in cited emails and entries ───────────────────────────────────

def _cites_near(text: str, start: int, end: int) -> list[str]:
    """The personal references of the sentence (else line) a fact stands in."""
    from services import fact_check as fc

    line_s = text.rfind("\n", 0, start) + 1
    line_e = text.find("\n", end)
    line_e = len(text) if line_e < 0 else line_e
    nxt = fc._SENT_END_RE.search(text, end)
    sent_e = line_e if not nxt or nxt.start() > line_e else nxt.start()
    tail = re.match(r"(?:\s*\[\^[^\]]*\])+", text[sent_e:line_e])
    if tail:
        sent_e += tail.end()
    prev = max((m.end() for m in fc._SENT_END_RE.finditer(text, line_s, start)), default=line_s)
    own = refs_in(text[prev:sent_e])
    return own or refs_in(text[line_s:line_e])


def verify_facts(text: str, texts: dict[str, str]) -> list[dict]:
    """Hard facts of ``text`` found in the cited emails / entries' text
    (``texts``: ref → what the tool showed). Its own sentence's reference first,
    then every cited one. ``[{start, end, text, ref, mark}]``."""
    from services import fact_check as fc

    cited = [r for r in refs_in(text) if texts.get(r)]
    if not cited:
        return []
    math = [(m.start(), m.end()) for m in fc._MATH_RE.finditer(text)]
    out = []
    for f in fc.facts(text):
        if any(a <= f.start < b for a, b in math):
            continue
        order = [r for r in _cites_near(text, f.start, f.end) if r in cited]
        order += [r for r in cited if r not in order]
        hit = next((r for r in order if fc.find(f, texts[r])), None)
        if hit:
            out.append({"start": f.start, "end": f.end, "text": f.text, "ref": hit,
                        "mark": fc.mark_at(text, f.end) if f.kind != "code" else f.end})
    return out


def stored_facts(text: str, stored: list[dict] | None) -> list:
    """Stored checks as `fact_check.Verified`, only where the answer still
    holds the same fact at the same place (an edit may have moved it)."""
    from services.fact_check import Verified

    out = []
    for v in stored or []:
        try:
            s, e = int(v["start"]), int(v["end"])
            if text[s:e] != v["text"]:
                continue
            out.append(Verified(s, e, v["text"], v["ref"], 0, int(v.get("mark", e))))
        except (KeyError, TypeError, ValueError):
            continue
    return out


# ── Where the cited text is ──────────────────────────────────────────────────

def passage_spans(body: str, claim: str) -> list[tuple[int, int]]:
    """Character spans of ``body`` that best support ``claim`` — the same
    passage finder documents use; [] when nothing clearly does."""
    from services import citations

    passage, _score = citations.best_passage(body, claim)
    if not passage:
        return []
    segs = citations.segments(body)
    pos, located = 0, []
    for seg in segs:
        at = body.find(seg, pos)
        if at < 0:
            continue
        located.append((seg, at, at + len(seg)))
        pos = at + len(seg)
    for i in range(len(located)):
        for j in range(i, min(i + citations.MAX_WINDOW, len(located))):
            if " ".join(s for s, _a, _b in located[i:j + 1]) == passage:
                return [(a, b) for _s, a, b in located[i:j + 1]]
    return []


def fact_spans(body: str, fact_text: str) -> list[tuple[int, int]]:
    from services import fact_check as fc

    fs = fc.facts(fact_text, hard_only=False)
    f = next((x for x in fs if x.start == 0 and x.end == len(fact_text.strip())), None) or (fs[0] if fs else None)
    if f is None:
        return []
    return fc.find(f, body)[:1]


def marked_html(text: str, marks: list[tuple[int, int]], others: list[tuple[int, int]] = ()) -> str:
    """``text`` as escaped HTML with the given spans in `<mark class="pb-mark">`
    (``others`` fainter, `is-other`). Plain text in, never the item's own HTML."""
    import html

    spans = sorted({(a, b, "pb-mark") for a, b in marks}
                   | {(a, b, "pb-mark is-other") for a, b in others if (a, b) not in set(marks)})
    out, pos = [], 0
    for a, b, cls in spans:
        if a < pos or b <= a:
            continue
        out.append(html.escape(text[pos:a]))
        out.append(f'<mark class="{cls}">{html.escape(text[a:b])}</mark>')
        pos = b
    out.append(html.escape(text[pos:]))
    return "".join(out)
