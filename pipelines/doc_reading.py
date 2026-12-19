"""The hybrid path's text-only reading of a whole document.

What the vision pass writes per page — a one-sentence page summary, actions and
deadlines, cross-references, the document type — comes, for pages Docling read,
from one text-only call per document with the model's thinking on
(docs/hybrid-ingestion-plan.md). A long document is read in parts (map); the
condensed summary of several parts comes from their page summaries (reduce,
`VisionClient.summarize_document`, numbers checked there).

Numbers the summary names must be in the document's text (`numbers_supported`),
else it is dropped and the reduce step writes it — a summary heads every chunk.

A document longer than the admin's limit (`full_read_limit`) is read as an
excerpt (`plan`): its beginning and its end, plus the headings of all its pages
(`outline`). A 2 000-page compendium would otherwise take ~200 calls whose
references are section numbers and statutes; what a document is, its parties,
deadlines and file numbers stand at its beginning and end. Every page is still
read (Docling, vision) and embedded; the form's own "label: value" identifiers
of every page still join in code (`cross_ref_index.complete`).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

#: Characters of document text per call (~8 000 tokens): leaves room for the
#: prompt, the thinking and the answer in a 32k window.
PART_CHARS = 24_000


#: A page of full text, in characters — the admin sets the limit in pages.
CHARS_PER_PAGE = 2_500
#: Read in full up to this many pages of full text (`full_read_limit`).
DEFAULT_FULL_READ_PAGES = 30
#: Of the limit, the share read at the beginning and at the end of a longer
#: document (at least its first and its last page).
HEAD_SHARE = 0.6
TAIL_SHARE = 0.15
#: The outline a long document's summary is written from.
OUTLINE_CHARS = 6_000
_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$", re.MULTILINE)


def full_read_limit() -> int:
    """Characters of text up to which a document is read in full; 0 = no limit
    (admin area, in pages of full text)."""
    from werkbank import settings_store as ws

    pages = ws.get_full_read_pages()
    return (DEFAULT_FULL_READ_PAGES if pages is None else pages) * CHARS_PER_PAGE


def text_size(pages: list[dict]) -> int:
    """The document's text as the model would read it, in characters."""
    return sum(len(page_block(p)) for p in pages)


@dataclass
class Plan:
    """Which pages the model reads: all (`long` False), or the beginning
    (`head`) and the end (`tail`) of a long document, as page numbers."""
    long: bool = False
    head: list[int] = field(default_factory=list)
    tail: list[int] = field(default_factory=list)
    limit: int = 0

    @property
    def pages(self) -> set[int]:
        return set(self.head) | set(self.tail)

    def record(self, n_pages: int) -> dict:
        """What the sidecar keeps of it (`excerpt`), for the re-ingest check."""
        return {"limit": self.limit, "pages": n_pages,
                "head": [self.head[0], self.head[-1]] if self.head else [],
                "tail": [self.tail[0], self.tail[-1]] if self.tail else []}


def plan(pages: list[dict], limit: int | None = None) -> Plan:
    """The reading plan for `pages` (sidecar page dicts, in order)."""
    limit = full_read_limit() if limit is None else limit
    nums = [p["page_number"] for p in pages]
    if not limit or len(pages) < 3 or text_size(pages) <= limit:
        return Plan(head=nums, limit=limit)
    sizes = [len(page_block(p)) for p in pages]
    head, size = [], 0
    for n, sz in zip(nums, sizes):
        if head and size + sz > limit * HEAD_SHARE:
            break
        head.append(n)
        size += sz
    tail, size = [], 0
    for n, sz in zip(reversed(nums), reversed(sizes)):
        if n in head or (tail and size + sz > limit * TAIL_SHARE):
            break
        tail.insert(0, n)
        size += sz
    return Plan(long=True, head=head, tail=tail, limit=limit)


