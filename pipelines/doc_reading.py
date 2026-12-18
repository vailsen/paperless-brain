"""The hybrid path's text-only reading of a whole document.

What the vision pass writes per page — a one-sentence page summary, actions and
deadlines, cross-references, the document type — comes, for pages Docling read,
from one text-only call per document with the model's thinking on
(docs/hybrid-ingestion-plan.md). A long document is read in parts (map); the
condensed summary of several parts comes from their page summaries (reduce,
`VisionClient.summarize_document`, numbers checked there).

Numbers the summary names must be in the document's text (`numbers_supported`),
else it is dropped and the reduce step writes it — a summary heads every chunk.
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
               glossary: str = "") -> Reading:
    """Read `pages` (sidecar page dicts with `page_text` and `images`). Never
    raises: a part that fails leaves its pages without summaries."""
    from config.extraction_rules import DOCUMENT_READING_PROMPT
    from services.picture_context import numbers_supported
    from services.script_drift import drifted

    res = Reading()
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
            part=(f" (part {k + 1} of {len(groups)})" if many else ""),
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
