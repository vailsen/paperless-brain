"""Topic dossiers (architecture §4.4): one Markdown file per matter in the
user's `Dossiers/` folder — current state, a timeline with a document id per
entry, open questions, saved insights, research links.

Built once from the whole thread (app side, `deep_dive_app.dossier`), then
updated incrementally: a new document in the topic plus the existing dossier
gives the updated dossier, without re-reading everything. Bumping
`PROACTIVE_ANALYSIS_VERSION` rebuilds it. Code checks every timeline entry —
a date that does not parse or a document id outside the dossier's documents is
dropped — and sets `revisit_after` from the topic's interest weight.

Findings workspace (docs/findings-workspace.md):

- **The folder tree under `Dossiers/` is the dossier tree.** A dossier may sit
  in a subfolder; it is found by its `topic` key, never by its path.
- **Sections carry invisible anchors** (`<!-- pb:state -->` …) because the
  headings are translated.
- **Insights are code-owned**, like `research`: saved from a chat answer by
  the user, never edited or dropped by a rebuild. Their provenance comes from
  the turn's tool log (`app_ui/dossier_save.py`), never from a model.
- A dossier the user created by hand has `origin: user`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from proactive import clock
from proactive.paths import DOSSIERS, findings_root

log = logging.getLogger("proactive.dossiers")

_TL_RE = re.compile(r"^- (\d{4}-\d{2}-\d{2}) — (.*) — \[#(\d+)\]")
_ANCHOR_RE = re.compile(r"^<!-- pb:(\w+) -->\s*$")
_INSIGHT_RE = re.compile(r"^<!-- pb:insight (\{.*\}) -->\s*$")
_RESOLVED_RE = re.compile(r"^~~(.*)~~")
#: Folder depth shown in the tree (a binder shelf, not a file system).
MAX_DEPTH = 3
#: Shelves next to the tree, inside `Dossiers/`: archived dossiers, and the
#: record of deleted ones. Never part of the tree, never found by `load`.
ARCHIVE = "_Archive"
TRASH = "_Deleted"
SHELVES = (ARCHIVE, TRASH)
SECTION_KEYS = ("state", "timeline", "questions", "insights", "research")


@dataclass
class Insight:
    """One saved chat excerpt. `text`/`title` are the user's (after the merge
    round's preview); everything else is written by code."""

    insight_id: str
    created: str  # local ISO minute, "2026-11-02T14:03"
    title: str
    text: str
    evidence: str = "reasoning"  # documents | web | documents+web | reasoning
    conv_id: str = ""
    msg_index: int = -1
    model: str = ""
    expert: str = ""
    docs: list[dict] = field(default_factory=list)  # [{id, page}]
    web: list[dict] = field(default_factory=list)   # [{url, title}]
    merged_by: str = ""  # model of the merge round; "" = saved verbatim
    unsupported: list[str] = field(default_factory=list)  # numbers the check could not find
    answers: list[str] = field(default_factory=list)  # open questions this answered

    def meta(self) -> dict:
        d = {
            "id": self.insight_id, "created": self.created, "evidence": self.evidence,
            "conv": self.conv_id, "msg": self.msg_index, "model": self.model, "expert": self.expert,
            "docs": self.docs, "web": self.web, "merged_by": self.merged_by,
        }
        if self.unsupported:
            d["unsupported"] = self.unsupported
        if self.answers:
            d["answers"] = self.answers
        return d


@dataclass
class Dossier:
    topic: str
    doc_ids: list[int] = field(default_factory=list)
    current_state: str = ""
    timeline: list[dict] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)
    last_doc_id: int = 0
    analysis_version: int = 1
    revisit_after: str | None = None
    lang: str = "en"
    #: Research notes on this matter (Obsidian links into `PaperlessBrain
    #: Research/`), newest last — written by the deep dive, not by the model.
    research: list[str] = field(default_factory=list)
    #: Saved insights, newest first — code-owned (see module docstring).
    insights: list[Insight] = field(default_factory=list)
    #: Open questions an insight answered: `{question, insight}` — code-owned.
    resolved: list[dict] = field(default_factory=list)
    origin: str = "proactive"  # proactive | user
    label: str = ""  # display name of a hand-made dossier
    expert: str = ""  # default expert of the chat dock
    #: Documents the user added by hand — code-owned: a rebuild reads them and
    #: never drops them.
    added_docs: list[int] = field(default_factory=list)
    #: Questions the user removed — code-owned, so a rebuild cannot bring
    #: them back.
    dropped_questions: list[str] = field(default_factory=list)
    #: Lifecycle (see "Archive and trash" below) — code-owned.
    archived: str = ""          # date it went into the archive
    archived_from: str = ""     # its folder before
    closed_findings: dict = field(default_factory=dict)  # finding id → status the archive closed
    new_since_archive: list[int] = field(default_factory=list)
    deleted: str = ""           # date it went into the trash
    reset: str = ""             # … by "Reset": its documents were handed back to the worker
    #: Merge and move (see "Merge and move" below) — code-owned.
    aliases: list[str] = field(default_factory=list)      # topic keys merged into this one
    excluded_docs: list[int] = field(default_factory=list)  # moved or taken out: never back in
    merged_into: str = ""       # a trash record: the topic it was merged into
    #: Changed by hand since its last rebuild (documents added, moved, taken
    #: out, merged): the state is out of date. A rebuild clears it — by
    #: `from_result` not carrying it over; the night queues a rescan for it.
    stale: str = ""
    #: Documents of the matter the last rescan was given but could not read in
    #: (no longer readable, or older than its `RELOOK_MAX_DOCS` newest) —
    #: code-owned. Not "pending": a rescan would read them no better, and they
    #: kept the dossier under "Rescan pending" for good, rescan after rescan.
    rescanned_docs: list[int] = field(default_factory=list)
    #: What the user did with the matter's findings — a deadline marked done, a
    #: finding dismissed — code-owned (`sync_marks`): `{finding, title, status,
    #: by, on}`. Shown under the paragraph of the state they concern, so the
    #: dossier no longer reads "still to pay" after the user paid; a rebuild
    #: gets them as context and never drops them.
    marks: list[dict] = field(default_factory=list)
    pbrain_id: str = ""
    rel: str = ""
    sha: str = ""

    def existing_payload(self) -> dict:
        out = {
            "doc_ids": self.doc_ids, "current_state": self.current_state,
            "timeline": self.timeline, "open_questions": self.open_questions, "lang": self.lang,
        }
        if self.marks:
            # What the user settled since: the state must not say it is still open.
            out["user_marks"] = [f"{m.get('on', '')} {m.get('title', '')}: {MARK_STATUS.get(m.get('status'), m.get('status'))} "
                                 f"by the user" for m in self.marks]
        if self.insights:
            # Read-only context for the rebuild: the state may reflect what the
            # user saved, but the model cannot edit or drop an insight.
            out["saved_insights"] = [f"{i.created[:10]} {i.title}: {i.text[:300]}" for i in self.insights[:10]]
        return out

    @property
    def display(self) -> str:
        if self.label:
            return self.label
        from proactive.findings import topic_display

        return topic_display(self.topic, "", self.lang)

    @property
    def shelf(self) -> str:
        """Where the file lives: "" (the tree), `ARCHIVE` or `TRASH`."""
        if self.deleted or self.reset:
            return TRASH
        return ARCHIVE if self.archived else ""

    @property
    def folder(self) -> str:
        """Folder inside `Dossiers/` ("" = root), from the file's path."""
        parts = Path(self.rel).parts
        try:
            i = parts.index(DOSSIERS)
        except ValueError:
            return ""
        return "/".join(parts[i + 1:-1])


