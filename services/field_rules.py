"""Field rules: fill a Paperless custom field from what ingestion extracted.

docs/field-rules-plan.md, Part 2. Pure code — no I/O, no model: a rule and a
sidecar go in, a decision comes out. Storage, writing and the rescan job live
in `services/field_rule_store.py` and `pipelines/field_fill.py`.

A rule has a **pattern** (what a value looks like, built from examples into
slots), **labels** (words that mark a value as this field's) and **not-after
words** (words that mark a match as a mention). The pattern alone cannot tell a
report's own number from the earlier reports it cites; a label alone ("Nr.")
is on every page. Together they are precise.

Nothing here knows any domain: a test report number, an order number, an
inspection date and a customer number are the same rule with other inputs.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal

# ── Rules ─────────────────────────────────────────────────────────────────────

LABEL_REQUIRED, LABEL_PREFERRED, LABEL_OFF = "required", "preferred", "off"
LABEL_MODES = (LABEL_REQUIRED, LABEL_PREFERRED, LABEL_OFF)
TAKES_OWN, TAKES_ALL = "own", "all"
DRAFT, ACTIVE, PAUSED = "draft", "active", "paused"
STATES = (DRAFT, ACTIVE, PAUSED)

#: How far before a value its label may stand on the same line.
LABEL_WINDOW = 40
#: A line above counts as the label's line only when it is this short.
LABEL_LINE_MAX = 40
#: What may follow a label before the value ("Versuchs-Nr.", "Report No.").
_LABEL_TAIL = r"(?:nr|no|nummer|number|num|n°|#)?"


@dataclass
class Slot:
    """One part of a value's shape.

    kind: "lit" (these letters), "letters" (min–max letters), "digits"
    (min–max digits), "year" (two or four digits, written with four).
    `gap` is what may stand before the slot: "" nothing, " " optional space,
    or a separator ("/", "-", ".") — `gap_required` says whether it must."""

    kind: str
    text: str = ""
    min: int = 1
    max: int = 1
    gap: str = ""
    gap_required: bool = False
    #: The gap as the canonical form writes it (the first example's).
    gap_out: str = ""


@dataclass
class Pattern:
    slots: list[Slot] = field(default_factory=list)
    #: Slots only some examples have ("-E"): optional, all or nothing.
    tail: list[Slot] = field(default_factory=list)
    #: An expert's own regex; when set, it replaces the slots.
    regex: str = ""

    def to_dict(self) -> dict:
        return {"slots": [asdict(s) for s in self.slots],
                "tail": [asdict(s) for s in self.tail], "regex": self.regex}

    @classmethod
    def from_dict(cls, d: dict | None) -> "Pattern":
        d = d or {}
        return cls(
            slots=[Slot(**s) for s in d.get("slots") or []],
            tail=[Slot(**s) for s in d.get("tail") or []],
            regex=str(d.get("regex") or ""),
        )


@dataclass
class Rule:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    field_id: int = 0
    field_name: str = ""
    examples: list[str] = field(default_factory=list)
    pattern: Pattern = field(default_factory=Pattern)
    labels: list[str] = field(default_factory=list)
    not_after: list[str] = field(default_factory=list)
    label_mode: str = LABEL_PREFERRED
    takes: str = TAKES_OWN
    include_mentions: bool = False
    #: Write the value as the page spells it instead of the canonical form.
    as_found: bool = False
    #: {"document_types": [ids], "tags": [ids], "correspondents": [ids]} — any-of
    #: within, AND across; empty = every document.
    scope: dict = field(default_factory=dict)
    #: Where the value is printed: {"page": n (0 any, -1 last), "top": %,
    #: "bottom": %} from the top of the page. Empty = anywhere.
    region: dict = field(default_factory=dict)
    #: Rename the documents the rule fills, from `rename_template` ({value}
    #: = the value written).
    rename: bool = False
    rename_template: str = ""
    state: str = DRAFT
    rev: int = 1

    def to_dict(self) -> dict:
        d = asdict(self)
        d["pattern"] = self.pattern.to_dict()
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Rule":
        d = dict(d)
        d["pattern"] = Pattern.from_dict(d.get("pattern"))
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in d.items() if k in known})

    def in_scope(self, doc) -> bool:
        sc = self.scope or {}
        types = set(sc.get("document_types") or [])
        tags = set(sc.get("tags") or [])
        corrs = set(sc.get("correspondents") or [])
        if types and getattr(doc, "document_type_id", None) not in types:
            return False
        if corrs and getattr(doc, "correspondent_id", None) not in corrs:
            return False
        if tags and not tags & set(getattr(doc, "tag_ids", None) or []):
            return False
        return True


# ── Patterns from examples ───────────────────────────────────────────────────

_TOKEN_RE = re.compile(r"[^\W\d_]+|\d+|\s+|[^\w\s]|_")
_SEP_CHARS = "/-.:_#"


def _tokens(example: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Core tokens (("L"|"D", text)) and the gap before each (separators and
    spaces squeezed: "VS 2026/111" → [L VS, D 2026, D 111], ["", " ", "/"]).
    Characters that are neither (a "§") count as a gap."""
    core: list[tuple[str, str]] = []
    gaps: list[str] = []
    pending = ""
    for t in _TOKEN_RE.findall(example.strip()):
        if t.isdigit():
            core.append(("D", t))
            gaps.append(pending)
            pending = ""
        elif t.isalpha():
            core.append(("L", t))
            gaps.append(pending)
            pending = ""
        else:
            pending += " " if t.isspace() else t
    return core, gaps


