# services/glossary.py

"""The user's glossary: abbreviations and in-house terms, one Markdown file.

**The file is the glossary** — `<vault>/<memory folder>/Glossary.md`, one term
per line, editable in Obsidian or the note editor like any note:

    - **DWP**: Druckwechselprüfung (#956)

Code reads only lines in that pattern; headings and notes around them are the
user's. The file is *not* a memory fact: one embedding for two hundred terms
would match nothing, so `vault.sync` leaves it out of the index
(`is_glossary_path`). It is looked up by exact match instead.

**Where it helps — the model meeting a term, not the user typing one:**

- a chat tool result (a document's text, a search hit) that contains a term
  gets one line per term appended (`annotate`), marked as the glossary's, not
  the document's words;
- ingestion: a born-digital page whose text holds a term gets it as reading
  help in the page prompt, and the document summary is written knowing the
  terms (`pipelines.ingest`). page_text stays verbatim.

**Suggestions come from the user's own documents** (`scan`, code only, no
model): terms a document defines itself ("Maximum-Likelihood (MLH)",
Schwartz–Hearst), and abbreviations that recur without a definition, for the
user to fill in. They live in app data (`data/glossary/<user>.json`), never in
the file: only the user's "Add" writes a line, a rejected term never returns,
and a hand edit of the file is never overwritten. The scan reads only sidecars
of documents the user can open.

**Sharing is off by default** (`common: true` in the file's frontmatter turns it
on). Shared terms are added to every other user's lookups at use time, never
copied, without their source documents; a user's own term wins over a shared
one with the same name. Ingestion uses the document owner's glossary plus the
shared ones — the sidecar is read by everyone who can open the document.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

from config.settings import settings

log = logging.getLogger(__name__)

FILE_NAME = "Glossary.md"

#: A recurring abbreviation without a definition is suggested from this many documents.
UNKNOWN_MIN_DOCS = 2
#: Sources kept per suggestion, suggestions kept per user.
MAX_SOURCES = 5
MAX_SUGGESTIONS = 300
#: Terms appended to one tool result at most.
MAX_ANNOTATIONS = 12
#: An explanation is stored up to this length, and sent to the chat model up to
#: `EXPLAIN_CHARS`: the glossary lines go along with every document tool result.
MAX_EXPLANATION = 600
EXPLAIN_CHARS = 300

_LINE_RE = re.compile(r"^\s*[-*+]\s+\*\*(?P<term>[^*]+?)\*\*\s*[:—–]\s*(?P<meaning>.+?)\s*$")
# An explanation is the indented line under its term (Obsidian shows it as part
# of the list item); any other line ends the entry.
_EXPLAIN_RE = re.compile(r"^[ \t]{2,}(?![-*+]\s)(?P<text>\S.*?)\s*$")
_SOURCES_RE = re.compile(r"\s*\((#\d+(?:\s*,\s*#\d+)*)\)\s*$")

TEMPLATE = """---
common: false
---
# Glossary

Abbreviations and terms of your documents, one per line: `- **TERM**: meaning`,
optionally followed by an indented line that explains it.
PaperlessBrain explains them to the model wherever they appear in a document.