def _root(user: str) -> Path:
    return findings_root(user) / DOSSIERS


def _files(user: str, shelf: str = "") -> list[Path]:
    """The tree's dossier files — or, with `shelf`, the archive's / trash's."""
    d = _root(user) / shelf if shelf else _root(user)
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.rglob("*.md")):
        if p.name.endswith(".conflict.md") or p.is_symlink():
            continue
        parts = p.relative_to(d).parts
        if len(parts) > (1 if shelf else MAX_DEPTH + 1) or (not shelf and parts[0] in SHELVES):
            continue
        out.append(p)
    return out


def _topic_of(p: Path) -> str:
    try:
        head = p.read_text(encoding="utf-8")[:2000]
    except OSError:
        return ""
    m = re.search(r"^topic:\s*['\"]?([^'\"\n]+?)['\"]?\s*$", head, re.M)
    return m.group(1) if m else ""


def _path(user: str, topic: str, shelf: str = "") -> Path:
    """The file of a topic: wherever it sits in the tree (or on `shelf`); a
    new one at the root."""
    for p in _files(user, shelf):
        if _topic_of(p) == topic:
            return p
    return (_root(user) / shelf if shelf else _root(user)) / f"{topic}.md"


def _ref(doc: dict) -> str:
    from proactive.findings import paperless_link

    page = f" p{doc['page']}" if doc.get("page") else ""
    return f"[#{doc['id']}{page}]({paperless_link(doc['id'])})"


def render_insight(i: Insight, _=lambda s: s) -> str:
    when = i.created.replace("T", " ")[:16]
    lines = [f"### {when} — {i.title}", f"<!-- pb:insight {json.dumps(i.meta(), ensure_ascii=False)} -->",
             i.text.strip(), ""]
    src = [f"> pb-source: chat · {_('conversation')} `{i.conv_id[:8] or '-'}` · {when}"]
    who = " · ".join(x for x in (f"model: {i.model}" if i.model else "", f"expert: {i.expert}" if i.expert else "") if x)
    if who:
        src.append(f"> {who}")
    if i.docs:
        src.append(f"> {_('documents')}: " + " · ".join(_ref(d) for d in i.docs))
    if i.web:
        src.append("> web: " + " · ".join(w["url"] for w in i.web))
    check = _("evidence: {e}").format(e=i.evidence)
    if i.merged_by:
        check += " · " + _("merged by {m}").format(m=i.merged_by)
    if i.unsupported:
        check += " · " + _("unconfirmed numbers: {n}").format(n=", ".join(i.unsupported))
    src.append(f"> {check}")
    return "\n".join(lines + src)


# ── The user's marks (a finding marked done, dismissed) ───────────────────────

_MARK_RE = re.compile(r"<!-- pb:mark [\w-]+ -->")
#: Finding statuses a dossier records, and how the rebuild model is told.
MARK_STATUS = {"done": "marked done", "dismissed": "dismissed"}
_MARK_WORD_RE = re.compile(r"[^\W\d_]{4,}", re.UNICODE)
_MARK_NUM_RE = re.compile(r"\d[\d.,']*\d|\d")


def _strip_marks(text: str) -> str:
    """The state as the model wrote it: the code's mark lines taken out."""
    kept = "\n".join(ln for ln in text.splitlines() if not _MARK_RE.search(ln))
    return re.sub(r"\n{3,}", "\n\n", kept).strip("\n")


def _mark_tokens(text: str) -> tuple[set[str], set[str]]:
    words = {w.casefold() for w in _MARK_WORD_RE.findall(text)}
    nums = {re.sub(r"[.,']", "", n) for n in _MARK_NUM_RE.findall(text) if len(re.sub(r"\D", "", n)) >= 2}
    return words, nums


def mark_paragraph(paragraphs: list[str], mark: dict) -> int | None:
    """Index of the paragraph of the state a mark concerns: the one sharing
    the most with the finding's title and deadline — an amount or date counts
    triple. None when no paragraph shares a number or two words."""
    words, nums = _mark_tokens(f"{mark.get('title', '')} {mark.get('deadline', '')}")
    best, best_score = None, 0.0
    for i, para in enumerate(paragraphs):
        pw, pn = _mark_tokens(para)
        shared_nums, shared_words = len(nums & pn), len(words & pw)
        if not shared_nums and shared_words < 2:
            continue
        score = 3 * shared_nums + shared_words
        if score > best_score:
            best, best_score = i, score
    return best


def mark_line(mark: dict, _=lambda s: s) -> str:
    status = {"done": _("Marked done"), "dismissed": _("Dismissed")}.get(mark.get("status"), mark.get("status"))
    who = mark.get("by") or ""
    when = mark.get("on") or ""
    tail = ", ".join(x for x in (who, when) if x)
    return (f"> ✓ {status}: {mark.get('title', '')}" + (f" — {tail}" if tail else "")
            + f" <!-- pb:mark {mark.get('finding', '')} -->")


def with_marks(state: str, marks: list[dict], _=lambda s: s) -> str:
    """The state with each mark right under the paragraph it concerns; the
    rest at the end. Written by code on every write, so a rebuilt state gets
    them again."""
    if not marks:
        return state
    paras = [p for p in re.split(r"\n\s*\n", state) if p.strip()] if state else []
    under: dict[int, list[str]] = {}
    rest: list[str] = []
    for m in marks:
        i = mark_paragraph(paras, m)
        (under.setdefault(i, []) if i is not None else rest).append(mark_line(m, _))
    out = []
    for i, p in enumerate(paras):
        out.append(p + ("\n\n" + "\n".join(under[i]) if i in under else ""))
    if rest:
        out.append("\n".join(rest))
    return "\n\n".join(out)


def desired_mark(f) -> dict | None:
    """The mark a finding's current status asks for in its dossier, or None."""
    status = f.status if f.status in MARK_STATUS else None
    if status is None:
        return None
    on = (getattr(f, "status_changed", "") or "")[:10]
    m = {"finding": f.finding_id, "title": f.title, "status": status, "by": f.user, "on": on}
    if getattr(f, "deadline", None):
        m["deadline"] = str(f.deadline)
    return m


def _same_mark(a: dict | None, b: dict | None) -> bool:
    keys = ("finding", "status", "title")
    return (a is None) == (b is None) and (a is None or all(a.get(k) == b.get(k) for k in keys))