def outline(pages: list[dict]) -> list[dict]:
    """The headings of `pages` (Markdown "#" to "###" in the page text, as
    Docling writes them), each with its page: [{"page", "level", "heading"}].
    A heading repeated on the next pages (a running head) is kept once."""
    out, seen = [], set()
    for p in pages:
        for m in _HEADING_RE.finditer(p.get("page_text") or ""):
            heading = " ".join(m.group(2).split())[:160]
            key = heading.casefold()
            if not heading or key in seen or not any(c.isalpha() for c in heading):
                continue
            seen.add(key)
            out.append({"page": p["page_number"], "level": len(m.group(1)), "heading": heading})
    return out


def outline_text(items: list[dict], limit: int = OUTLINE_CHARS) -> str:
    """An outline as lines ("p. 12: 3.2 Testing"), within `limit` characters:
    the deepest level goes first, then headings are taken evenly across the
    document — a 2 000-page book keeps its chapters from start to end."""
    def lines(xs):
        return [f"p. {x['page']}: {'  ' * (x['level'] - 1)}{x['heading']}" for x in xs]

    for depth in (3, 2, 1):
        xs = [x for x in items if x["level"] <= depth]
        if xs and len("\n".join(lines(xs))) <= limit:
            return "\n".join(lines(xs))
    xs = [x for x in items if x["level"] == min((x["level"] for x in items), default=1)]
    all_lines = lines(xs)
    if not all_lines:
        return ""
    avg = max(1, len("\n".join(all_lines)) // len(all_lines))
    keep = max(1, limit // (avg + 1))
    step = max(1.0, len(all_lines) / keep)
    picked = [all_lines[int(i * step)] for i in range(min(keep, len(all_lines)))]
    return "\n".join(picked)[:limit]


@dataclass
class Reading:
    summary: str = ""
    page_summaries: dict[int, str] = field(default_factory=dict)
    actions: list[dict] = field(default_factory=list)
    cross_references: list[dict] = field(default_factory=list)
    document_type: str = ""
    calls: int = 0


def page_block(page: dict) -> str:
    """One page as the model reads it: its text, then its pictures."""
    lines = [f"=== Page {page['page_number']} ===", (page.get("page_text") or "").strip()]
    for n, img in enumerate(page.get("images") or [], 1):
        if isinstance(img, dict) and img.get("description"):
            lines.append(f"[Image {n}: {img['description'].strip()}]")
    return "\n".join(l for l in lines if l)


def parts(pages: list[dict], limit: int = PART_CHARS) -> list[list[dict]]:
    """Pages grouped into calls of at most `limit` characters (a longer page is
    a part of its own, cut)."""
    out, cur, size = [], [], 0
    for p in pages:
        n = len(page_block(p))
        if cur and size + n > limit:
            out.append(cur)
            cur, size = [], 0
        cur.append(p)
        size += n
    if cur:
        out.append(cur)
    return out


def parse(raw: str) -> dict:
    txt = re.sub(r"^```[^\n]*\n?|\n?```\s*$", "", (raw or "").strip())
    txt = re.sub(r"(?s)^.*?</think>", "", txt).strip()   # a server that inlines thinking
    try:
        d = json.loads(txt)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", txt, re.S)
        try:
            d = json.loads(m.group(0)) if m else {}
        except json.JSONDecodeError:
            d = {}
    return d if isinstance(d, dict) else {}


def _list_of_dicts(v) -> list[dict]:
    if isinstance(v, str):   # a model's list as a JSON string
        try:
            v = json.loads(v)
        except ValueError:
            return []
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _clean_actions(items: list[dict]) -> list[dict]:
    out = []
    for a in items:
        desc = str(a.get("description") or "").strip()
        dl = str(a.get("deadline") or "").strip()
        if desc and re.fullmatch(r"\d{4}-\d{2}-\d{2}", dl):
            out.append({"description": desc, "deadline": dl,
                        "deadline_certain": bool(a.get("deadline_certain"))})
    return out


def _clean_refs(items: list[dict], text: str) -> list[dict]:
    """References whose value the text holds (ignoring case, spaces and
    separators) — a made-up number would link two unrelated documents."""
    compact = re.sub(r"[\s\-./:]", "", text).lower()
    out = []
    for r in items:
        val = str(r.get("value") or "").strip()
        key = re.sub(r"[\s\-./:]", "", val).lower()
        if val and key and key in compact:
            out.append({"type": str(r.get("type") or "").strip(), "value": val})
    return out


async def read(vision, pages: list[dict], *, language: str, rules: str = "",
               glossary: str = "", read_plan: Plan | None = None) -> Reading:
    """Read `pages` (sidecar page dicts with `page_text` and `images`) — for a
    long document (`read_plan.long`) only its beginning and its end. Never
    raises: a part that fails leaves its pages without summaries."""
    from config.extraction_rules import DOCUMENT_READING_PROMPT
    from services.picture_context import numbers_supported
    from services.script_drift import drifted

    res = Reading()
    excerpt = ""
    if read_plan is not None and read_plan.long:
        by_num = {p["page_number"]: p for p in pages}
        groups = (parts([by_num[n] for n in read_plan.head if n in by_num])
                  + parts([by_num[n] for n in read_plan.tail if n in by_num]))
        pages = [p for g in groups for p in g]
        excerpt = (f" — an excerpt of a document of {len(by_num)} pages: its beginning"
                   f" (pages {read_plan.head[0]}–{read_plan.head[-1]})"
                   + (f" and its end (pages {read_plan.tail[0]}–{read_plan.tail[-1]})" if read_plan.tail else "")
                   + "; the pages between are not shown")
    else:
        groups = parts(pages)
    full_text = "\n\n".join(page_block(p) for p in pages)
    part_summaries = []
    from services import ingest_progress

    for k, group in enumerate(groups):
        ingest_progress.report("llm", "reading", k, len(groups),
                               first=group[0].get("page_number"), last=group[-1].get("page_number"))
        text = "\n\n".join(page_block(p) for p in group)[: PART_CHARS * 2]
        many = len(groups) > 1
        prompt = DOCUMENT_READING_PROMPT.format(
            part=(f" (part {k + 1} of {len(groups)}{excerpt})" if many or excerpt else ""),
            part_of=(" part" if many else ""),
            language=language,
            rules=(f"\n{rules.strip()}\n" if rules.strip() else "")
            + (f"\nAbbreviations in this archive (reading help, not the document's words):\n{glossary.strip()}\n"
               if glossary.strip() else ""),
            text=text,
        )
        try:
            d = parse(await vision.text_answer(prompt))
            res.calls += 1
        except Exception:  # noqa: BLE001
            log.warning("[doc-reading] part %s failed", k + 1, exc_info=True)
            continue
        ps = d.get("page_summaries") or {}
        if isinstance(ps, list):
            ps = {str(g["page_number"]): s for g, s in zip(group, ps)}
        if isinstance(ps, dict):
            for key, val in ps.items():
                m = re.search(r"\d+", str(key))
                if m and isinstance(val, str) and not drifted(val):
                    res.page_summaries[int(m.group(0))] = val.strip()
        res.actions += _clean_actions(_list_of_dicts(d.get("actions")))
        res.cross_references += _clean_refs(_list_of_dicts(d.get("cross_references")), text)
        if k == 0 and isinstance(d.get("document_type"), str):
            res.document_type = d["document_type"].strip()[:80]
        s = d.get("summary") if isinstance(d.get("summary"), str) else ""
        if s:
            part_summaries.append(s.strip())
    if len(groups) == 1 and part_summaries:
        s = part_summaries[0]
        if not drifted(s) and numbers_supported(s, full_text + "\n" + glossary):
            res.summary = s
        else:
            log.info("[doc-reading] summary dropped (another script or a number the text lacks)")
    return res