"""


@dataclass
class Term:
    term: str
    meaning: str
    sources: list[int] = field(default_factory=list)
    owner: str = ""  # set for a term shared by another user
    explanation: str = ""  # the user's own words: what it is, beyond its long form

    def line(self) -> str:
        src = f" ({', '.join(f'#{i}' for i in self.sources)})" if self.sources else ""
        return f"- **{self.term}**: {self.meaning}{src}"

    def lines(self) -> list[str]:
        """The entry as written in the file: its line, and the explanation below."""
        out = [self.line()]
        if self.explanation:
            out.append(f"  {self.explanation}")
        return out


def _entry_end(lines: list[str], i: int) -> int:
    """The index after the entry that starts at `lines[i]` (its explanation lines)."""
    j = i + 1
    while j < len(lines) and _EXPLAIN_RE.match(lines[j]):
        j += 1
    return j


def _clean_explanation(text: str) -> str:
    return " ".join((text or "").split())[:MAX_EXPLANATION]


# ── The file ──────────────────────────────────────────────────────────────────


def rel_path() -> str:
    return f"{settings.brain_subfolder}/{FILE_NAME}"


def is_glossary_path(rel: Path) -> bool:
    """The glossary file, relative to the vault root — never indexed."""
    return rel.parts == (settings.brain_subfolder, FILE_NAME)


def file_path(user: str) -> Path:
    from vault.paths import brain_path

    return brain_path(user) / FILE_NAME


def key(term: str) -> str:
    return " ".join(term.split()).casefold()


def parse(text: str) -> list[Term]:
    out: list[Term] = []
    seen: set[str] = set()
    lines = (text or "").splitlines()
    for i, line in enumerate(lines):
        m = _LINE_RE.match(line)
        if not m:
            continue
        explanation = " ".join(
            _EXPLAIN_RE.match(ln).group("text") for ln in lines[i + 1:_entry_end(lines, i)]
        )
        term = " ".join(m.group("term").split())
        meaning = m.group("meaning")
        sources: list[int] = []
        sm = _SOURCES_RE.search(meaning)
        if sm:
            sources = [int(x) for x in re.findall(r"\d+", sm.group(1))]
            meaning = meaning[: sm.start()].strip()
        if term and meaning and key(term) not in seen:
            seen.add(key(term))
            out.append(Term(term, meaning, sources, explanation=explanation))
    return out


def is_shared(text: str) -> bool:
    from vault.note_text import properties, split_note

    return properties(split_note(text or "").fm_raw).get("common") is True


_cache: dict[str, tuple[tuple[float, int], list[Term], bool]] = {}
_cache_lock = threading.Lock()


def read(user: str) -> tuple[list[Term], bool]:
    """(terms, shared) of `user`'s glossary; ([], False) without a file."""
    if not user:
        return [], False
    p = file_path(user)
    try:
        st = p.stat()
    except OSError:
        return [], False
    sig = (st.st_mtime, st.st_size)
    with _cache_lock:
        hit = _cache.get(user)
        if hit and hit[0] == sig:
            return list(hit[1]), hit[2]
    try:
        text = p.read_text(encoding="utf-8")
    except OSError:
        return [], False
    terms, shared = parse(text), is_shared(text)
    with _cache_lock:
        _cache[user] = (sig, terms, shared)
    return list(terms), shared


def _users() -> list[str]:
    root = Path(settings.vault_root)
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    out = []
    for p in entries:
        if p.name.startswith(".") or p.is_symlink():
            continue
        try:
            if p.is_dir():
                out.append(p.name)
        except OSError:
            continue
    return sorted(out)


def shared_terms(exclude: str = "") -> list[Term]:
    """Terms of every glossary its owner shares, `exclude`'s own left out.
    Without their sources: another user may not open those documents."""
    out: list[Term] = []
    for owner in _users():
        if owner == exclude:
            continue
        try:
            terms, shared = read(owner)
        except Exception:  # one unreadable vault must not hide the rest
            log.warning("[glossary] could not read %s's glossary", owner, exc_info=True)
            continue
        if shared:
            out.extend(Term(t.term, t.meaning, [], owner, t.explanation) for t in terms)
    return out


def terms_for(user: str | None) -> list[Term]:
    """What a lookup uses: `user`'s own terms, then the shared ones it lacks.
    Two shared meanings of one term are both kept."""
    own = read(user)[0] if user else []
    have = {key(t.term) for t in own}
    out = list(own)
    seen_shared: set[tuple[str, str]] = set()
    for t in shared_terms(exclude=user or ""):
        k = (key(t.term), t.meaning.casefold())
        if key(t.term) in have or k in seen_shared:
            continue
        seen_shared.add(k)
        out.append(t)
    return out


async def _write(user: str, edit) -> None:
    """Apply `edit(text) -> text` to the file, creating it from the template."""
    import asyncio

    from vault import notes
    from vault.locks import get_user_lock
    from vault.paths import atomic_write_text, ensure_vault_dir

    p = file_path(user)

    def _ensure() -> None:
        if not p.exists():
            ensure_vault_dir(p.parent)
            atomic_write_text(p, TEMPLATE)

    async with get_user_lock(user):
        await asyncio.to_thread(_ensure)
    snap = await notes.read_note(user, rel_path())
    new = edit(snap.text)
    if new != snap.text:
        await notes.save_note(user, rel_path(), new, expected_sha=snap.sha, base_text=snap.text)
    with _cache_lock:
        _cache.pop(user, None)