def mark_dossiers(user: str, f) -> list[Dossier]:
    """The dossiers a finding concerns: its topic's (a merged-in or renamed key
    resolved), and every dossier holding one of its documents — a deadline's
    topic comes from its document's analysis ("einkommensteuer-2024") and may
    not be the dossier's key ("steuererklaerung") while the letter is in it.
    And any dossier that carries a mark for it already, so a reopened finding's
    mark is taken back wherever it is."""
    out: dict[str, Dossier] = {}
    if f.topic:
        topic = resolve_topic(user, f.topic)
        d = load(user, topic) if topic else None
        if d is not None:
            out[d.topic] = d
    docs = set(f.doc_ids or [])
    for d in list_dossiers(user):
        if d.topic in out:
            continue
        mine = (set(d.doc_ids) | set(d.added_docs)) - set(d.excluded_docs)
        if (docs & mine) or any(m.get("finding") == f.finding_id for m in d.marks):
            out[d.topic] = d
    return list(out.values())


def mark_needed(user: str, f) -> list[Dossier]:
    """The dossiers whose mark for finding `f` is missing or out of date
    (empty: nothing to do — no dossier, or each already says so)."""
    want = desired_mark(f)
    return [d for d in mark_dossiers(user, f)
            if not _same_mark(next((m for m in d.marks if m.get("finding") == f.finding_id), None), want)]


async def sync_marks(user: str, finding_id: str) -> bool:
    """Bring the dossiers' mark for one finding in line with its status:
    added when done or dismissed, removed when reopened. True if it wrote."""
    from proactive import findings

    f = findings.get(user, finding_id)
    if f is None:
        return False
    stale = mark_needed(user, f)
    if not stale:
        return False
    want = desired_mark(f)
    if want and not want["on"] and f.rel:
        # Settled before the finding recorded when: the file's last change.
        try:
            from datetime import datetime

            from vault.paths import vault_path

            want["on"] = datetime.fromtimestamp((vault_path(user) / f.rel).stat().st_mtime).date().isoformat()
        except OSError:
            pass
    for d in stale:
        d.marks = [m for m in d.marks if m.get("finding") != f.finding_id] + ([dict(want)] if want else [])
        await write(user, d)
        log.info("%s: dossier %s — mark for finding %s %s", user, d.topic, finding_id,
                 f"set ({want['status']})" if want else "removed")
    return True


def render_body(d: Dossier) -> str:
    from i18n import translator_for
    from proactive.findings import paperless_link

    _ = translator_for(d.lang)
    out = ["<!-- pb:state -->", f"## {_('Current state')}", "", with_marks(d.current_state.strip(), d.marks, _), "",
           "<!-- pb:timeline -->", f"## {_('Timeline')}", ""]
    for t in d.timeline:
        out.append(f"- {t['date']} — {t['event']} — [#{t['doc_id']}]({paperless_link(t['doc_id'])})")
    out += ["", "<!-- pb:questions -->", f"## {_('Open questions')}", ""]
    out += [f"- {q}" for q in d.open_questions] or ["-"]
    for r in d.resolved:
        link = r.get("insight") or ""
        out.append(f"- ~~{r['question']}~~" + (f" → {link}" if link else ""))
    if d.insights:
        out += ["", "<!-- pb:insights -->", f"## {_('Insights')}", ""]
        out.append("\n\n".join(render_insight(i, _) for i in d.insights))
    if d.research:
        out += ["", "<!-- pb:research -->", f"## {_('Research')}", ""]
        out += [f"- {link}" for link in d.research]
    return "\n".join(out) + "\n"


def _sections(body: str) -> dict[str, list[str]]:
    """The body's sections, by their `<!-- pb:… -->` anchors."""
    out: dict[str, list[str]] = {}
    cur = None
    for ln in body.splitlines():
        m = _ANCHOR_RE.match(ln)
        if m and m.group(1) in SECTION_KEYS:
            cur = m.group(1)
            out[cur] = []
        elif cur is not None and not (ln.startswith("## ") and not out[cur]):
            out[cur].append(ln)
    return out


def _parse_insights(lines: list[str]) -> list[Insight]:
    out: list[Insight] = []
    cur: dict | None = None
    body: list[str] = []

    def flush() -> None:
        if cur is None:
            return
        meta = cur.get("meta") or {}
        text = "\n".join(body).strip()
        out.append(Insight(
            insight_id=str(meta.get("id") or uuid.uuid4().hex[:8]), created=str(meta.get("created") or cur["when"]),
            title=cur["title"], text=text, evidence=str(meta.get("evidence") or "reasoning"),
            conv_id=str(meta.get("conv") or ""), msg_index=int(meta.get("msg") if meta.get("msg") is not None else -1),
            model=str(meta.get("model") or ""), expert=str(meta.get("expert") or ""),
            docs=[d for d in meta.get("docs") or [] if isinstance(d, dict) and str(d.get("id", "")).isdigit()],
            web=[w for w in meta.get("web") or [] if isinstance(w, dict) and w.get("url")],
            merged_by=str(meta.get("merged_by") or ""),
            unsupported=[str(x) for x in meta.get("unsupported") or []],
            answers=[str(x) for x in meta.get("answers") or []],
        ))

    for ln in lines:
        if ln.startswith("### "):
            flush()
            head = ln[4:]
            when, _sep, title = head.partition(" — ")
            cur, body = {"when": when.strip().replace(" ", "T"), "title": title.strip() or head.strip()}, []
            continue
        if cur is None:
            continue
        m = _INSIGHT_RE.match(ln)
        if m:
            try:
                cur["meta"] = json.loads(m.group(1))
            except ValueError:
                cur["meta"] = {}
            continue
        if ln.startswith("> pb-source") or cur.get("footer"):
            cur["footer"] = True  # the footer is regenerated from the metadata
            continue
        body.append(ln)
    flush()
    return out


def parse(text: str, *, rel: str = "") -> Dossier | None:
    from vault.frontmatter import get_id
    from vault.note_text import properties, split_note
    from vault.notes import sha_of

    note = split_note(text)
    m = properties(note.fm_raw)
    if not m.get("topic"):
        return None
    sec = _sections(note.body)
    timeline = []
    for line in sec.get("timeline", []):
        mt = _TL_RE.match(line.strip())
        if mt:
            timeline.append({"date": mt.group(1), "event": mt.group(2), "doc_id": int(mt.group(3))})
    questions = []
    for ln in sec.get("questions", []):
        if ln.startswith("- ") and ln[2:].strip() and ln[2:].strip() != "-" and not _RESOLVED_RE.match(ln[2:].strip()):
            questions.append(ln[2:].strip())
    research = [ln[2:].strip() for ln in sec.get("research", []) if ln.startswith("- ") and ln[2:].strip()]
    rev = m.get("revisit_after")
    resolved = [r for r in m.get("resolved") or [] if isinstance(r, dict) and r.get("question")]
    return Dossier(
        topic=str(m["topic"]),
        doc_ids=[int(x) for x in m.get("doc_ids") or [] if str(x).isdigit()],
        current_state=_strip_marks("\n".join(sec.get("state", []))).strip(),
        timeline=timeline,
        open_questions=questions,
        last_doc_id=int(m.get("last_doc_id") or 0),
        analysis_version=int(m.get("analysis_version") or 1),
        revisit_after=rev.isoformat() if hasattr(rev, "isoformat") else (str(rev) if rev else None),
        lang=str(m.get("lang") or "en"),
        research=[str(x) for x in m.get("research") or [] if str(x).strip()] or research,
        insights=_parse_insights(sec.get("insights", [])),
        resolved=resolved,
        origin=str(m.get("origin") or "proactive"),
        label=str(m.get("label") or ""),
        expert=str(m.get("expert") or ""),
        added_docs=[int(x) for x in m.get("added_docs") or [] if str(x).isdigit()],
        dropped_questions=[str(x) for x in m.get("dropped_questions") or [] if str(x).strip()],
        archived=_day(m.get("archived")),
        archived_from=str(m.get("archived_from") or ""),
        closed_findings={str(k): str(v) for k, v in (m.get("closed_findings") or {}).items()}
        if isinstance(m.get("closed_findings"), dict) else {},
        new_since_archive=[int(x) for x in m.get("new_since_archive") or [] if str(x).isdigit()],
        deleted=_day(m.get("deleted")),
        reset=_day(m.get("reset")),
        aliases=[str(x) for x in m.get("aliases") or [] if str(x).strip()],
        excluded_docs=[int(x) for x in m.get("excluded_docs") or [] if str(x).isdigit()],
        merged_into=str(m.get("merged_into") or ""),
        stale=_day(m.get("stale")),
        rescanned_docs=[int(x) for x in m.get("rescanned_docs") or [] if str(x).isdigit()],
        marks=[x for x in m.get("marks") or [] if isinstance(x, dict) and x.get("finding")],
        pbrain_id=get_id(m),
        rel=rel,
        sha=sha_of(text),
    )