def _gap_spec(seen: list[str]) -> tuple[str, bool, str]:
    """(gap, required, as written) from the gaps of every example at one place."""
    seps = {g.replace(" ", "") for g in seen}
    first = seen[0]
    marks = sorted(s for s in seps if s)
    if not marks:
        return (" " if any(g.strip() == "" and g for g in seen) else ""), False, first
    mark = marks[0] if len(marks) == 1 else "".join(sorted(set("".join(marks))))
    return mark, "" not in seps, first


def _is_year(texts: list[str]) -> bool:
    """A year slot only when the examples show both spellings ("26" and
    "2026"): one "2026" may be a year or a part number, and a guessed year
    would match "34" and write "2034"."""
    lens = {len(t) for t in texts}
    return lens == {2, 4} and all(len(t) == 2 or t[:2] in ("19", "20") for t in texts)


def pattern_from_examples(examples: list[str]) -> Pattern:
    """The slots every example shares, plus an optional tail some have.

    Raises ValueError when the examples do not share a shape (one starts with
    letters, another with digits)."""
    parsed = [_tokens(e) for e in examples if e and e.strip()]
    if not parsed:
        raise ValueError("no examples")
    n = min(len(c) for c, _g in parsed)
    if n == 0:
        raise ValueError("an example has no letters or digits")
    kinds = [c[i][0] for c in [parsed[0][0]] for i in range(n)]
    for core, _g in parsed:
        if [core[i][0] for i in range(n)] != kinds:
            raise ValueError("the examples do not share a shape")
    slots: list[Slot] = []
    last_digits = max((i for i in range(n) if kinds[i] == "D"), default=-1)
    for i in range(n):
        texts = [core[i][1] for core, _g in parsed]
        gap, req, out = _gap_spec([g[i] for _c, g in parsed]) if i else ("", False, "")
        lens = [len(t) for t in texts]
        if kinds[i] == "L":
            if len({t.casefold() for t in texts}) == 1:
                slot = Slot("lit", text=texts[0], min=len(texts[0]), max=len(texts[0]))
            else:
                slot = Slot("letters", min=min(lens), max=max(lens))
        elif i < n - 1 and _is_year(texts):
            slot = Slot("year", min=2, max=4)
        elif i != last_digits:
            # A number block keeps the widths the examples show ("2026" is
            # four digits, not "26"); only the last one — a running number —
            # grows and shrinks.
            slot = Slot("digits", min=min(lens), max=max(lens))
        else:
            slot = Slot("digits", min=1, max=max(lens) + 1)
        slot.gap, slot.gap_required, slot.gap_out = gap, req, out
        slots.append(slot)
    tail: list[Slot] = []
    longer = [(c, g) for c, g in parsed if len(c) > n]
    if longer:
        core, gaps = max(longer, key=lambda cg: len(cg[0]))
        for j in range(n, len(core)):
            kind, text = core[j]
            have = [c[j][1] for c, _g in longer if len(c) > j]
            lens = [len(t) for t in have]
            gap, req, out = _gap_spec([g[j] for c, g in longer if len(c) > j])
            if kind == "L":
                slot = Slot("letters", min=1, max=max(3, max(lens)))
            else:
                slot = Slot("digits", min=1, max=max(lens) + 1)
            slot.gap, slot.gap_required, slot.gap_out = gap, req, out
            tail.append(slot)
    return Pattern(slots=slots, tail=tail)