async def set_term(user: str, term: str, meaning: str, sources: list[int] | None = None,
                   explanation: str | None = None) -> None:
    """Add a term, or replace the entry that has it. Only that entry (its line
    and its explanation) changes; everything else in the file stays byte for
    byte. `sources=None` keeps the entry's sources, `explanation=None` its
    explanation ("" removes it)."""
    term, meaning = " ".join(term.split()), " ".join(meaning.split())
    if not term or not meaning:
        raise ValueError("term and meaning are required")

    def edit(text: str) -> str:
        lines = text.split("\n")
        for i, line in enumerate(lines):
            m = _LINE_RE.match(line)
            if m and key(m.group("term")) == key(term):
                end = _entry_end(lines, i)
                old = parse("\n".join(lines[i:end]))
                old_t = old[0] if old else Term(term, meaning)
                new = Term(
                    term, meaning,
                    old_t.sources if sources is None else list(sources)[:MAX_SOURCES],
                    explanation=old_t.explanation if explanation is None else _clean_explanation(explanation),
                )
                lines[i:end] = new.lines()
                return "\n".join(lines)
        new = Term(term, meaning, list(sources or [])[:MAX_SOURCES],
                   explanation=_clean_explanation(explanation or ""))
        body = text if text.endswith("\n") else text + "\n"
        return body + "\n".join(new.lines()) + "\n"

    await _write(user, edit)


async def remove_term(user: str, term: str) -> None:
    def edit(text: str) -> str:
        lines = text.split("\n")
        for i, ln in enumerate(lines):
            if (m := _LINE_RE.match(ln)) and key(m.group("term")) == key(term):
                del lines[i:_entry_end(lines, i)]
                break
        return "\n".join(lines)

    await _write(user, edit)


async def set_shared(user: str, shared: bool) -> None:
    from vault.note_text import NoteText, apply_edits, join_note, split_note

    def edit(text: str) -> str:
        note = split_note(text)
        fm = apply_edits(note.fm_raw, set_={"common": bool(shared)})
        if note.fm_raw is None:
            return f"---\n{fm}---\n{note.body}" if fm else note.body
        return join_note(NoteText(fm, note.body, note.open_fence, note.close_fence))

    await _write(user, edit)


# ── Lookup ────────────────────────────────────────────────────────────────────


def _pattern(term: str) -> re.Pattern:
    # An abbreviation is matched as written (DWP, not "dwp" in a word); a term
    # with lowercase letters in any case.
    flags = 0 if term.upper() == term else re.IGNORECASE
    body = r"\s+".join(re.escape(w) for w in term.split())
    return re.compile(rf"(?<![\w-]){body}(?![\w-])", flags)


def find(text: str, terms: list[Term]) -> list[Term]:
    """The terms that occur in `text`, in glossary order."""
    if not text or not terms:
        return []
    return [t for t in terms if _pattern(t.term).search(text)]


def _short(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(",;:") + " …"


def lines_for(text: str, terms: list[Term], limit: int = MAX_ANNOTATIONS, *, explain: bool = False) -> str:
    """`TERM = meaning` lines for the terms in `text`, "" for none. `explain`
    adds the user's explanation — for the chat model only: ingestion would
    carry it into the summary as if the document said it."""
    hits = find(text, terms)[:limit]
    return "\n".join(
        f"- {t.term} = {t.meaning}"
        + (f" — {_short(t.explanation, EXPLAIN_CHARS)}" if explain and t.explanation else "")
        for t in hits
    )


def annotate(text: str, user: str | None) -> str:
    """A tool result with the glossary terms it contains explained below it."""
    try:
        lines = lines_for(text, terms_for(user), explain=True)
    except Exception:  # noqa: BLE001 — a glossary must never break a tool
        log.warning("[glossary] lookup failed", exc_info=True)
        return text
    if not lines:
        return text
    return (
        f"{text}\n\nGlossary (from the user's glossary, not the document's words — "
        f"cite the document, never this):\n{lines}"
    )


# ── Suggestions ───────────────────────────────────────────────────────────────

# Letters only: "KW49" is a calendar week, "M8" a thread size.
_SHORT_RE = re.compile(r"(?<![\w-])([A-ZÄÖÜ][A-ZÄÖÜ&/]{1,7})(?![\w-])")
_PAREN_RE = re.compile(r"\(([^()]{2,80})\)")
_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)
_ROMAN_RE = re.compile(r"^[IVXLCDM]+$")
#: Capitals that are no abbreviation worth explaining.
STOP = frozenset("""
AG KG OHG GMBH UG EV EU EUR USD CHF GBP PLN DE EN FR IT ES US USA UK PDF JPG PNG
HTTP HTTPS URL WWW EMAIL IBAN BIC SWIFT NR TEL FAX MOBIL OK NO ID PLZ VAT UST MWST
CO LTD INC SA BV AB OY PS CC BCC RE AW FW TOP II III IV VI VII VIII IX XI XII
XL XXL XS S M L XS MM CM KM KG MG ML KW KWH PS DIN ISO EN ABC ZB BZW USW INKL EXKL
CA GGF NN TBD AM PM UTC MEZ MESZ CET CEST QR
""".split())