def _day(v) -> str:
    return v.isoformat() if hasattr(v, "isoformat") else (str(v) if v else "")


def _load_path(user: str, p: Path) -> Dossier | None:
    from vault.paths import vault_path

    from proactive import file_cache

    rel = p.relative_to(vault_path(user)).as_posix()
    try:
        return file_cache.parsed(p, lambda text: parse(text, rel=rel), "dossier")
    except OSError:
        return None


def load(user: str, topic: str, shelf: str = "") -> Dossier | None:
    return _load_path(user, _path(user, topic, shelf))


def list_dossiers(user: str) -> list[Dossier]:
    out, seen = [], set()
    for p in _files(user):
        x = _load_path(user, p)
        if x is not None and x.topic not in seen:
            seen.add(x.topic)
            out.append(x)
    return out


def by_id(user: str, pbrain_id: str) -> Dossier | None:
    if not pbrain_id:
        return None
    return next((d for d in list_dossiers(user) if d.pbrain_id == pbrain_id), None)


def folders(user: str) -> list[str]:
    """Every folder inside `Dossiers/` (relative, POSIX), shallow first."""
    d = _root(user)
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.rglob("*")):
        if p.is_dir() and not p.is_symlink() and not p.name.startswith("."):
            rel = p.relative_to(d)
            if rel.parts[0] in SHELVES:
                continue
            if len(rel.parts) <= MAX_DEPTH:
                out.append(rel.as_posix())
    return sorted(out, key=lambda s: (s.count("/"), s.casefold()))


def revisit_after(user: str, topic: str, today: date) -> str | None:
    """By interest weight: high 30 days, normal 90, low 180, muted never."""
    from proactive import interests

    i = interests.load(user)
    if topic in i.muted:
        return None
    w = i.weight(topic)
    days = 30 if w >= 1.5 else (180 if w <= 0.6 else 90)
    return (today + timedelta(days=days)).isoformat()


def _as_list(value) -> list:
    """A list field as the model sent it. Local models sometimes send the
    list as a JSON string (`'["Wer zahlt?", …]'`); iterating that string
    filed every character as an open question of its own."""
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text[:1] in "[{":
            from werkbank.v2.models import repair_json

            for candidate in (text, repair_json(text)):
                try:
                    parsed = json.loads(candidate)
                except ValueError:
                    continue
                return parsed if isinstance(parsed, list) else [parsed]
        return [ln.strip().lstrip("-*•").strip() for ln in text.splitlines() if ln.strip().lstrip("-*•").strip()]
    return []


def validated(result: dict, allowed_ids: set[int]) -> tuple[list[dict], list[str]]:
    """Timeline entries with a real date and a document of this dossier,
    oldest first; non-empty open questions."""
    tl = []
    for t in _as_list(result.get("timeline")):
        if not isinstance(t, dict):
            continue
        try:
            day = date.fromisoformat(str(t.get("date", ""))[:10])
            doc = int(t.get("doc_id"))
        except (TypeError, ValueError, AttributeError):
            continue
        event = " ".join(str(t.get("event") or "").split()).replace(" — ", " - ")
        if doc in allowed_ids and event:
            tl.append({"date": day.isoformat(), "event": event[:300], "doc_id": doc})
    tl.sort(key=lambda t: (t["date"], t["doc_id"]))
    qs = [" ".join(str(q).split()) for q in _as_list(result.get("open_questions")) if str(q).strip()]
    return tl, qs[:20]


def _meta(d: Dossier) -> dict:
    meta = {
        "pbrain_id": d.pbrain_id or str(uuid.uuid4()),
        "topic": d.topic,
        "doc_ids": sorted(set(d.doc_ids)),
        "last_doc_id": max(d.doc_ids) if d.doc_ids else 0,
        "analysis_version": d.analysis_version,
        "revisit_after": d.revisit_after,
        "lang": d.lang,
        "origin": d.origin,
    }
    if d.research:
        meta["research"] = list(d.research)
    if d.resolved:
        meta["resolved"] = list(d.resolved)
    if d.label:
        meta["label"] = d.label
    if d.expert:
        meta["expert"] = d.expert
    if d.added_docs:
        meta["added_docs"] = sorted(set(d.added_docs))
    if d.dropped_questions:
        meta["dropped_questions"] = list(d.dropped_questions)
    if d.marks:
        meta["marks"] = [dict(m) for m in d.marks]
    for k in _LIFECYCLE:
        v = getattr(d, k)
        if v:
            meta[k] = v if not isinstance(v, list) else sorted(set(v))
    return meta


_LIFECYCLE = ("archived", "archived_from", "closed_findings", "new_since_archive", "deleted", "reset",
              "aliases", "excluded_docs", "merged_into", "stale", "rescanned_docs")


def _file_of(user: str, d: Dossier) -> Path:
    """The file `d` is written to: on a shelf (archive, trash) the very file
    it was read from — the trash may hold several records of one topic."""
    if d.shelf and d.rel:
        from vault.paths import vault_path

        p = vault_path(user) / d.rel
        if p.exists():
            return p
    return _path(user, d.topic, d.shelf)


async def write(user: str, d: Dossier) -> Dossier:
    """Create or replace (hash-checked, like findings) the dossier file."""
    from vault.locks import get_user_lock
    from vault.note_text import apply_edits, dump_mapping, join_note, split_note
    from vault.notes import NoteConflict, read_note, save_note
    from vault.paths import atomic_write_text, ensure_vault_dir, vault_path

    meta = _meta(d)
    body = render_body(d)
    for _attempt in range(2):
        path = _file_of(user, d)
        rel = path.relative_to(vault_path(user)).as_posix()
        if not path.exists():
            def _create(path=path) -> bool:
                if path.exists():
                    return False
                ensure_vault_dir(path.parent.parent)
                ensure_vault_dir(path.parent)
                atomic_write_text(path, f"---\n{dump_mapping(meta)}---\n{body}")
                return True

            async with get_user_lock(user):
                if await asyncio.to_thread(_create):
                    return _load_path(user, path)
            continue
        snap = await read_note(user, rel)
        note = split_note(snap.text)
        meta.pop("pbrain_id", None)  # keep the file's own identity
        remove = tuple(k for k in ("research", "resolved", "label", "expert", "added_docs", "dropped_questions",
                                   "marks", *_LIFECYCLE) if k not in meta)
        text = join_note(type(note)(apply_edits(note.fm_raw, set_=meta, remove=remove), body,
                                    note.open_fence, note.close_fence))
        try:
            await save_note(user, rel, text, expected_sha=snap.sha, base_text=snap.text)
            return _load_path(user, path)
        except NoteConflict:
            continue
    raise RuntimeError(f"{user}: dossier {d.topic} kept changing")