def _cls(kind: str) -> str:
    return "D" if kind in ("digits", "year") else "L"


def _slot_re(s: Slot, name: str, first: bool = False, prev: str = "") -> str:
    """`prev`: the kind of the slot before. Two digit slots (or two letter
    slots) never meet without something between them — else one number
    splits into two slots ("2026" read as "202" + "6")."""
    if s.kind == "lit":
        body = re.escape(s.text)
    elif s.kind == "letters":
        body = rf"[^\W\d_]{{{s.min},{s.max}}}"
    elif s.kind == "year":
        body = r"(?:19|20)?\d{2}"
    else:
        body = rf"\d{{{s.min},{s.max}}}"
    same = bool(prev) and _cls(prev) == _cls(s.kind)
    if first:
        gap = ""
    elif s.gap.strip():
        cls = "[" + re.escape(s.gap) + "]"
        if s.gap_required:
            gap = rf"\s*{cls}\s*"
        else:
            gap = rf"(?:\s*{cls}\s*|\s+)" if same else rf"\s*{cls}?\s*"
    elif same:
        gap = r"\s+"
    else:
        # Spaces are never required between letters and digits: OCR and
        # people drop and add them.
        gap = r"\s*" if s.gap == " " else r"\s?"
    return f"{gap}(?P<{name}>{body})"


def compile_pattern(p: Pattern) -> re.Pattern:
    """The pattern as a regex: never inside a longer word or number."""
    if p.regex:
        body = p.regex
    else:
        if not p.slots:
            raise ValueError("empty pattern")
        body = _slot_re(p.slots[0], "s0", first=True) + "".join(
            _slot_re(s, f"s{i}", prev=p.slots[i - 1].kind) for i, s in enumerate(p.slots[1:], 1))
        if p.tail:
            chain = p.slots + p.tail
            body += "(?:" + "".join(
                _slot_re(s, f"t{i}", prev=chain[len(p.slots) + i - 1].kind) for i, s in enumerate(p.tail)) + ")?"
    return re.compile(rf"(?<![^\W_]){body}(?![^\W_])", re.IGNORECASE)


def _year4(y: str) -> str:
    """A two-digit year with its century: up to 50 years ahead is this
    century, the rest the last ("26" → 2026, "98" → 1998)."""
    if len(y) != 2:
        return y
    limit = (date.today().year + 50) % 100
    return ("20" if int(y) <= limit else "19") + y


def canonical(p: Pattern, m: re.Match, *, as_found: bool = False) -> str:
    """The value as written: the first example's spelling of letters and gaps,
    a year with four digits, a tail upper case — or the page's own spelling
    (`as_found`, and any expert regex)."""
    if as_found or p.regex:
        try:
            raw = m.group("value")
        except IndexError:
            raw = m.group(0)
        return " ".join(raw.split())
    out = []
    for i, s in enumerate(p.slots):
        got = m.group(f"s{i}") or ""
        part = s.text if s.kind == "lit" else _year4(got) if s.kind == "year" else got
        if s.kind == "letters":
            part = got.upper() if got.isupper() or len(got) <= 4 else got
        out.append((s.gap_out if i else "") + part)
    if p.tail and m.group("t0"):
        for i, s in enumerate(p.tail):
            got = m.group(f"t{i}") or ""
            out.append(s.gap_out + (got.upper() if s.kind == "letters" else got))
    return "".join(out)


