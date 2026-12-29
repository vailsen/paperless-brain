"""The inbox's judgement, without I/O (docs/inbox-triage-plan.md): what the
sources say about a document, checked in code and merged per field.

A source is Paperless (its own suggestions), the archive (the nearest read
documents) or the AI (the ingestion model). An *option* is one value with the
sources that name it. Two sources agreeing preselect it; a value only one
names is preselected only where nothing else speaks and the checks pass.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

PAPERLESS, ARCHIVE, AI, RULE = "paperless", "archive", "ai", "rule"

#: field → the plural Paperless and the name lists use.
KINDS = {"correspondent": "correspondents", "document_type": "document_types",
         "storage_path": "storage_paths", "tags": "tags"}
SINGLE = ("correspondent", "document_type", "storage_path")
#: Kinds a model may propose a new name for; the permission each needs.
ADD_PERMISSION = {"correspondent": "add_correspondent", "document_type": "add_documenttype",
                  "tags": "add_tag"}
NAME_MAX = 128   # Paperless' limit for a name
#: A new type or tag is a label, not a description of the document.
LABEL_WORDS, LABEL_MAX = 2, 40

#: A neighbours' vote counts from this share of the weight, by two documents or more.
VOTE_SHARE = 0.5
VOTE_MIN_DOCS = 2
SIMILAR_OVERLAP = 0.6
SIMILAR_MAX = 3


# ── names ─────────────────────────────────────────────────────────────────────


def norm(name: str) -> str:
    """A name without case, spaces and punctuation: what "exact" means here."""
    t = unicodedata.normalize("NFKC", name or "").casefold()
    return "".join(c for c in t if c.isalnum())


def _tokens(name: str) -> set[str]:
    t = unicodedata.normalize("NFKC", name or "").casefold()
    return {w for w in re.findall(r"[^\W_]+", t) if len(w) > 1}


def is_label(name: str) -> bool:
    """Short enough for a new document type or tag (a model likes to describe)."""
    return len(name.split()) <= LABEL_WORDS and len(name) <= LABEL_MAX


def exact(name: str, names: dict[int, str]) -> int | None:
    """The existing object with this name; the same spelling wins over a
    merely equal one."""
    same = [i for i, n in names.items() if n == name]
    if same:
        return same[0]
    want = norm(name)
    hits = [i for i, n in names.items() if want and norm(n) == want]
    return min(hits) if hits else None


def similar(name: str, names: dict[int, str]) -> list[int]:
    """Existing objects a new name may mean: one contains the other, or most
    words of the shorter one are shared. A word many names carry ("GmbH")
    tells nothing. Offered to the user, never merged."""
    want, words = norm(name), _tokens(name)
    common = {w for w, n in Counter(w for x in names.values() for w in _tokens(x)).items()
              if n >= max(3, len(names) * 0.05)}
    scored = []
    for i, other in names.items():
        o = norm(other)
        if not want or not o or o == want:
            continue
        if min(len(o), len(want)) >= 4 and (o in want or want in o):
            scored.append((1.0, i))
            continue
        a, b = words - common, _tokens(other) - common
        if a and b:
            share = len(a & b) / min(len(a), len(b))
            if share >= SIMILAR_OVERLAP:
                scored.append((share * 0.9, i))
    scored.sort(key=lambda x: (-x[0], names[x[1]]))
    return [i for _s, i in scored[:SIMILAR_MAX]]


# ── checks against the text ───────────────────────────────────────────────────


def line_with(text: str, start: int, limit: int = 160) -> str:
    s = text.rfind("\n", 0, start) + 1
    e = text.find("\n", start)
    line = " ".join(text[s:len(text) if e < 0 else e].split())
    if len(line) <= limit:
        return line
    at = max(0, min(start - s - limit // 2, len(line) - limit))
    return "…" + line[at:at + limit] + "…"


def find_date(iso: str, text: str) -> str | None:
    """The line the date is printed in, in any format; None when it is not."""
    from services.fact_check import Fact, find

    spans = find(Fact(0, len(iso), iso, "date"), text)
    return line_with(text, spans[0][0]) if spans else None


def find_name(name: str, text: str) -> str | None:
    """The line a name is printed in, whatever its case, spacing and
    punctuation (a letterhead broken over two lines too); None when it is
    not — "Uni" is not found in "Universal"."""
    parts = re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", name or ""))
    if not parts:
        return None
    text = unicodedata.normalize("NFKC", text or "")
    rx = r"(?<![^\W_])" + r"[\W_]*".join(re.escape(p) for p in parts) + r"(?![^\W_])"
    m = re.search(rx, text, re.I)
    return line_with(text, m.start()) if m else None


# ── the model's answer ────────────────────────────────────────────────────────


def parse_answer(raw: str) -> dict:
    """The JSON object in the model's answer. ValueError when there is none."""
    txt = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.S)
    a, b = txt.find("{"), txt.rfind("}")
    if a < 0 or b <= a:
        raise ValueError("no JSON in the answer")
    ans = json.loads(txt[a:b + 1])
    if not isinstance(ans, dict):
        raise ValueError("the answer is not an object")
    return ans