def from_result(user: str, topic: str, result: dict, *, lang: str, version: int, existing: Dossier | None) -> Dossier:
    ids = {int(x) for x in result.get("doc_ids") or []}
    if existing is not None:
        ids -= set(existing.excluded_docs)  # moved or taken out by the user: never back in
    tl, qs = validated(result, ids)
    if existing is not None:
        ids |= set(existing.doc_ids) if existing.origin == "user" else set()
        ids |= set(existing.added_docs) - set(existing.excluded_docs)
        done = {r["question"] for r in existing.resolved} | set(existing.dropped_questions)
        qs = [q for q in qs if q not in done]
    return Dossier(
        topic=topic,
        doc_ids=sorted(ids),
        current_state=str(result.get("current_state") or "").strip(),
        timeline=tl,
        open_questions=qs,
        analysis_version=version,
        revisit_after=revisit_after(user, topic, clock.local_now().date()),
        lang=lang,
        # Code-owned parts the model never edits: research links, insights,
        # resolved questions, and what the user set by hand.
        research=list(existing.research) if existing else [],
        insights=list(existing.insights) if existing else [],
        resolved=list(existing.resolved) if existing else [],
        origin=existing.origin if existing else "proactive",
        label=existing.label if existing else "",
        expert=existing.expert if existing else "",
        added_docs=list(existing.added_docs) if existing else [],
        dropped_questions=list(existing.dropped_questions) if existing else [],
        aliases=list(existing.aliases) if existing else [],
        excluded_docs=list(existing.excluded_docs) if existing else [],
        rescanned_docs=list(existing.rescanned_docs) if existing else [],
        marks=list(existing.marks) if existing else [],
        pbrain_id=existing.pbrain_id if existing else "",
    )


async def add_research(user: str, topic: str, note_rel: str) -> bool:
    """Link a research note into the topic's dossier, if there is one. A
    matter without a dossier keeps the link in its finding only — building a
    dossier is a model job of its own."""
    from vault.research import wikilink

    if not topic:
        return False
    d = load(user, topic)
    if d is None:
        return False
    link = wikilink(note_rel)
    if link in d.research:
        return False
    d.research.append(link)
    await write(user, d)
    return True


# ── Workspace: hand-made dossiers, tree, insights ──────────────────────

class DossierError(ValueError):
    pass


async def create_manual(user: str, label: str, folder: str = "", lang: str = "en") -> Dossier:
    """A dossier the user creates by hand. Its topic key comes from the label
    (`interests.slugify`), so findings of that topic land in it as well."""
    from proactive import interests

    label = " ".join((label or "").split())[:120]
    topic = interests.slugify(label)
    if not topic:
        raise DossierError("name")
    if load(user, topic) is not None:
        raise DossierError("exists")
    from proactive import analysis

    # Current analysis version: a version bump rebuilds proactive dossiers
    # from their thread; a hand-made one has no thread to rebuild from.
    d = Dossier(topic=topic, origin="user", label=label, lang=lang,
                revisit_after=None, analysis_version=analysis.version())
    if folder:
        await ensure_folder(user, folder)
        await write(user, d)
        await move(user, topic, folder)
        return load(user, topic)
    return await write(user, d)


def _safe_folder(folder: str) -> str:
    parts = [p.strip() for p in (folder or "").replace("\\", "/").split("/") if p.strip()]
    if any(p in (".", "..") or p.startswith(".") for p in parts) or len(parts) > MAX_DEPTH:
        raise DossierError("folder")
    from services.vault_config import safe_filename

    return "/".join(safe_filename(p) for p in parts)


async def ensure_folder(user: str, folder: str) -> str:
    from vault.locks import get_user_lock
    from vault.paths import ensure_vault_dir

    folder = _safe_folder(folder)
    target = _root(user) / folder

    def _mk() -> None:
        ensure_vault_dir(findings_root(user))
        ensure_vault_dir(_root(user))
        cur = _root(user)
        for part in Path(folder).parts:
            cur = cur / part
            ensure_vault_dir(cur)

    async with get_user_lock(user):
        await asyncio.to_thread(_mk)
    return target.relative_to(_root(user)).as_posix()


async def move(user: str, topic: str, folder: str) -> Dossier | None:
    """Move a dossier file into another folder of the tree ("" = root). The
    identity (`pbrain_id`, `topic`) is in the file and survives."""
    from vault.locks import get_user_lock

    folder = _safe_folder(folder)
    src = _path(user, topic)
    if not src.exists():
        return None
    dest_dir = _root(user) / folder if folder else _root(user)
    if folder:
        await ensure_folder(user, folder)

    def _mv() -> None:
        dest = dest_dir / src.name
        if dest == src:
            return
        if dest.exists():
            raise DossierError("exists")
        src.rename(dest)

    async with get_user_lock(user):
        await asyncio.to_thread(_mv)
    return load(user, topic)


async def rename(user: str, topic: str, label: str) -> Dossier | None:
    d = load(user, topic)
    if d is None:
        return None
    d.label = " ".join((label or "").split())[:120]
    return await write(user, d)


async def set_expert(user: str, topic: str, expert_id: str) -> Dossier | None:
    d = load(user, topic)
    if d is None:
        return None
    d.expert = expert_id or ""
    return await write(user, d)


async def add_insight(user: str, topic: str, insight: Insight, *, answered: list[str] | None = None,
                      new_questions: list[str] | None = None) -> Dossier:
    """Add a saved insight (newest first); tick the questions it answered and
    append the new ones. Hash-checked through `write`."""
    d = load(user, topic)
    if d is None:
        raise DossierError("missing")
    if not insight.insight_id:
        insight.insight_id = uuid.uuid4().hex[:8]
    d.insights.insert(0, insight)
    link = f"[[#{insight.created.replace('T', ' ')[:16]} — {insight.title}]]"
    for q in answered or []:
        if q in d.open_questions:
            d.open_questions.remove(q)
            d.resolved.append({"question": q, "insight": link})
    for q in new_questions or []:
        q = " ".join(q.split())[:300]
        if q and q not in d.open_questions:
            d.open_questions.append(q)
    return await write(user, d)


async def delete_insight(user: str, topic: str, insight_id: str) -> Dossier | None:
    d = load(user, topic)
    if d is None:
        return None
    d.insights = [i for i in d.insights if i.insight_id != insight_id]
    return await write(user, d)