def describe(p: Pattern) -> list[dict]:
    """The slots as chips for the editor: [{kind, text, optional}]."""
    chips = []
    for i, s in enumerate(p.slots + p.tail):
        is_tail = i >= len(p.slots)
        if i and s.gap.strip():
            chips.append({"kind": "sep", "text": s.gap, "optional": not s.gap_required or is_tail})
        elif i and s.gap == " ":
            chips.append({"kind": "space", "text": " ", "optional": True})
        chips.append({"kind": s.kind, "text": s.text, "min": s.min, "max": s.max, "optional": is_tail})
    return chips


# ── Labels ────────────────────────────────────────────────────────────────────

_COMPACT_RE = re.compile(r"[^\w]|_", re.UNICODE)


def _compact(text: str) -> str:
    return _COMPACT_RE.sub("", (text or "").casefold())


def _word_re(word: str) -> str:
    """A label or not-after word as a regex over compact text; `*` is any
    letters ("*nummer" = "Versuchsnummer", "Prüfnummer")."""
    parts = [re.escape(_compact(p)) for p in word.split("*")]
    return r"\w*".join(parts)


@dataclass
class _Words:
    ends: re.Pattern | None
    whole: re.Pattern | None
    anywhere: re.Pattern | None


def _words(words: list[str]) -> _Words:
    alts = [_word_re(w) for w in words if _compact(w.replace("*", ""))]
    if not alts:
        return _Words(None, None, None)
    alt = "(?:" + "|".join(alts) + ")"
    return _Words(
        ends=re.compile(alt + _LABEL_TAIL + "$"),
        whole=re.compile("^" + alt + _LABEL_TAIL + "$"),
        anywhere=re.compile(alt),
    )


# ── Candidates ────────────────────────────────────────────────────────────────

SRC_TEXT, SRC_TABLE, SRC_REF, SRC_TITLE = "text", "table", "reference", "title"


@dataclass
class Candidate:
    value: str          # canonical
    raw: str            # as on the page
    source: str
    page: int | None
    labelled: bool
    negated: bool
    label: str = ""     # the label or header found, as written
    context: str = ""   # a short piece of the text around it, for the preview


def _line_bounds(text: str, pos: int) -> tuple[int, int]:
    s = text.rfind("\n", 0, pos) + 1
    e = text.find("\n", pos)
    return s, len(text) if e < 0 else e


def _text_candidates(rule: Rule, rx: re.Pattern, text: str, page: int | None,
                     labels: _Words, negs: _Words, source: str = SRC_TEXT) -> list[Candidate]:
    out: list[Candidate] = []
    prev_end_on_line: dict[int, int] = {}
    for m in rx.finditer(text or ""):
        ls, le = _line_bounds(text, m.start())
        start = max(ls, prev_end_on_line.get(ls, ls), m.start() - LABEL_WINDOW)
        prefix = text[start:m.start()]
        prev_end_on_line[ls] = m.end()
        cp = _compact(prefix)
        label = ""
        labelled = bool(labels.ends and cp and labels.ends.search(cp))
        if labelled:
            label = prefix.strip(" :\t")
        elif labels.whole and not prefix.strip() and ls > 0:
            ps, pe = _line_bounds(text, ls - 1)
            above = text[ps:pe].strip()
            if above and len(above) <= LABEL_LINE_MAX and labels.whole.search(_compact(above)):
                labelled, label = True, above
        negated = bool(negs.anywhere and cp and negs.anywhere.search(cp))
        ctx_s, ctx_e = max(ls, m.start() - 50), min(le, m.end() + 30)
        out.append(Candidate(
            value=canonical(rule.pattern, m, as_found=rule.as_found), raw=m.group(0),
            source=source, page=page, labelled=labelled and not negated, negated=negated,
            label=label, context=" ".join(text[ctx_s:ctx_e].split()),
        ))
    return out


