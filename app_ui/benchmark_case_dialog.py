"""The editor for one benchmark test (a question and what its answer must hold).

Opened from the benchmark page (own tests), the admin area (tests for everyone,
synthetic or on a real document) and a chat answer's "…" menu ("Use as
benchmark test"), which fills it from the answer: the question before it, the
facts the fact check confirmed, the documents and pages it cited. Nothing is
saved before the user presses Save.

Fields are plain text, one entry per line — a phone has no chip editor that
behaves. Alternatives within one entry: "a | b".
"""

from __future__ import annotations

import re
from typing import Awaitable, Callable

from nicegui import ui

from i18n import get_translator
from services.benchmark import store

_DOC_LINE_RE = re.compile(r"#?(\d{1,7})(?:\s*(?:[-,:]\s*)?(?:p|page|s|seite)\.?\s*(\d{1,4}))?", re.I)


def parse_docs(text: str) -> list[dict]:
    """'241', '#241 p3', '241-p3', '241 page 3' — one per line or comma."""
    out = []
    for part in re.split(r"[\n;]+", text or ""):
        m = _DOC_LINE_RE.fullmatch(part.strip())
        if m:
            d = {"id": int(m.group(1))}
            if m.group(2):
                d["page"] = int(m.group(2))
            out.append(d)
    return out


def docs_text(docs: list[dict]) -> str:
    return "\n".join(f"#{d['id']}" + (f" p{d['page']}" if d.get("page") else "") for d in docs)


def _lines(text: str) -> list[str]:
    return [ln.strip() for ln in (text or "").splitlines() if ln.strip()]


def from_answer(question: str, answer: str, verified: list[str]) -> dict:
    """A draft test from a chat answer: its question, the checked facts (one
    per value — "1.240,00" and "1240" are one), the cited documents, with a
    page only when every citation of that document names the same one."""
    from services import fact_check as fc
    from services.citations import CITE_RE

    pages: dict[int, set[int]] = {}
    for m in CITE_RE.finditer(answer or ""):
        pages.setdefault(int(m.group(1)), set()).add(int(m.group(2) or 0))
    facts: list[str] = []
    seen: list[set] = []
    for v in verified:
        found = fc.facts(v, hard_only=False)
        key = {(f.kind, r) for f in found for r in fc.readings(f)} or {("text", v.lower())}
        if v and not any(key & k for k in seen):
            seen.append(key)
            facts.append(v)
    docs = []
    for i, ps in pages.items():
        one = next(iter(ps)) if len(ps) == 1 else 0
        docs.append({"id": i, **({"page": one} if one else {})})
    return {"question": " ".join((question or "").split()), "category": "",
            "expect": {"facts": facts, "docs": docs}}


async def open_case_dialog(case: dict | None, *, owner: str, token: str, kind: str = "user",
                           on_saved: Callable[[], Awaitable[None] | None] | None = None,
                           admin: bool = False) -> None:
    """Edit ``case`` (None or a draft without ``case_id`` = a new test).

    ``owner`` '' = an admin test (``admin`` must be True). The documents named
    must be ones this user can open — a test on a document nobody sees could
    never be shown to anyone."""
    _ = get_translator()
    case = dict(case or {})
    exp = store.clean_expect(case.get("expect"))
    is_new = not case.get("case_id")

    with ui.dialog() as dlg, ui.card().classes("w-full").style("max-width:640px"):
        ui.label(_("New benchmark test") if is_new else _("Edit benchmark test")).classes(
            "text-base font-semibold")
        if admin and kind == "synthetic":
            ui.label(_("A test of the shipped set. Editing it changes it for everyone.")).classes(
                "text-xs text-gray-500")
        q = ui.textarea(_("Question"), value=case.get("question", "")).props(
            "outlined dense autogrow").classes("w-full")
        cat = ui.input(_("Category (optional)"), value=case.get("category", "")).props("outlined dense").classes(
            "w-full")
        refuse = ui.checkbox(_("The documents do not answer this — the answer must say so"),
                             value=exp["must_refuse"])
        hint = _("One per line. Alternatives: a | b. Part of a word: *grau, Halteverbot*. "
              "Numbers, dates and ids match however they are written.")
        facts = ui.textarea(_("Facts the answer must state"), value="\n".join(exp["facts"])).props(
            "outlined dense autogrow").classes("w-full")
        facts.bind_visibility_from(refuse, "value", backward=lambda v: not v)
        ui.label(hint).classes("text-xs text-gray-500 -mt-2")
        docs = ui.textarea(_("Documents it must cite (#id, optionally p<page>)"), value=docs_text(exp["docs"])).props(
            "outlined dense autogrow").classes("w-full")
        forb = ui.textarea(_("Facts it must not state"), value="\n".join(exp["forbidden"])).props(
            "outlined dense autogrow").classes("w-full")
        kw = ui.textarea(_("Words it should use (optional)"), value="\n".join(exp["keywords"])).props(
            "outlined dense autogrow").classes("w-full")
        enabled = ui.switch(_("Included in runs"), value=case.get("enabled", True))
        err = ui.label("").classes("text-xs pb-warn-text")

        async def _save() -> None:
            expect = {"facts": [] if refuse.value else _lines(facts.value), "forbidden": _lines(forb.value),
                      "docs": parse_docs(docs.value), "keywords": _lines(kw.value), "must_refuse": refuse.value}
            if not (q.value or "").strip():
                err.set_text(_("A test needs a question."))
                return
            if not (expect["facts"] or expect["docs"] or expect["keywords"] or expect["must_refuse"]):
                err.set_text(_("Name at least one fact, document or word the answer must contain."))
                return
            ids = [d["id"] for d in expect["docs"]]
            if ids:
                from config.settings import settings
                from services.paperless import PaperlessClient

                try:
                    readable = await PaperlessClient(settings.paperless_url, token).readable_ids(ids)
                except Exception:  # noqa: BLE001
                    readable = set()
                missing = [i for i in ids if i not in readable]
                if missing:
                    err.set_text(_("You cannot open these documents: {ids}").format(
                        ids=", ".join(f"#{i}" for i in missing)))
                    return
            store.save_case({**case, "owner": owner, "kind": case.get("kind") or kind, "question": q.value,
                             "category": cat.value, "expect": expect, "enabled": enabled.value})
            dlg.close()
            ui.notify(_("Test saved"), type="positive")
            if on_saved:
                res = on_saved()
                if hasattr(res, "__await__"):
                    await res

        async def _delete() -> None:
            store.delete_case(case["case_id"])
            dlg.close()
            ui.notify(_("Test deleted"), type="info")
            if on_saved:
                res = on_saved()
                if hasattr(res, "__await__"):
                    await res

        with ui.row().classes("w-full justify-between items-center mt-2"):
            if not is_new:
                ui.button(_("Delete"), icon="delete", on_click=_delete, color=None).props("flat dense no-caps").classes(
                    "text-gray-400")
            else:
                ui.element("span")
            with ui.row().classes("gap-2"):
                ui.button(_("Cancel"), on_click=dlg.close, color=None).props("flat no-caps")
                ui.button(_("Save"), on_click=_save).props("unelevated no-caps").classes("bg-primary text-white")
    dlg.open()