async def add_documents(user: str, topic: str, doc_ids: list[int]) -> Dossier | None:
    """The user puts documents into a dossier. They count from now on (the
    Documents tab, the next relook); the model reads them on the relook."""
    d = load(user, topic)
    if d is None:
        return None
    d.added_docs = sorted(set(d.added_docs) | {int(i) for i in doc_ids})
    _stale(d)
    return await write(user, d)


async def remove_document(user: str, topic: str, doc_id: int) -> Dossier | None:
    """Only a hand-added document can be taken out; the rest belongs to the
    matter's thread and comes back on every rebuild."""
    d = load(user, topic)
    if d is None or doc_id not in d.added_docs:
        return d
    d.added_docs = [i for i in d.added_docs if i != doc_id]
    d.doc_ids = [i for i in d.doc_ids if i != doc_id]
    _stale(d)
    return await write(user, d)


async def _edit_questions(user: str, topic: str, change) -> Dossier | None:
    d = load(user, topic)
    if d is None:
        return None
    change(d)
    return await write(user, d)


async def resolve_question(user: str, topic: str, question: str) -> Dossier | None:
    """The user ticks a question off: answered, by them."""
    def change(d: Dossier) -> None:
        if question in d.open_questions:
            d.open_questions.remove(question)
            d.resolved.append({"question": question, "insight": "", "by": "user",
                               "at": clock.local_now().date().isoformat()})
    return await _edit_questions(user, topic, change)


async def reopen_question(user: str, topic: str, question: str) -> Dossier | None:
    def change(d: Dossier) -> None:
        d.resolved = [r for r in d.resolved if r.get("question") != question]
        if question not in d.open_questions:
            d.open_questions.append(question)
    return await _edit_questions(user, topic, change)


async def drop_question(user: str, topic: str, question: str) -> Dossier | None:
    """Not a question for this matter: gone, and kept out of every rebuild."""
    def change(d: Dossier) -> None:
        d.open_questions = [q for q in d.open_questions if q != question]
        if question not in d.dropped_questions:
            d.dropped_questions.append(question)
    return await _edit_questions(user, topic, change)


async def add_question(user: str, topic: str, question: str) -> Dossier | None:
    question = " ".join((question or "").split())[:300]

    def change(d: Dossier) -> None:
        if question and question not in d.open_questions:
            d.open_questions.append(question)
            d.dropped_questions = [q for q in d.dropped_questions if q != question]
    return await _edit_questions(user, topic, change)


def _stale(d: Dossier) -> None:
    d.stale = d.stale or clock.local_now().date().isoformat()


def stale_dossiers(user: str) -> list[Dossier]:
    """The dossiers whose state a hand change made out of date."""
    return [d for d in list_dossiers(user) if d.stale]


def needs_rescan(user: str) -> list[Dossier]:
    """Every dossier whose own page offers "Rescan": changed by hand, or with
    documents of the matter it was not built from yet. The navigator's
    "Rescan pending" lists exactly these — a dossier that asks for a rescan on
    its page must never be missing from the global list — and the night
    rescans exactly these (`tasks.topics.dossier_stale_check`). It used to take
    only the hand-changed ones, so a dossier with unread documents waited in
    the list night after night."""
    return [d for d in list_dossiers(user) if d.stale or pending_docs(user, d)]


def relook_key(user: str, topic: str) -> str:
    """Dedupe key of the user's "Relook" job (`tasks.topics.dossier_relook`)."""
    return f"dossier_relook:{user}:{topic}"


def all_doc_ids(user: str, d: Dossier) -> list[int]:
    """Everything this matter knows of: what the dossier was built from, what
    the user added, and the documents of its findings."""
    ids = set(d.doc_ids) | set(d.added_docs)
    for f in findings_of(user, d.topic):
        ids |= set(f.doc_ids)
    return sorted(ids - set(d.excluded_docs))


def pending_docs(user: str, d: Dossier) -> list[int]:
    """Documents of the matter the dossier was not built from yet — what a
    relook would read for the first time. Not those the last rescan was given
    and could not read (`rescanned_docs`)."""
    done = set(d.doc_ids) | set(d.rescanned_docs)
    return [i for i in all_doc_ids(user, d) if i not in done]


async def file_finding(user: str, finding_id: str, topic: str) -> bool:
    """Put a finding into a dossier: it takes the dossier's topic (membership
    is the topic key). Its documents become the dossier's pending documents;
    reactions already counted for its old topic stay where they were."""
    from proactive import findings

    d = load(user, topic)
    if d is None:
        raise DossierError("missing")
    out = await findings.update(user, finding_id, lambda f: (
        None if f.topic == topic else {"topic": topic, "topic_label": d.display}))
    if out is not None and set(out.doc_ids) - set(d.doc_ids):
        _stale(d)  # its documents are new to the dossier
        await write(user, d)
    return out is not None


def context_text(d: Dossier, limit: int = 6000) -> str:
    """The dossier as the chat sees it: state, open questions and the user's
    saved insights first (they are what the dossier knows beyond its
    documents), then the newest timeline entries. A map, not evidence."""
    parts = [f"Current state:\n{d.current_state.strip() or '(not written yet)'}"]
    if d.open_questions:
        parts.append("Open questions:\n" + "\n".join(f"- {q}" for q in d.open_questions))
    if d.insights:
        parts.append("Insights the user saved (newest first):\n" + "\n".join(
            f"- {i.created[:10]} {i.title}: {' '.join(i.text.split())[:500]}" for i in d.insights[:8]))
    if d.timeline:
        parts.append("Timeline (newest first):\n" + "\n".join(
            f"- {t['date']} {t['event']} [#{t['doc_id']}]" for t in reversed(d.timeline[-25:])))
    ids = sorted(set(d.doc_ids) | set(d.added_docs))
    if ids:
        parts.append("Documents of this matter: " + ", ".join(f"#{i}" for i in ids[:80]))
    return "\n\n".join(parts)[:limit]


def findings_of(user: str, topic: str) -> list:
    from proactive import findings

    return [f for f in findings.list_findings(user) if f.topic == topic]


# ── Archive and trash ────────────────────────────────────────────────────
#
# A matter can be closed for good (archive) or taken away (delete, reset).
# Both shelves are folders in `Dossiers/` next to the tree, so the files stay
# in the user's vault — the vault is the source of truth, and what was put
# away can be brought back.
#
# - **Archive** closes the matter: the dossier moves to `_Archive/`, its open
#   findings are set to done (`closed_findings` remembers what each was), and
#   it is out of the tree, the chat's picker and every rebuild. A new document
#   of the matter is only noted (`new_since_archive`) — no model work, and a
#   finding of an archived topic is written as done, so nothing is sent.
#   "Unarchive" puts it back, reopens what the archive closed (a deadline that
#   has passed meanwhile stays done) and lists the new documents as pending.
# - **Delete** moves the file to `_Deleted/` — the record: name, documents,
#   insights. Its findings stay (they show as "not in a dossier").
# - **Reset** deletes the dossier *and* its findings, and hands its documents
#   back to the worker (`doc_reprocess`), which reads them as if new. The
#   record in `_Deleted/` keeps the list, so a reset can be repeated later.
# - From the trash: restore, reset, or remove the record for good.


class Shelved(DossierError):
    pass