def _table_candidates(rule: Rule, rx: re.Pattern, table: dict, labels: _Words,
                      negs: _Words) -> list[Candidate]:
    out: list[Candidate] = []
    page = table.get("page_number")
    rows = table.get("rows") or []
    for row in rows:
        if not isinstance(row, dict):
            continue
        items = [(str(k), str(v)) for k, v in row.items() if v not in (None, "")]
        for i, (header, cell) in enumerate(items):
            for m in rx.finditer(cell):
                # The column header is the label; in a two-column key/value
                # table the key cell is.
                keys = [header] + ([items[0][1]] if len(items) == 2 and i == 1 else [])
                hit = next((k for k in keys if labels.ends and labels.ends.search(_compact(k))), "")
                neg = any(negs.anywhere and negs.anywhere.search(_compact(k + " " + cell[:m.start()]))
                          for k in keys)
                out.append(Candidate(
                    value=canonical(rule.pattern, m, as_found=rule.as_found), raw=m.group(0),
                    source=SRC_TABLE, page=page, labelled=bool(hit) and not neg, negated=neg,
                    label=hit, context=f"{header}: {cell}"[:90],
                ))
    return out


def _page_of(value_raw: str, pages: list[dict]) -> int | None:
    want = _compact(value_raw)
    for i, p in enumerate(pages, 1):
        if want and want in _compact(p.get("page_text") or ""):
            return p.get("page_number") or i
    return None


def candidates(rule: Rule, sidecar: dict, title: str = "") -> list[Candidate]:
    """Every match of the rule's pattern in a document: page text, tables,
    the extracted references, the title."""
    from services.cross_ref_index import complete

    rx = compile_pattern(rule.pattern)
    labels, negs = _words(rule.labels), _words(rule.not_after)
    pages = [p for p in sidecar.get("pages") or [] if isinstance(p, dict)]
    out: list[Candidate] = []
    for i, p in enumerate(pages, 1):
        out += _text_candidates(rule, rx, p.get("page_text") or "", p.get("page_number") or i, labels, negs)
    for t in sidecar.get("tables") or []:
        if isinstance(t, dict):
            out += _table_candidates(rule, rx, t, labels, negs)
    for ref in complete(sidecar.get("cross_refs") or [], pages):
        label, value = str(ref.get("type") or ""), str(ref.get("value") or "")
        for m in rx.finditer(value):
            cl = _compact(label)
            neg = bool(negs.anywhere and negs.anywhere.search(cl))
            out.append(Candidate(
                value=canonical(rule.pattern, m, as_found=rule.as_found), raw=m.group(0),
                source=SRC_REF, page=_page_of(m.group(0), pages),
                labelled=bool(labels.ends and labels.ends.search(cl)) and not neg,
                negated=neg, label=label, context=f"{label}: {value}"[:90],
            ))
    for m in rx.finditer(title or ""):
        out.append(Candidate(
            value=canonical(rule.pattern, m, as_found=rule.as_found), raw=m.group(0),
            source=SRC_TITLE, page=None, labelled=False, negated=False, context=title[:90],
        ))
    return out


# ── Deciding ──────────────────────────────────────────────────────────────────

FOUND, AMBIGUOUS, NO_MATCH = "found", "ambiguous", "no_match"


@dataclass
class Decision:
    outcome: str
    values: list[str] = field(default_factory=list)
    #: Why: the step that decided, and for each value where it was found.
    reason: str = ""
    evidence: list[Candidate] = field(default_factory=list)

    @property
    def value(self) -> str:
        return ", ".join(self.values)


# ── Where on the page ────────────────────────────────────────────────────────
#
# A band of a page ("page 1, 0–33 % from the top") is checked on the PDF's own
# text layer — the producer's, or the OCR layer Paperless put into a scan's
# archive PDF. The sidecar's text has no positions. A value whose position is
# not found is not taken: a band is the user's statement of where the value
# is, and a guess would break it.

REGION_ANY = 0
REGION_LAST = -1


def has_region(rule: Rule) -> bool:
    r = rule.region or {}
    return bool(r) and (int(r.get("page") or 0) != REGION_ANY or float(r.get("top") or 0) > 0
                        or float(r.get("bottom") if r.get("bottom") is not None else 100) < 100)