def _entry(x) -> tuple[str, bool, str]:
    if isinstance(x, str):
        return x.strip(), False, ""
    if not isinstance(x, dict):
        return "", False, ""
    name = x.get("name")
    reason = x.get("reason")
    return (" ".join(name.split()) if isinstance(name, str) else "", x.get("new") is True,
            " ".join(reason.split())[:300] if isinstance(reason, str) else "")


@dataclass
class Opinion:
    """One value a source names for a field."""

    source: str
    id: int | None = None     # an existing object
    name: str = ""            # a new one's name, or a date
    reason: str = ""
    extra: bool = False       # offered beside this source's answer, no vote

    @property
    def key(self) -> str:
        return f"id:{self.id}" if self.id is not None else f"new:{norm(self.name)}"


def ai_opinions(answer: dict, names: dict[str, dict[int, str]], text: str,
                can_add: set[str]) -> dict[str, list]:
    """The model's answer per field, checked: a name on the user's list is that
    object; any other counts only when marked new, when the user may add one,
    and — a correspondent — when the document prints it. `similar` holds the
    existing objects a new name may mean, per field."""
    out: dict[str, list] = {"similar": {}}
    for fld, kind in KINDS.items():
        raw = answer.get(fld)
        entries = raw if isinstance(raw, list) else [raw]
        if fld in SINGLE:
            entries = entries[:1]
        got: list[Opinion] = []
        have = names.get(kind) or {}
        for x in entries:
            name, is_new, reason = _entry(x)
            if not name or len(name) > NAME_MAX:
                continue
            oid = exact(name, have)
            if oid is None:
                if not is_new or fld not in ADD_PERMISSION:
                    continue
                if fld == "correspondent" and find_name(name, text) is None:
                    continue
                near = out["similar"].setdefault(fld, [])
                near += [i for i in similar(name, have) if i not in near]
                if fld not in can_add or not norm(name) or (fld != "correspondent" and not is_label(name)):
                    continue
            op = Opinion(AI, id=oid, name="" if oid is not None else name, reason=reason)
            if all(o.key != op.key for o in got):
                got.append(op)
            if fld == "document_type" and fld in can_add:
                got += _specific(x, oid, have, out["similar"], reason)
        out[fld] = got
    d = answer.get("date")
    value = d.get("value") if isinstance(d, dict) else d
    reason = _entry(d)[2]
    out["date"] = [Opinion(AI, name=iso, reason=reason)] if (iso := iso_date(value)) else []
    return out


def _specific(entry, oid: int | None, have: dict[int, str], near: dict, reason: str) -> list[Opinion]:
    """The more exact new type the model may name beside a general existing
    one. It is offered, never preselected; one that exists is not new."""
    name = entry.get("specific") if isinstance(entry, dict) else None
    name = " ".join(name.split()) if isinstance(name, str) else ""
    if oid is None or not norm(name) or not is_label(name) or exact(name, have) is not None:
        return []
    ids = near.setdefault("document_type", [])
    ids += [i for i in similar(name, have) if i not in ids]
    return [Opinion(AI, name=name, reason=reason, extra=True)]


def iso_date(value) -> str:
    from datetime import date

    m = re.match(r"\s*(\d{4}-\d{2}-\d{2})(?!\d)", str(value or ""))
    try:
        return date.fromisoformat(m.group(1)).isoformat() if m else ""
    except ValueError:
        return ""


# ── the archive's vote ────────────────────────────────────────────────────────


def neighbour_votes(neighbours: list[tuple[float, dict]], skip_tags: set[int]) -> dict[str, list[Opinion]]:
    """What the nearest documents are filed under. `neighbours`: (distance,
    {correspondent, document_type, storage_path: id or None, tags: [ids]}),
    each weighted by how close it is to the closest."""
    out: dict[str, list[Opinion]] = {f: [] for f in KINDS}
    if not neighbours:
        return out
    best = max(min(d for d, _m in neighbours), 1e-6)
    weighted = [((best / max(d, best)) ** 2, m) for d, m in neighbours]
    total = sum(w for w, _m in weighted)
    for fld in KINDS:
        votes: dict[int, float] = {}
        docs: Counter = Counter()
        for w, m in weighted:
            v = m.get(fld)
            for i in (v or []) if fld == "tags" else ([v] if v is not None else []):
                votes[i] = votes.get(i, 0.0) + w
                docs[i] += 1
        for i, w in sorted(votes.items(), key=lambda x: -x[1]):
            if i in skip_tags and fld == "tags":
                continue
            if w / total >= VOTE_SHARE and docs[i] >= VOTE_MIN_DOCS:
                out[fld].append(Opinion(ARCHIVE, id=i, reason=f"{docs[i]}/{len(neighbours)}"))
                if fld != "tags":
                    break
    return out


