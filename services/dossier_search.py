""""Find with AI" for a dossier: the user describes the matter, the findings
model picks the documents that belong to it — the user ticks what is added.

- **Candidates come from code**, as the user (the scoped client: their token,
  no test documents): the archive search for the description and for the
  dossier's name, plus the latest documents of the senders already in the
  dossier. What the dossier already has or the user took out is not offered.
- **The model only chooses among them** (`SCHEMA`: ids + a short reason); an id
  that was not offered is dropped. It reads title, date, sender and the
  document's analysis summary — one call, no tools.
- **Nothing is added by the model.** The result is a ticked list in the "Add
  documents" dialog; only the user's "Add" writes (`dossiers.add_documents`),
  which marks the dossier for a rescan as any hand change does.
- **The findings model, under the findings rules**: `resolve_model` and, for
  a cloud model, `PROACTIVE_CLOUD_ALLOWED` and the daily cap.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

log = logging.getLogger(__name__)

#: At most this many documents are shown to the model.
MAX_CANDIDATES = 50
#: Latest documents per sender already in the dossier.
PER_SENDER = 20

SCHEMA = {
    "type": "object",
    "properties": {
        "documents": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer", "description": "The document's number from the list."},
                    "reason": {"type": "string", "description": "One short sentence why it belongs."},
                },
                "required": ["id", "reason"],
            },
        },
    },
    "required": ["documents"],
}

SYSTEM = """You sort documents into a dossier — one matter in a person's archive.
The user describes the matter; below are candidate documents from their archive.
Pick every document that belongs to this matter, and nothing that merely shares a
word, a sender or a date with it. Use only numbers from the list. For each pick,
one short reason in {language}. Answer only through the tool."""


@dataclass
class Suggestion:
    id: int
    title: str
    date: str
    sender: str
    reason: str


class SearchUnavailable(Exception):
    """No model to ask, or the findings rules forbid it now — the message says why."""


def _summary(doc_id: int) -> str:
    try:
        from proactive import analysis

        a = analysis.get(doc_id)
        return (a.summary or "")[:300] if a is not None else ""
    except Exception:  # noqa: BLE001 — a missing summary is only less context
        return ""


async def candidates(client, description: str, label: str, have: set[int], own_ids: list[int]) -> dict[int, dict]:
    """doc id → {title, date, sender}, readable by the user, not yet in the dossier."""
    from pipelines.search import search

    out: dict[int, dict] = {}

    def add(doc) -> None:
        if doc.id in have or doc.id in out or len(out) >= MAX_CANDIDATES:
            return
        out[doc.id] = {"title": doc.title or f"#{doc.id}",
                       "date": doc.created.date().isoformat() if getattr(doc, "created", None) else "",
                       "sender": getattr(doc, "correspondent", "") or ""}

    for q in dict.fromkeys(x.strip() for x in (description, label) if x and x.strip()):
        try:
            for r in await search({}, semantic_query=q, n_results=30, paperless_client=client):
                add(r.document)
        except Exception as exc:  # noqa: BLE001 — the other sources still count
            log.info("dossier search: archive search failed: %s", exc)
    if own_ids and len(out) < MAX_CANDIDATES:
        try:
            senders = {d.correspondent for d in await client.list_documents(ids=own_ids[:30]) if d.correspondent}
            by_name = {n: i for i, n in (await client.get_correspondent_map()).items()}
            for name in sorted(senders):
                cid = by_name.get(name)
                if cid is None:
                    continue
                for d in await client.list_documents(correspondent=[cid], fetch_all=False, page_size=PER_SENDER):
                    add(d)
        except Exception as exc:  # noqa: BLE001
            log.info("dossier search: sender lookup failed: %s", exc)
    return out


def listing(cands: dict[int, dict]) -> str:
    lines = []
    for i, c in cands.items():
        line = f"#{i} | {c['date']} | {c['sender'] or '—'} | {c['title']}"
        s = _summary(i)
        if s:
            line += f"\n   {s}"
        lines.append(line)
    return "\n".join(lines)


def picked(raw: dict | None, cands: dict[int, dict]) -> list[Suggestion]:
    """The model's picks, only ids that were offered, each once, in its order."""
    out: list[Suggestion] = []
    seen: set[int] = set()
    for item in (raw or {}).get("documents") or []:
        try:
            i = int(item.get("id"))
        except (TypeError, ValueError, AttributeError):
            continue
        if i not in cands or i in seen:
            continue
        seen.add(i)
        c = cands[i]
        out.append(Suggestion(i, c["title"], c["date"], c["sender"], " ".join(str(item.get("reason") or "").split())[:240]))
    return out


async def suggest(user: str, token: str, client, dossier, description: str) -> tuple[list[Suggestion], int]:
    """(suggestions, number of candidates read). Raises SearchUnavailable."""
    from i18n import language_name
    from proactive import dossiers, llm, prefs
    from proactive.jobs import Defer
    from proactive.models import resolve_model
    from werkbank.llm_lane import complete_structured

    model = resolve_model(user, token)
    if model is None:
        raise SearchUnavailable("no model")
    try:
        llm.check_cloud_cap(user, model)
    except Defer as exc:
        raise SearchUnavailable(str(exc)) from exc
    have = set(dossiers.all_doc_ids(user, dossier)) | set(dossier.excluded_docs)
    cands = await candidates(client, description, dossier.display, have, sorted(set(dossier.doc_ids) | set(dossier.added_docs)))
    if not cands:
        return [], 0
    lang = language_name(prefs.get(user).content_language)
    who, tok = (user, token) if model.uses_registry else ("", "")
    content = (f"The matter: {dossier.display}\nWhat the user says it is about: {description.strip()}\n\n"
               f"Candidate documents (number | date | sender | title, then its summary):\n{listing(cands)}")
    raw = await complete_structured(SYSTEM.format(language=lang), [{"role": "user", "content": content}],
                                    model=model.name, user_id=who, token=tok, json_schema=SCHEMA,
                                    tool_name="documents", max_tokens=4000)
    llm.record_cloud_doc(user, model)
    return picked(raw, cands), len(cands)