def region_page(rule: Rule, page_count: int) -> int | None:
    """The one page the band is on, or None for every page."""
    n = int((rule.region or {}).get("page") or 0)
    if n == REGION_LAST:
        return page_count or None
    return n if n > 0 else None


def in_band(rule: Rule, y: float) -> bool:
    r = rule.region or {}
    top = float(r.get("top") or 0) / 100
    bottom = float(r.get("bottom") if r.get("bottom") is not None else 100) / 100
    return top - 1e-9 <= y <= bottom + 1e-9


def positions(rule: Rule, words: list) -> dict[str, list[float]]:
    """Every value of the rule's pattern on one page's text layer → the
    heights (centre, fraction of the page) where it is printed. `words`: the
    layer in reading order, each with `.text` and `.box` (x, y, w, h)."""
    joined, starts = "", []
    for w in words:
        starts.append(len(joined))
        joined += w.text + " "
    out: dict[str, list[float]] = {}
    try:
        rx = compile_pattern(rule.pattern)
    except re.error:
        return out
    for m in rx.finditer(joined):
        s, e = m.span()
        idx = [i for i, st in enumerate(starts) if st < e and st + len(words[i].text) > s]
        if not idx:
            continue
        b = words[idx[0]].box
        out.setdefault(_key(canonical(rule.pattern, m, as_found=rule.as_found)), []).append(
            b[1] + b[3] / 2)
    return out


def _fallback_y(raw: str, words: list) -> float | None:
    """The OCR layer spells a value another way than the vision text did:
    the citations' forgiving lookup, first occurrence."""
    from services.fact_check import word_spans

    idx = word_spans(raw, [w.text for w in words])
    if not idx:
        return None
    b = words[idx[0]].box
    return b[1] + b[3] / 2


def region_filter(rule: Rule, cands: list[Candidate], words_by_page: dict[int, list],
                  page_count: int) -> tuple[list[Candidate], str]:
    """The candidates printed inside the band, and why none is when none is:
    "not in the region" or "position not found"."""
    page = region_page(rule, page_count)
    kept: list[Candidate] = []
    unknown = False
    cache: dict[int, dict[str, list[float]]] = {}
    for c in cands:
        if c.source == SRC_TITLE or not c.page or (page is not None and c.page != page):
            continue
        words = words_by_page.get(c.page)
        if not words:
            unknown = True
            continue
        if c.page not in cache:
            cache[c.page] = positions(rule, words)
        ys = cache[c.page].get(_key(c.value))
        if not ys:
            y = _fallback_y(c.raw, words)
            ys = [y] if y is not None else []
        if not ys:
            unknown = True
        elif any(in_band(rule, y) for y in ys):
            kept.append(c)
    why = "" if kept else ("position not found" if unknown else "not in the region")
    return kept, why


def _key(v: str) -> str:
    from services.custom_fields import match_key

    return match_key(v)


def _distinct(cands: list[Candidate]) -> list[str]:
    seen: dict[str, str] = {}
    for c in cands:
        seen.setdefault(_key(c.value), c.value)
    return list(seen.values())