def list_shelf(user: str, shelf: str) -> list[Dossier]:
    out = [x for p in _files(user, shelf) if (x := _load_path(user, p)) is not None]
    key = (lambda d: d.archived) if shelf == ARCHIVE else (lambda d: d.deleted or d.reset)
    return sorted(out, key=key, reverse=True)


def shelved_by_id(user: str, pbrain_id: str) -> Dossier | None:
    """A dossier of the archive or the trash, by its id."""
    for shelf in SHELVES:
        for d in list_shelf(user, shelf):
            if d.pbrain_id == pbrain_id:
                return d
    return None


def is_archived(user: str, topic: str) -> bool:
    """The topic's matter is closed: archived, and no live dossier of it
    (one made again by hand wins)."""
    if not topic or not any(_topic_of(p) == topic for p in _files(user, ARCHIVE)):
        return False
    return not any(_topic_of(p) == topic for p in _files(user))


async def _move_file(user: str, d: Dossier, dest_dir: Path) -> Path:
    """Move `d`'s file into `dest_dir` under a free name; returns the new path."""
    from vault.locks import get_user_lock
    from vault.paths import ensure_vault_dir, vault_path

    src = vault_path(user) / d.rel

    def _mv() -> Path:
        if not src.exists():
            raise DossierError("missing")
        ensure_vault_dir(_root(user))
        ensure_vault_dir(dest_dir)
        dest, n = dest_dir / src.name, 2
        while dest.exists() and dest != src:
            dest = dest_dir / f"{src.stem} ({n}){src.suffix}"
            n += 1
        if dest != src:
            src.rename(dest)
        return dest

    async with get_user_lock(user):
        return await asyncio.to_thread(_mv)


def _open_status(status: str) -> bool:
    from proactive.states import display_status

    return display_status(status) in ("open", "relevant")


async def archive(user: str, topic: str) -> Dossier:
    """Close the matter: the dossier into the archive, its open findings done."""
    from proactive import findings

    d = load(user, topic)
    if d is None:
        raise DossierError("missing")
    closed: dict[str, str] = {}
    for f in findings_of(user, topic):
        if _open_status(f.status):
            done = await findings.update(user, f.finding_id, lambda x: (
                {"status": "done", "snoozed_until": None} if _open_status(x.status) else None))
            if done is not None:
                closed[f.finding_id] = f.status
    folder = d.folder
    path = await _move_file(user, d, _root(user) / ARCHIVE)
    a = _load_path(user, path)
    a.archived = clock.local_now().date().isoformat()
    a.archived_from = folder
    a.closed_findings = closed
    log.info("%s: dossier %s archived, %d finding(s) closed", user, topic, len(closed))
    return await write(user, a)


async def unarchive(user: str, pbrain_id: str) -> Dossier:
    """Back into the tree (its old folder), with what the archive closed."""
    from proactive import findings

    d = shelved_by_id(user, pbrain_id)
    if d is None or d.shelf != ARCHIVE:
        raise DossierError("missing")
    if load(user, d.topic) is not None:
        raise DossierError("exists")
    today = clock.local_now().date().isoformat()
    for fid, status in d.closed_findings.items():
        f = findings.get(user, fid)
        if f is None or f.status != "done" or (f.deadline and str(f.deadline)[:10] < today):
            continue
        back = "surfaced" if status in ("new", "held", "snoozed") else status
        await findings.update(user, fid, lambda x, s=back: {"status": s} if x.status == "done" else None)
    try:
        folder = _safe_folder(d.archived_from)
    except DossierError:
        folder = ""
    if folder:
        await ensure_folder(user, folder)
    path = await _move_file(user, d, _root(user) / folder if folder else _root(user))
    out = _load_path(user, path)
    out.added_docs = sorted(set(out.added_docs) | set(out.new_since_archive))
    out.archived = out.archived_from = ""
    out.closed_findings, out.new_since_archive = {}, []
    return await write(user, out)


async def note_archived_doc(user: str, topic: str, doc_id: int) -> bool:
    """A new document of an archived matter: noted, nothing else."""
    d = load(user, topic, ARCHIVE)
    if d is None or doc_id in d.new_since_archive or doc_id in d.doc_ids:
        return False
    d.new_since_archive.append(int(doc_id))
    await write(user, d)
    return True


def _record_doc_ids(user: str, d: Dossier) -> list[int]:
    return sorted(set(all_doc_ids(user, d)) | set(d.new_since_archive))


async def delete_dossier(user: str, pbrain_id: str) -> Dossier:
    """Into the trash, as a record; its findings stay."""
    d = by_id(user, pbrain_id) or shelved_by_id(user, pbrain_id)
    if d is None or d.shelf == TRASH:
        raise DossierError("missing")
    path = await _move_file(user, d, _root(user) / TRASH)
    rec = _load_path(user, path)
    rec.deleted = clock.local_now().date().isoformat()
    rec.added_docs = sorted(set(rec.added_docs) | set(rec.new_since_archive))
    log.info("%s: dossier %s deleted (record kept)", user, d.topic)
    return await write(user, rec)


async def reset_dossier(user: str, pbrain_id: str) -> list[int]:
    """Delete the dossier and every finding of its topic; returns the
    documents to hand back to the worker. Also from the trash (a record)."""
    from proactive import findings
    from vault.notes import delete

    d = by_id(user, pbrain_id) or shelved_by_id(user, pbrain_id)
    if d is None:
        raise DossierError("missing")
    if d.shelf == TRASH and load(user, d.topic) is not None:
        raise DossierError("exists")  # a new dossier of that topic: reset that one
    ids = _record_doc_ids(user, d)
    for f in findings_of(user, d.topic):
        try:
            await delete(user, f.rel)
        except FileNotFoundError:
            pass
        findings._index.pop(f.finding_id, None)
    if d.shelf != TRASH:
        path = await _move_file(user, d, _root(user) / TRASH)
        d = _load_path(user, path)
    d.reset = clock.local_now().date().isoformat()
    d.added_docs = sorted(set(d.added_docs) | set(ids))
    await write(user, d)
    log.info("%s: dossier %s reset — %d document(s) back to the worker", user, d.topic, len(ids))
    return ids


async def restore(user: str, pbrain_id: str) -> Dossier:
    """A record from the trash back into the tree, at the top level."""
    d = shelved_by_id(user, pbrain_id)
    if d is None or d.shelf != TRASH:
        raise DossierError("missing")
    if load(user, d.topic) is not None:
        raise DossierError("exists")
    if d.merged_into:
        # Brought back after a merge: its name no longer stands for the other one.
        target = load(user, d.merged_into)
        if target is not None and d.topic in target.aliases:
            target.aliases = [a for a in target.aliases if a != d.topic]
            await write(user, target)
    path = await _move_file(user, d, _root(user))
    out = _load_path(user, path)
    out.merged_into = ""
    out.deleted = out.reset = out.archived = out.archived_from = ""
    out.closed_findings, out.new_since_archive = {}, []
    return await write(user, out)


async def purge(user: str, pbrain_id: str) -> bool:
    """Remove a record from the trash for good."""
    from vault.notes import delete

    d = shelved_by_id(user, pbrain_id)
    if d is None or d.shelf != TRASH:
        return False
    await delete(user, d.rel)
    return True