def _is_short_form(s: str) -> bool:
    s = s.strip()
    letters = sum(c.isalpha() for c in s)
    return (
        2 <= len(s) <= 10 and " " not in s and letters >= 2 and s[0].isalnum()
        and sum(c.isupper() for c in s) >= 2
    )


def best_long_form(short: str, long: str) -> str | None:
    """Schwartz & Hearst (2003): the shortest end of `long` whose letters spell
    `short` in order, its first letter at the start of a word."""
    s = [c.lower() for c in short if c.isalnum()]
    lf = long
    s_i, l_i = len(s) - 1, len(lf) - 1
    while s_i >= 0:
        c = s[s_i]
        while l_i >= 0 and (
            lf[l_i].lower() != c
            or (s_i == 0 and l_i > 0 and lf[l_i - 1].isalnum())
        ):
            l_i -= 1
        if l_i < 0:
            return None
        l_i -= 1
        s_i -= 1
    start = lf.rfind(" ", 0, l_i + 1) + 1
    out = lf[start:].strip(" ,;:-–")
    words = out.split()
    if not words or len(words) > min(len(s) + 5, len(s) * 2) or len(out) <= len(short):
        return None
    if short.lower() in out.lower().split():
        return None
    return out


def definitions(text: str) -> list[tuple[str, str]]:
    """(short, long) pairs the text defines: "long form (SHORT)" and
    "SHORT (long form)"."""
    out: list[tuple[str, str]] = []
    for m in _PAREN_RE.finditer(text or ""):
        inner = m.group(1).strip()
        before = text[max(0, m.start() - 120): m.start()].rstrip()
        if _is_short_form(inner):
            # "… Maximum-Likelihood (MLH)": the words before the bracket.
            tail = re.split(r"[.;:\n()]", before)[-1].strip()
            long = best_long_form(inner, tail)
            if long:
                out.append((inner, long))
        else:
            # "MLH (Maximum-Likelihood)": the word before the bracket.
            words = before.split()
            if words and _is_short_form(words[-1].strip(",:;")):
                short = words[-1].strip(",:;")
                long = best_long_form(short, inner)
                if long and long == inner.strip(" ,;:-–"):
                    out.append((short, long))
    return out


def _glued(text: str, a: int, b: int) -> bool:
    """A token joined to a word by a dot or slash: a card payment's merchant
    string ("CAP.MARKT.MU/MUSTERSTADT", "LIVE.SRL.SEMPLIFICATA/OLBIA") is shop
    and place names in capitals, not abbreviations."""
    before = a >= 2 and text[a - 1] in "./" and text[a - 2].isalnum()
    after = b + 1 < len(text) and text[b] in "./" and text[b + 1].isalnum()
    return before or after


def _abbreviations(text: str) -> set[str]:
    out = set()
    text = text or ""
    for m in _SHORT_RE.finditer(text):
        if _glued(text, m.start(1), m.end(1)):
            continue
        tok = m.group(1).strip("&/")
        if (
            len(tok) >= 2 and sum(c.isalpha() for c in tok) >= 2
            and tok.upper() == tok and tok not in STOP and not _ROMAN_RE.match(tok)
        ):
            out.add(tok)
    return out


@dataclass
class Suggestion:
    term: str
    meaning: str  # "" for an abbreviation nothing defines: the user fills it in
    sources: list[int]
    docs: int = 1

    @property
    def defined(self) -> bool:
        return bool(self.meaning)