def decide(rule: Rule, cands: list[Candidate]) -> Decision:
    """The document's value — or nothing, and why.

    `own`: the first step that gives exactly one distinct value wins —
    labelled matches (not with label `off`); then, unless labels are
    required, a value in the title; then the document's only value. Two
    values at a step is ambiguous: nothing is written. No step looks at a
    page's position — where a document prints its own number is the
    document's business, not something a rule can assume.
    `all`: every distinct value, mentions only with `include_mentions`."""
    if not cands:
        return Decision(NO_MATCH, reason="no match")
    if rule.takes == TAKES_ALL:
        use = [c for c in cands if rule.include_mentions or not c.negated]
        if rule.label_mode == LABEL_REQUIRED:
            use = [c for c in use if c.labelled or (rule.include_mentions and c.negated)]
        vals = _distinct(use)
        if not vals:
            return Decision(NO_MATCH, reason="only mentions" if cands else "no match")
        return Decision(FOUND, values=vals, reason="all values", evidence=use)

    own = [c for c in cands if not c.negated]
    steps: list[tuple[str, list[Candidate]]] = []
    if rule.label_mode != LABEL_OFF:
        steps.append(("labelled", [c for c in own if c.labelled]))
    if rule.label_mode != LABEL_REQUIRED:
        steps.append(("in the title", [c for c in own if c.source == SRC_TITLE]))
        steps.append(("only value", own))
    for why, group in steps:
        vals = _distinct(group)
        if len(vals) == 1:
            return Decision(FOUND, values=vals, reason=why,
                            evidence=[c for c in group if _key(c.value) == _key(vals[0])])
        if len(vals) > 1:
            return Decision(AMBIGUOUS, values=vals, reason=why, evidence=group)
    if not own:
        return Decision(NO_MATCH, reason="only mentions", evidence=cands)
    return Decision(NO_MATCH, reason="no labelled match", evidence=own)


# ── Field types ───────────────────────────────────────────────────────────────


class Unfit(ValueError):
    """The value cannot be stored in this field (too long, not a number, no
    such option) — reported, never forced."""


def _one(readings: set, what: str):
    if len(readings) != 1:
        raise Unfit(f"{what}: {'no' if not readings else 'more than one'} reading")
    return next(iter(readings))


def to_api(value: str, fdef) -> object:
    """The value as Paperless stores it in a field of `fdef`'s type."""
    from services import custom_fields as cf
    from services.fact_check import _date_readings, _number_readings, _word_date

    kind = fdef.data_type
    v = value.strip()
    if kind in (cf.STRING, cf.URL):
        if len(v) > cf.STRING_MAX:
            raise Unfit(f"longer than {cf.STRING_MAX} characters")
        return v
    if kind == cf.LONGTEXT:
        return v
    if kind in (cf.INTEGER, cf.FLOAT, cf.MONETARY):
        cur = ""
        m = re.search(r"(?i)\b(EUR|USD|CHF|GBP|PLN)\b|[€$£]", v)
        if m:
            cur = {"€": "EUR", "$": "USD", "£": "GBP"}.get(m.group(0), m.group(0).upper())
        num_txt = re.sub(r"(?i)\b(EUR|USD|CHF|GBP|PLN)\b|[€$£\s]", "", v)
        neg = num_txt.startswith("-")
        n: Decimal = _one(_number_readings(num_txt.lstrip("-+")), "number")
        n = -n if neg else n
        if kind == cf.INTEGER:
            if n != n.to_integral_value():
                raise Unfit("not a whole number")
            return int(n)
        if kind == cf.FLOAT:
            return float(n)
        return f"{(cur or fdef.default_currency or '').upper()}{n.quantize(Decimal('0.01'))}"
    if kind == cf.DATE:
        return _one(_date_readings(v) or _word_date(v), "date")
    if kind == cf.BOOLEAN:
        return True
    if kind == cf.SELECT:
        oid = fdef.option_id(v)
        if oid is None:
            raise Unfit("no such option")
        return int(oid) if oid.isdigit() else oid
    raise Unfit(f"field type {kind} is not filled by rules")


#: Field types a rule can fill.
FILLABLE = ("string", "longtext", "url", "integer", "float", "monetary", "date", "boolean", "select")
#: Types that take several values (`takes = all`).
MULTI = ("string", "longtext")


def same_value(api_value: object, current: object, fdef) -> bool:
    """Whether Paperless' current value is the one written (number formats
    and money as stored may differ from what was sent)."""
    if current is None:
        return api_value is None
    if fdef.data_type in ("float", "integer"):
        try:
            return float(api_value) == float(current)
        except (TypeError, ValueError):
            return False
    if fdef.data_type == "monetary":
        from services.custom_fields import money_parts

        a, b = money_parts(api_value), money_parts(current)
        try:
            return a[0] == b[0] and Decimal(a[1]) == Decimal(b[1])
        except Exception:  # noqa: BLE001
            return False
    return str(api_value) == str(current)