async def delete_folder(user: str, folder: str) -> int:
    """Remove a folder of the tree. Its dossiers (and subfolders' dossiers)
    move up to the folder's parent first, so no dossier is lost; returns how
    many moved."""
    from vault.locks import get_user_lock

    folder = _safe_folder(folder)
    if not folder or folder.split("/")[0] in SHELVES:
        raise DossierError("folder")
    parent = folder.rpartition("/")[0]
    target = _root(user) / folder
    moved = 0
    for d in list_dossiers(user):
        if d.folder == folder or d.folder.startswith(folder + "/"):
            await _move_file(user, d, _root(user) / parent if parent else _root(user))
            moved += 1

    def _rm() -> None:
        # Empty folders only, deepest first: anything else in there (a note
        # that is not a dossier, an attachment) is the user's and stays.
        if not target.is_dir():
            return
        from proactive.folder_overview import remove_files

        remove_files(target)  # the folder's overviews are ours
        for p in sorted((x for x in target.rglob("*") if x.is_dir()), key=lambda x: -len(x.parts)) + [target]:
            try:
                p.rmdir()
            except OSError:
                pass
        if target.exists():
            raise DossierError("not_empty")

    async with get_user_lock(user):
        await asyncio.to_thread(_rm)
    return moved


# ── Merge and move ───────────────────────────────────────────────────────
#
# Two dossiers of one matter ("Riester" and "Riester-Rente") are merged: the
# target takes the other's findings, documents, insights, questions and
# research, and keeps its key as an alias — so a model that names the old
# matter again lands in the target (`resolve_topic`), which is what stops the
# twin from coming back. Names are never matched by similarity:
# "Altersvorsorge" is part of "Altersvorsorge - Metallrente".
#
# One matter split off another (Metallrente letters in "Altersvorsorge"):
# the user moves documents. They are excluded from the old dossier for good
# (`excluded_docs` — a rebuild or a finding of the old topic cannot bring them
# back) and added to the new one; a finding whose documents all moved goes
# with them.


def resolve_topic(user: str, key: str) -> str:
    """The dossier a topic key belongs to: its own, a merged one's (alias),
    or a dossier's display name (a renamed dossier keeps its old key). Else
    the key itself."""
    if not key:
        return key
    try:
        ds = list_dossiers(user)
    except Exception:  # noqa: BLE001 — an unreadable folder never stops a finding
        return key
    from proactive.interests import slugify

    for d in ds:
        if key == d.topic or key in d.aliases:
            return d.topic
    for d in ds:
        if slugify(d.display) == key:
            return d.topic
    return key


async def _retopic(user: str, f, target: Dossier) -> None:
    from proactive import findings

    await findings.update(user, f.finding_id, lambda x: (
        None if x.topic == target.topic else {"topic": target.topic, "topic_label": target.display}))


async def merge(user: str, source_id: str, target_id: str) -> Dossier:
    """Merge dossier `source_id` into `target_id`; the source becomes a trash
    record (`merged_into`). Returns the target."""
    src, dst = by_id(user, source_id), by_id(user, target_id)
    if src is None or dst is None:
        raise DossierError("missing")
    if src.topic == dst.topic:
        raise DossierError("same")
    keys = {src.topic, *src.aliases}
    for f in [f for f in _all_findings(user) if f.topic in keys]:
        await _retopic(user, f, dst)
    docs = set(all_doc_ids(user, src)) | set(src.new_since_archive)
    dst.added_docs = sorted((set(dst.added_docs) | docs) - set(dst.doc_ids))
    dst.excluded_docs = [i for i in dst.excluded_docs if i not in docs]
    have = {i.insight_id for i in dst.insights}
    dst.insights = sorted(dst.insights + [i for i in src.insights if i.insight_id not in have],
                          key=lambda i: i.created, reverse=True)
    for q in src.open_questions:
        if q not in dst.open_questions:
            dst.open_questions.append(q)
    known = {r.get("question") for r in dst.resolved}
    dst.resolved += [r for r in src.resolved if r.get("question") not in known]
    dst.dropped_questions = sorted(set(dst.dropped_questions) | set(src.dropped_questions))
    dst.research += [r for r in src.research if r not in dst.research]
    from proactive.interests import slugify

    dst.aliases = sorted((set(dst.aliases) | keys | {slugify(src.display)}) - {dst.topic, ""})
    _stale(dst)
    out = await write(user, dst)
    path = await _move_file(user, src, _root(user) / TRASH)
    rec = _load_path(user, path)
    rec.deleted = clock.local_now().date().isoformat()
    rec.merged_into = dst.topic
    await write(user, rec)
    log.info("%s: dossier %s merged into %s", user, src.topic, dst.topic)
    return out


def _all_findings(user: str) -> list:
    from proactive import findings

    return findings.list_findings(user)


async def move_documents(user: str, source_id: str, doc_ids: list[int], target_id: str = "") -> int:
    """Take documents out of a dossier for good and, with `target_id`, put
    them into another. A finding of the source whose documents all moved goes
    along. Returns how many findings moved."""
    src = by_id(user, source_id)
    dst = by_id(user, target_id) if target_id else None
    if src is None or (target_id and dst is None):
        raise DossierError("missing")
    if dst is not None and dst.topic == src.topic:
        raise DossierError("same")
    ids = {int(i) for i in doc_ids}
    moved = 0
    if dst is not None:
        for f in findings_of(user, src.topic):
            if f.doc_ids and set(f.doc_ids) <= ids:
                await _retopic(user, f, dst)
                moved += 1
    src = by_id(user, source_id)  # re-read: nothing else changed it, but stay exact
    src.excluded_docs = sorted(set(src.excluded_docs) | ids)
    src.added_docs = [i for i in src.added_docs if i not in ids]
    src.doc_ids = [i for i in src.doc_ids if i not in ids]
    src.timeline = [t for t in src.timeline if t["doc_id"] not in ids]
    _stale(src)
    await write(user, src)
    if dst is not None:
        dst = by_id(user, target_id)
        dst.excluded_docs = [i for i in dst.excluded_docs if i not in ids]
        dst.added_docs = sorted((set(dst.added_docs) | ids) - set(dst.doc_ids))
        _stale(dst)
        await write(user, dst)
    log.info("%s: %d document(s) out of %s%s, %d finding(s) along", user, len(ids), src.topic,
             f" into {dst.topic}" if dst else "", moved)
    return moved


async def rename_folder(user: str, folder: str, new_name: str) -> str:
    """Rename a folder of the tree (its last part); the dossiers inside move
    with it — they are found by their topic, never by their path."""
    from vault.locks import get_user_lock

    folder = _safe_folder(folder)
    if not folder or folder.split("/")[0] in SHELVES:
        raise DossierError("folder")
    name = _safe_folder(new_name)
    if not name or "/" in name or name in SHELVES:
        raise DossierError("folder")
    parent = folder.rpartition("/")[0]
    new = f"{parent}/{name}" if parent else name
    src, dst = _root(user) / folder, _root(user) / new

    def _mv() -> None:
        if not src.is_dir():
            raise DossierError("missing")
        if dst.exists() and dst != src:
            raise DossierError("exists")
        src.rename(dst)

    async with get_user_lock(user):
        await asyncio.to_thread(_mv)
    return new