# ── merging ───────────────────────────────────────────────────────────────────


@dataclass
class Merged:
    """One field on the card. `options`: {key, id, name, sources, reasons,
    passage, unchecked}; `pick`: the preselected key ("" = as it is now);
    `agreed`: whether two sources stand behind the pick; `similar`: ids."""

    options: list[dict] = field(default_factory=list)
    pick: str = ""
    picks: list[str] = field(default_factory=list)   # tags
    agreed: bool = False
    similar: list[int] = field(default_factory=list)

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def _options(opinions: list[Opinion], names: dict[int, str], rejected: set[str]) -> list[dict]:
    out: dict[str, dict] = {}
    for op in opinions:
        if op.id is not None and op.id not in names:
            continue   # not visible to this user (Paperless caches its suggestions for everyone)
        if op.key in rejected:
            continue
        o = out.setdefault(op.key, {"key": op.key, "id": op.id, "name": names.get(op.id, op.name),
                                    "sources": [], "reasons": {}, "passage": "", "unchecked": False,
                                    "extra": op.extra})
        if op.source not in o["sources"]:
            o["sources"].append(op.source)
        if op.reason:
            o["reasons"].setdefault(op.source, op.reason)
    return sorted(out.values(), key=lambda o: -len(o["sources"]))


def _single_pick(options: list[dict], has_current: bool) -> tuple[str, bool]:
    """(key, agreed). Two sources behind one value win; a lone opinion only
    where no other value is named and nothing is set yet."""
    options = [o for o in options if not o.get("extra")]
    ok = [o for o in options if not o["unchecked"]]
    top = [o for o in ok if len(o["sources"]) >= 2]
    if top:
        n = len(top[0]["sources"])
        best = [o for o in top if len(o["sources"]) == n]
        return (best[0]["key"], True) if len(best) == 1 else ("", False)
    if len(options) == 1 and ok and not has_current:
        return ok[0]["key"], False
    return "", False


def merge_single(opinions: list[Opinion], names: dict[int, str], current: int | None, *,
                 text: str = "", rejected: set[str] = frozenset(), similar_ids: list[int] = ()) -> Merged:
    opts = _options(opinions, names, rejected)
    for o in opts:
        o["passage"] = find_name(o["name"], text) or ""
    pick, agreed = _single_pick(opts, current is not None)
    return Merged(opts, pick, agreed=agreed, similar=[i for i in similar_ids if i in names])


def merge_date(opinions: list[Opinion], *, text: str, rejected: set[str] = frozenset()) -> Merged:
    """The current date does not hold a lone opinion back: Paperless always
    sets one, the first date in the text or the day of the upload."""
    by: dict[str, dict] = {}
    for op in opinions:
        key = op.name
        if not key or key in rejected:
            continue
        o = by.setdefault(key, {"key": key, "id": None, "name": key, "sources": [], "reasons": {},
                                "passage": "", "unchecked": False})
        if op.source not in o["sources"]:
            o["sources"].append(op.source)
        if op.reason:
            o["reasons"].setdefault(op.source, op.reason)
    opts = sorted(by.values(), key=lambda o: -len(o["sources"]))
    for o in opts:
        line = find_date(o["key"], text)
        o["passage"], o["unchecked"] = line or "", line is None
    pick, agreed = _single_pick(opts, False)
    return Merged(opts, pick, agreed=agreed)


def merge_tags(opinions: list[Opinion], names: dict[int, str], current: set[int], *,
               skip: set[int] = frozenset(), rejected: set[str] = frozenset(),
               similar_ids: list[int] = ()) -> Merged:
    """Tags are a set: what the document has stays, a proposed one joins it
    when two sources name it."""
    opts = [o for o in _options(opinions, names, rejected)
            if o["id"] not in skip and o["id"] not in current]
    picks = [o["key"] for o in opts if len(o["sources"]) >= 2]
    return Merged(opts, picks=picks, agreed=len(picks) == len(opts),
                  similar=[i for i in similar_ids if i in names and i not in current])


# ── what may be accepted without a look ───────────────────────────────────────


def all_agree(rec: dict) -> bool:
    """Whether every field of an analysed document was decided by agreement:
    correspondent, type and date each by two sources, no tag or storage path
    left open, no new object, no field rule's value in doubt."""
    f = rec.get("fields") or {}
    if rec.get("stage") != "done" or rec.get("ai_error"):
        return False
    if not all((f.get(k) or {}).get("agreed") and f[k].get("pick") for k in ("correspondent", "document_type", "date")):
        return False
    if (f.get("storage_path") or {}).get("options") and not f["storage_path"].get("agreed"):
        return False
    if not (f.get("tags") or {}).get("agreed", True):
        return False
    picks = [f[k]["pick"] for k in SINGLE if f.get(k)] + list((f.get("tags") or {}).get("picks") or [])
    if any(p.startswith("new:") for p in picks):
        return False
    return all(r["status"] not in ("ambiguous", "unfit") for r in rec.get("rules") or [])