def suggest(texts: dict[int, str], known: set[str], rejected: set[str],
            limit: int | None = MAX_SUGGESTIONS) -> list[Suggestion]:
    """Suggestions from `texts` (doc id → text): definitions first, then
    abbreviations recurring in `UNKNOWN_MIN_DOCS` documents without one.
    `known` and `rejected` are `key`s that are never suggested."""
    defined: dict[str, Suggestion] = {}
    seen_in: dict[str, list[int]] = {}
    spelled: dict[str, str] = {}
    lower_words: set[str] = set()
    for doc_id, text in sorted(texts.items()):
        for short, long in definitions(text):
            k = key(short)
            s = defined.get(k)
            if s is None:
                defined[k] = Suggestion(short, long, [doc_id])
            elif doc_id not in s.sources:
                s.docs += 1
                if len(s.sources) < MAX_SOURCES:
                    s.sources.append(doc_id)
        for tok in _abbreviations(text):
            spelled.setdefault(key(tok), tok)
            seen_in.setdefault(key(tok), []).append(doc_id)
        # A word that also appears in ordinary case is a heading in capitals
        # ("BERICHT"), not an abbreviation.
        lower_words.update(w.casefold() for w in _WORD_RE.findall(text or "") if not w.isupper())
    out = [s for k, s in defined.items() if k not in known and k not in rejected]
    have = {key(s.term) for s in out}
    unknown = []
    for k, docs in seen_in.items():
        if k in known or k in rejected or k in have or k in defined or k in lower_words:
            continue
        if len(docs) >= UNKNOWN_MIN_DOCS:
            unknown.append(Suggestion(spelled[k], "", docs[:MAX_SOURCES], len(docs)))
    out.sort(key=lambda s: (-s.docs, s.term.casefold()))
    unknown.sort(key=lambda s: (-s.docs, s.term.casefold()))
    return (out + unknown)[:limit] if limit else out + unknown


# ── Per-user suggestion store ─────────────────────────────────────────────────

_store_lock = threading.Lock()


def _store_path(user: str) -> Path:
    safe = re.sub(r"[^\w.-]", "_", user)
    return settings.app_path / "data" / "glossary" / f"{safe}.json"


def _load(user: str) -> dict:
    try:
        return json.loads(_store_path(user).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(user: str, data: dict) -> None:
    p = _store_path(user)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def pending(user: str) -> list[Suggestion]:
    """The suggestions still open — none the glossary already has."""
    with _store_lock:
        data = _load(user)
    known = {key(t.term) for t in read(user)[0]}
    rejected = set(data.get("rejected") or [])
    return [
        Suggestion(s["term"], s.get("meaning", ""), list(s.get("sources") or []), int(s.get("docs") or 1))
        for s in data.get("suggestions") or []
        if key(s.get("term", "")) not in known and key(s.get("term", "")) not in rejected
    ]


def reject(user: str, term: str) -> None:
    with _store_lock:
        data = _load(user)
        rejected = set(data.get("rejected") or [])
        rejected.add(key(term))
        data["rejected"] = sorted(rejected)
        _save(user, data)


def _sidecar_file(doc_id: int) -> Path:
    return settings.app_path / settings.extraction_sidecar_path / f"{doc_id}.json"


def _signature(ids: set[int]) -> str:
    import hashlib

    h = hashlib.sha256()
    for i in sorted(ids):
        try:
            st = _sidecar_file(i).stat()
        except OSError:
            continue
        h.update(f"{i}:{st.st_mtime_ns};".encode())
    return h.hexdigest()


def scan(user: str, visible_ids: set[int]) -> int:
    """Suggestions from the sidecars of the documents `user` can open — all of
    them, so the first scan covers the archive as it is. Skipped when nothing
    changed since the last one. Returns the number of open suggestions.
    CPU work: run it off the event loop."""
    sig = _signature(visible_ids)
    with _store_lock:
        data = _load(user)
    if data.get("signature") == sig:
        open_now = len(pending(user))
        # A capped list refills once half of it is done: the rest waited behind
        # the cap, and accepting or rejecting changes no document.
        if not (data.get("capped") and open_now <= MAX_SUGGESTIONS // 2):
            return open_now
    texts: dict[int, str] = {}
    for i in visible_ids:
        try:
            sc = json.loads(_sidecar_file(i).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        texts[i] = sc.get("full_text") or "\n".join(
            p.get("page_text") or "" for p in sc.get("pages") or []
        )
    known = {key(t.term) for t in read(user)[0]}
    rejected = set(data.get("rejected") or [])
    found = suggest(texts, known, rejected, limit=None)
    with _store_lock:
        data = _load(user)
        data["signature"] = sig
        data["capped"] = len(found) > MAX_SUGGESTIONS
        data["suggestions"] = [
            {"term": s.term, "meaning": s.meaning, "sources": s.sources, "docs": s.docs}
            for s in found[:MAX_SUGGESTIONS]
        ]
        _save(user, data)
    return len(pending(user))
