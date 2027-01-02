# app_ui/pages/chat.py

import asyncio
import html as _html
import json
import logging
import dataclasses
import re
import time
import urllib.parse

from nicegui import app as ng_app
from nicegui import ui

from app_ui import tool_trace as _tool_trace_mod
from app_ui.chat_images import rich_captions, with_images
from app_ui.cluster_dialog import create_cluster_dialog
from app_ui.document_dialog import create_document_dialog
from app_ui.similar_dialog import create_similar_dialog
from app_ui.layout import page_layout, require_auth
from app_ui.model_picker import model_select
from app_ui.pages.browser import _render_card
from config.chat_prompts import build_system_prompt
from config.proactive import is_enabled as proactive_enabled
from werkbank.settings_store import get_archive_language
from i18n import DEFAULT_LANG, conversation_language, detect_language, get_translator
from services.citations import group_sources, number_citations
from services import personal_refs
from models.brain_fact_result import BrainFactResult
from models.result_document import DocumentResult
from models.vault_note_result import VaultNoteResult
from services import citations, doc_image_service, sync_state, web_citations
from services.user_prefs import bind_user, get_pref, set_pref
from services.session_auth import get_session_token

_log = logging.getLogger(__name__)

# Werkbank runs started from chat. Held module-level so the task is not
# garbage-collected mid-run when the dialog that started it goes away.
_wb2_runs: set[asyncio.Task] = set()

# One setting for every view (LaTeX → MathML among them): app_ui/markdown_extras.py
from app_ui.markdown_extras import MD_EXTRAS as _MD_EXTRAS  # noqa: E402
from services.chat_service import (
    TOOL_DEFINITIONS,
    ClaudeChatBackend,
    DocsRetrievedEvent,
    DoneEvent,
    OffloadEvent,
    ImageDisplayEvent,
    IterationEvent,
    OpenAICompatibleChatBackend,
    ThinkingEvent,
    TextTokenEvent,
    ToolCallEvent,
    ToolResultEvent,
    ModelCallEvent,
    TranscriptEvent,
    BrainFactsRetrievedEvent,
    VaultNotesRetrievedEvent,
    WebResultsRetrievedEvent,
    _current_owner,
    _current_token,
    _current_scope,
    _current_skills,
    _web_fetch_mode,
)
from services.clients import get_session_paperless
from services import dossier_merge as _dossier_merge
from services import skills as _skills_mod
from services import source_tag as _source_tag
from services.markdown_text import escape_intraword_underscores
from services import chat_attachments as attachments
from services.chat_attachments import strip_for_title
from services.credential_store import load_credentials, save_credentials
import services.chat_history_service as _chat_hist
from services import chat_edit

_DOC_ID_RE = re.compile(r"(?<!\]\()(?<![`\w])(#)(\d+)\b")
# A model links a document by its number: "[Segmentfreigabe L4](#356)" — an
# anchor in the chat's own page, which did nothing.
_MD_DOC_LINK_RE = re.compile(r"\[([^\]\n]{1,200})\]\(#(\d{1,7})\)")
# A web source as `services/web_citations` stores it: "([Name](url), [B](url))".
# Shown as reference numbers like a document's, the links in the source box.
_WEB_LINK = r"\[[^\]\n]{1,200}\]\(https?://[^)\s]+\)"
_WEB_CITE_RUN_RE = re.compile(r"[ \t]?\((" + _WEB_LINK + r"(?:, " + _WEB_LINK + r")*)\)")
_WEB_ONE_RE = re.compile(r"\[([^\]\n]{1,200})\]\((https?://[^)\s]+)\)")
_VAULT_LINK_RE = re.compile(r"\[([^\]]+)\]\(vault:([a-f0-9-]{32,})\)")
_VAULT_WIKI_RE = re.compile(r"`?\[\[([^\]|]+?)(?:\|[^\]]+)?\]\]`?")
_PARTIAL_CITE_RE = re.compile(r"\^?\[\^[^\]\s]{0,16}$|\^\[(?:#?\d[^\]\s]{0,15})?$|\^$")
_MD_TABLE_RE = re.compile(r"^\|.+\|[ \t]*\n\|[-: |]+\|", re.MULTILINE)


def _extract_markdown_csvs(text: str) -> list[bytes]:
    """Return UTF-8-BOM CSV bytes for every markdown table found in text."""
    import csv
    import io

    def _cells(line: str) -> list[str]:
        return [c.strip() for c in line.strip().strip("|").split("|")]

    def _table_to_csv(lines: list[str]) -> bytes | None:
        if len(lines) < 2:
            return None
        header = _cells(lines[0])
        rows = [
            _cells(row)
            for row in lines[2:]
            if row.strip() and not re.fullmatch(r"[\| \-:]+", row.strip())
        ]
        buf = io.StringIO()
        csv.writer(buf).writerows([header] + rows)
        return buf.getvalue().encode("utf-8-sig")

    results = []
    pos = 0
    while True:
        m = _MD_TABLE_RE.search(text, pos)
        if not m:
            break
        start = text.rfind("\n", 0, m.start()) + 1
        lines: list[str] = []
        for line in text[start:].splitlines():
            if line.strip().startswith("|"):
                lines.append(line)
            elif lines:
                break
        csv_bytes = _table_to_csv(lines)
        if csv_bytes:
            results.append(csv_bytes)
        # advance past this table
        pos = start + sum(len(ln) + 1 for ln in lines)
    return results


_CHECK_SVG = ('<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" '
              'd="M9 16.17 4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z"/></svg>')


def _fact_key(k: int) -> str:
    # Letters only: digits in a placeholder would meet the number and #id passes.
    return "\x02" + "".join(chr(97 + int(d)) for d in str(k)) + "\x02"


def _fact_mark(v) -> str:
    """The check mark behind a hard fact found in its source (`services/fact_check`):
    a tap opens the page with the fact marked."""
    _ = get_translator()
    label = _html.escape(_("Fact verified against source"), quote=True)
    return (f'<span class="pb-fact" role="button" tabindex="0" title="{label}" aria-label="{label}" '
            f'data-fact="{v.doc}-{v.page}" data-fact-q="{_html.escape(v.text, quote=True)}">{_CHECK_SVG}</span>')
# (An email's or calendar entry's check carries its reference: "mail-k2q7ab-0".)


def _inject_doc_links(
    text: str, vault_index: dict | None = None, titles: dict[int, str] | None = None,
    facts: list | None = None, personal: dict | None = None,
) -> str:
    # The verified facts' marks go in first, while the positions are the raw
    # text's; placeholders now, the mark itself at the end.
    fact_marks: dict[str, str] = {}
    for k, v in sorted(enumerate(facts or []), key=lambda kv: -(kv[1].mark if kv[1].mark >= 0 else kv[1].end)):
        key = _fact_key(k)
        fact_marks[key] = _fact_mark(v)
        at = v.mark if v.mark >= 0 else v.end  # behind the unit ("4.693 mm✓")
        text = text[:at] + key + text[at:]
    # Picture captions: short line, expand control, place opens the Source pane.
    text = rich_captions(text)
    # Before any link injection: a document filename is full of underscores and
    # markdown2 would eat them as emphasis markers.
    text = escape_intraword_underscores(text)

    def _vault_a(psid: str, label: str) -> str:
        return (
            f'<a href="#" data-vault-id="{psid}" '
            f'style="color:#60a5fa;text-decoration:underline;cursor:pointer;'
            f'touch-action:manipulation;">{label}'
            f'<span style="font-size:0.7em;vertical-align:super;margin-left:2px;opacity:0.7;">↗</span>'
            f'</a>'
        )

    # Replace explicit [name](vault:uuid) links the LLM may have written
    text = _VAULT_LINK_RE.sub(
        lambda m: _vault_a(m.group(2), m.group(1).replace("**", "")),
        text,
    )

    # Convert [[note-name]] wiki-links the LLM may write → clickable vault links
    if vault_index:
        def _wiki_replace(m: re.Match) -> str:
            name = m.group(1).strip()
            psid = vault_index.get(name.lower())
            if psid:
                return _vault_a(psid, name)
            return m.group(0)  # unknown note → leave as-is
        text = _VAULT_WIKI_RE.sub(_wiki_replace, text)

    # Citations become placeholders first: a model writing [^#241-p3] would
    # otherwise have its "#241" turned into a document link mid-marker.
    sups: list[str] = []

    def _sup(n: int, doc: int, page: int) -> str:
        sups.append(
            f'<sup class="pb-cite" data-cite="{doc}-{page}" data-n="{n}">{n}</sup>'
        )
        return f"\x00{len(sups) - 1}\x00"

    # While streaming, a marker arrives in pieces; hide the unfinished tail.
    text = _PARTIAL_CITE_RE.sub("", text)
    # Web markers of answers stored before they were linked: plain "(name)".
    text = web_citations.plain_web_refs(text)
    text, sources = number_citations(text, _sup)

    # Emails and calendar entries (services/personal_refs): numbered after the
    # documents, each citation its own number like a document's; a tap opens
    # the item in the Source tab, fetched live.
    pers: list[tuple[int, str]] = []
    last = [-1, ""]

    def _pers_sub(m: re.Match) -> str:
        ref = m.group(1).lower()
        if m.start() == last[0] and ref == last[1]:
            return ""
        last[0], last[1] = m.end(), ref
        n = len(sources) + len(pers) + 1
        pers.append((n, ref))
        sups.append(f'<sup class="pb-cite pb-pers-cite" data-cite="{ref}" data-n="{n}">{n}</sup>')
        return f"\x00{len(sups) - 1}\x00"

    text = personal_refs.REF_RE.sub(_pers_sub, text)

    # Web sources: numbered after the documents, in order of first use; the
    # number opens the page in a new tab, the box below lists name and link.
    web: dict[str, tuple[int, str]] = {}

    def _web_run(m: re.Match) -> str:
        chips = []
        for name, url in _WEB_ONE_RE.findall(m.group(1)):
            if url not in web:
                web[url] = (len(sources) + len(pers) + len(web) + 1, name)
            n = web[url][0]
            sups.append(
                f'<a class="pb-cite pb-web-cite" href="{_html.escape(url, quote=True)}" target="_blank" '
                f'rel="noopener" title="{_html.escape(name, quote=True)}">{n}</a>'
            )
            chips.append(f"\x00{len(sups) - 1}\x00")
        return "".join(chips)

    text = _WEB_CITE_RUN_RE.sub(_web_run, text)
    # A source list the model wrote at the end anyway: into the box, numbered.
    text, listed = web_citations.split_source_list(text)
    for name, url in listed:
        if url not in web:
            web[url] = (len(sources) + len(pers) + len(web) + 1, name)

    text = _MD_DOC_LINK_RE.sub(
        lambda m: (
            f'<a href="#" data-doc-id="{m.group(2)}" '
            f'style="color:var(--c-accent-text);text-decoration:underline;cursor:pointer;'
            f'touch-action:manipulation;">{m.group(1)} (&num;{m.group(2)})</a>'  # entity: no '#' for the pass below
        ),
        text,
    )
    text = _DOC_ID_RE.sub(
        lambda m: (
            f'<a href="#" data-doc-id="{m.group(2)}" '
            f'style="color:var(--c-accent-text);text-decoration:underline;cursor:pointer;'
            f'touch-action:manipulation;">#{m.group(2)}'
            f'<span style="font-size:0.7em;vertical-align:super;margin-left:2px;opacity:0.7;">↗</span>'
            f'</a>'
        ),
        text,
    )
    for key, mark in fact_marks.items():
        text = text.replace(key, mark)
    if not sources and not web and not pers:
        return text
    text = re.sub("\x00(\\d+)\x00", lambda m: sups[int(m.group(1))], text)
    return text.rstrip() + "\n\n" + _citation_list(sources, titles or {}, web, pers, personal) + "\n"


#: Source rows shown before "Show more".
SOURCES_SHOWN = 3


def _citation_list(sources: list[tuple[int, int, int]], titles: dict[int, str],
                   web: dict[str, tuple[int, str]] | None = None,
                   pers: list[tuple[int, str]] | None = None, personal: dict | None = None) -> str:
    """The source box under an answer: one row per document, its cited pages as
    numbered chips that open the page. A title not known yet is filled in by
    the browser once ``_fill_cite_titles`` has it."""
    _ = get_translator()
    page_label = _("p. {n}")
    dl_label = _html.escape(_("Download original file"), quote=True)
    # One chip per cited page, carrying every number that cites it; a tap
    # opens the page with the passage of its first number.
    by_doc: dict[int, list[tuple[int, list[int]]]] = {}
    for doc, page, ns in group_sources(sources):
        by_doc.setdefault(doc, []).append((page, ns))
    rows = []
    for doc, cited in by_doc.items():
        chips = "".join(
            f'<span class="pb-cite-item{"" if page else " is-bare"}" data-cite="{doc}-{page}" data-n="{ns[0]}">'
            f"<b>{', '.join(map(str, ns))}</b>"
            + (_html.escape(page_label.format(n=page)) if page else "")
            + "</span>"
            for page, ns in cited
        )
        title = _html.escape(titles.get(doc, ""))
        rows.append(
            f'<div class="pb-cite-doc"><a href="#" class="pb-cite-doclink" data-doc-id="{doc}">'
            f'<span class="pb-cite-title" data-doc="{doc}">{title}</span>'
            f'<span class="pb-cite-id">#{doc}</span></a>'
            f'<span class="pb-cite-pages">{chips}</span>'
            f'<a class="pb-cite-dl" href="/api/doc-download/{doc}" download title="{dl_label}" '
            f'aria-label="{dl_label}"><i class="q-icon notranslate material-icons">download</i></a></div>'
        )
    # Emails and calendar entries: one row each, the numbers that cite it.
    by_ref: dict[str, list[int]] = {}
    for n, ref in pers or []:
        by_ref.setdefault(ref, []).append(n)
    for ref, ns in by_ref.items():
        rec = (personal or {}).get(ref) or {}
        is_mail = personal_refs.kind_of(ref) == "mail"
        title = rec.get("subject") or (_("Email") if is_mail else _("Calendar entry"))
        sub = " · ".join(x for x in ((rec.get("from") or "") if is_mail else (rec.get("location") or ""),
                                     rec.get("date") or "") if x)
        icon = "mail" if is_mail else "event"
        rows.append(
            f'<div class="pb-cite-doc"><a href="#" class="pb-cite-doclink" data-cite="{ref}" data-n="{ns[0]}">'
            f'<i class="q-icon notranslate material-icons pb-cite-kind">{icon}</i>'
            f'<span class="pb-cite-title">{_html.escape(title)}</span>'
            f'<span class="pb-cite-id is-sub" title="{_html.escape(sub, quote=True)}">{_html.escape(sub)}</span></a>'
            f'<span class="pb-cite-pages"><span class="pb-cite-item is-bare" data-cite="{ref}" data-n="{ns[0]}">'
            f'<b>{", ".join(map(str, ns))}</b></span></span></div>'
        )
    for url, (n, name) in sorted((web or {}).items(), key=lambda kv: kv[1][0]):
        from urllib.parse import urlparse

        host = urlparse(url).hostname or ""
        host = host[4:] if host.startswith("www.") else host
        u = _html.escape(url, quote=True)
        site = host
        if name.lower().removeprefix("www.") == host.lower():
            # Only the site's name: the address itself says which page — whole,
            # site first, shortened in the middle so its end (often the
            # article's id) stays; the full address on hover.
            full = url.split("://", 1)[-1].removeprefix("www.").split("?")[0].rstrip("/")
            name = full if len(full) <= 90 else f"{full[:50]}…{full[-35:]}"
            site = ""
        rows.append(
            f'<div class="pb-cite-doc"><a href="{u}" target="_blank" rel="noopener" class="pb-cite-doclink" '
            f'title="{u}">'
            f'<span class="pb-cite-title">{_html.escape(name)}</span>'
            f'<span class="pb-cite-id">{_html.escape(site)}</span></a>'
            f'<span class="pb-cite-pages"><a class="pb-cite-item is-bare" href="{u}" target="_blank" '
            f'rel="noopener"><b>{n}</b></a></span></div>'
        )
    head = _html.escape(_("Sources"))
    body = "".join(rows)
    if len(rows) > SOURCES_SHOWN:
        # The first few stay in sight; the rest behind "Show n more" — a long
        # answer's box pushed the next question off the screen.
        more = _html.escape(_("Show {n} more").format(n=len(rows) - SOURCES_SHOWN))
        less = _html.escape(_("Show less"))
        body = ("".join(rows[:SOURCES_SHOWN])
                + f'<details class="pb-cite-more"><summary><span class="m">{more}</span>'
                f'<span class="l">{less}</span></summary>{"".join(rows[SOURCES_SHOWN:])}</details>')
    return f'<div class="pb-cite-list"><div class="pb-cite-head">{head}</div>{body}</div>'


async def _resolve_vault_wiki_links(text: str, index: dict, username: str) -> None:
    """Query vault_chroma for any [[name]] in text not yet in index, add pbrain_id."""
    from services.clients import vault_chroma
    unresolved = [
        m.group(1).strip()
        for m in _VAULT_WIKI_RE.finditer(text)
        if m.group(1).strip().lower() not in index
    ]
    if not unresolved or not username:
        return
    try:
        total = await vault_chroma.count()
        if not total:
            return
        for name in set(unresolved):
            # EXACT filename match only. A [[Foo]] must open the note literally
            # named Foo. No semantic fallback — guessing the embedding-nearest
            # note is exactly what made wrong notes open (e.g. a non-existent
            # [[Urlaubslog]] resolving to an unrelated note). If there's no exact
            # match, leave the [[name]] as plain text (no link).
            try:
                exact = await vault_chroma.get(
                    where={"$and": [
                        {"user": {"$eq": username}},
                        {"note_name": {"$eq": name}},
                    ]}
                )
                if exact:
                    psid = (exact[0].get("metadata") or {}).get("pbrain_id", "")
                    if psid:
                        index[name.lower()] = psid
            except Exception:
                pass
    except Exception:
        pass



_TABS_H = "48px"
#: German prose and JSON tool schemas run 3–4 characters a token in the
#: tokenizers in use; the meter is an estimate either way.
_CHARS_PER_TOKEN = 3.5

# ── Tool groups (display name, icon, [tool names in TOOL_DEFINITIONS]) ────────
_TOOL_GROUPS: list[tuple[str, str, list[str]]] = [
    (
        "documents",
        "description",
        [
            "search",
            "search_exact",
            "find_similar_documents",
            "get_document_details",
            "get_document_table",
            "get_document_page_text",
            "show_document_image",
            "analyze_picture",
            "get_actions",
        ],
    ),
    ("email", "email", ["search_emails"]),
    ("calendar", "calendar_month", ["search_calendar"]),
    ("web", "public", ["web_search", "web_fetch_page", "web_page_images"]),
    ("calculate", "calculate", ["calculate"]),
    ("visual", "visibility", ["view_document_page"]),
    ("memory", "psychology", ["remember_fact", "create_deadline", "search_memory", "update_brain_fact", "delete_brain_fact"]),
    ("vault", "book", ["vault_search"]),
    # Letters and email drafts are buttons in the conversation menu
    # (app_ui/compose_dialogs.py), not tools. This one writes into Paperless
    # straight away — worth its own switch.
    ("document_notes", "sticky_note_2", ["create_note"]),
]
_TOOL_ALWAYS_ON: set[str] = {
    "get_current_date",
    # Only offered when the active expert has more skills than fit inline
    # (services/skills.prompt_block) — see _active_tools().
    "use_skill",
}
_TOOL_GROUP_DEFAULTS: dict[str, bool] = {
    name: (name != "visual") for name, _, _ in _TOOL_GROUPS
}

# Stored tool_prefs used the old German group names — map them once on load.
_LEGACY_GROUP_KEYS: dict[str, str] = {
    "Dokumente": "documents", "E-Mail": "email", "Kalender": "calendar",
    "Web": "web", "Rechnen": "calculate", "Visuell": "visual",
    "Gedächtnis": "memory", "Vault": "vault",
    "Erstellen": "create",
}

# Guard: every tool MUST belong to a group (or be always-on), otherwise it is
# silently dropped by _active_tools() and the model can never call it — exactly
# the bug create_deadline hit. Fail loudly at import instead.
_GROUPED_TOOLS: set[str] = _TOOL_ALWAYS_ON | {
    tool for _, _, tool_names in _TOOL_GROUPS for tool in tool_names
}
_UNGROUPED_TOOLS: set[str] = {t["name"] for t in TOOL_DEFINITIONS} - _GROUPED_TOOLS
assert not _UNGROUPED_TOOLS, (
    f"Tools nicht in _TOOL_GROUPS/_TOOL_ALWAYS_ON eingetragen (würden stumm "
    f"herausgefiltert): {sorted(_UNGROUPED_TOOLS)}"
)

# Quick-chip labels + prompts are defined (translated) at render time inside
# chat() as _QUICK_CHIPS_LOCAL.


def _activity_hint(_tool_name: str, tool_input: dict) -> str:
    """Extract a short readable hint from tool input for the activity bar."""
    _ = get_translator()
    q = tool_input.get("query") or tool_input.get("text") or ""
    doc_id = tool_input.get("document_id") or tool_input.get("source_doc_id")
    if q:
        short = q[:60].rstrip()
        return f": {short}{'…' if len(q) > 60 else ''}"
    if doc_id:
        return _(": Doc #{id}").format(id=doc_id)
    return ""


# How much of a finding goes along with each turn of a "Chat about this".
FINDING_CTX_CHARS = 6000

_CHAT_CSS = """<style>
html, body { overflow: hidden !important; }
.q-page { min-height: 0 !important; overflow: hidden !important; }
.chat-main-col {
    position: fixed !important;
    top: var(--q-header-height, 52px) !important;
    left: 0 !important; right: 0 !important; bottom: 0 !important;
}
.chat-splitter > .q-splitter__panel {
    position: relative !important; overflow: hidden !important;
}
.chat-splitter > .q-splitter__panel:first-child {
    border-right: 1px solid var(--c-border) !important;
}
.dl-table th {
    background: var(--c-surface) !important; color: var(--c-text-muted) !important;
    font-size: 0.75rem !important; padding: 6px 10px !important;
}
.dl-table td {
    color: var(--c-text-2) !important; font-size: 0.75rem !important;
    padding: 4px 10px !important; white-space: normal !important;
    word-break: break-word; vertical-align: top;
}
.dl-table .q-table { background: transparent !important; }
.dl-table .q-table__container { border: 1px solid var(--c-border); border-radius: 4px; }
.dl-splitter > .q-splitter__panel { position: relative !important; overflow: hidden !important; }
.dl-splitter > .q-splitter__panel:first-child { border-right: 1px solid var(--c-border) !important; }
.chat-md { color: var(--c-text-2); font-size: 0.875rem; line-height: 1.6; }
.chat-md p { margin: 0 0 0.4rem 0; }
.chat-md p:last-child { margin-bottom: 0; }
.chat-md ul, .chat-md ol { padding-left: 1.4rem; margin: 0 0 0.4rem 0; }
.chat-md li { margin-bottom: 0.15rem; }
.chat-md li:has(> input[type="checkbox"]) { list-style: none; margin-left: -1.15rem; }
.chat-md input[type="checkbox"] { margin-right: 0.45rem; vertical-align: -0.1em; accent-color: var(--c-accent); }
.chat-md strong { color: var(--c-text); }
.chat-md em { color: var(--c-text-2); }
.chat-md code { background: var(--c-surface-3); border: 1px solid var(--c-border); border-radius: 4px; padding: 0.05rem 0.3rem; font-family: monospace; font-size: 0.85em; color: var(--c-text); }
.chat-md pre { background: var(--c-bg); border: 1px solid var(--c-border); border-radius: 6px; padding: 0.75rem; overflow-x: auto; margin: 0.4rem 0; }
.chat-md pre code { background: transparent; padding: 0; color: var(--c-text-2); }
.chat-md h1, .chat-md h2, .chat-md h3 { color: var(--c-text); margin: 0.5rem 0 0.2rem 0; font-weight: 600; }
.chat-md h1 { font-size: 1rem; }
.chat-md h2 { font-size: 0.95rem; }
.chat-md h3 { font-size: 0.875rem; }
.chat-md blockquote { border-left: 3px solid var(--c-accent); padding-left: 0.75rem; color: var(--c-text-muted); margin: 0.4rem 0; }
/* A wide table scrolls inside the bubble instead of stretching it. `display:
   block` makes the table its own scroll container; `width: max-content` lets
   the columns keep their natural width inside it, and `max-width: 100%` is what
   stops the bubble from growing. Narrow tables still fill the bubble via the
   min-width. Cells keep their table display, so the layout is unaffected. */
.chat-md table {
  display: block; overflow-x: auto; width: max-content; max-width: 100%; min-width: 100%;
  border-collapse: collapse; margin: 0.4rem 0; font-size: 0.8em;
}
.chat-md th { background: var(--c-border); color: var(--c-text-muted); padding: 4px 8px; text-align: left; white-space: nowrap; }
.chat-md td { border-top: 1px solid var(--c-border); padding: 4px 8px; color: var(--c-text-2); }
/* Cells opt out of the bubble's `overflow-wrap: anywhere`. With it, a cell's
   min-content width is one character, so the auto table layout squeezes a
   narrow column until "Karlsruhe" reads as five stacked pairs of letters.
   Word-level wrapping keeps each column at least as wide as its longest word.

   The floor is what stops a column from being sized by its *header* — "Ort"
   is three characters, and inside a bubble the table is laid out at min-content,
   so the data underneath got whatever the heading needed. Measured at 390px on a
   five-column table: 4rem still wrapped "1.240,00 EUR" and "2026-03-14" onto two
   lines, 6rem put every value on one line, and beyond that only the horizontal
   scroll grew (509px at 6rem, 640px at 8rem). Long prose in a cell still wraps
   — the floor is a minimum, not a fixed width. */
.chat-md td, .chat-md th { overflow-wrap: normal; word-break: normal; min-width: 6rem; }
/* The bubble itself must never be the thing that scrolls the page sideways.
   `min-width: 0` is the load-bearing part: a flex item's automatic minimum size
   is its content, and in CSS min-width beats max-width — so without this the
   bubble's `max-width: 85%` loses against a max-content-wide table and the
   whole bubble grows past the screen. The bubble carries the same override. */
.chat-md { max-width: 100%; min-width: 0; overflow-wrap: anywhere; }
/* Pictures from show_document_image: a preview, not the page — a tap opens it
   in the picture box (`__pbImgBox`) with zoom and the whole description. */
.chat-md img {
    display: block; max-width: 100%; height: auto; max-height: 70vh;
    object-fit: contain; border-radius: 8px; margin: 0.5rem 0 0.15rem 0;
    border: 1px solid var(--c-border); background: var(--c-bg); cursor: zoom-in;
}
.chat-md img[src^="/api/doc-image/"] { max-width: min(100%, 340px); max-height: 260px; }
.chat-md .chat-img-cap {
    display: flex; align-items: baseline; gap: 0.35rem; max-width: min(100%, 340px);
    font-size: 0.72rem; color: var(--c-text-muted); margin-bottom: 0.4rem;
}
.chat-md .chat-img-cap .pb-cap-t {
    flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.chat-md .chat-img-cap.open { flex-wrap: wrap; }
.chat-md .chat-img-cap.open .pb-cap-t { white-space: normal; flex-basis: 100%; order: 3; color: var(--c-text-2); }
.chat-md .chat-img-cap .pb-cap-more, .chat-md .chat-img-cap .pb-cap-src {
    flex: 0 0 auto; color: var(--c-accent-text); text-decoration: none; cursor: pointer; white-space: nowrap;
}
.chat-md .chat-img-cap .pb-cap-more::before { content: "▾"; }
.chat-md .chat-img-cap.open .pb-cap-more::before { content: "▴"; }
.chat-md .chat-img-cap .pb-cap-src:hover { text-decoration: underline; }
/* The picture box. */
.pb-imgbox { position: fixed; inset: 0; z-index: 7000; background: rgba(0,0,0,.55);
    display: flex; align-items: center; justify-content: center; }
.pb-imgbox-panel { background: var(--c-surface); color: var(--c-text); border: 1px solid var(--c-border);
    border-radius: 12px; width: min(920px, 94vw); height: min(86vh, 900px);
    display: flex; flex-direction: column; overflow: hidden; box-shadow: 0 10px 40px rgba(0,0,0,.35); }
.pb-imgbox-bar { display: flex; align-items: center; gap: 0.25rem; padding: 0.4rem 0.5rem;
    border-bottom: 1px solid var(--c-border); }
.pb-imgbox-bar .t { flex: 1; min-width: 0; font-size: 0.85rem; font-weight: 600;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pb-imgbox-bar button { background: none; border: 0; color: var(--c-text-2); cursor: pointer;
    width: 32px; height: 32px; border-radius: 8px; display: inline-flex; align-items: center; justify-content: center; }
.pb-imgbox-bar button:hover { background: var(--c-surface-2); color: var(--c-text); }
.pb-imgbox-bar .z { font-size: 0.75rem; color: var(--c-text-muted); min-width: 3rem; text-align: center; }
.pb-imgbox-view { flex: 1 1 auto; min-height: 0; overflow: auto; background: var(--c-bg);
    cursor: grab; touch-action: pan-x pan-y; }
.pb-imgbox-view.drag { cursor: grabbing; }
.pb-imgbox-view img { display: block; margin: auto; max-width: none; max-height: none;
    user-select: none; -webkit-user-drag: none; }
.pb-imgbox-desc { flex: 0 0 auto; max-height: 30%; overflow: auto; padding: 0.6rem 0.8rem;
    border-top: 1px solid var(--c-border); font-size: 0.82rem; line-height: 1.45; color: var(--c-text-2); }
.pb-imgbox-desc .ctx { margin-top: 0.35rem; color: var(--c-text-muted); }
@media (max-width: 640px) { .pb-imgbox-panel { width: 100vw; height: 100dvh; border-radius: 0; } }
/* Chat history left drawer — always available (desktop + mobile). Its width
   lives on :root, so the chat column can make room for it (docked, below). */
:root { --hist-w: 252px; }
.chat-history-drawer {
    position: fixed !important;
    top: var(--q-header-height, 52px);
    left: calc(-1 * var(--hist-w) - 4px); bottom: 0;
    width: var(--hist-w) !important;
    background: var(--c-bg-deep); border-right: 1px solid var(--c-border);
    box-shadow: 4px 0 24px rgba(0,0,0,.75);
    z-index: 501; transition: left .3s cubic-bezier(.4,0,.2,1);
    display: flex; flex-direction: column; overflow: hidden;
}
.chat-history-drawer.open { left: 0 !important; }
/* A wide screen: the open drawer is a column beside the chat, not an overlay
   over it — no scrim, no shadow, the chat column starts after it. */
.chat-main-col { transition: left .3s cubic-bezier(.4,0,.2,1); }
body.pb-hist-dragging .chat-main-col { transition: none; }
@media (min-width: 1024px) {
    /* `width: auto`: the column carries `w-full`, and width: 100% beat
       left + right — shifted, it ran past the right edge. */
    body:not(.pb-compact):has(.chat-history-drawer.open) .chat-main-col {
        left: var(--hist-w) !important; width: auto !important; }
    .chat-history-drawer { box-shadow: none !important; }
    .chat-history-scrim.open { display: none !important; }
}
.chat-hist-resize {
    position: absolute; right: 0; top: 0; bottom: 0;
    width: 5px; cursor: col-resize; z-index: 2;
    background: transparent; transition: background .15s;
}
.chat-hist-resize:hover, .chat-hist-resize.dragging { background: var(--c-accent-border); }
.chat-history-scrim {
    display: none; position: fixed;
    top: var(--q-header-height, 52px); left: 0; right: 0; bottom: 0;
    z-index: 500; background: rgba(0,0,0,.5);
}
.chat-history-scrim.open { display: block; }
.chat-history-item {
    display: flex; align-items: center; gap: 2px;
    padding: 5px 6px 5px 10px; border-radius: 6px;
    border-left: 2px solid transparent;
    transition: background .15s; min-width: 0;
}
.chat-history-item:hover { background: var(--c-surface-2); }
.chat-history-item:hover .chat-hist-actions { opacity: 1; }
.chat-history-item.active { background: var(--c-surface-3); border-left-color: var(--c-accent); }
.chat-hist-actions { opacity: 0; transition: opacity .15s; display: flex; gap: 0; flex-shrink: 0; }
/* A note the user added: a bar across the conversation, not a bubble. */
.pb-note-bar { max-width: min(92%, 640px); width: 100%; margin: 4px 0; padding: 6px 14px 8px;
    border-top: 1px dashed var(--c-border-strong); border-bottom: 1px dashed var(--c-border-strong);
    text-align: center; color: var(--c-text-2); font-size: .82rem; }
.pb-note-head { justify-content: center; font-size: .68rem; font-weight: 600; color: var(--c-text-muted);
    margin-bottom: 2px; }
.pb-note-text { overflow-wrap: anywhere; }
/* A one-line note stays centred; anything with structure (a carried-over
   answer: paragraphs, lists, tables) reads from the left. */
.pb-note-text > p:only-child { margin: 0; }
.pb-note-text:has(> :nth-child(2)), .pb-note-text:has(table, ul, ol, pre) { text-align: left; }
/* Edit mode: a tick box per message, the ticked ones tinted. */
body.pb-editing .chat-quick-strip { display: none !important; }
.pb-edit-item { gap: 4px; padding: 2px 4px; border-radius: 10px; min-width: 0; }
.pb-edit-item.is-sel { background: var(--c-accent-soft); }
.chat-edit-bar { flex-shrink: 0; background: var(--c-bg-deep); border-top: 1px solid var(--c-surface-2);
    padding: 8px 12px; }
.chat-edit-inner { max-width: 860px; margin: 0 auto; width: 100%; display: flex; align-items: center;
    gap: 6px; flex-wrap: wrap; row-gap: 4px; }
.chat-edit-count { flex: 1 1 140px; min-width: 0; font-size: .75rem; color: var(--c-text-muted); }
/* A section of the list: a rule above, darker type, and it stays at the top
   while its rows scroll under it — the sections read as sections. */
.chat-hist-group { gap: 6px; padding: 8px 8px 5px 10px; margin-top: 8px; font-size: .76rem;
    font-weight: 700; color: var(--c-text-2); min-width: 0; border-top: 1px solid var(--c-border);
    position: sticky; top: 0; z-index: 1; background: var(--c-bg-deep); }
.chat-hist-group:first-child { margin-top: 0; }
.chat-hist-group .q-icon { color: var(--c-text-muted); }
.chat-hist-count { font-weight: 500; color: var(--c-text-muted); font-size: .7rem; font-variant-numeric: tabular-nums; }
.chat-hist-more { align-self: flex-start; margin-left: 4px; font-size: .7rem !important;
    color: var(--c-text-muted) !important; }
/* Folders of the pinned section: a row that folds its conversations. */
.chat-pin-folder { display: flex; align-items: center; gap: 5px; padding: 4px 4px 4px 8px; border-radius: 6px;
    cursor: pointer; font-size: .75rem; font-weight: 600; color: var(--c-text-2); min-width: 0; }
.chat-pin-folder:hover { background: var(--c-surface-2); }
.chat-pin-folder:hover .chat-hist-actions { opacity: 1; }
.chat-pin-folder .q-icon { color: var(--c-text-muted); flex-shrink: 0; }
.chat-history-item.in-folder { margin-left: 14px; }
@media (max-width: 767px) {
    .chat-hist-actions { opacity: 1 !important; }
}
/* Mobile: docs panel slides in from right as fixed overlay */
@media (max-width: 767px) {
    .chat-splitter > .q-splitter__panel.q-splitter__before { width: 100% !important; }
    .chat-splitter .q-splitter__separator-area { display: none !important; }
    .chat-docs-mobile {
        position: fixed !important;
        top: var(--q-header-height, 52px); right: -100%; bottom: 0;
        width: 94% !important; max-width: 480px !important;
        background: var(--c-bg); border-left: 1px solid var(--c-border);
        box-shadow: -4px 0 24px rgba(0,0,0,.7);
        z-index: 500; transition: right .3s cubic-bezier(.4,0,.2,1); overflow: hidden;
    }
    .chat-docs-mobile.open { right: 0 !important; }
    .chat-docs-scrim {
        display: none; position: fixed;
        top: var(--q-header-height, 52px); left: 0; right: 0; bottom: 0;
        z-index: 499; background: rgba(0,0,0,.5);
    }
    .chat-docs-scrim.open { display: block; }
    /* Tighter spacing in the narrow drawer so cards don't force overflow */
    .chat-docs-mobile .doc-cards-row { gap: 8px !important; padding: 8px !important; }
    .chat-docs-mobile .chat-results-exp .q-expansion-item__container > .q-item { padding: 0 6px; }
}
@media (min-width: 768px) {
    .chat-docs-mobile { display: none !important; }
    .chat-docs-scrim { display: none !important; }
}
@media (max-width: 767px) {
    .chat-temp-input { display: none !important; }
}
/* Narrow by width, never by orientation: the findings dock is wider than
   tall when dragged low, and the pickers then ran past the screen. */
@media (max-width: 767px) {
    .chat-expert-sel { min-width: 4.5rem !important; max-width: 6.5rem !important; }
    .chat-expert-sel .q-field__native { font-size: 0.7rem !important; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .chat-expert-sel .q-field__control { padding-left: 4px !important; padding-right: 2px !important; }
    .chat-expert-sel .q-field__prepend { padding-right: 2px; }
    .chat-model-sel { min-width: 5rem !important; max-width: 7rem !important; }
    .chat-model-sel .q-field__native { font-size: 0.7rem !important; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .chat-model-sel .q-field__control { padding-left: 6px !important; padding-right: 2px !important; }
    .chat-title { display: none !important; }
}
/* A phone: the two pickers share the row's free width instead of sitting
   at a fixed small size behind an empty spacer. */
@media (max-width: 767px) {
    .chat-head-spacer { display: none !important; }
    .chat-expert-sel, .chat-model-sel { flex: 1 1 0 !important; min-width: 0 !important; max-width: none !important;
        width: auto !important; }
    .chat-expert-sel { flex-grow: 0.8 !important; }
}
@media (max-width: 767px) and (orientation: portrait) {
    .chat-temp-input { display: flex !important; }
    .chat-backend-sel { min-width: 5.5rem !important; max-width: 7rem !important; }
    .chat-backend-sel .q-field__native { font-size: 0.7rem !important; }
    .chat-backend-sel .q-field__control { padding-left: 6px !important; padding-right: 2px !important; }
}
/* Quick chips horizontal scroll, no scrollbar */
.chat-quick-strip { overflow-x: auto; overflow-y: hidden; scrollbar-width: none; }
.chat-quick-strip::-webkit-scrollbar { display: none; }
/* Prominent chat input */
.chat-main-input .q-field__control {
    border-color: var(--c-border-strong) !important;
    border-radius: 12px !important;
    background: var(--c-surface) !important;
}
.chat-main-input .q-field__control:hover {
    border-color: var(--c-border-strong) !important;
}
.chat-main-input.q-field--focused .q-field__control {
    border-color: var(--c-accent) !important;
    box-shadow: 0 0 0 3px var(--c-accent-soft) !important;
}
.chat-main-input .q-field__native { color: var(--c-text-2) !important; }
/* The model and backend selects are not user input in the accent sense — they
   pick a setting. Neutral border, so the accent keeps meaning one thing. */
.chat-model-sel .q-field__control:before,
.chat-model-sel .q-field__control:after,
.chat-expert-sel .q-field__control:before,
.chat-expert-sel .q-field__control:after,
.chat-backend-sel .q-field__control:before,
.chat-backend-sel .q-field__control:after {
    border-color: var(--c-border-strong) !important;
}
/* Input row controls: neutral icons, and a send button with the input's
   corner radius — a round button read as a foreign element next to it. */
.chat-input-tool { flex-shrink: 0; min-width: 36px; width: 36px; height: 36px;
    color: var(--c-text-muted); border-radius: 10px; }
.chat-input-tool:hover { color: var(--c-text); }
/* A phone: tools and compression move from the input row into the
   conversation menu above the chat — the row is the input, mic and send. */
.chat-menu-tool { display: none !important; }
@media (max-width: 767px) {
    .chat-input-row .chat-input-tool { display: none !important; }
    body:not(.pb-compact) .chat-menu-tool { display: flex !important; }
    .chat-input-row { padding: 8px 10px !important; }
}
.chat-send-btn { flex-shrink: 0; width: 44px; height: 44px; border-radius: 12px; }
/* Attach: in the row on every width (unlike the tool buttons) — asking about
   a file is the input, not configuration. */
.chat-attach-btn { flex-shrink: 0; min-width: 36px; width: 36px; height: 36px;
    color: var(--c-text-muted); border-radius: 10px; }
.chat-attach-btn:hover { color: var(--c-text); }
.chat-attach-upload { display: none !important; }
.chat-attach-strip { max-width: 860px; margin: 0 auto; width: 100%; padding: 6px 16px 0;
    display: flex; flex-wrap: wrap; gap: 6px; }
.pb-attach-chips { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 6px; white-space: normal; }
.pb-attach-chip { display: inline-flex; align-items: center; gap: 4px; max-width: 100%;
    padding: 2px 8px; border-radius: 8px; font-size: 0.75rem; color: var(--c-text-2);
    background: color-mix(in srgb, currentColor 10%, transparent); min-width: 0; }
.pb-attach-chip .q-icon { font-size: 14px; flex-shrink: 0; }
.pb-attach-name { overflow-wrap: anywhere; min-width: 0; }
.pb-attach-pages { color: var(--c-text-muted); flex-shrink: 0; }
.pb-attach-chip.is-error { color: var(--c-warn); background: var(--c-warn-bg); }
.chat-send-btn .q-icon { font-size: 20px; }
/* Mic button active state */
.chat-mic-btn.mic-active { background: #450a0a !important; }
.chat-mic-btn.mic-active .q-icon, .chat-mic-btn.mic-active i { color: #f87171 !important; }
/* Tool panel checkbox label size */
.chat-tool-cb .q-checkbox__label { font-size: 0.72rem !important; color: var(--c-text-muted) !important; }
/* Right-edge drawer handle (slider flag, mid-right screen edge) */
.chat-edge-handle {
    position: fixed; right: 0; top: 50%; transform: translateY(-50%);
    width: 22px; height: 96px; z-index: 498;
    background: var(--c-surface);
    border: 1px solid var(--c-border); border-right: none;
    border-radius: 10px 0 0 10px;
    display: flex; align-items: center; justify-content: center;
    cursor: pointer; user-select: none;
    transition: right .3s cubic-bezier(.4,0,.2,1), background .15s;
    box-shadow: -2px 0 10px rgba(0,0,0,0.35);
}
/* Keyboard shrinks the mobile viewport: a handle at 50% lands exactly on the
   send button. Park it at 25% on mobile instead. Must come AFTER the base
   rule above — equal specificity, source order decides. */
@media (max-width: 767px) {
    .chat-edge-handle { top: 25%; }
}
.chat-edge-handle:hover { background: var(--c-surface-2); }
.chat-edge-handle .q-icon { color: var(--c-text-muted); font-size: 18px; }
.chat-edge-handle.has-results {
    background: var(--c-accent-soft);
    border-color: var(--c-accent-border);
}
.chat-edge-handle.has-results .q-icon { color: var(--c-accent-text); }
.chat-edge-badge {
    position: absolute; top: -7px; left: -9px; z-index: 2;
    background: var(--c-accent); color: #fff;
    font-size: 0.6rem; font-weight: 700; line-height: 1;
    border-radius: 999px; padding: 2px 5px; min-width: 16px;
    text-align: center; pointer-events: none;
    box-shadow: 0 1px 4px rgba(0,0,0,0.5);
}
@keyframes results-pulse {
    0% { box-shadow: 0 0 0 0 rgba(79,124,243,0.7); }
    100% { box-shadow: 0 0 0 12px rgba(79,124,243,0); }
}
.chat-edge-handle.pulse { animation: results-pulse 0.9s ease-out 2; }
/* Quasar gives q-scrollarea__content min-width:100% + absolute positioning,
   so it grows to max-content (two 208px cards side by side) and overflows the
   narrow mobile drawer, clipping expansions/cards on the right. Cap it. */
.chat-results-scroll .q-scrollarea__content { max-width: 100%; }
/* Citations: small numbered pills behind a sentence, a source line under the
   answer. Neutral at rest; the accent marks the one whose source is open. */
.pb-cite {
    display: inline-block; min-width: 1.35em; padding: 0 .35em; margin-left: 2px;
    border-radius: .7em; font-size: .68em; line-height: 1.45; text-align: center;
    vertical-align: super; background: var(--c-accent-soft); color: var(--c-accent-text);
    box-shadow: inset 0 0 0 1px var(--c-accent-border);
    /* Quasar's normalize lifts every <sup> another half line (position:
       relative; top: -.5em): a document's number stood above a web page's. */
    position: relative; top: 0;
    cursor: pointer; user-select: none; touch-action: manipulation;
}
.pb-cite:hover, .pb-cite-item:hover { color: var(--c-text); }
.chat-md a.pb-web-cite, .chat-md a.pb-cite-item { text-decoration: none; color: var(--c-accent-text); }
/* The user's own message: an accent tint, not a solid slab. */
.pb-user-bubble {
    background: var(--c-accent-soft); border: 1px solid var(--c-accent-border);
    border-radius: 12px 12px 3px 12px; padding: 10px 14px; font-size: 0.875rem;
    color: var(--c-text); word-break: break-word; line-height: 1.5;
    /* The user's line breaks (Shift+Enter) are part of what they wrote. */
    white-space: pre-wrap;
}
.chat-bubble { border: 1px solid var(--c-border); }
/* Quasar's default track is a pale grey that vanishes on the light surface.
   Its colour class is layered !important, so set the SVG stroke instead. */
.chat-ctx-ring .q-circular-progress__track { stroke: var(--c-border-strong) !important; }
.pb-cite.is-active { background: var(--c-accent); color: #fff; }
/* A hard fact found in its source (services/fact_check): a small green check
   right behind it; a tap opens the page with the fact marked. */
.pb-fact { display: inline-flex; vertical-align: -0.12em; margin-left: 1px; color: var(--c-ok);
    cursor: pointer; border-radius: 3px; touch-action: manipulation; }
.pb-fact svg { width: .85em; height: .85em; }
.pb-fact:hover, .pb-fact.is-active { background: var(--c-ok-soft); }
/* The tooltip a touch screen does not show, for a moment after the tap. */
.pb-fact-tip { position: fixed; z-index: 9000; max-width: 80vw; padding: 4px 8px; border-radius: 6px;
    font-size: .75rem; background: var(--c-surface); color: var(--c-ok); border: 1px solid var(--c-ok-soft);
    box-shadow: 0 2px 10px rgba(0,0,0,.25); pointer-events: none; transition: opacity .4s; }
.pb-fact-tip.is-gone { opacity: 0; }
.pb-cite-list {
    display: flex; flex-direction: column; gap: 4px; margin-top: 10px; padding: 8px 10px;
    border: 1px solid var(--c-border); border-radius: 8px; background: var(--c-surface-2);
    font-size: .75rem; line-height: 1.45; color: var(--c-text-muted);
}
.pb-cite-head { font-size: .7rem; font-weight: 600; color: var(--c-text-muted); }
/* Title and chips share a row while the title has room; on a phone the
   chips drop below it instead of squeezing the title to a few letters. */
.pb-cite-doc {
    display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px 10px; min-width: 0;
}
.chat-md a.pb-cite-doclink {
    flex: 1 1 18em; display: flex; align-items: baseline; gap: 6px; min-width: 0;
    color: var(--c-text-2); text-decoration: none; touch-action: manipulation;
}
.chat-md a.pb-cite-doclink:hover .pb-cite-title { color: var(--c-text); text-decoration: underline; }
.pb-cite-title { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pb-cite-id { flex-shrink: 0; color: var(--c-text-muted); font-size: .7rem; }
/* An email's sender and date, a calendar entry's place: as long as they like,
   so they shrink with an ellipsis instead of pushing the row out of the box. */
.pb-cite-id.is-sub { flex-shrink: 1; min-width: 0; max-width: 45%; overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; }
.pb-cite-pages { display: flex; flex-wrap: wrap; gap: 4px; margin-left: auto; }
.pb-cite-item {
    display: inline-flex; align-items: center; gap: 4px; padding: 0 6px 0 0;
    border-radius: .7em; background: var(--c-surface-3); color: var(--c-text-2);
    cursor: pointer; white-space: nowrap; touch-action: manipulation;
}
.pb-cite-item b {
    display: inline-block; min-width: 1.45em; padding: 0 .3em; border-radius: .7em;
    text-align: center; background: var(--c-border-strong); color: var(--c-text);
    font-weight: 600;
}
.pb-cite-item.is-bare { padding-right: 0; }
.chat-md a.pb-cite-dl {
    display: inline-flex; align-items: center; align-self: center; color: var(--c-text-muted);
    text-decoration: none; font-size: 1rem; touch-action: manipulation;
}
.chat-md a.pb-cite-dl:hover { color: var(--c-text); }
.pb-cite-item.is-active b { background: var(--c-accent); color: #fff; }
.pb-cite-more > summary { list-style: none; cursor: pointer; font-size: .72rem;
    color: var(--c-text-muted); padding: 2px 0; }
.pb-cite-more > summary::-webkit-details-marker { display: none; }
.pb-cite-more > summary:hover { color: var(--c-text); }
.pb-cite-more[open] > summary .m, .pb-cite-more:not([open]) > summary .l { display: none; }
.pb-drawer-tabbar {
    position: absolute; top: 0; left: 0; right: 0; height: 40px; gap: 4px;
    padding: 0 8px; align-items: center; flex-wrap: nowrap;
    background: var(--c-surface); border-bottom: 1px solid var(--c-border);
}
.q-btn.pb-drawer-tab { color: var(--c-text-muted); }
.q-btn.pb-drawer-tab.is-active { color: var(--c-text); }
.pb-drawer-tab.is-active::after {
    content: ""; position: absolute; left: 8px; right: 8px; bottom: -1px;
    height: 2px; background: var(--c-accent);
}
.pb-src-head {
    flex-shrink: 0; padding: 6px 8px 6px 12px; min-width: 0;
    border-bottom: 1px solid var(--c-border);
}
.pb-src-head .q-btn { color: var(--c-text-2); }
.pb-src-title {
    flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.pb-src-scroll {
    flex: 1; min-height: 0; width: 100%; overflow-y: auto; overflow-x: hidden;
    position: relative;
}
.pb-src-quote {
    margin: 10px 12px 4px; padding: 4px 10px; font-size: .8rem; line-height: 1.5;
    color: var(--c-text-2); border-left: 2px solid var(--c-accent);
    overflow-wrap: anywhere; white-space: pre-wrap;
}
.pb-src-page { position: relative; margin: 8px; background: #fff; }
.chat-src-overlay { position: fixed; inset: 0; z-index: 5000; display: none; flex-direction: column;
    background: var(--c-bg); }
.chat-src-overlay.open { display: flex; }
.chat-src-overlay-bar { flex-shrink: 0; padding: 4px 6px; border-bottom: 1px solid var(--c-border); }
.chat-src-overlay-body { position: relative; flex: 1; min-height: 0; }
.pb-src-img { display: block; width: 100%; height: 100%; object-fit: contain; }
.pb-src-hl {
    position: absolute; pointer-events: none; border-radius: 2px;
    background: var(--c-hl); box-shadow: 0 0 0 1px var(--c-hl-line);
    mix-blend-mode: multiply;
}
.pb-src-hl.is-other { background: var(--c-hl-soft); box-shadow: none; }
/* A picture is framed, not painted: under a wash a chart is hard to read. */
.pb-src-hl.is-pic { background: var(--c-hl-soft); box-shadow: 0 0 0 2px var(--c-hl-line);
    border-radius: 3px; mix-blend-mode: normal; }
.pb-src-hl.is-pic.is-other { background: none; box-shadow: 0 0 0 1.5px var(--c-hl-line); opacity: .55; }
/* An email or calendar entry in the Source tab (services/personal_refs). */
.pb-pers { padding: 10px 12px 16px; font-size: .85rem; line-height: 1.55; color: var(--c-text-2); min-width: 0; }
.pb-pers-head { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 2px 10px;
    padding-bottom: 8px; margin-bottom: 10px; border-bottom: 1px solid var(--c-border); font-size: .78rem; }
.pb-pers-row { display: contents; }
.pb-pers-row .k { color: var(--c-text-muted); }
.pb-pers-row .v { overflow-wrap: anywhere; }
.pb-pers-body { white-space: pre-wrap; overflow-wrap: anywhere; color: var(--c-text); }
.pb-pers-body mark.pb-mark { background: var(--c-hl); color: inherit; border-radius: 2px;
    box-shadow: 0 0 0 1px var(--c-hl-line); }
.pb-pers-body mark.pb-mark.is-other { background: var(--c-hl-soft); box-shadow: none; }
.pb-cite-kind { font-size: 15px; margin-right: 4px; color: var(--c-text-muted); vertical-align: -3px; }
/* Same trap, message list: without the cap the content box grows to the
   max-content width of the widest thing in the conversation — one wide table
   and every bubble's `max-width: 85%` is suddenly 85% of something far larger
   than the screen. The whole list then scrolls sideways instead of the table
   scrolling inside its bubble, which is why nothing appeared to stick out. */
.chat-messages-scroll .q-scrollarea__content { max-width: 100%; width: 100%; }
/* Phone: reclaim the horizontal space the desktop proportions waste. Three
   things eat into a 390px screen — the list's 16px gutters, the 15% the bubble
   gives back for the left/right alignment, and 14px of inner padding a side.
   Trimmed together they hand ~48px (roughly 17%) back to the content, which is
   the difference between a table column fitting and not. The bubbles keep a
   visible offset so who-said-what still reads at a glance. Desktop is
   unchanged. `!important` because every bubble carries these inline. */
@media (max-width: 767px) {
    .chat-messages-list { padding-left: 0.5rem !important; padding-right: 0.5rem !important; }
    .chat-bubble, .chat-bubble-wrap { max-width: 92% !important; }
    .chat-bubble, .chat-bubble-wrap > div {
        padding-left: 10px !important; padding-right: 10px !important;
    }
}
/* Results panel accordion sections */
.chat-results-exp {
    border: 1px solid var(--c-border); border-radius: 8px;
    background: var(--c-surface); overflow: hidden;
}
.chat-results-exp .q-expansion-item__container > .q-item {
    min-height: 36px; padding: 0 10px;
}
.chat-results-exp .q-expansion-item__content { background: var(--c-bg); }
.tab-count {
    font-size: 0.6rem; background: var(--c-border); color: var(--c-text-muted);
    border-radius: 999px; padding: 1px 6px; line-height: 1.2; min-width: 15px;
    text-align: center;
}
.chat-results-exp.has-hits .tab-count { background: var(--c-accent-soft); color: var(--c-accent-text); }
/* Web result cards (RSS-feed style) */
.web-card { transition: transform .12s, box-shadow .12s; }
.web-card:hover { transform: translateY(-1px); box-shadow: 0 4px 18px rgba(0,0,0,0.45) !important; }
.web-card-link { text-decoration: none !important; display: block; width: 100%; }
/* Live steps at the top of a bubble while the loop works */
.pb-steps { display:flex; flex-direction:column; font-size:0.74rem; margin:0 0 2px; min-width:0; }
.pb-st { display:flex; align-items:center; gap:8px; min-width:0; line-height:1.55; color:var(--c-text-2); }
.pb-st { min-height:20px; }
.pb-st .rail { position:relative; width:18px; align-self:stretch; flex-shrink:0; }
.pb-st .rail::before { content:''; position:absolute; left:8px; top:0; bottom:0; width:2px;
    background:var(--c-border); }
.pb-st:first-child .rail::before { top:50%; }
.pb-st:nth-last-child(2) .rail::before { bottom:50%; }
.pb-st:first-child:nth-last-child(2) .rail::before { display:none; }
/* Each station carries its step's number: the loop's steps, counted. */
.pb-st .dot { position:absolute; left:0; top:50%; width:18px; height:18px; margin-top:-9px;
    border-radius:50%; box-sizing:border-box; background:var(--c-text-muted); color:var(--c-surface);
    font-size:0.58rem; font-weight:600; line-height:18px; text-align:center;
    font-variant-numeric:tabular-nums; letter-spacing:-0.02em; }
.pb-st.is-now .dot { background:var(--c-surface); color:var(--c-text);
    box-shadow:inset 0 0 0 2px var(--c-border); }
.pb-st.is-now .dot::after { content:''; position:absolute; inset:0; border-radius:50%;
    box-sizing:border-box; border:2px solid var(--c-accent); border-top-color:transparent;
    animation:pb-st-spin .8s linear infinite; }
.pb-st .t { flex-shrink:0; }
.pb-st .h { min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
    color:var(--c-text-muted); }
.pb-st.is-now { color:var(--c-text); animation:pb-st-in .35s ease-out; }
.pb-st.age-1 { opacity:.6; } .pb-st.age-2 { opacity:.35; } .pb-st.age-3 { opacity:.14; }
.pb-st-meta { font-size:0.66rem; color:var(--c-text-muted); padding-left:26px; }
@keyframes pb-st-spin { to { transform:rotate(360deg); } }
@keyframes pb-st-in { from { opacity:0; transform:translateY(5px); } }
/* Typing indicator */
.typing-dots { display:inline-flex; align-items:center; gap:4px; padding:2px 0; }
.typing-dots span {
    display:inline-block; width:7px; height:7px; border-radius:50%;
    background:var(--c-accent); opacity:0.3;
    animation: typing-bounce 1.2s ease-in-out infinite;
}
.typing-dots span:nth-child(2) { animation-delay:0.2s; }
.typing-dots span:nth-child(3) { animation-delay:0.4s; }
@keyframes typing-bounce {
    0%, 60%, 100% { transform: translateY(0); opacity:0.3; }
    30% { transform: translateY(-5px); opacity:1; }
}
</style>"""


_EMBED_CSS = """<style>
.q-header{display:none!important;}
:root{--q-header-height:0px;}
.q-page-container{padding-top:0!important;}
/* The dock, not maximized: a quick chat under the item it is about. No
   history drawer, no title, no context bar (the item is right above), no
   quick actions, tool switches or compaction, no document drawer — the
   maximized dock has all of that. */
body.pb-compact .chat-hist-btn, body.pb-compact .chat-title, body.pb-compact .chat-ctx-row,
body.pb-compact .chat-quick-strip, body.pb-compact .chat-input-tool, body.pb-compact .chat-tool-panel,
body.pb-compact .chat-edge-handle, body.pb-compact .chat-docs-mobile, body.pb-compact .chat-docs-scrim,
body.pb-compact .chat-history-drawer, body.pb-compact .chat-history-scrim,
body.pb-compact .chat-splitter > .q-splitter__separator,
body.pb-compact .chat-splitter > .q-splitter__after{display:none!important;}
body.pb-compact .chat-splitter > .q-splitter__before{width:100%!important;}
body.pb-compact .chat-input-row{padding:6px 10px!important;}
.chat-head{padding:0 8px!important;gap:6px!important;}
body.pb-compact .chat-dock-min, body:not(.pb-compact) .chat-dock-max{display:none!important;}
/* The full-screen source layer is only for the compact dock, which has no
   drawer. Maximized, the drawer on the right shows the source — the layer
   covered it until "Back to the chat" revealed it. */
body:not(.pb-compact) .chat-src-overlay.open{display:none!important;}
/* A phone-width dock: a reference number opens the document drawer on its
   Source tab, as in the full chat — the full-screen source layer read as a
   viewer, and tapping a page opens the viewer anyway. The layer stays for a
   wide compact dock, which has no drawer. No app header in the frame. */
@media (max-width: 767px) {
  body.pb-compact div.chat-docs-mobile{display:block!important;}
  body.pb-compact .chat-docs-scrim.open{display:block!important;}
  .chat-src-overlay.open{display:none!important;}
  .chat-docs-mobile, .chat-docs-scrim{top:0!important;}
}
</style>
<script>
// The findings page says whether its dock is maximized (pb-dock-mode).
document.addEventListener('DOMContentLoaded',function(){document.body.classList.add('pb-compact');});
window.addEventListener('message',function(e){
  if(e.origin!==window.location.origin||!e.data||e.data.type!=='pb-dock-mode')return;
  document.body.classList.toggle('pb-compact',!e.data.full);
});
</script>"""


#: Conversation context of the findings dock on the overview.
OVERVIEW_CTX = "findings:overview"

#: The chat can read a finding or dossier, never change one: offering to
#: "update the finding" ended in nothing happening (there is no such tool).
_CTX_READ_ONLY = (
    "You cannot change findings or dossiers — no tool does that, so never offer to update, note or "
    "file anything in them. To keep an answer, the user presses \"Save to dossier\" under it."
)


#: The chat turn each user has running in /chat, by username. A turn runs on in
#: the background when its page is left for another module; a /chat page opened
#: meanwhile shows it (live) instead of the stale state, and its answer lands in
#: the conversation either way. Process-local, like the turn itself.
_LIVE_TURNS: dict[str, dict] = {}


#: The picture box and the caption's expand control (`chat_images.rich_captions`).
_IMGBOX_JS = r"""<script>
(function () {
  var L = __LABELS__;
  function parts(src) {
    var m = /\/api\/doc-image\/(\d+)\/(\d+)(?:\?i=(\d+))?/.exec(src || '');
    return m ? { doc: m[1], page: m[2], i: m[3] } : null;
  }
  var infoCache = {};
  function info(p) {
    var url = '/api/doc-image-info/' + p.doc + '/' + p.page + (p.i != null ? '?i=' + p.i : '');
    if (!infoCache[url]) infoCache[url] = fetch(url, { credentials: 'same-origin' })
      .then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; });
    return infoCache[url];
  }
  function full(d) { return d ? [d.description, d.context].filter(Boolean).join(' — ') : ''; }
  // The caption's expand control: the whole description, fetched once.
  window.__pbCapToggle = function (cap) {
    if (!cap) return;
    var open = !cap.classList.contains('open');
    cap.classList.toggle('open', open);
    var more = cap.querySelector('.pb-cap-more');
    if (more) more.setAttribute('aria-expanded', open ? 'true' : 'false');
    var t = cap.querySelector('.pb-cap-t');
    if (!t) return;
    if (!t.hasAttribute('data-short')) t.setAttribute('data-short', t.textContent);
    if (!open) { t.textContent = t.getAttribute('data-short'); return; }
    var k = (cap.getAttribute('data-img') || '').split('/');
    if (k.length < 2) return;
    info({ doc: k[0], page: k[1], i: k[2] }).then(function (d) {
      var txt = full(d);
      if (txt) { cap.setAttribute('data-full', txt); if (cap.classList.contains('open')) t.textContent = txt; }
    });
  };
  // The picture box: zoom (buttons, Ctrl/⌘ + wheel, double click), drag to pan,
  // the whole description below, and the page in the Source pane.
  window.__pbImgBox = function (img) {
    var p = parts(img.getAttribute('src'));
    if (!p) return;
    var cap = img.closest('p') && img.closest('p').nextElementSibling;
    if (!cap || !cap.classList || !cap.classList.contains('chat-img-cap')) {
      cap = img.parentElement && img.parentElement.querySelector('.chat-img-cap');
    }
    var box = document.createElement('div');
    box.className = 'pb-imgbox';
    box.innerHTML =
      '<div class="pb-imgbox-panel" role="dialog" aria-modal="true">' +
      '<div class="pb-imgbox-bar"><span class="t"></span>' +
      '<button data-a="out" title="' + L.out + '"><i class="material-icons">zoom_out</i></button>' +
      '<span class="z"></span>' +
      '<button data-a="in" title="' + L.in + '"><i class="material-icons">zoom_in</i></button>' +
      '<button data-a="fit" title="' + L.fit + '"><i class="material-icons">fit_screen</i></button>' +
      '<button data-a="dl" title="' + L.dl + '"><i class="material-icons">download</i></button>' +
      (cap && cap.querySelector('.pb-cap-src') ? '<button data-a="page" title="' + L.page + '"><i class="material-icons">description</i></button>' : '') +
      '<button data-a="close" title="' + L.close + '"><i class="material-icons">close</i></button></div>' +
      '<div class="pb-imgbox-view"><img alt=""></div>' +
      '<div class="pb-imgbox-desc">' + L.loading + '</div></div>';
    document.body.appendChild(box);
    var view = box.querySelector('.pb-imgbox-view'), pic = view.querySelector('img');
    var zl = box.querySelector('.z'), desc = box.querySelector('.pb-imgbox-desc');
    box.querySelector('.t').textContent = img.getAttribute('alt') || '';
    var scale = 1, fitScale = 1;
    function apply(s, cx, cy) {
      var old = scale;
      scale = Math.max(fitScale * 0.5, Math.min(8, s));
      var w = pic.naturalWidth * scale;
      // Keep the point under the cursor (or the centre) where it was.
      cx = cx == null ? view.clientWidth / 2 : cx; cy = cy == null ? view.clientHeight / 2 : cy;
      var fx = (view.scrollLeft + cx) / (pic.offsetWidth || 1), fy = (view.scrollTop + cy) / (pic.offsetHeight || 1);
      pic.style.width = w + 'px';
      if (old !== scale) { view.scrollLeft = fx * pic.offsetWidth - cx; view.scrollTop = fy * pic.offsetHeight - cy; }
      zl.textContent = Math.round(scale * 100) + ' %';
    }
    function fit() {
      if (!pic.naturalWidth) return;
      fitScale = Math.min(view.clientWidth / pic.naturalWidth, view.clientHeight / pic.naturalHeight, 4);
      apply(fitScale);
    }
    pic.onload = fit;
    pic.src = img.getAttribute('src');
    if (pic.complete) fit();
    function close() { document.removeEventListener('keydown', key, true); box.remove(); }
    function key(e) {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
      else if (e.key === '+' || e.key === '=') apply(scale * 1.25);
      else if (e.key === '-') apply(scale / 1.25);
      else if (e.key === '0') fit();
    }
    document.addEventListener('keydown', key, true);
    box.addEventListener('click', function (e) {
      if (e.target === box) { close(); return; }
      var b = e.target.closest('button[data-a]');
      if (!b) return;
      var a = b.getAttribute('data-a');
      if (a === 'close') close();
      else if (a === 'in') apply(scale * 1.25);
      else if (a === 'out') apply(scale / 1.25);
      else if (a === 'fit') fit();
      else if (a === 'dl') {
        // Same origin, same access check: the file is the picture as shown.
        var d = document.createElement('a');
        d.href = img.getAttribute('src');
        d.download = 'document-' + p.doc + '-page-' + p.page + (p.i != null ? '-' + p.i : '') + '.jpg';
        document.body.appendChild(d); d.click(); d.remove();
      }
      else if (a === 'page') { close(); window.__openCite(cap.querySelector('.pb-cap-src')); }
    });
    view.addEventListener('wheel', function (e) {
      if (!(e.ctrlKey || e.metaKey)) return;
      e.preventDefault();
      var r = view.getBoundingClientRect();
      apply(scale * (e.deltaY < 0 ? 1.15 : 1 / 1.15), e.clientX - r.left, e.clientY - r.top);
    }, { passive: false });
    view.addEventListener('dblclick', function (e) {
      var r = view.getBoundingClientRect();
      if (scale > fitScale * 1.05) fit(); else apply(fitScale * 2.5, e.clientX - r.left, e.clientY - r.top);
    });
    var drag = null;
    view.addEventListener('pointerdown', function (e) {
      if (e.pointerType !== 'mouse' || e.button !== 0) return;
      drag = { x: e.clientX, y: e.clientY, l: view.scrollLeft, t: view.scrollTop };
      view.classList.add('drag'); view.setPointerCapture(e.pointerId); e.preventDefault();
    });
    view.addEventListener('pointermove', function (e) {
      if (!drag) return;
      view.scrollLeft = drag.l - (e.clientX - drag.x); view.scrollTop = drag.t - (e.clientY - drag.y);
    });
    function up() { drag = null; view.classList.remove('drag'); }
    view.addEventListener('pointerup', up); view.addEventListener('pointercancel', up);
    info(p).then(function (d) {
      var txt = d && d.description;
      if (!txt) { desc.textContent = cap ? (cap.getAttribute('data-full') || img.getAttribute('alt') || '') : (img.getAttribute('alt') || ''); return; }
      desc.textContent = d.description;
      if (d.context) { var c = document.createElement('div'); c.className = 'ctx'; c.textContent = d.context; desc.appendChild(c); }
    });
  };
})();
</script>"""


#: Stop cancels a turn that has shown nothing for this long — a request held by
#: the model host, or a model that never answers. A turn that streams stops at
#: its next event, and a running tool is never cut off (it may be writing).
STOP_IDLE_S = 1.5


def _request_stop(st: dict) -> None:
    """The stop button for the turn of `st` (a page's state)."""
    st["stop_requested"] = True
    task = st.get("turn_task")
    if (task is not None and not task.done() and not st.get("in_tool")
            and time.monotonic() - st.get("last_event_at", 0.0) > STOP_IDLE_S):
        st["stop_cancel"] = True
        task.cancel()


def _host_label(base_url: str) -> str:
    """host:port of a model URL, for messages."""
    from urllib.parse import urlparse

    u = urlparse(base_url or "")
    return u.netloc or base_url or "?"


class UserFacingError(Exception):
    """A failed turn whose message is already written for the user."""


def _turn_error_text(exc: BaseException, _) -> str:
    """What a failed turn shows. A model host that cannot be reached says so —
    httpx's own text for a connect timeout is often empty ("Error: ")."""
    import httpx

    if isinstance(exc, UserFacingError):
        return str(exc)
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        try:  # httpx raises RuntimeError, not AttributeError, when no request is attached
            url = str(exc.request.url)
        except Exception:  # noqa: BLE001
            url = ""
        return _("Cannot reach the model host {host}. Is it switched on?").format(host=_host_label(url))
    if isinstance(exc, httpx.ReadTimeout):
        return _("The model stopped answering — no response for several minutes.")
    text = str(exc).strip() or type(exc).__name__
    return _("Error: {err}").format(err=text)


def push_live_step(steps: list[dict], label: str, hint: str = "", kind: str = "tool") -> bool:
    """A new live step starts (`kind`: tool / think / write): everything before
    it is done. Only tool calls are steps of their own — a "Thinking" step still
    running becomes the next one (the tool call it led to, or the answer). False
    when nothing changed (the same thinking or writing step again)."""
    last = steps[-1] if steps else None
    if last and not last["done"] and last["label"] == label and kind != "tool":
        return False
    step = {"label": label, "hint": hint, "done": False, "kind": kind}
    if last and not last["done"] and last["kind"] == "think":
        steps[-1] = step
    else:
        for st in steps:
            st["done"] = True
        steps.append(step)
    return True


def live_steps_html(steps: list[dict], meta: str) -> str:
    """The last four live steps as stations on one line, the current one at the
    bottom with a spinner, the ones before it fading. A tool call's station
    carries its number among the turn's calls; "Thinking" the number of the
    call it may become; writing the answer none."""
    rows = steps[-4:]
    n_tools = sum(1 for st in steps[:len(steps) - len(rows)] if st["kind"] == "tool")
    out = []
    for k, st in enumerate(rows):
        age = len(rows) - 1 - k
        cls = "pb-st" + (" is-now" if not st["done"] else " is-done") + f" age-{age}"
        if st["kind"] == "tool":
            n_tools += 1
            num = str(n_tools)
        else:
            num = str(n_tools + 1) if st["kind"] == "think" else ""
        hint = f'<span class="h">{_html.escape(st["hint"].lstrip(": "))}</span>' if st["hint"] else ""
        out.append(f'<div class="{cls}"><span class="rail"><span class="dot">{num}</span></span>'
                   f'<span class="t">{_html.escape(st["label"].rstrip("."))}</span>{hint}</div>')
    return f'<div class="pb-steps">{"".join(out)}<div class="pb-st-meta">{_html.escape(meta)}</div></div>'


@ui.page("/chat")
async def chat(finding: str = "", expert: str = "", dossier: str = "", embed: int = 0, conv: str = "",
               overview: int = 0):
    if not require_auth():
        return
    page_layout()
    _ = get_translator()
    ui.add_head_html(_CHAT_CSS)
    _embed = bool(embed)
    # Embedded (the findings page's chat dock): no app header, and the open
    # conversation is not this browser's /chat conversation — a dock about a
    # dossier must not change what /chat reopens.
    _cstore: dict = {} if _embed else ng_app.storage.user
    if _embed:
        ui.add_head_html(_EMBED_CSS)

    # Render-time translations for import-time constants. Keys stay German
    # (stable state keys in tool_prefs); only display labels are translated.
    _TOOL_GROUP_LABELS = {
        "documents": _("Documents"),
        "email": _("Email"),
        "calendar": _("Calendar"),
        "web": _("Web"),
        "calculate": _("Calc"),
        "visual": _("Visual"),
        "memory": _("Memory"),
        "vault": _("Vault"),
        # "Document notes", not "Notes": the Vault group already covers the
        # user's own notes, these are notes on Paperless documents.
        "document_notes": _("Document notes"),
    }
    # (icon, label, prompt — or a callable for what needs no model: those
    # open a dialog instead of asking the model to). Icons come from the same Material set as the
    # navigation — emoji in UI chrome is the most recognisable amateur tell and
    # costs nothing to drop.
    _QUICK_CHIPS_LOCAL = [
        ("auto_awesome", _("What can you do?"), _("Show me what you can do! List all your capabilities and tools.")),
        ("event_busy", _("Open deadlines"), _("What open deadlines do I have?")),
        ("calendar_month", _("Next month"), _("What's in my calendar next month?")),
        ("description", _("New documents"), _("Show me my latest documents from the last 30 days.")),
        ("mail", _("New emails"), _("What are my latest emails?")),
        ("receipt_long", _("Invoices"), _("Are there any open invoices or outstanding payments?")),
        ("edit_note", _("Write a letter"), lambda: _compose("letter")),
        ("outgoing_mail", _("Write an email"), lambda: _compose("email")),
        ("save", _("Save conversation"), lambda: _save_conversation()),
    ]

    open_document, _doc_dlg = create_document_dialog(
        open_cluster_fn=lambda doc_id: open_cluster(doc_id),
        open_similar_fn=lambda doc_id: open_similar(doc_id),
        pin_fn=lambda r: _on_pin(r),
        get_pin_state_fn=lambda doc_id: doc_id in _pinned_ids(),
        client_fn=lambda: _scoped_pl(),
    )

    # ── Vault note dialog ─────────────────────────────────────────────────────
    with ui.dialog() as _vault_dlg:
        with ui.card().style(
            "background:var(--c-bg); width:min(720px,98vw); max-height:90vh;"
            "overflow-y:auto; border:1px solid var(--c-border);"
        ):
            with ui.row().classes("items-center justify-between mb-2 w-full"):
                _vault_dlg_title = ui.label(_("Note")).classes(
                    "text-base font-semibold text-blue-300"
                )
                ui.button(icon="close", on_click=_vault_dlg.close).props(
                    "flat dark dense"
                ).classes("text-gray-400")
            _vault_dlg_path = ui.label("").classes("text-xs text-gray-400 font-mono mb-1")
            ui.separator()
            _vault_dlg_body = ui.markdown("", extras=_MD_EXTRAS).classes("chat-md mt-3")

    async def open_vault_note(pbrain_id: str) -> None:
        from services.clients import brain, vault_chroma
        from vault.frontmatter import read as fm_read
        from vault.paths import vault_path
        username = ng_app.storage.user.get("paperless_user", "")
        try:
            # Try vault collection first, then brain (fact) collection
            items = await vault_chroma.get(where={"pbrain_id": {"$eq": pbrain_id}})
            if not items:
                items = await brain._chroma.get(ids=[pbrain_id])
            if not items:
                ui.notify(_("Note not found."), type="warning")
                return
            entry = items[0]
            meta_stored = entry.get("metadata") or {}
            path_str = meta_stored.get("path", "")

            if path_str and username:
                # File-backed: read from disk
                abs_path = vault_path(username) / path_str
                fm_meta, body = fm_read(abs_path)
                name = path_str.rsplit("/", 1)[-1].removesuffix(".md")
                _vault_dlg_title.set_text(fm_meta.get("title") or name)
                _vault_dlg_path.set_text(path_str)
                _vault_dlg_body.set_content(
                    escape_intraword_underscores(body) if body else _("_Empty_")
                )
            else:
                # Chroma-only fact (no file yet): show document text directly
                doc_text = entry.get("document") or _("_No content_")
                import json as _json
                tags = _json.loads(meta_stored.get("tags", "[]") or "[]")
                conf = meta_stored.get("confidence", 1.0)
                header = _("**Memory fact** (ID: `{id}…`)").format(id=pbrain_id[:8])
                if tags:
                    header += "\n\n" + _("Tags: {tags}").format(tags=', '.join(tags))
                if float(conf) < 1.0:
                    header += " · " + _("Confidence: {conf}").format(conf=f"{float(conf):.0%}")
                _vault_dlg_title.set_text(_("🧠 Memory fact"))
                _vault_dlg_path.set_text(f"brain:{pbrain_id[:8]}")
                _vault_dlg_body.set_content(
                    f"{header}\n\n---\n\n{escape_intraword_underscores(doc_text)}"
                )
            _vault_dlg.open()
        except Exception as e:
            ui.notify(_("Error: {err}").format(err=e), type="negative")

    def _render_vault_card(note: VaultNoteResult) -> None:
        _card = ui.card().classes("w-52 hover:shadow-xl bg-gray-800 gap-0 doc-card").style(
            "position:relative; overflow:hidden; cursor:pointer;"
        )
        _card.on("click", lambda n=note: asyncio.ensure_future(open_vault_note(n.pbrain_id)))
        with _card:
            with ui.element("div").classes("w-full rounded-t").style(
                "height:9rem; background:#0d2137; position:relative;"
                "display:flex; align-items:center; justify-content:center;"
            ):
                ui.icon("article", size="xl").classes("text-gray-400 opacity-60")
                ui.label("MD").style(
                    "position:absolute; top:8px; left:8px; font-size:0.6rem;"
                    "background:#1e3a5f; color:#93c5fd; border-radius:3px; padding:1px 5px;"
                    "font-family:monospace; letter-spacing:1px;"
                )
            with ui.column().classes("p-2 gap-1 w-full"):
                ui.label(note.title or note.pbrain_id[:8]).classes(
                    "font-semibold text-xs text-blue-200 leading-tight"
                ).style(
                    "display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;"
                    "overflow:hidden;overflow-wrap:anywhere;"
                )
                ui.separator().classes("my-1")
                if note.heading_path:
                    with ui.row().classes("items-center gap-1"):
                        ui.icon("tag", size="xs").classes("text-gray-400")
                        ui.label(note.heading_path).classes("text-xs text-gray-400 truncate max-w-36")
                if note.distance < 1.0:
                    ui.label(_("Dist: {dist}").format(dist=f"{note.distance:.2f}")).classes("text-xs text-blue-600")
                if note.snippet:
                    ui.label(note.snippet[:120]).classes(
                        "text-xs text-gray-400 leading-tight"
                    ).style(
                        "display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden;"
                    )
                with ui.row().classes("items-center justify-between mt-1 w-full"):
                    ui.badge("vault", color="blue").classes("text-xs")
                    ui.icon("open_in_new", size="xs").classes("text-gray-600")

    def _render_brain_card(fact: BrainFactResult) -> None:
        _card = ui.card().classes("w-52 hover:shadow-xl bg-gray-800 gap-0 doc-card").style(
            "position:relative; overflow:hidden; cursor:pointer;"
        )
        _card.on("click", lambda f=fact: asyncio.ensure_future(open_vault_note(f.pbrain_id)))
        with _card:
            with ui.element("div").classes("w-full rounded-t").style(
                "height:9rem; background:#1a0a2e; position:relative;"
                "display:flex; align-items:center; justify-content:center;"
            ):
                ui.icon("psychology", size="xl").classes("text-gray-400 opacity-70")
                # Corner badge matching the vault card's "MD", not an emoji: a
                # colour glyph next to a monochrome icon reads as a mistake.
                ui.label(_("Memory")).style(
                    "position:absolute; top:8px; left:8px; font-size:0.6rem;"
                    "background:var(--c-surface); color:var(--c-text-muted);"
                    "border-radius:3px; padding:1px 5px;"
                    "font-family:monospace; letter-spacing:1px;"
                )
                if fact.confidence < 1.0:
                    ui.label(f"{fact.confidence:.0%}").style(
                        "position:absolute; top:8px; right:8px; font-size:0.6rem;"
                        "background:var(--c-accent-soft); color:var(--c-accent-text); border-radius:3px; padding:1px 4px;"
                        "font-family:monospace;"
                    )
            with ui.column().classes("p-2 gap-1 w-full"):
                ui.label(fact.text).classes(
                    "text-xs pb-accent-text leading-tight"
                ).style(
                    "display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;"
                    "overflow:hidden;"
                )
                ui.separator().classes("my-1")
                if fact.tags:
                    with ui.row().classes("flex-wrap gap-1"):
                        for t in fact.tags[:3]:
                            ui.badge(t, color="primary").classes("text-xs")
                if fact.distance < 1.0:
                    ui.label(_("Dist: {dist}").format(dist=f"{fact.distance:.2f}")).classes("text-xs pb-accent-text")
                with ui.row().classes("items-center justify-between mt-1 w-full"):
                    ui.badge("memory", color="primary").classes("text-xs")
                    ui.icon("open_in_new", size="xs").classes("text-gray-600")

    def _render_web_card(r) -> None:
        """RSS-feed style card for a web search hit. Click opens the article."""
        img = r.img_src or ""
        if img.startswith("//"):
            img = "https:" + img
        try:
            domain = urllib.parse.urlparse(r.url).netloc.removeprefix("www.")
        except Exception:
            domain = r.url
        with ui.link(target=r.url, new_tab=True).classes("web-card-link"):
            with ui.card().classes(
                "w-full bg-gray-800 gap-0 web-card"
            ).style(
                "cursor:pointer; overflow:hidden; padding:0;"
                "border:1px solid var(--c-border);"
            ):
                with ui.row().classes("w-full gap-0 no-wrap items-stretch"):
                    # The tile is always there and always 96px wide, whether or
                    # not an image exists or loads. The placeholder sits behind
                    # the image rather than instead of it, so a broken URL
                    # falls back to the globe instead of collapsing the tile and
                    # shifting every card in the list.
                    with ui.element("div").style(
                        "width:96px; min-height:96px; flex-shrink:0; position:relative;"
                        "background:#062a22; display:flex;"
                        "align-items:center; justify-content:center;"
                    ):
                        ui.icon("public", size="lg").classes(
                            "text-gray-400 opacity-60"
                        )
                        if img:
                            ui.html(
                                f'<img src="{_html.escape(img, quote=True)}" '
                                f'style="position:absolute; inset:0; width:100%;'
                                f'height:100%; object-fit:cover; display:block;" '
                                f'loading="lazy" '
                                f"onerror=\"this.style.display='none'\">",
                                sanitize=False,
                            )
                    with ui.column().classes("gap-1").style(
                        "flex:1; min-width:0; padding:10px 12px;"
                    ):
                        ui.label(r.title or r.url).classes(
                            "text-xs font-semibold text-teal-100 leading-tight"
                        ).style(
                            "display:-webkit-box; -webkit-line-clamp:2;"
                            "-webkit-box-orient:vertical; overflow:hidden;"
                            "word-break:break-word;"
                        )
                        with ui.row().classes("items-center gap-2 no-wrap").style(
                            "min-width:0;"
                        ):
                            ui.icon("language", size="xs").classes("text-gray-500")
                            ui.label(domain).classes(
                                "text-xs text-teal-500 truncate"
                            ).style("font-family:monospace; font-size:0.65rem;")
                            if r.published:
                                ui.label(r.published).classes(
                                    "text-xs text-gray-500"
                                ).style("font-size:0.65rem; flex-shrink:0;")
                        if r.snippet:
                            ui.label(r.snippet).classes(
                                "text-xs text-gray-400 leading-tight"
                            ).style(
                                "display:-webkit-box; -webkit-line-clamp:3;"
                                "-webkit-box-orient:vertical; overflow:hidden;"
                            )

    ui.add_head_html("""<script>
(function fixViewport() {
    var m = document.querySelector('meta[name="viewport"]');
    var c = 'width=device-width, initial-scale=1.0, user-scalable=yes';
    if (m) { m.content = c; } else {
        m = document.createElement('meta'); m.name = 'viewport'; m.content = c;
        document.head.appendChild(m);
    }
})();
</script>""")

    # ── User credentials ──────────────────────────────────────────────────────
    _username = ng_app.storage.user.get("paperless_user", "")
    _token = get_session_token()
    _creds = load_credentials(_username, _token) if _username and _token else {}
    if _username and _token:
        # The Universal expert's archive map is built in the background; started
        # here, it is in the prompt from the first turn on — appearing only on
        # the second would change the system prompt and void the model's cache.
        from services.expert_prompt import warm_map

        warm_map(_username, _token, pooled=not _embed)
    _llm = _creds.get("llm", {})
    # Fallback only for registry entries without a key of their own — keys are
    # configured per model in Settings > AI Models.
    _api_key = _llm.get("anthropic_api_key", "")

    # ── Persistent chat settings (credential store, cross-device) ────────────
    _chat_cfg: dict = _creds.get("chat_settings", {})

    def _save_chat_settings() -> None:
        if not _username or not _token:
            return
        fresh = load_credentials(_username, _token)
        fresh["chat_settings"] = _chat_cfg
        save_credentials(_username, _token, fresh)

    # Dossiers (save to dossier, dossier context) belong to the findings
    # module and exist only with the proactive system on.
    _dossiers_on = proactive_enabled()

    # ── Experts (services/experts.py) ─────────────────────────────────────────
    # One expert per conversation: its scope narrows every document tool, its
    # switched-off groups leave the tool list, its personality is the user-
    # editable part of the prompt (where the custom instructions used to be).
    from services import expert_prompt as _expert_prompt
    from services import experts as _experts_mod

    if _username:
        try:
            await _experts_mod.ensure_universal(_username, _token)
        except Exception:  # a vault problem must not keep the chat from opening
            _log.warning("could not create the Universal expert", exc_info=True)
    _experts_list = _experts_mod.list_experts(_username) if _username else []
    _known_experts = {e.expert_id for e in _experts_list}
    # Hiding the Experts module (Settings > Modules) takes only its page out
    # of the menus — the experts stay pickable here. The dock never takes the
    # expert last picked in /chat — that put one particular expert on every
    # dossier: the dossier's own default (?expert=) or the user's default.
    # A new chat starts with the user's default expert ("Use as default
    # expert"), the dock with the dossier's own (?expert=) or that default.
    _initial_expert_id = (
        expert if expert in _known_experts
        else _experts_mod.default_id(_username)
    )

    def _scoped_pl():
        """The user's Paperless client, narrowed to the active expert — for the
        page's own lookups (citation titles, pins, downloads), so an
        out-of-scope id reveals nothing here either."""
        from config.settings import settings as _cfg
        from services.expert_scope import scoped_client

        tok = get_session_token()
        if not tok:
            return get_session_paperless()
        ex = _expert()
        return scoped_client(_cfg.paperless_url, tok, _pooled(None if ex.builtin else ex.scope))

    def _pooled(scope):
        """``scope`` with the user's source tag (services/source_tag) — not in
        the findings dock (embedded), which keeps the whole archive."""
        return scope if _embed else _source_tag.apply(scope, _username)

    def _pool_tag() -> dict | None:
        return None if _embed else _source_tag.current(_username)

    def _expert():
        """The active expert, re-read from its file: an edit in /experts (or in
        Obsidian) applies to the next turn, as the custom instructions did."""
        return _experts_mod.get_or_universal(_username, _s.get("expert_id"))

    # ── Session state ─────────────────────────────────────────────────────────
    _saved_tool_prefs = {
        _LEGACY_GROUP_KEYS.get(k, k): v
        for k, v in (_chat_cfg.get("tool_prefs") or {}).items()
    }
    _initial_tool_prefs = {
        name: _saved_tool_prefs.get(name, default)
        for name, default in _TOOL_GROUP_DEFAULTS.items()
    }

    # Pinned docs: list of {"id": int, "title": str} — persisted in storage
    _pinned_cache: list[dict] = list(get_pref("pinned_docs_cache") or [])

    # ── Model registry ────────────────────────────────────────────────────────
    from services.model_registry import get_models as _get_reg_models
    _reg_models = [m for m in _get_reg_models(_username, _token) if m.get("enabled", True)]
    _saved_name = get_pref("chat_model_name", "")
    _initial_model_name = (
        _saved_name if any(m["name"] == _saved_name for m in _reg_models)
        else (_reg_models[0]["name"] if _reg_models else "")
    )
    # Someone else is chatting with another model on the same host: start with
    # theirs instead of making the host swap models. The saved choice stays.
    from services import chat_model_use as _model_use

    _shared_model_name = ""
    _initial_rm = next((m for m in _reg_models if m["name"] == _initial_model_name), None)
    # Short: a page that takes longer than NiceGUI's response timeout fails.
    _in_use = await _model_use.conflict(_username, _initial_rm, timeout=1.5)
    if _in_use:
        _shared_rm = _model_use.entry_for(_reg_models, _initial_rm, _in_use)
        if _shared_rm:
            _initial_model_name = _shared_model_name = _shared_rm["name"]

    _reg_backends: dict = {}
    for _rm in _reg_models:
        _think_cfg = _rm.get("think")  # None=auto, True/False=explicit
        if _rm.get("backend") == "anthropic":
            _reg_backends[_rm["name"]] = ClaudeChatBackend(
                api_key=_rm.get("api_key") or _api_key,
                model=_rm["model"],
                base_url=_rm.get("base_url", ""),
                think=bool(_think_cfg) if _think_cfg is not None else None,
                thinking_budget=int(_rm.get("thinking_budget") or 0),
                effort=str(_rm.get("effort") or ""),
                max_output_tokens=int(_rm.get("max_output_tokens") or 0) or None,
            )
        else:
            from services.model_registry import tool_config as _tool_config
            from services.sampling import overrides as _sampling_overrides

            _reg_backends[_rm["name"]] = OpenAICompatibleChatBackend(
                base_url=_rm.get("base_url", ""),
                api_key=_rm.get("api_key", ""),
                model=_rm["model"],
                max_output_tokens=int(_rm.get("max_output_tokens") or 0) or None,
                think=bool(_think_cfg) if _think_cfg is not None else None,
                sampling=_sampling_overrides(_rm),
                **_tool_config(_rm),
            )

    _s: dict = {
        "messages": [],
        "running": False,
        # (model, model someone else uses) the user chose to load anyway.
        "model_use_ok": set(),
        "asking_model": False,
        "stop_requested": False,
        "chat_model_name": _initial_model_name,
        "total_tokens": 0,
        "context_window": 0,
        "current_ctx_tokens": 0,
        "conv_id": None,
        "history_visible": False,
        "docs_visible": False,
        "pinned_docs": _pinned_cache,
        "tool_prefs": _initial_tool_prefs,
        "tools_panel_open": False,
        "max_iterations": int(_chat_cfg.get("max_iterations", 16)),
        "web_fetch_mode": _chat_cfg.get("web_fetch_mode", "hybrid"),
        "expert_id": _initial_expert_id,
        "dossier_ctx": None,
        # The findings dock opened on the overview (no finding or dossier
        # selected): the chat sees the inbox, deadlines and dossiers.
        "overview_ctx": False,
        # Per assistant message (index in "messages"): its turn's provenance,
        # for "Save to dossier" (services/dossier_merge.provenance).
        "turn_meta": {},
    }
    _rs: dict = {
        "last_results": [], "vault_results": [], "brain_results": [],
        "web_results": [], "vault_index": {}, "right_panel": None,
        "section_order": ["docs", "brain", "vault", "web"],
        "expanded": {"docs"},
    }
    # vault_index: {lowercase_title: pbrain_id} for auto-linking in LLM responses
    _tool_cbs: list[tuple] = []  # (ui.checkbox, group_name)

    # ── Helpers that don't depend on layout elements ───────────────────────────

    def _placeholder() -> None:
        with ui.column().style(
            "position:absolute; top:0; left:0; right:0; bottom:0;"
            "display:flex; align-items:center; justify-content:center;"
        ):
            ui.icon("manage_search", size="xl").classes("text-gray-600")
            ui.label(_("Search results appear here")).classes(
                "text-gray-500 text-sm mt-2"
            )

    # ── Results drawer: "Results" and "Source" tabs ───────────────────────────
    # Two panes stacked in the same box, shown one at a time — the drawer exists
    # twice (desktop splitter, mobile overlay), so do both tab rows and panes.
    # Not QTabPanels: clear() inside those silently fails.
    _drawer: dict = {
        "tab": "results", "buttons": [], "result_panes": [], "preview_hosts": [],
        "library_panes": [], "libraries": [],
    }

    def _drawer_panes(top: str):
        style = f"position:absolute; top:{top}; left:0; right:0; bottom:0; overflow:hidden;"
        results = ui.element("div").style(style)
        preview = ui.element("div").style(style)
        preview.set_visibility(False)
        library = ui.element("div").style(style + "display:flex; flex-direction:column;")
        library.set_visibility(False)
        _drawer["result_panes"].append(results)
        _drawer["library_panes"].append(library)
        # "Library": what the active expert can see (app_ui/doc_library.py).
        from app_ui.doc_library import DocLibrary

        # A lambda: open_doc_by_id is defined further down this page function.
        # A group's name opens the browser filtered to it — in a new tab from
        # the findings dock, whose page (and half-typed input) must stay.
        lib = DocLibrary(_scoped_pl, lambda d: open_doc_by_id(d), subtitle=_library_subtitle,
                         open_group=lambda url: ui.navigate.to(url, new_tab=_embed))
        with library:
            lib.render()
        _drawer["libraries"].append(lib)
        return results, preview

    def _library_subtitle() -> str:
        ex = _expert()
        _pool = _pool_tag()
        if _pool:
            if ex.builtin or ex.scope.unrestricted:
                return _("Expert {name}: documents tagged {tag}").format(name=ex.name, tag=_pool["name"])
            return _("Expert {name}: {scope}, tagged {tag}").format(
                name=ex.name, tag=_pool["name"], scope=" · ".join(
                    ("−" if k.startswith("exclude_") else "") + ", ".join(v)
                    for k, v in ex.scope_names().items()))
        if ex.builtin or ex.scope.unrestricted:
            return _("Expert {name}: all documents").format(name=ex.name)
        return _("Expert {name}: {scope}").format(
            name=ex.name, scope=" · ".join(
                ("−" if k.startswith("exclude_") else "") + ", ".join(v) for k, v in ex.scope_names().items()))

    def _render_library_all() -> None:
        for lib in _drawer["libraries"]:
            lib.invalidate()
        if _drawer["tab"] == "library":
            for lib in _drawer["libraries"]:
                asyncio.ensure_future(lib.reload())

    def _drawer_tab_buttons() -> None:
        for key, label, icon in (
            ("results", _("Results"), "manage_search"),
            ("preview", _("Source"), "description"),
            ("library", _("Library"), "folder_open"),
        ):
            btn = (
                # color=None: Quasar's text-primary sits in a cascade layer
                # whose !important no page rule can outrank.
                ui.button(
                    label, icon=icon, color=None, on_click=lambda k=key: _show_drawer_tab(k)
                )
                .props("flat dense no-caps size=sm")
                .classes("pb-drawer-tab" + (" is-active" if key == _drawer["tab"] else ""))
            )
            _drawer["buttons"].append((key, btn))

    def _show_drawer_tab(key: str) -> None:
        _drawer["tab"] = key
        for k, btn in _drawer["buttons"]:
            if k == key:
                btn.classes(add="is-active")
            else:
                btn.classes(remove="is-active")
        for pane in _drawer["result_panes"]:
            pane.set_visibility(key == "results")
        for pane in _drawer["preview_hosts"]:
            pane.set_visibility(key == "preview")
        for pane in _drawer["library_panes"]:
            pane.set_visibility(key == "library")
        if key == "library":
            for lib in _drawer["libraries"]:
                if not lib.loaded:
                    asyncio.ensure_future(lib.reload())

    def _welcome_msg() -> None:
        # Without a model no question can be answered: say what to do instead.
        text = (
            _("Hello! I am your document assistant. I can search and read documents and answer general questions. What would you like to know?")
            if _reg_backends
            else _("Hello! I am your document assistant. Before I can answer, add an AI model in the settings.")
        )
        with ui.row().classes("justify-start w-full"):
            ui.html(
                '<div class="chat-bubble" style="background:var(--c-surface);'
                'border-radius:0 12px 12px 12px;'
                'padding:10px 14px;max-width:85%;min-width:0;font-size:0.875rem;color:var(--c-text-2);">'
                + _html.escape(text)
                + (
                    ""
                    if _reg_backends
                    else '<br><a href="/settings?s=ai" class="pb-accent-text">' + _html.escape(_("Add model")) + "</a>"
                )
                + "</div>",
                sanitize=False,
            )

    def _user_bubble(content: str) -> None:
        """A user message: their words, and a chip per attached file instead
        of the file's text (which stays in the message for the model)."""
        words, files = attachments.split(content)
        chips = "".join(
            '<span class="pb-attach-chip"><i class="q-icon material-icons">attach_file</i>'
            f'<span class="pb-attach-name">{_html.escape(f["name"])}</span>'
            f'<span class="pb-attach-pages">{_html.escape(_pages_label(f["pages"]))}</span></span>'
            for f in files
        )
        with ui.row().classes("justify-end w-full"):
            ui.html(
                '<div class="pb-user-bubble">'
                + (f'<div class="pb-attach-chips">{chips}</div>' if chips else "")
                + _html.escape(words)
                + "</div>",
                sanitize=False,
            ).classes("chat-bubble-wrap").style("max-width:85%;min-width:0;")

    def _pages_label(n: int) -> str:
        # TODO i18n-plural
        return _("1 page") if n == 1 else _("{n} pages").format(n=n)

    def _note_bar(text: str) -> None:
        """A note the user added (`services/chat_edit`): a bar across the
        conversation — their words, but not a question."""
        with ui.row().classes("w-full justify-center"):
            with ui.element("div").classes("pb-note-bar"):
                with ui.row().classes("items-center gap-1 no-wrap pb-note-head"):
                    ui.icon("sticky_note_2").style("font-size:14px")
                    ui.label(_("Note"))
                # Markdown like an answer: "Continue in a new chat" carries an
                # answer over as a note, tables and citations included.
                ui.markdown(
                    _inject_doc_links(text, None, _rs.get("doc_titles")),
                    sanitize=False,
                    extras=_MD_EXTRAS,
                ).classes("chat-md pb-note-text")

    _fact_pages: dict[int, list[tuple[int, str]]] = {}  # doc → its pages' text, for this page's life

    def _fact_docs(extra: dict | None = None) -> set[int]:
        """Documents a tool returned to this user in this conversation — the
        only ones an answer's facts are checked against (`services/fact_check`)."""
        out: set[int] = set()
        for meta in [*(_s.get("turn_meta") or {}).values(), extra or {}]:
            for d in meta.get("docs") or []:
                try:
                    out.add(int(d["id"] if isinstance(d, dict) else d))
                except (KeyError, TypeError, ValueError):
                    pass
            for d in meta.get("read") or []:
                try:
                    out.add(int(d))
                except (TypeError, ValueError):
                    pass
        return out

    def _personal_records() -> dict:
        """Every email and calendar entry this conversation cited, by reference
        (`services/personal_refs`) — where to find it again, never its text."""
        out: dict = {}
        for meta in (_s.get("turn_meta") or {}).values():
            out.update(meta.get("personal") or {})
        return out

    def _facts_for(text: str, extra_meta: dict | None = None, idx: int | None = None) -> list:
        """The answer's hard facts found in its sources — each gets a check mark.
        Documents are checked now; emails and calendar entries were checked
        when the answer was stored (their text is never kept)."""
        from services import fact_check

        def _pages(doc: int) -> list[tuple[int, str]]:
            if doc not in _fact_pages:
                _fact_pages[doc] = citations._sidecar_pages(doc)
            return _fact_pages[doc]

        try:
            found = fact_check.verify(text or "", _fact_docs(extra_meta), _pages)
        except Exception:  # noqa: BLE001 — a check mark is a nicety; the answer renders without
            _log.warning("fact check failed", exc_info=True)
            found = []
        meta = extra_meta if extra_meta is not None else (
            (_s.get("turn_meta") or {}).get(idx, {}) if idx is not None else {})
        taken = {v.start for v in found}
        found += [v for v in personal_refs.stored_facts(text or "", meta.get("personal_facts"))
                  if v.start not in taken]
        return found

    def _render_stored_msg(msg: dict, idx: int = -1) -> None:
        """Render a single stored message dict into messages_container.
        `idx` = its position in the conversation, for "Save to dossier"."""
        _nt = chat_edit.note_text(msg["content"]) if msg["role"] == "user" else None
        if _nt is not None:
            _note_bar(_nt)
        elif msg["role"] == "user":
            _user_bubble(msg["content"])
        else:
            with ui.row().classes("justify-start w-full"):
                with ui.element("div").classes("chat-bubble").style(
                    "background:var(--c-surface);border-radius:0 12px 12px 12px;"
                    "padding:10px 14px;max-width:85%;min-width:0;font-size:0.875rem;color:var(--c-text-2);"
                ) as _sb:
                    ui.markdown(
                        _inject_doc_links(msg["content"], None, _rs.get("doc_titles"),
                                          facts=_facts_for(msg["content"], idx=idx),
                                          personal=_personal_records()),
                        sanitize=False,
                        extras=_MD_EXTRAS,
                    ).classes("chat-md")
                    if (msg.get("content") or "").strip():
                        _rec = _tool_trace_mod.kept(
                            (_username, _s.get("conv_id"), idx)) if _s.get("conv_id") else None
                        if _rec is None:
                            _answer_menu(idx, _sb, msg["content"])
                        else:
                            with ui.row().classes("justify-end items-center w-full mt-1 gap-1 no-wrap"):
                                _answer_menu(idx, _sb, msg["content"], inline=True)
                                with _sb:
                                    _rtv = _tool_trace_mod.view_for(_rec)
                                ui.button(icon="info_outline", color=None, on_click=_rtv.open).props(
                                    "flat dark dense round").classes("text-gray-600").tooltip(_("Behind the answer"))

    async def _resolve_cite_titles(texts: list[str]) -> dict[int, str]:
        """Titles of the documents cited in ``texts`` — asked of Paperless as
        this user, so a made-up marker cannot reveal a title they may not see."""
        titles: dict[int, str] = _rs.setdefault("doc_titles", {})
        ids = {int(m.group(1)) for t in texts for m in citations.CITE_RE.finditer(t or "")}
        missing = ids - titles.keys()
        if missing:
            paperless = _scoped_pl()

            async def _one(doc_id: int) -> None:
                try:
                    titles[doc_id] = (await paperless.get_document(doc_id)).title or ""
                except Exception:
                    titles[doc_id] = ""

            await asyncio.gather(*(_one(i) for i in missing))
        return titles

    async def _fill_cite_titles(texts: list[str]) -> None:
        """Put the titles into source boxes rendered before they were known."""
        titles = await _resolve_cite_titles(texts)
        known = {str(k): v for k, v in titles.items() if v}
        if known:
            ui.run_javascript(f"window.__pbFillCiteTitles({json.dumps(known)})")

    def _fill_titles_later(messages: list[dict]) -> None:
        # Notes too: a carried-over answer keeps its reference numbers.
        texts = [m["content"] for m in messages
                 if m.get("role") == "assistant" or chat_edit.is_note(m)]
        if any(citations.CITE_RE.search(t or "") for t in texts):
            ui.timer(0.05, lambda: _fill_cite_titles(texts), once=True)

    def _active_groups() -> set[str]:
        off = _expert().disabled_groups
        return {
            name
            for name, _, _ in _TOOL_GROUPS
            if _s["tool_prefs"].get(name, _TOOL_GROUP_DEFAULTS.get(name, True)) and name not in off
        }

    def _active_tools(use_skill: bool = False) -> list[dict]:
        enabled: set[str] = _TOOL_ALWAYS_ON - {"use_skill"}
        if use_skill:
            enabled.add("use_skill")
        groups = _active_groups()
        for name, _, tool_names in _TOOL_GROUPS:
            if name in groups:
                enabled.update(tool_names)
        from services import service_setup

        if not service_setup.searxng_url():
            enabled.discard("web_search")
        return [t for t in TOOL_DEFINITIONS if t["name"] in enabled]

    def _on_tool_pref_change(group: str, enabled: bool) -> None:
        _s["tool_prefs"][group] = enabled
        _chat_cfg["tool_prefs"] = dict(_s["tool_prefs"])
        _save_chat_settings()

    # ── History drawer helpers ────────────────────────────────────────────────

    def _est_tokens() -> int:
        """What the model reads at the start of the next turn: the system
        prompt and tool definitions of the last turn (`ctx_base_chars`) plus
        the conversation. Counting only the messages left out the part that
        is there on every turn — a long chat read 2 % of a 141k window.
        Ollama's own count is no help: it reports only the tokens it had to
        evaluate, not those reused from its cache."""
        chars = sum(len(str(m.get("content", ""))) for m in _s["messages"])
        return max(0, int((chars + int(_s.get("ctx_base_chars") or 0)) / _CHARS_PER_TOKEN))

    def _get_model_ctx_win() -> int:
        """Context window from model config — used before first API response."""
        name = _s.get("chat_model_name", "")
        rm = next((m for m in _reg_models if m["name"] == name), None)
        if rm and rm.get("backend") == "anthropic":
            from services.chat_service import _claude_ctx_window
            return _claude_ctx_window(rm.get("model", ""))
        return 0

    def _reg_model(name: str) -> dict | None:
        return next((m for m in _reg_models if m["name"] == name), None)

    def _use_model(name: str) -> None:
        """Switch this chat to `name` without asking and without saving it as
        the user's choice."""
        _s["chat_model_name"] = name  # first: the select's handler then has nothing to do
        _s["context_window"] = 0
        if _chat_model_sel is not None:
            _chat_model_sel.set_value(name)
        _update_context_progress()
        _update_sync_block()

    async def _ask_model_in_use(wanted: str, current: str = "") -> tuple[str | None, str]:
        """Before `wanted` is loaded while someone else chats with another model
        on its host (`services/chat_model_use.py`). Returns the answer —
        "switch" also when there is nothing to ask — and the model offered
        instead. `current`: the model the chat is on when the user picks."""
        rm = _reg_model(wanted)
        key = (wanted, _model_use.other_model(_username, rm))
        if not key[1] or key in _s["model_use_ok"]:
            return "switch", ""
        active = await _model_use.conflict(_username, rm)
        if not active:
            return "switch", ""
        from app_ui.model_in_use_dialog import ask

        shared = _model_use.entry_for(_reg_models, rm, active)
        cur = _reg_model(current)
        # A cloud model, or one on another host, is no part of the swapping.
        if cur and current != wanted and not _model_use.other_model(_username, cur):
            stay = current
        else:
            stay = shared["name"] if shared else ""
        with _dlg_host:
            answer = await ask(_, wanted, shared["name"] if shared else active, stay)
        if answer == "switch":
            _s["model_use_ok"].add((wanted, active))
        return answer, stay

    def _chat_uses_local_lane() -> bool:
        """True if the selected chat model runs on the local Ollama lane.

        Sync/ingest occupies the local GPU, so only local-lane chat models are
        blocked while a sync runs; API-lane models keep working. Unknown models
        count as local (conservative: keep the old blocking behavior).
        """
        name = _s.get("chat_model_name", "")
        rm = next((m for m in _reg_models if m["name"] == name), None)
        return rm.get("lane", "api") == "local" if rm else True

    def _fmt_conv_time(updated_at: str) -> str:
        """Format ISO timestamp as short relative string."""
        from datetime import datetime, timedelta
        try:
            dt = datetime.fromisoformat(updated_at).astimezone()
            now = datetime.now(dt.tzinfo)
            delta = now - dt
            if delta < timedelta(minutes=2):
                return _("just now")
            if delta < timedelta(hours=1):
                return _("{n}m ago").format(n=int(delta.total_seconds() / 60))
            if delta < timedelta(days=1):
                return dt.strftime("%H:%M")
            if delta < timedelta(days=7):
                return [_("Mon"), _("Tue"), _("Wed"), _("Thu"), _("Fri"), _("Sat"), _("Sun")][dt.weekday()]
            return dt.strftime("%d.%m.")
        except Exception:
            return ""

    def _toggle_history(visible: bool) -> None:
        """The user opened or closed the drawer. Docked (a wide screen), that
        choice is remembered for the next visit (pref `chat_hist_open`)."""
        _set_history_visible(visible)
        if _s.get("hist_dock") and not _embed:
            set_pref("chat_hist_open", visible)

    def _close_history_overlay() -> None:
        """After picking a conversation: an overlay drawer gets out of the
        way, a docked one stays where the user put it — redrawn, so the
        conversation now open is the one marked."""
        if not _s.get("hist_dock"):
            _set_history_visible(False)
        elif _s.get("history_visible"):
            _refresh_history_list()

    def _set_history_visible(visible: bool) -> None:
        _s["history_visible"] = visible
        if visible:
            history_drawer.classes(add="open")
            history_scrim.classes(add="open")
            _refresh_history_list()
        else:
            history_drawer.classes(remove="open")
            history_scrim.classes(remove="open")
        history_toggle_btn.classes(
            remove="text-gray-400 pb-accent-text",
            add="pb-accent-text" if visible else "text-gray-400",
        )

    _hist_ui: dict = {"q": "", "hits": set(), "open": set()}  # search text, content hits, expanded sections
    # The list fills the drawer before sections fold: rows that fit the
    # window (`_s["view_h"]`, measured once the page is connected), each later
    # section still a few rows and its "Show all".
    _HIST_ROW_PX, _HIST_CHROME_PX, _HIST_MIN_PER_GROUP = 37, 230, 3

    def _refresh_history_list() -> None:
        """The drawer's list: searched, then grouped by expert or by date
        (`app_ui/conv_groups.py`), each section newest first and folded to a
        few rows until "Show all"."""
        from datetime import datetime as _dt

        from app_ui import conv_groups as _cg

        history_list_container.clear()
        convs = _chat_hist.list_conversations(_username) if _username else []
        q = _hist_ui["q"]
        convs = [c for c in convs if _cg.matches(c, q, _hist_ui["hits"])]
        mode = get_pref("chat_hist_group", "expert")
        if mode not in _cg.MODES:
            mode = "expert"
        experts = {e.expert_id: e for e in _experts_mod.list_experts(_username)} if _username else {}
        date_labels = {"today": _("Today"), "yesterday": _("Yesterday"), "week": _("Previous 7 days"),
                       "month": _("Previous 30 days"), "older": _("Older")}
        ctx_icons = {"finding": ("lightbulb", _("About a finding")),
                     "dossier": ("folder_open", _("About a dossier")),
                     "overview": ("dashboard", _("About the findings overview"))}

        def _mi(icon: str, label: str, on_click) -> None:
            with ui.menu_item(on_click=on_click):
                with ui.row().classes("items-center gap-3 no-wrap"):
                    ui.icon(icon, size="1.1rem").classes("text-gray-500")
                    ui.label(label).classes("text-sm")

        def _row(c: dict, in_folder: bool = False, show_expert: bool = True) -> None:
            is_active = c["id"] == _s.get("conv_id")
            with ui.element("div").classes("chat-history-item" + (" active" if is_active else "")
                                           + (" in-folder" if in_folder else "")):
                with ui.column().style(
                    "min-width:0; flex:1; overflow:hidden; gap:1px; cursor:pointer;"
                ).on("click", lambda cid=c["id"]: _load_conv(cid)):
                    with ui.row().classes("items-center no-wrap w-full").style("gap:4px; min-width:0"):
                        kind = _cg.context_kind(c)
                        if kind:
                            ui.icon(ctx_icons[kind][0]).style(
                                "font-size:12px; color:var(--c-text-muted); flex-shrink:0").tooltip(ctx_icons[kind][1])
                        # The expert, unless it is Universal or the section
                        # already says it (grouped by expert).
                        ex = experts.get(c.get("expert_id") or "")
                        if show_expert and ex and ex.expert_id != _experts_mod.UNIVERSAL_ID:
                            ui.icon(ex.icon or "psychology").style(
                                "font-size:12px; color:var(--c-text-muted); flex-shrink:0").tooltip(ex.name)
                        ui.label(c["title"]).classes("text-xs text-gray-300 w-full").style(
                            "overflow:hidden; text-overflow:ellipsis;"
                            "white-space:nowrap; line-height:1.4; min-width:0"
                        )
                    ui.label(_fmt_conv_time(c["updated_at"])).style(
                        "font-size:0.6rem; color:var(--c-border-strong); line-height:1;"
                    )
                if c.get("pinned") and not in_folder:
                    ui.icon("push_pin").style("font-size:12px; color:var(--c-text-muted); flex-shrink:0")
                with ui.row().classes("chat-hist-actions").style("gap:0; flex-shrink:0;"):
                    with ui.button(icon="more_vert").props("flat dense round size=sm").classes(
                            "card-action-btn").tooltip(_("More")):
                        with ui.menu().props("auto-close"):
                            _mi("push_pin", _("Unpin") if c.get("pinned") else _("Pin to the top"),
                                lambda cid=c["id"], p=bool(c.get("pinned")): _toggle_pin(cid, not p))
                            _mi("drive_file_move", _("Move to a folder …"),
                                lambda cid=c["id"], f=c.get("pin_folder"): _file_conv(cid, f))
                            _mi("edit", _("Rename"), lambda cid=c["id"], t=c["title"]: _rename_conv(cid, t))
                            if not _cg.context_kind(c):
                                _mi("psychology", _("Move to another expert …"),
                                    lambda cid=c["id"]: _move_conv(cid))
                            ui.separator()
                            _mi("delete_outline", _("Delete"), lambda cid=c["id"]: _delete_conv(cid))

        def _toggle_all(key: str) -> None:
            _hist_ui["open"].symmetric_difference_update({key})
            _refresh_history_list()

        rows_left = max(10, ((_s.get("view_h") or 850) - _HIST_CHROME_PX) // _HIST_ROW_PX)
        with history_list_container:
            # Always show a placeholder for the current (possibly unsaved) session
            if not _s.get("conv_id") and not q:
                with ui.element("div").classes("chat-history-item active"):
                    with ui.column().style(
                        "min-width:0; flex:1; overflow:hidden; gap:1px;"
                    ):
                        ui.label(_("Current chat")).classes("text-xs text-gray-300").style(
                            "overflow:hidden; text-overflow:ellipsis;"
                            "white-space:nowrap; line-height:1.4;"
                        )
                        ui.label("–").style(
                            "font-size:0.6rem; color:var(--c-border-strong); line-height:1;"
                        )
            if q and not convs:
                ui.label(_("No conversation mentions this.")).classes("text-xs px-2 py-3").style(
                    "color:var(--c-text-muted)")
            pinned = [c for c in convs if c.get("pinned")]
            folders = _chat_hist.list_pin_folders(_username) if _username else []
            # The section is always there (outside a search), so "New folder" is
            # too — with nothing pinned yet it says what the section is for.
            if pinned or not q:
                with ui.row().classes("chat-hist-group items-center no-wrap w-full"):
                    ui.icon("push_pin").style("font-size:13px")
                    ui.label(_("Pinned")).classes("flex-1 min-w-0")
                    ui.label(str(len(pinned))).classes("chat-hist-count")
                    ui.button(icon="create_new_folder", on_click=lambda: _new_pin_folder()).props(
                        "flat dense round size=xs").classes("card-action-btn").tooltip(_("New folder"))
                if not pinned and not folders:
                    ui.label(_("Pin a conversation to keep it here, or file it into a folder.")).classes(
                        "text-xs px-2 pb-1").style("color:var(--c-text-muted)")
                closed = set(get_pref("chat_pin_folders_closed", []) or [])
                for f in folders:
                    inside = [c for c in pinned if c.get("pin_folder") == f["id"]]
                    if q and not inside:
                        continue
                    is_open = bool(q) or f["id"] not in closed
                    with ui.element("div").classes("chat-pin-folder"):
                        with ui.row().classes("items-center no-wrap flex-1 min-w-0").style("gap:5px").on(
                                "click", lambda fid=f["id"]: _toggle_pin_folder(fid)):
                            ui.icon("folder_open" if is_open else "folder").style("font-size:15px")
                            ui.label(f["name"]).classes("flex-1 min-w-0").style(
                                "overflow:hidden; text-overflow:ellipsis; white-space:nowrap")
                            ui.label(str(len(inside))).classes("chat-hist-count")
                        with ui.row().classes("chat-hist-actions").style("gap:0; flex-shrink:0;"):
                            with ui.button(icon="more_vert").props("flat dense round size=sm").classes(
                                    "card-action-btn").tooltip(_("More")):
                                with ui.menu().props("auto-close"):
                                    _mi("edit", _("Rename"),
                                        lambda fid=f["id"], n=f["name"]: _rename_pin_folder(fid, n))
                                    _mi("folder_delete", _("Delete folder"),
                                        lambda fid=f["id"], n=f["name"]: _delete_pin_folder(fid, n))
                    if is_open:
                        for c in inside:
                            _row(c, in_folder=True)
                fids = {f["id"] for f in folders}
                for c in pinned:
                    if c.get("pin_folder") not in fids:
                        _row(c)
                rows_left -= 1 + len(folders) + len(pinned)
            for g in _cg.group([c for c in convs if not c.get("pinned")], mode, _dt.now().astimezone()):
                if mode == "expert":
                    e = experts.get(g.key)
                    label = e.name if e else (_("Universal") if g.key == _cg.UNIVERSAL else _("Removed expert"))
                    icon = (e.icon if e else "") or ("public" if g.key == _cg.UNIVERSAL else "psychology")
                else:
                    label, icon = date_labels[g.key], ""
                with ui.row().classes("chat-hist-group items-center no-wrap w-full"):
                    if icon:
                        ui.icon(icon).style("font-size:13px")
                    ui.label(label).classes("flex-1 min-w-0").style(
                        "overflow:hidden; text-overflow:ellipsis; white-space:nowrap")
                    ui.label(str(len(g.convs))).classes("chat-hist-count")
                rows_left -= 1
                fits = max(min(_HIST_MIN_PER_GROUP, len(g.convs)), rows_left)
                shown = g.convs if (q or g.key in _hist_ui["open"]) else g.convs[:fits]
                rows_left -= len(shown)
                for c in shown:
                    _row(c, show_expert=mode != "expert")
                if not q and len(g.convs) > fits:
                    more = g.key in _hist_ui["open"]
                    ui.button(
                        _("Show fewer") if more else _("Show all {n}").format(n=len(g.convs)),
                        on_click=lambda k=g.key: _toggle_all(k),
                    ).props("flat dense no-caps size=sm").classes("chat-hist-more")

    async def _search_history(text: str) -> None:
        _hist_ui["q"] = (text or "").strip()
        _hist_ui["hits"] = (await asyncio.to_thread(_chat_hist.search_conversations, _username, _hist_ui["q"])
                            if _hist_ui["q"] and _username else set())
        _refresh_history_list()

    def _set_hist_group(mode: str) -> None:
        set_pref("chat_hist_group", mode)
        _refresh_history_list()

    def _update_context_progress() -> None:
        # Use API-reported value; fall back to model config before first response
        cw = _s["context_window"] or _get_model_ctx_win()
        ct = _est_tokens()  # always estimated from actual message content
        if cw > 0:
            ratio = min(1.0, ct / cw)
            pct = int(ratio * 100)
            color = "red" if ratio >= 0.9 else "orange" if ratio >= 0.75 else "primary"
            ctx_progress.set_value(ratio)
            ctx_progress.props(f"color={color}")
            ctx_progress.style("opacity:1;")
            ctx_pct_label.set_text(f"{pct}%")
            ct_k = f"{ct/1000:.0f}k" if ct >= 1000 else str(ct)
            cw_k = f"{cw/1000:.0f}k" if cw >= 1000 else str(cw)
            ctx_tt.set_text(_("Context: {ct} / {cw}").format(ct=ct_k, cw=cw_k))
            # Highlight compact button when context is getting full
            compact_btn.classes(
                remove="text-gray-600 text-amber-500",
                add="text-amber-500" if ratio >= 0.75 else "text-gray-600",
            )
            # On a phone compression lives in this menu: the hint goes with it.
            conv_menu_btn.classes(
                remove="text-gray-400 text-amber-500",
                add="text-amber-500" if ratio >= 0.75 else "text-gray-400",
            )
        else:
            # No window size known yet (before the first answer). An empty chat
            # still uses exactly 0 % of any window — say so instead of an empty
            # ring; with messages but no size, the share is genuinely unknown.
            ctx_progress.set_value(0.0)
            ctx_progress.style("opacity:1;")
            ctx_pct_label.set_text("0%" if ct == 0 else "–")
            ctx_tt.set_text(_("Context: –"))
            compact_btn.classes(remove="text-amber-500", add="text-gray-600")
            conv_menu_btn.classes(remove="text-amber-500", add="text-gray-400")

    def _load_conv(conv_id: str) -> None:
        if conv_id != _s.get("conv_id"):
            _set_finding_ctx(None)
        messages = _chat_hist.load_messages(conv_id, _username)
        _s["messages"] = messages
        _s["conv_id"] = conv_id
        _s["turn_meta"] = _chat_hist.load_turn_meta(conv_id, _username)
        _conv = _chat_hist.get_conversation(conv_id, _username) or {}
        # The conversation's own expert — fixed per conversation.
        _apply_expert(_conv.get("expert_id") or _experts_mod.UNIVERSAL_ID)
        _ctx = _conv.get("context") or ""
        if _ctx.startswith("dossier:"):
            _set_dossier_ctx(_ctx.split(":", 1)[1])
        elif not _embed:
            _set_dossier_ctx(None)
        if _ctx == OVERVIEW_CTX:
            _set_overview_ctx(True)
        elif not _embed:
            _set_overview_ctx(False)
        if _ctx.startswith("finding:"):
            _set_finding_ctx(_ctx.split(":", 1)[1])
        _s["total_tokens"] = 0
        _s["context_window"] = 0
        _s["current_ctx_tokens"] = 0
        _cstore["chat_conv_id"] = conv_id
        _cstore.pop("chat_fresh", None)
        _cstore.pop("chat_history", None)
        _cstore.pop("chat_token_count", None)
        _cstore.pop("chat_context_window", None)
        _edit_reset()
        _render_all()
        _update_context_progress()
        _close_history_overlay()
        _scroll_bottom_later()

    def _scroll_bottom_later() -> None:
        """To the newest message — now and again once markdown, tables and
        pictures have their height (a switch from the history landed mid-way)."""
        messages_scroll.scroll_to(percent=1.0)
        # The element's client, not `ui.run_javascript`: this runs from
        # background tasks too (a turn, a compaction), which have no UI slot.
        messages_scroll.client.run_javascript(
            "(function(){var f=function(){var e=document.querySelector("
            "'.chat-messages-scroll .q-scrollarea__container');if(e){e.scrollTop=e.scrollHeight;}};"
            "f();[80,250,600,1200,2000].forEach(function(t){setTimeout(f,t);});})()")

    def _delete_conv(conv_id: str) -> None:
        _chat_hist.delete_conversation(conv_id, _username)
        if _s.get("conv_id") == conv_id:
            _s["conv_id"] = None
            _s["messages"].clear()
            _s["total_tokens"] = 0
            _s["context_window"] = 0
            _s["current_ctx_tokens"] = 0
            _cstore.pop("chat_conv_id", None)
            messages_container.clear()
            with messages_container:
                _welcome_msg()
            _update_context_progress()
        _refresh_history_list()

    def _rename_conv(conv_id: str, current_title: str) -> None:
        with ui.dialog() as dlg, ui.card().style(
            "background:var(--c-surface); min-width:300px; padding:16px;"
        ):
            ui.label(_("Rename conversation")).classes("text-sm font-semibold text-gray-200 mb-2")
            name_input = ui.input(value=current_title).props("outlined dark dense").classes("w-full")
            with ui.row().classes("justify-end gap-2 mt-3"):
                ui.button(_("Cancel"), on_click=dlg.close).props("flat dark dense").classes("text-gray-400")
                def _do_rename() -> None:
                    new_title = name_input.value.strip()
                    if new_title:
                        _chat_hist.rename_conversation(conv_id, _username, new_title)
                        dlg.close()
                        _refresh_history_list()
                ui.button(_("Save"), on_click=_do_rename).props("unelevated dark dense").classes("bg-primary text-white")
        dlg.open()

    def _new_conv() -> None:
        _edit_reset()
        _s["messages"].clear()
        _s["total_tokens"] = 0
        _s["context_window"] = 0
        _s["current_ctx_tokens"] = 0
        _s["conv_id"] = None
        # Tool prefs and the iteration cap are persisted user settings, not
        # conversation state. Resetting them here desynced _s from the settings
        # widgets, which keep rendering the user's value while the run silently
        # falls back to the defaults.
        _cstore.pop("chat_history", None)
        _cstore.pop("chat_token_count", None)
        _cstore.pop("chat_context_window", None)
        _cstore.pop("chat_conv_id", None)
        _set_finding_ctx(None)
        _s["turn_meta"] = {}
        if not _embed:
            _s["dossier_ctx"] = None
            _s["overview_ctx"] = False
            _render_ctx_bar()
        # Deliberately empty: coming back must not reopen the latest
        # conversation from the database (chat_on_open == "last").
        _cstore["chat_fresh"] = True
        messages_container.clear()
        with messages_container:
            _welcome_msg()
        _rs["last_results"] = []
        _rs["vault_results"] = []
        _rs["brain_results"] = []
        _rs["web_results"] = []
        _rs["section_order"] = ["docs", "brain", "vault", "web"]
        _rs["expanded"] = {"docs"}
        _render_results()
        # Drawer open/closed state deliberately untouched — clearing the chat
        # must not collapse a panel the user opened (or reopen a closed one).
        _update_context_progress()
        for _cb, _grp in _tool_cbs:
            _cb.set_value(_TOOL_GROUP_DEFAULTS.get(_grp, True))
        _close_history_overlay()
        # A new conversation starts with the default expert (a dossier's dock
        # with the dossier's own); picking another one follows this.
        _apply_expert(_s.get("dock_expert") or _experts_mod.default_id(_username))

    def _continue_new(answer: str) -> None:
        """A new conversation (same expert) that starts with this answer as a
        note — the context carried over, the rest of the old chat left behind."""
        if _s["running"]:
            ui.notify(_("Wait until the answer is written."), type="info")
            return
        old = _chat_hist.get_conversation(_s["conv_id"], _username) if _s.get("conv_id") else None
        old_title = (old or {}).get("title") or _("Conversation")
        eid = _s.get("expert_id")
        _new_conv()
        if eid:
            _apply_expert(eid)
        _ensure_conv(_("{title} (continued)").format(title=old_title))
        note = chat_edit.make_note(_("From the conversation “{title}”:").format(title=old_title) + "\n\n" + answer)
        new, meta, imap = chat_edit.insert(_s["messages"], _s["turn_meta"], 0, note)
        _edit_apply(new, meta, imap)
        _s["undo"] = []  # nothing to undo in a conversation that just began
        input_field.run_method("focus")

    def _toggle_pin(conv_id: str, pinned: bool) -> None:
        _chat_hist.set_pinned(conv_id, _username, pinned)
        _refresh_history_list()

    # ── Folders of the pinned section (chat_history_service.*pin_folder*) ──
    def _toggle_pin_folder(folder_id: str) -> None:
        """Fold or unfold a folder — remembered per user."""
        closed = set(get_pref("chat_pin_folders_closed", []) or [])
        closed.symmetric_difference_update({folder_id})
        set_pref("chat_pin_folders_closed", sorted(closed))
        _refresh_history_list()

    async def _folder_name_dialog(title: str, value: str = "") -> str | None:
        with ui.dialog() as dlg, ui.card().style("background:var(--c-surface); width:340px; max-width:94vw;"):
            ui.label(title).classes("text-sm font-semibold").style("color:var(--c-text)")
            name = ui.input(_("Folder name"), value=value).props("outlined dense autofocus").classes("w-full")
            name.on("keydown.enter", lambda: dlg.submit(name.value))
            with ui.row().classes("justify-end w-full gap-2"):
                ui.button(_("Cancel"), on_click=dlg.close).props("flat no-caps")
                ui.button(_("Save"), on_click=lambda: dlg.submit(name.value)).props("unelevated no-caps color=primary")
        res = await dlg
        dlg.delete()
        return (res or "").strip() or None

    async def _new_pin_folder() -> str | None:
        name = await _folder_name_dialog(_("New folder"))
        if not name or not _username:
            return None
        fid = _chat_hist.create_pin_folder(_username, name)
        _refresh_history_list()
        return fid

    async def _rename_pin_folder(folder_id: str, current: str) -> None:
        name = await _folder_name_dialog(_("Rename folder"), current)
        if name and name != current:
            _chat_hist.rename_pin_folder(folder_id, _username, name)
            _refresh_history_list()

    async def _delete_pin_folder(folder_id: str, name: str) -> None:
        with ui.dialog() as dlg, ui.card().style("background:var(--c-surface); width:340px; max-width:94vw;"):
            ui.label(_("Delete the folder “{name}”?").format(name=name)).classes("text-sm font-semibold").style(
                "color:var(--c-text)")
            ui.label(_("Its conversations stay pinned, outside any folder.")).classes("text-xs").style(
                "color:var(--c-text-muted)")
            with ui.row().classes("justify-end w-full gap-2"):
                ui.button(_("Cancel"), on_click=dlg.close).props("flat no-caps")
                ui.button(_("Delete folder"), on_click=lambda: dlg.submit(True)).props(
                    "unelevated no-caps color=negative")
        ok = await dlg
        dlg.delete()
        if ok:
            _chat_hist.delete_pin_folder(folder_id, _username)
            _refresh_history_list()

    async def _file_conv(conv_id: str, current: str | None) -> None:
        """Put a conversation into a folder (pinning it), or take it out."""
        NEW = "__new__"
        folders = _chat_hist.list_pin_folders(_username) if _username else []
        options = {"": _("No folder")} | {f["id"]: f["name"] for f in folders} | {NEW: _("New folder …")}
        with ui.dialog() as dlg, ui.card().style("background:var(--c-surface); width:340px; max-width:94vw;"):
            ui.label(_("Move to a folder")).classes("text-sm font-semibold").style("color:var(--c-text)")
            ui.label(_("A conversation in a folder is pinned.")).classes("text-xs").style("color:var(--c-text-muted)")
            pick = ui.radio(options, value=current if current in options else "").props("dense")
            with ui.row().classes("justify-end w-full gap-2"):
                ui.button(_("Cancel"), on_click=dlg.close).props("flat no-caps")
                ui.button(_("Move"), on_click=lambda: dlg.submit(pick.value)).props("unelevated no-caps color=primary")
        res = await dlg
        dlg.delete()
        if res is None:
            return
        if res == NEW:
            res = await _new_pin_folder()
            if not res:
                return
        if (res or None) == current:
            return
        _chat_hist.set_pin_folder(conv_id, _username, res or None)
        _refresh_history_list()

    async def _move_conv(conv_id: str | None) -> None:
        """Another expert for a conversation (None: the open one, not stored
        yet). Its scope is focus, not security: earlier answers may mention
        documents outside the new expert's focus."""
        conv = (_chat_hist.get_conversation(conv_id, _username) or {}) if conv_id else {}
        current = (conv.get("expert_id") if conv_id else _s.get("expert_id")) or _experts_mod.UNIVERSAL_ID
        options = {e.expert_id: e.name for e in _experts_mod.list_experts(_username)}
        with ui.dialog() as dlg, ui.card().style("background:var(--c-surface); width:380px; max-width:94vw;"):
            ui.label(_("Move to another expert")).classes("text-sm font-semibold").style("color:var(--c-text)")
            ui.label(_("The next answer uses the new expert's focus and skills. Earlier answers stay as "
                       "they are and may mention documents outside that focus.")).classes("text-xs").style(
                "color:var(--c-text-muted)")
            pick = ui.radio(options, value=current).props("dense")
            with ui.row().classes("justify-end w-full gap-2"):
                ui.button(_("Cancel"), on_click=dlg.close).props("flat no-caps")
                ui.button(_("Move"), on_click=lambda: dlg.submit(pick.value)).props("unelevated no-caps color=primary")
        eid = await dlg
        dlg.delete()
        if not eid or eid == current:
            return
        if conv_id:
            _chat_hist.set_expert(conv_id, _username, eid)
        if conv_id == _s.get("conv_id"):
            _apply_expert(eid)
            _edit_bar_view.refresh()
        _refresh_history_list()
        ui.notify(_("Moved to {name}.").format(name=options.get(eid, eid)), type="positive")

    # ── Editing a conversation (services/chat_edit) ───────────────────────────
    # "Edit conversation" ticks single messages to remove or compact them;
    # notes go in at the end or after the ticked ones. Every change can be
    # undone until the page is left (`_s["undo"]`, in memory only).

    def _render_all() -> None:
        """The whole conversation from `_s["messages"]` — in edit mode each
        message with its tick box."""
        msgs = _s["messages"]
        ed = _s.get("edit")
        messages_container.clear()
        with messages_container:
            if not msgs:
                _welcome_msg()
                return
            for i, m in enumerate(msgs):
                if ed is None:
                    _render_stored_msg(m, i)
                    continue
                with ui.row().classes("pb-edit-item w-full items-start no-wrap"
                                      + (" is-sel" if i in ed["sel"] else "")) as row:
                    ui.checkbox(value=i in ed["sel"],
                                on_change=lambda e, i=i, r=row: _edit_toggle(i, bool(e.value), r)).props("dense")
                    with ui.column().classes("flex-1 min-w-0 gap-0"):
                        _render_stored_msg(m, i)
            _fill_titles_later(msgs)

    def _edit_toggle(i: int, on: bool, row) -> None:
        ed = _s.get("edit")
        if ed is None:
            return
        (ed["sel"].add if on else ed["sel"].discard)(i)
        row.classes(add="is-sel") if on else row.classes(remove="is-sel")
        _edit_bar_view.refresh()

    @ui.refreshable
    def _edit_bar_view() -> None:
        ed = _s.get("edit") or {"sel": set()}
        n = len(ed["sel"])
        with ui.element("div").classes("chat-edit-inner"):
            ui.label(_("{n} selected").format(n=n) if n else _("Tick messages to remove or compact them.")) \
                .classes("chat-edit-count")
            with ui.row().classes("items-center no-wrap gap-1"):
                def _b(label: str, icon: str, fn, enabled: bool = True) -> ui.button:
                    b = ui.button(label, icon=icon, on_click=fn).props("flat dense no-caps size=sm")
                    if not enabled:
                        b.disable()
                    return b
                _b(_("Remove"), "delete_outline", _edit_remove, n > 0)
                _b(_("Compact"), "compress", lambda: _compact_chat(set(ed["sel"])), n > 0)
                _b(_("Note"), "sticky_note_2", lambda: _note_dialog())
                # The conversation's expert, switched in place — the chat's own
                # picker starts a new conversation instead.
                _ex_now = next((e for e in _experts_list if e.expert_id == _s.get("expert_id")), None)
                _b(_ex_now.name if _ex_now else _("Expert"), (_ex_now.icon if _ex_now else "") or "psychology",
                   lambda: _move_conv(_s.get("conv_id"))).tooltip(_("Switch this conversation to another expert"))
                if _s.get("undo"):
                    _b(_("Undo"), "undo", _edit_undo)
                ui.button(_("Done"), icon="check", on_click=lambda: _edit_exit()).props(
                    "unelevated dense no-caps size=sm color=primary")

    def _edit_enter() -> None:
        if _s["running"]:
            ui.notify(_("Wait until the answer is written."), type="info")
            return
        if not _s["messages"]:
            ui.notify(_("Nothing to edit yet."), type="info")
            return
        _s["edit"] = {"sel": set()}
        input_row.set_visibility(False)
        edit_bar.set_visibility(True)
        _editing_class(True)
        _edit_bar_view.refresh()
        _render_all()

    def _editing_class(on: bool) -> None:
        """Quick actions and attachments step aside while editing."""
        input_row.client.run_javascript(
            f"document.body.classList.toggle('pb-editing', {'true' if on else 'false'})")

    def _edit_exit() -> None:
        _s["edit"] = None
        edit_bar.set_visibility(False)
        input_row.set_visibility(True)
        _editing_class(False)
        _render_all()
        _scroll_bottom_later()

    def _edit_reset() -> None:
        """Another conversation: no edit mode, nothing to undo."""
        _s["undo"] = []
        if _s.get("edit") is not None:
            _s["edit"] = None
            edit_bar.set_visibility(False)
            input_row.set_visibility(True)
            _editing_class(False)

    def _ensure_conv(title: str) -> None:
        """A stored conversation to write the edit into (a note can come first)."""
        if _s.get("conv_id") or not _username:
            return
        _s["conv_id"] = _chat_hist.create_conversation(
            _username, title[:60] or _("New conversation"), expert_id=_s.get("expert_id"),
            context=_conv_context())
        _cstore["chat_conv_id"] = _s["conv_id"]
        _cstore.pop("chat_fresh", None)

    def _edit_apply(new_msgs: list[dict], new_meta: dict, index_map: dict[int, int]) -> None:
        conv = _s.get("conv_id")
        _s.setdefault("undo", []).append({
            "messages": list(_s["messages"]), "meta": dict(_s["turn_meta"]),
            "traces": _tool_trace_mod.snapshot(_username, conv) if conv else {},
        })
        _s["messages"] = new_msgs
        _s["turn_meta"] = new_meta
        if conv and _username:
            _chat_hist.rewrite_conversation(conv, _username, new_msgs, new_meta)
            _tool_trace_mod.rekey(_username, conv, index_map)
        _cstore["chat_history"] = list(new_msgs)
        if _s.get("edit") is not None:
            _s["edit"]["sel"] = set()
        _render_all()
        _edit_bar_view.refresh()
        _update_context_progress()
        _refresh_history_list()

    def _edit_remove() -> None:
        ed = _s.get("edit")
        if not ed or not ed["sel"]:
            return
        new, meta, imap = chat_edit.remove(_s["messages"], _s["turn_meta"], set(ed["sel"]))
        _edit_apply(new, meta, imap)
        ui.notify(_("Removed. “Undo” brings it back until you leave the page."), type="info")

    def _edit_undo() -> None:
        if not _s.get("undo"):
            return
        snap = _s["undo"].pop()
        conv = _s.get("conv_id")
        _s["messages"] = snap["messages"]
        _s["turn_meta"] = snap["meta"]
        if conv and _username:
            _chat_hist.rewrite_conversation(conv, _username, _s["messages"], _s["turn_meta"])
            _tool_trace_mod.restore(_username, conv, snap["traces"])
        _cstore["chat_history"] = list(_s["messages"])
        if _s.get("edit") is not None:
            _s["edit"]["sel"] = set()
        _render_all()
        _edit_bar_view.refresh()
        _update_context_progress()

    async def _note_dialog() -> None:
        """A note: after the last ticked message in edit mode, else at the end.
        Awaited by its button's handler — so it keeps the page's UI slot."""
        if _s["running"]:
            ui.notify(_("Wait until the answer is written."), type="info")
            return
        ed = _s.get("edit")
        at = (max(ed["sel"]) + 1) if (ed and ed["sel"]) else len(_s["messages"])
        with ui.dialog() as dlg, ui.card().style("background:var(--c-surface); width:440px; max-width:94vw;"):
            ui.label(_("Add a note")).classes("text-sm font-semibold").style("color:var(--c-text)")
            ui.label(_("Your own words for the conversation — context, not a question. "
                       "The model reads it as a note and does not answer it.")).classes("text-xs").style(
                "color:var(--c-text-muted)")
            area = ui.textarea(placeholder=_("e.g. Ignore the 2023 contract, it was cancelled.")).props(
                "outlined autogrow autofocus").classes("w-full")
            with ui.row().classes("justify-end w-full gap-2"):
                ui.button(_("Cancel"), on_click=dlg.close).props("flat no-caps")
                ui.button(_("Add note"), on_click=lambda: dlg.submit((area.value or "").strip())).props(
                    "unelevated no-caps color=primary")
        text = await dlg
        dlg.delete()
        if not text:
            return
        _ensure_conv(text)
        new, meta, imap = chat_edit.insert(_s["messages"], _s["turn_meta"], at, chat_edit.make_note(text))
        _edit_apply(new, meta, imap)
        _scroll_bottom_later()

    async def _compact_chat(indices: set[int] | None = None) -> None:
        """Replace the conversation by a summary of `indices` (all when None);
        what is not selected is removed. Undo works as for any edit."""
        if not _s["messages"] or _s["running"]:
            ui.notify(_("No conversation to compress") if not _s["messages"] else _("Chat running"), type="warning")
            return

        backend = _reg_backends.get(_s["chat_model_name"])
        if not backend:
            ui.notify(_("No model selected"), type="warning")
            return
        picked = sorted(indices) if indices else list(range(len(_s["messages"])))
        selected = [_s["messages"][i] for i in picked if 0 <= i < len(_s["messages"])]
        if not selected:
            return

        from i18n import language_name

        # English instructions; the summary in the conversation's own language.
        lang = detect_language(" ".join(attachments.strip_for_title(m["content"]) for m in selected)[:4000],
                               default=get_pref("language", DEFAULT_LANG))
        system, request = chat_edit.compact_prompt(selected, language_name(lang))

        _s["running"] = True
        _s["stop_requested"] = False
        send_btn.props(add="icon=stop color=red")

        with messages_container:
            with ui.row().classes("justify-start w-full") as spin_row:
                with ui.element("div").classes("chat-bubble").style(
                    "background:var(--c-surface-3); border-radius:0 12px 12px 12px;"
                    "padding:10px 14px; max-width:85%;min-width:0; font-size:0.875rem; color:var(--c-text-2);"
                    "border-left:3px solid var(--c-accent); display:flex; flex-direction:column; gap:6px;"
                ):
                    with ui.row().classes("items-center gap-2"):
                        ui.spinner(size="xs").classes("pb-accent-text")
                        ui.label(_("Compressing…")).classes("text-xs pb-accent-text")
                    compact_md = ui.markdown(
                        "", sanitize=False, extras=_MD_EXTRAS
                    ).classes("chat-md")
        messages_scroll.scroll_to(percent=1.0)

        summary = ""
        try:
            parts: list[str] = []
            async for ev in backend.run_turn(
                system=system,
                messages=[{"role": "user", "content": request}],
                tools=[],
                temperature=0.2,
                max_iterations=1,
            ):
                if _s["stop_requested"]:
                    break
                if isinstance(ev, TextTokenEvent):
                    parts.append(ev.text)
                    compact_md.set_content(escape_intraword_underscores("".join(parts)))
            summary = "".join(parts).strip()
        except Exception as e:
            ui.notify(_("Error compressing: {err}").format(err=e), type="negative")
        finally:
            _s["running"] = False
            _s["stop_requested"] = False
            send_btn.props(add="icon=send color=primary")
            try:
                spin_row.delete()
            except Exception:  # noqa: BLE001 — already gone with a re-render
                pass
        if not summary:
            if not _s["stop_requested"]:
                ui.notify(_("Compression produced no result"), type="warning")
            return
        _s["total_tokens"] = 0
        _s["context_window"] = 0
        _s["current_ctx_tokens"] = 0
        # Everything not selected goes; the summary is the conversation now.
        _edit_apply([chat_edit.summary_message(summary, _("**[Summary]**"))], {},
                    {})
        _scroll_bottom_later()

    # ── Chat history left drawer ──────────────────────────────────────────────
    history_scrim = ui.element("div").classes("chat-history-scrim")
    history_drawer = ui.element("div").classes("chat-history-drawer")
    with history_drawer:
        # Resize handle (right edge)
        ui.element("div").classes("chat-hist-resize")
        with ui.row().style(
            "flex-shrink:0; height:44px; background:var(--c-bg-deep);"
            "border-bottom:1px solid #1e2a3a;"
            "align-items:center; padding:0 8px 0 12px; gap:6px;"
        ):
            ui.icon("forum", size="xs").classes("text-gray-400")
            ui.label(_("Conversations")).classes("text-sm text-gray-300 font-semibold flex-1")
            ui.button(
                icon="close",
                on_click=lambda: _toggle_history(False),
            ).props("flat dark dense").classes("text-gray-600")
        # "Neuer Chat" button
        with ui.element("div").style(
            "flex-shrink:0; padding:8px 10px 6px 10px;"
            "display:flex; justify-content:stretch;"
        ):
            ui.button(
                _("New chat"), icon="add",
                on_click=lambda: _new_conv(),
            ).props("unelevated dark no-caps").style(
                "flex:1; max-width:220px; height:30px; border-radius:7px;"
                "background:var(--c-accent); color:#fff;"
                "font-weight:600; font-size:0.78rem; letter-spacing:0.01em;"
            )
        # Search (titles and message text) and how the list is grouped.
        with ui.row().classes("items-center no-wrap w-full").style("padding:0 8px 4px 10px; gap:2px"):
            _hist_search = ui.input(placeholder=_("Search conversations …")).props(
                "dense outlined clearable debounce=300").classes("flex-1 min-w-0").style("font-size:.8rem")
            with _hist_search.add_slot("prepend"):
                ui.icon("search", size="xs")
            _hist_search.on("update:model-value",
                            lambda e: _search_history(e.args if isinstance(e.args, str) else ""))
            with ui.button(icon="sort").props("flat dense round size=sm").classes(
                    "text-gray-500").tooltip(_("Group conversations")):
                with ui.menu().props("auto-close"):
                    ui.menu_item(_("By expert"), on_click=lambda: _set_hist_group("expert"))
                    ui.menu_item(_("By date"), on_click=lambda: _set_hist_group("date"))
        # Conversation list (scrollable)
        history_list_container = ui.element("div").style(
            "flex:1; overflow-y:auto; padding:4px 6px 8px 6px;"
            "display:flex; flex-direction:column; gap:1px;"
        )

    # ── Mobile docs drawer ────────────────────────────────────────────────────
    scrim = ui.element("div").classes("chat-docs-scrim")
    mobile_docs = ui.element("div").classes("chat-docs-mobile")
    with mobile_docs:
        with ui.row().style(
            "position:absolute; top:0; left:0; right:0; height:44px; z-index:1;"
            "background:var(--c-surface); border-bottom:1px solid var(--c-border);"
            "align-items:center; padding:0 12px; gap:8px; flex-shrink:0;"
        ):
            _drawer_tab_buttons()
            ui.element("div").style("flex:1;")
            ui.button(
                icon="close",
                on_click=lambda: _set_docs_visible(False),
            ).props("flat dark dense").classes("text-gray-400")
        mobile_docs_inner, _mobile_preview = _drawer_panes(top="44px")

    # ── Right-edge drawer handle (slider flag) ────────────────────────────────
    docs_edge_handle = ui.element("div").classes("chat-edge-handle")
    with docs_edge_handle:
        docs_handle_icon = ui.icon("chevron_left")
        docs_badge = ui.label("").classes("chat-edge-badge").style("display:none;")
        ui.tooltip(_("Show/hide search results"))
    docs_edge_handle.on("click", lambda: _set_docs_visible(not _s["docs_visible"]))

    # Keep the handle glued to the results panel's left edge — follows both
    # programmatic open/close AND manual splitter dragging (desktop only;
    # on mobile the panel is a fixed overlay and the handle stays at right:0).
    ui.add_head_html("""<script>
(function trackEdgeHandle() {
    function upd() {
        var handle = document.querySelector('.chat-edge-handle');
        var splitter = document.querySelector('.chat-splitter');
        var after = document.querySelector('.chat-splitter > .q-splitter__after');
        if (!handle || !after) return;
        // No transition while the user drags the separator — 1:1 tracking
        var dragging = splitter && splitter.classList.contains('q-splitter--active');
        handle.style.transition = dragging ? 'none' : '';
        if (window.matchMedia('(min-width:768px)').matches) {
            handle.style.right = after.getBoundingClientRect().width + 'px';
        } else {
            handle.style.right = '0px';
        }
    }
    function setup() {
        var after = document.querySelector('.chat-splitter > .q-splitter__after');
        if (!after) { setTimeout(setup, 300); return; }
        new ResizeObserver(upd).observe(after);
        window.addEventListener('resize', upd);
        upd();
    }
    setTimeout(setup, 300);
})();
</script>""")

    def _set_docs_visible(visible: bool) -> None:
        _s["docs_visible"] = visible
        _splitter.set_value(66.7 if visible else 100)  # chat : results = 2 : 1
        if visible:
            mobile_docs.classes(add="open")
            scrim.classes(add="open")
            docs_edge_handle.classes(add="open")
            docs_edge_handle.classes(remove="pulse")
            docs_handle_icon.set_name("chevron_right")
        else:
            mobile_docs.classes(remove="open")
            scrim.classes(remove="open")
            if _drawer.get("src_overlay") is not None:  # the dock's source layer goes too
                _drawer["src_overlay"].classes(remove="open")
            docs_edge_handle.classes(remove="open")
            docs_handle_icon.set_name("chevron_left")

    scrim.on("click", lambda: _set_docs_visible(False))
    history_scrim.on("click", lambda: _set_history_visible(False))

    # ── Querverweis-Cluster dialog ────────────────────────────────────────────
    open_cluster = create_cluster_dialog(
        open_document_fn=open_document,
        pin_fn=lambda r: _on_pin(r),
        get_pinned_ids_fn=lambda: _pinned_ids(),
        render_card_fn=_render_card,
        client_fn=lambda: _scoped_pl(),
    )

    # ── Similar-documents dialog ──────────────────────────────────────────────
    open_similar = create_similar_dialog(
        open_document_fn=open_document,
        pin_fn=lambda r: _on_pin(r),
        get_pinned_ids_fn=lambda: _pinned_ids(),
        render_card_fn=_render_card,
        client_fn=lambda: _scoped_pl(),
    )

    # ── Page layout ───────────────────────────────────────────────────────────
    _expert_sel = None
    _chat_model_sel = None
    with (
        ui.column()
        .classes("w-full bg-gray-900 chat-main-col")
        .style("overflow:hidden;")
    ):
        with (
            ui.splitter(value=100)
            .classes("chat-splitter")
            .style("height:100%; overflow:hidden; width:100%;") as _splitter
        ):
            # ── Left: chat panel ──────────────────────────────────────────────
            with _splitter.before:
                with ui.element("div").style(
                    "position:absolute; top:0; left:0; right:0; bottom:0;"
                    "display:flex; flex-direction:column; overflow:hidden;"
                ):
                    # Header row
                    with ui.row().classes("chat-head").style(
                        f"flex-shrink:0; height:{_TABS_H};"
                        "background:var(--c-surface); border-bottom:1px solid var(--c-border);"
                        "align-items:center; padding:0 12px; gap:8px;"
                        "flex-wrap:nowrap !important; overflow:hidden;"
                    ):
                        history_toggle_btn = (
                            ui.button(icon="menu")
                            .props("flat dark dense")
                            .classes("text-gray-400 chat-hist-btn")
                            .tooltip(_("Conversation history"))
                        )
                        history_toggle_btn.on_click(
                            lambda: _toggle_history(not _s["history_visible"])
                        )
                        # The title is the first thing to go on a phone: the
                        # pickers and the delete button need the width.
                        ui.icon("chat", size="xs").classes("text-gray-400 chat-title")
                        ui.label(_("Chat")).classes(
                            "text-gray-200 font-semibold text-sm chat-title"
                        ).style("flex-shrink:0;")
                        # Spacer — pushes spinner + model + buttons to right
                        ui.element("div").classes("chat-head-spacer").style("flex:1;")
                        # Context usage progress
                        with ui.element("div").style(
                            "display:inline-flex; align-items:center; gap:4px; cursor:default;"
                        ):
                            with ui.element("div").style(
                                "position:relative; display:inline-flex;"
                                "align-items:center; justify-content:center;"
                                "width:30px; height:30px;"
                            ):
                                ctx_progress = ui.circular_progress(
                                    value=0.0, min=0.0, max=1.0, size="30px",
                                    color="primary", show_value=False,
                                ).props("thickness=0.2").classes("chat-ctx-ring")
                                # An empty chat uses 0 % of any window.
                                ctx_pct_label = ui.label("0%").style(
                                    "position:absolute;"
                                    "top:50%; left:50%; transform:translate(-50%,-50%);"
                                    "font-size:8px; font-weight:700;"
                                    "color:var(--c-text-2); pointer-events:none; line-height:1;"
                                    "white-space:nowrap;"
                                )
                                ctx_tt = ui.tooltip(_("Context: –"))

                        # Expert: an icon-led select; the scope chip says
                        # whether it narrows the archive.
                        _ex_opts = [(e.expert_id, e.name, e.icon or "psychology") for e in _experts_list] or [
                            ("universal", "Universal", "psychology")]
                        _expert_sel = (
                            ui.select({k: n for k, n, _i in _ex_opts}, value=_s["expert_id"])
                            .props("dense outlined dark options-dense")
                            .classes("chat-expert-sel")
                            .style("flex-shrink:0; width:10rem;")
                            .tooltip(_("Expert"))
                        )
                        # Each expert with its own icon — in the list and on the
                        # field. NiceGUI hands Quasar the options as
                        # {value: index, label}, so the slots look the icon up by index.
                        _ex_icons = json.dumps([i for _k, _n, i in _ex_opts])
                        _expert_sel.add_slot("option", (
                            '<q-item v-bind="props.itemProps">'
                            f"<q-item-section avatar style=\"min-width:28px\"><q-icon :name='{_ex_icons}[props.opt.value]' "
                            'size="18px" /></q-item-section><q-item-section><q-item-label>{{ props.opt.label }}'
                            "</q-item-label></q-item-section></q-item>"
                        ))
                        _ex_icon_of = {k: i for k, _n, i in _ex_opts}
                        with _expert_sel.add_slot("prepend"):
                            _ex_icon = ui.icon(_ex_icon_of.get(_s["expert_id"], "psychology"), size="18px").classes(
                                "text-gray-400")
                        _expert_sel.on_value_change(
                            lambda e: _ex_icon.props(f"name={_ex_icon_of.get(e.value, 'psychology')}"))
                        # A lambda: the handler is defined below the layout.
                        _expert_sel.on_value_change(lambda e: _on_expert_pick(e))
                        # The source tag (Settings > Documents) narrows every
                        # answer: say so where the expert is picked.
                        _pt = _pool_tag()
                        if _pt:
                            with ui.link(target="/settings?s=docs").classes(
                                "pb-pool-chip self-center no-underline"
                            ).style(
                                "flex-shrink:0; display:inline-flex; align-items:center; gap:3px;"
                                "font-size:.72rem; color:var(--c-text-2); max-width:9rem;"
                                "border:1px solid var(--c-border); border-radius:10px; padding:1px 7px;"
                            ):
                                ui.icon("filter_alt", size="14px")
                                ui.label(_pt["name"]).classes("truncate")
                                ui.tooltip(_("Only documents tagged {tag} are sources (Settings > Documents)")
                                           .format(tag=_pt["name"]))
                        if _reg_models:
                            _chat_model_sel = (
                                model_select(_reg_models, _initial_model_name)
                                .props("dense outlined dark")
                                .classes("chat-model-sel")
                                .style("flex-shrink:0; width:13rem;")
                            )

                            if _shared_model_name:
                                ui.notify(_("Someone else is chatting with {model}, so this chat starts "
                                            "with it too.").format(model=_shared_model_name), type="info")

                            async def _on_chat_model_change(e) -> None:
                                name = e.value
                                if name == _s["chat_model_name"]:
                                    return
                                answer, stay = await _ask_model_in_use(name, _s["chat_model_name"])
                                if _chat_model_sel.value != name:
                                    return  # picked again while the host was asked
                                if answer != "switch":
                                    _use_model(stay if answer == "stay" else _s["chat_model_name"])
                                    return
                                _s["chat_model_name"] = name
                                set_pref("chat_model_name", name)
                                # Reset API-reported context_window so _get_model_ctx_win() takes over
                                _s["context_window"] = 0
                                _update_context_progress()
                                _update_sync_block()

                            _chat_model_sel.on_value_change(_on_chat_model_change)
                        else:
                            ui.label(_("No models configured")).classes("text-xs text-red-400 self-center")

                        # What acts on the whole conversation sits above it, in
                        # one menu: download and delete — and on a phone also
                        # tools and compression, so the input row is the input.
                        def _conv_item(icon: str, label: str, on_click, cls: str = ""):
                            with ui.menu_item(on_click=on_click).classes(cls) as it:
                                with ui.row().classes("items-center gap-3 no-wrap"):
                                    ui.icon(icon, size="1.15rem").classes("text-gray-500")
                                    ui.label(label).classes("text-sm")
                            return it

                        # color=None: the glyph inherits the text colour; the
                        # accent is not a "menu" colour.
                        # Page-level dialogs (save chat, deep research) live here,
                        # not under the menu item that opened them.
                        _dlg_host = ui.element("div").style("display:none")
                        with ui.button(icon="more_vert", color=None).props("flat dark dense").classes(
                                "text-gray-400 chat-conv-menu").tooltip(_("Conversation")) as conv_menu_btn:
                            with ui.menu().props("auto-close"):
                                _conv_item("edit_note", _("Edit conversation"), lambda: _edit_enter())
                                _conv_item("sticky_note_2", _("Add a note"), lambda: _note_dialog())
                                ui.separator()
                                _conv_item("download", _("Download conversation as Markdown"),
                                           lambda: _dl_conversation())
                                _conv_item("description", _("Download conversation as Word"),
                                           lambda: _dl_conversation_word())
                                _conv_item("save", _("Save conversation …"),
                                           lambda: _save_conversation())
                                # Stays when the Deep research module is hidden: hiding
                                # takes a module out of the menus, not its features.
                                _conv_item("travel_explore", _("Deep research from this chat"),
                                           lambda: _research_from_chat())
                                _conv_item("mail", _("Write a letter"), lambda: _compose("letter"))
                                _conv_item("alternate_email", _("Write an email"), lambda: _compose("email"))
                                _conv_item("tune", _("Configure tools"),
                                           lambda: _toggle_tools_panel(), "chat-menu-tool")
                                _conv_item("compress", _("Compress chat"),
                                           lambda: _compact_chat(), "chat-menu-tool")
                                ui.separator()
                                _conv_item("delete_sweep", _("Delete conversation"), lambda: _clear_chat())
                        if _embed:
                            # The findings dock: maximize / back, in this row. A
                            # message to the page around it — no server round trip,
                            # no navigation, so the input and a running answer stay.
                            for _cls, _icon, _on, _tip in (
                                    ("chat-dock-max", "open_in_full", "true", _("Maximize the chat")),
                                    ("chat-dock-min", "close_fullscreen", "false", _("Back to the item"))):
                                ui.button(icon=_icon).props("flat dark dense").classes(
                                    f"text-gray-400 {_cls}").tooltip(_tip).on(
                                    "click", js_handler="() => window.parent.postMessage({type:'pb-dock-max',on:"
                                    + _on + "}, window.location.origin)")

                    # Messages scroll area
                    messages_scroll = (
                        ui.scroll_area()
                        .classes("chat-messages-scroll")
                        .style("flex:1; min-height:0;")
                    )
                    with messages_scroll:
                        messages_container = (
                            ui.column()
                            .classes("w-full gap-3 p-4 pb-2 chat-messages-list")
                            .style("max-width:860px; margin:0 auto;")
                        )

                    # Activity bar — shows current tool while running
                    activity_row = ui.row().style(
                        "flex-shrink:0; min-height:22px;"
                        "background:var(--c-surface-2); border-top:1px solid var(--c-surface);"
                    )
                    activity_row.set_visibility(False)
                    with activity_row:
                        with ui.element("div").style(
                            "max-width:860px; margin:0 auto; width:100%;"
                            "display:flex; align-items:flex-start; gap:6px;"
                            "padding:3px 12px; flex-wrap:nowrap;"
                        ):
                            ui.spinner(size="xs").classes("pb-accent-text").style("flex-shrink:0; margin-top:2px;")
                            activity_label = ui.label("").classes(
                                "text-xs text-gray-500"
                            ).style("white-space:normal; word-break:break-word; line-height:1.4;")

                    # Sync-blocking banner
                    sync_banner = ui.row().style(
                        "flex-shrink:0; background:#78350f22; border-top:1px solid #92400e;"
                    )
                    sync_banner.set_visibility(
                        sync_state.is_running[0] and _chat_uses_local_lane()
                    )
                    with sync_banner:
                        with ui.element("div").style(
                            "max-width:860px; margin:0 auto; width:100%;"
                            "display:flex; align-items:center; justify-content:center;"
                            "gap:6px; padding:4px 12px;"
                        ):
                            ui.icon("sync", size="xs").classes("text-yellow-500")
                            ui.label(_("Sync running — chat is locked")).classes(
                                "text-yellow-400 text-xs"
                            )

                    # No chat model configured — a fresh install has an empty
                    # registry, and without this the input accepts a message that
                    # can never be answered.
                    no_model_banner = ui.row().style(
                        "flex-shrink:0; background:#7f1d1d22; border-top:1px solid #b91c1c;"
                    )
                    no_model_banner.set_visibility(not _reg_backends)
                    with no_model_banner:
                        with ui.element("div").style(
                            "max-width:860px; margin:0 auto; width:100%;"
                            "display:flex; align-items:center; justify-content:center;"
                            "gap:6px; padding:4px 12px; flex-wrap:wrap;"
                        ):
                            ui.icon("smart_toy", size="xs").classes("text-red-400")
                            ui.label(_("No chat model configured")).classes(
                                "text-red-300 text-xs"
                            )
                            ui.button(
                                _("Set one up"),
                                on_click=lambda: ui.navigate.to("/settings?s=ai"),
                            ).props("flat dense no-caps color=red").classes("text-xs")

                    # Tool toggle panel (collapsible, hidden by default)
                    tools_panel = (
                        ui.row()
                        .classes("chat-tool-panel")
                        .style(
                            "flex-shrink:0; background:var(--c-surface-2); border-top:1px solid var(--c-surface);"
                        )
                    )
                    tools_panel.set_visibility(False)
                    with tools_panel:
                        with ui.element("div").style(
                            "max-width:860px; margin:0 auto; width:100%;"
                        ):
                            # ── Section 1: Tools ──────────────────────────────
                            with ui.element("div").style("padding:6px 14px 4px;"):
                                ui.label(_("Tools")).classes(
                                    "text-xs text-gray-500 mb-2 block"
                                )
                                with ui.row().classes("flex-wrap gap-x-4 gap-y-1 items-center"):
                                    for _grp_name, _grp_icon, _grp_tools in _TOOL_GROUPS:
                                        _initial_val = _s["tool_prefs"].get(_grp_name, True)
                                        _cb = ui.checkbox(
                                            _TOOL_GROUP_LABELS.get(_grp_name, _grp_name), value=_initial_val
                                        ).classes("text-gray-300 chat-tool-cb")
                                        _cb.on_value_change(
                                            lambda e, g=_grp_name: _on_tool_pref_change(g, e.value)
                                        )
                                        _tool_cbs.append((_cb, _grp_name))
                            ui.separator().classes("my-0").style("border-color:var(--c-surface);")
                            # ── Section 2: Web-Modus ──────────────────────────
                            with ui.element("div").style("padding:6px 14px 4px;"):
                                ui.label(_("Web")).classes(
                                    "text-xs text-gray-500 mb-2 block"
                                )
                                _web_mode_select = (
                                    ui.select(
                                        {"hybrid": _("Hybrid"), "crawl4ai": _("Crawl4AI (thorough)")},
                                        value=_s["web_fetch_mode"],
                                    )
                                    .props("dense outlined dark")
                                    .classes("chat-tool-cb")
                                    .style("min-width:10rem; max-width:18rem; width:fit-content;")
                                )
                                def _on_web_mode_change(e) -> None:
                                    _s["web_fetch_mode"] = e.value
                                    _chat_cfg["web_fetch_mode"] = e.value
                                    _save_chat_settings()
                                _web_mode_select.on_value_change(_on_web_mode_change)
                            ui.separator().classes("my-0").style("border-color:var(--c-surface);")
                            # ── Section 3: Sonstige ───────────────────────────
                            with ui.element("div").style("padding:6px 14px 6px;"):
                                ui.label(_("Other")).classes(
                                    "text-xs text-gray-500 mb-2 block"
                                )
                                with ui.row().classes("items-center gap-6 flex-wrap"):
                                    with ui.row().classes("items-center gap-2"):
                                        # Caps agentic loop iterations, not tool
                                        # calls — one iteration can fire several
                                        # tool calls in parallel.
                                        ui.label(_("Max. model rounds")).classes("text-xs text-gray-500")
                                        _max_iter_input = (
                                            ui.number(
                                                value=_s["max_iterations"], min=1, max=64, step=1
                                            )
                                            .props("outlined dark dense")
                                            .classes("chat-tool-cb")
                                            .style("width:64px;")
                                        )
                                        def _on_max_iter_change(e) -> None:
                                            val = max(1, int(e.value or 16))
                                            _s["max_iterations"] = val
                                            _chat_cfg["max_iterations"] = val
                                            _save_chat_settings()
                                        _max_iter_input.on_value_change(_on_max_iter_change)
                                    def _on_quick_toggle(e) -> None:
                                        set_pref("chat_quick_bar", bool(e.value))
                                        quick_strip.set_visibility(bool(e.value))

                                    ui.switch(_("Quick actions bar"), value=bool(get_pref("chat_quick_bar", True)),
                                              on_change=_on_quick_toggle).props("dense dark").classes(
                                        "text-gray-300 chat-tool-cb")

                    # Finding context ("Chat about this" on a finding page; auto-hide)
                    finding_row = ui.row().classes("chat-ctx-row").style(
                        "flex-shrink:0; min-height:30px; background:var(--c-surface-2);"
                        "border-top:1px solid var(--c-surface);"
                    )
                    finding_row.set_visibility(False)
                    with finding_row:
                        finding_bar = ui.element("div").style(
                            "max-width:860px; margin:0 auto; width:100%;"
                            "display:flex; align-items:center; gap:4px;"
                            "padding:4px 12px; min-width:0;"
                        )

                    # Pinned docs chips row (auto-hide)
                    pinned_row = ui.row().style(
                        "flex-shrink:0; min-height:30px; background:var(--c-surface-2);"
                        "border-top:1px solid var(--c-surface);"
                    )
                    pinned_row.set_visibility(False)
                    with pinned_row:
                        with ui.element("div").style(
                            "max-width:860px; margin:0 auto; width:100%;"
                            "display:flex; align-items:center; gap:4px;"
                            "padding:4px 12px;"
                        ):
                            ui.icon("push_pin", size="xs").classes(
                                "text-gray-400 flex-shrink-0"
                            )
                            pinned_chips_container = ui.row().classes(
                                "flex-wrap gap-1 flex-1 items-center"
                            )

                    # Quick action chips — the user can switch the bar off
                    # (tool settings, pref `chat_quick_bar`, default on).
                    with (
                        ui.element("div")
                        .classes("chat-quick-strip")
                        .style(
                            "flex-shrink:0; background:var(--c-surface-2); border-top:1px solid var(--c-surface);"
                            "height:36px;"
                        ) as quick_strip
                    ):
                        with ui.element("div").classes("suggestion-row").style(
                            "width:100%; overflow-x:auto; scrollbar-width:none;"
                            "display:flex; align-items:center; justify-content:safe center;"
                            "gap:6px; padding:4px 12px; height:100%;"
                        ):
                            for _chip_icon, _chip_label, _chip_text in _QUICK_CHIPS_LOCAL:
                                ui.button(
                                    _chip_label,
                                    icon=_chip_icon,
                                    on_click=(lambda t=_chip_text: t()) if callable(_chip_text)
                                    else (lambda t=_chip_text: _send_quick(t)),
                                ).props("flat dense dark no-wrap").classes(
                                    "text-xs text-gray-400 suggestion-chip"
                                ).style(
                                    "white-space:nowrap; border:1px solid var(--c-border);"
                                    "border-radius:999px; padding:0 10px 0 8px;"
                                    "height:24px; min-height:24px;"
                                )
                        # Mirror the fade once the row is scrolled away from its
                        # origin, and drop it entirely at the end — otherwise the
                        # last chip stays permanently half-faded.
                        ui.add_head_html("""<script>
(function bindSuggestionMask() {
    var el = document.querySelector('.suggestion-row');
    if (!el) { setTimeout(bindSuggestionMask, 200); return; }
    function update() {
        var atStart = el.scrollLeft <= 1;
        var atEnd = el.scrollLeft + el.clientWidth >= el.scrollWidth - 1;
        el.classList.toggle('no-mask', atStart && atEnd);
        el.classList.toggle('scrolled', !atStart && !atEnd);
        el.classList.toggle('at-end', !atStart && atEnd);
    }
    el.addEventListener('scroll', update, {passive: true});
    window.addEventListener('resize', update);
    update();
})();
</script>""")

                    quick_strip.set_visibility(bool(get_pref("chat_quick_bar", True)))

                    # Files waiting to go with the next message
                    @ui.refreshable
                    def _render_attachments() -> None:
                        files = _s.setdefault("attachments", [])
                        if not files:
                            return
                        with ui.element("div").classes("chat-attach-strip"):
                            for f in list(files):
                                with ui.element("span").classes(
                                        "pb-attach-chip" + (" is-error" if f["state"] == "error" else "")):
                                    if f["state"] == "reading":
                                        ui.spinner(size="14px")
                                    else:
                                        ui.icon("error_outline" if f["state"] == "error" else "attach_file")
                                    ui.html(f'<span class="pb-attach-name">{_html.escape(f["name"])}</span>')
                                    ui.html(f'<span class="pb-attach-pages">{_html.escape(f["note"])}</span>')
                                    ui.button(icon="close", color=None,
                                              on_click=lambda _e, f=f: _drop_attachment(f)).props(
                                        "flat dense round size=xs").tooltip(_("Remove"))

                    _render_attachments()

                    # "Edit conversation": this bar takes the input row's place.
                    edit_bar = ui.row().classes("chat-edit-bar w-full")
                    edit_bar.set_visibility(False)
                    with edit_bar:
                        _edit_bar_view()

                    # Input row
                    with (
                        ui.row()
                        .classes("chat-input-row")
                        .style(
                            "flex-shrink:0;"
                            "background:var(--c-bg-deep); border-top:1px solid var(--c-surface-2);"
                            "padding:10px 16px;"
                        ) as input_row
                    ):
                        with ui.element("div").style(
                            "max-width:860px; margin:0 auto; width:100%;"
                            "display:flex; align-items:center; gap:8px;"
                        ):
                            tools_toggle_btn = (
                                ui.button(icon="tune", color=None)
                                .props("flat dark")
                                .classes("chat-input-tool")
                                .tooltip(_("Configure tools"))
                            )
                            tools_toggle_btn.on_click(lambda: _toggle_tools_panel())

                            compact_btn = (
                                ui.button(icon="compress", color=None)
                                .props("flat dark")
                                .classes("chat-input-tool")
                                .tooltip(_("Compress chat"))
                            )
                            compact_btn.on_click(lambda: _compact_chat())

                            attach_upload = (
                                ui.upload(
                                    on_upload=lambda e: _on_attach(e),
                                    auto_upload=True,
                                    max_file_size=attachments.MAX_BYTES,
                                    on_rejected=lambda: ui.notify(
                                        _("The file exceeds {n} MB.").format(
                                            n=attachments.MAX_BYTES // (1024 * 1024)),
                                        type="warning"),
                                )
                                .props(f'accept="{attachments.ACCEPT}" hide-upload-btn')
                                .classes("chat-attach-upload")
                            )
                            (
                                ui.button(icon="add", color=None)
                                .props("flat dark")
                                .classes("chat-attach-btn")
                                .tooltip(_("Attach a PDF or picture (not saved to Paperless)"))
                                .on("click", js_handler=(
                                    "() => document.querySelector('.chat-attach-upload input[type=file]')"
                                    "?.click()"))
                            )

                            input_field = (
                                ui.textarea(placeholder=_("Message …"))
                                .classes("flex-1 chat-main-input")
                                .props("outlined dark autogrow rows=1")
                            )
                            _ph_wide = _("Message … (Shift+Enter for a new line)").replace("'", "\\'")
                            _ph_narrow = _("Message …").replace("'", "\\'")
                            ui.add_body_html(f"""<script>
(function(){{
  function _upd(){{
    document.querySelectorAll('.chat-main-input textarea').forEach(function(el){{
      // Kill the browser spellcheck (uses the English dict → marks German red)
      el.spellcheck=false;
      el.setAttribute('autocapitalize','off');
      if(window.matchMedia('(min-width:640px)').matches)
        el.placeholder='{_ph_wide}';
      else
        el.placeholder='{_ph_narrow}';
    }});
  }}
  window.addEventListener('load',_upd);
  window.addEventListener('resize',_upd);
  setTimeout(_upd,500);

}})();
</script>""")

                            def _warm_model() -> None:
                                """The user starts a question: load a local model now
                                (`services/chat_warm_up.py`), not when it is sent."""
                                from nicegui import background_tasks

                                from services import chat_warm_up

                                if _s["running"] or sync_state.is_running[0]:
                                    return
                                name = _s.get("chat_model_name", "")
                                rm = _reg_model(name)
                                other = _model_use.other_model(_username, rm)
                                if other and (name, other) not in _s["model_use_ok"]:
                                    return  # sending asks first (`_ask_model_in_use`)
                                _model_use.touch(_username, rm)
                                backend = _reg_backends.get(name)
                                if backend is not None and chat_warm_up.is_local(rm):
                                    background_tasks.create(
                                        chat_warm_up.warm(rm, backend.vision_client(), _username),
                                        name="chat warm-up")

                            # A key, not the value: a restored draft (layout.DRAFT_JS)
                            # must not wake a sleeping host on its own.
                            input_field.on("keydown", _warm_model, args=[], throttle=15.0,
                                           trailing_events=False)

                            def _handle_send_or_stop() -> None:
                                _live = _s.get("adopted")
                                if _live and not _live["done"]:
                                    # A turn from before the user left /chat.
                                    _request_stop(_live["state"])
                                elif _s["running"]:
                                    # A double tap on send is not a stop: the
                                    # button turned into "stop" under the finger.
                                    if time.monotonic() - _s.get("sent_at", 0.0) > 0.8:
                                        _request_stop(_s)
                                else:
                                    _s["sent_at"] = time.monotonic()
                                    asyncio.ensure_future(do_send())

                            with ui.element("div").classes("chat-mic-btn").style(
                                "display:inline-flex; align-items:center; justify-content:center;"
                                "width:44px; height:44px; border-radius:12px; cursor:pointer;"
                                "background:var(--c-surface-2); flex-shrink:0;"
                                "transition:background .2s, color .2s;"
                            ).on("click", _warm_model, args=[]):
                                ui.icon("mic").style("font-size:20px; color:var(--c-text-muted);")

                            send_btn = (
                                ui.button(icon="send", on_click=_handle_send_or_stop)
                                .props("color=primary unelevated dense")
                                .classes("chat-send-btn")
                            )

            # ── Right: doc panel ──────────────────────────────────────────────
            with _splitter.after:
                with ui.element("div").style(
                    "position:absolute; top:0; left:0; right:0; bottom:0;"
                    "background:var(--c-bg);"
                ):
                    with ui.row().classes("pb-drawer-tabbar"):
                        _drawer_tab_buttons()
                    _rs["right_panel"], _desktop_preview = _drawer_panes(top="40px")
                    with _rs["right_panel"]:
                        _placeholder()
                    _drawer["preview_hosts"] = [_desktop_preview, _mobile_preview]

    # The findings dock has no document drawer: a source opens over the chat,
    # with the way back on top — a reference number in the dock's own answers,
    # and one tapped on the finding beside it (`pb-open-cite`).
    _src_overlay = None
    if _embed:
        with ui.element("div").classes("chat-src-overlay") as _src_overlay:
            with ui.row().classes("chat-src-overlay-bar items-center no-wrap"):
                ui.button(_("Back to the chat"), icon="arrow_back",
                          on_click=lambda: _src_overlay.classes(remove="open")).props("flat dense no-caps")
            _embed_preview = ui.element("div").classes("chat-src-overlay-body")
        _drawer["preview_hosts"].append(_embed_preview)
        _drawer["src_overlay"] = _src_overlay

    # ── Enter key handling ────────────────────────────────────────────────────
    ui.add_head_html("""<script>
(function waitForChatInput() {
    var row = document.querySelector('.chat-input-row');
    if (!row) { setTimeout(waitForChatInput, 100); return; }
    var ta = row.querySelector('textarea');
    if (!ta) { setTimeout(waitForChatInput, 100); return; }
    ta.addEventListener('keydown', function(e) {
        if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            e.stopPropagation();
            var btn = document.querySelector('.chat-send-btn');
            if (btn) btn.click();
        }
    }, true);
})();
</script>""")

    # Whisper beats the browser's Web Speech API by a wide margin on German
    # dictation, so it takes the mic by default once a service is configured.
    # The interaction differs, though — Web Speech streams interim words while
    # you talk, Whisper shows nothing until you release the button and the round
    # trip returns — so the user picks the engine in settings. Whichever engine
    # is unavailable in this browser falls back to the other one.
    from app_ui.memo_dialog import chat_mic_engine as _mic_engine
    from app_ui.memo_dialog import memo_enabled as _memo_enabled
    from app_ui.memo_routes import TRANSCRIBE_PATH as _TRANSCRIBE_PATH
    from config.settings import settings as _settings

    from app_ui.memo_dialog import speech_recognition_lang as _speech_lang

    _mic_labels = {
        "recording": _("Recording — press again to stop"),
        "working": _("Transcribing …"),
        "failed": _("Transcription failed."),
        "denied": _("Microphone access was denied."),
    }
    # Whisper only answers after the round trip, so the user is already waiting
    # when the text appears — making them then reach for send is a second wait
    # for nothing. Dictation goes straight to the model. Only for this engine:
    # Web Speech writes along while you speak, where "done" is not a moment the
    # browser can identify.
    def _mic_send(e) -> None:
        text = ((e.args or "") if isinstance(e.args, str) else "").strip()
        if not text:
            return
        if _s["running"]:
            # A turn is already streaming, so this cannot be sent — but the user
            # has spoken it and the textarea was deliberately not written to.
            # Put it there rather than dropping it on the floor.
            input_field.set_value(text)
            return
        _send_quick(text)

    ui.on("chat_mic_send", _mic_send)

    ui.add_head_html(f"""<script>
window.__pbWhisperAvailable = {json.dumps(bool(_memo_enabled()))};
window.__pbWhisperMic = {json.dumps(bool(_memo_enabled()) and _mic_engine() == "whisper")};
window.__pbMicAutoSend = {json.dumps(bool(_memo_enabled()) and _mic_engine() == "whisper")};
window.__pbWhisperEndpoint = {json.dumps(_TRANSCRIBE_PATH)};
window.__pbMicLabels = {json.dumps(_mic_labels)};
window.__pbMicMaxMs = {_settings.memo_max_seconds * 1000};
window.__pbMicLang = {json.dumps(_speech_lang())};
</script>""")

    ui.add_head_html("""<script>
(function initMicInput() {
    var SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    function getMicBtn() { return document.querySelector('.chat-mic-btn'); }
    function getTextarea() {
        var row = document.querySelector('.chat-input-row');
        return row ? row.querySelector('textarea') : null;
    }
    function setVueValue(ta, value) {
        var setter = Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set;
        setter.call(ta, value);
        ta.dispatchEvent(new Event('input', { bubbles: true }));
    }
    function getIcon(b) { return b.querySelector('.q-icon, i'); }

    // ── Whisper: click to record, click again to transcribe server-side ──────
    // The chat mic deliberately inserts the RAW transcript. The user is
    // composing their own message; running it through the memo rewrite would
    // put words in their mouth — and the rewrite is a second model round trip
    // on top of the transcription, which is the slower half already.
    //
    // Click-to-toggle, not hold-to-talk: with auto-send a finger sliding off
    // the button would fire a half-sentence at the model, and there is no
    // unsend. A second deliberate press is the stop signal.
    function initWhisper(btn) {
        var L = window.__pbMicLabels || {};
        var recorder = null, chunks = [], stream = null, timer = null, busy = false;
        var baseText = '';

        // While the mic owns the input there is nothing to send: the message is
        // still being spoken, and the transcript submits itself. A send button
        // next to it can only post the half-written text it is about to
        // replace, so it goes away for the whole cycle — recording and the
        // transcribe wait alike — and comes back with the idle mic.
        function setSendHidden(hidden) {
            var b = document.querySelector('.chat-send-btn');
            if (!b) return;
            var ic = getIcon(b);
            // Mid-turn the same button is the stop control for the stream.
            // Hiding it would leave a running answer with no way to stop it.
            if (hidden && ic && ic.textContent.trim() === 'stop') return;
            b.style.display = hidden ? 'none' : '';
        }
        function reset(iconName) {
            btn.classList.remove('mic-active');
            var ic = getIcon(btn);
            if (ic) ic.textContent = iconName || 'mic';
            if (!iconName) setSendHidden(false);
        }
        function stop() {
            if (timer) { clearTimeout(timer); timer = null; }
            if (recorder && recorder.state === 'recording') recorder.stop();
        }
        async function start(e) {
            if (busy) return;
            try {
                stream = await navigator.mediaDevices.getUserMedia({audio: true});
            } catch (err) { reset(); return; }
            var ta = getTextarea();
            baseText = ta ? ta.value : '';
            if (baseText && !baseText.endsWith(' ')) baseText += ' ';
            chunks = [];
            recorder = new MediaRecorder(stream);
            recorder.ondataavailable = function(ev) {
                if (ev.data && ev.data.size) chunks.push(ev.data);
            };
            recorder.onstop = async function() {
                stream.getTracks().forEach(function(t) { t.stop(); });
                if (!chunks.length) { reset(); return; }
                busy = true;
                reset('hourglass_empty');
                var fd = new FormData();
                fd.append('audio', new Blob(chunks, {type: recorder.mimeType || 'audio/webm'}), 'dictation.webm');
                try {
                    var resp = await fetch(window.__pbWhisperEndpoint, {
                        method: 'POST', body: fd, credentials: 'same-origin'
                    });
                    var data = await resp.json().catch(function() { return {}; });
                    if (resp.ok && data.text) {
                        var full = baseText + data.text;
                        if (window.__pbMicAutoSend) {
                            // The transcript travels in the event, and the
                            // textarea is left alone: writing it would race the
                            // clear that sending performs — an input event that
                            // lands after it puts the sent message back in the
                            // box. The server clears whatever was typed.
                            emitEvent('chat_mic_send', full);
                        } else {
                            var ta2 = getTextarea();
                            if (ta2) setVueValue(ta2, full);
                        }
                    }
                } catch (err) { /* transcript lost, typed text untouched */ }
                busy = false;
                reset();
            };
            recorder.start();
            btn.classList.add('mic-active');
            var ic = getIcon(btn);
            if (ic) ic.textContent = 'stop';
            setSendHidden(true);
            timer = setTimeout(stop, window.__pbMicMaxMs || 300000);
        }
        btn.addEventListener('click', function(e) {
            e.preventDefault();
            e.stopPropagation();
            if (recorder && recorder.state === 'recording') { stop(); return; }
            start(e);
        });
        btn.addEventListener('contextmenu', function(e) { e.preventDefault(); });
    }

    function waitForBtn() {
        var btn = getMicBtn();
        if (!btn) { setTimeout(waitForBtn, 200); return; }
        var canRecord = !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
        if (window.__pbWhisperMic && canRecord) { initWhisper(btn); return; }
        // Preference says Web Speech, but this browser has none (Firefox, and
        // every browser outside a secure context). Whisper is better than no
        // mic at all.
        if (!SR) {
            if (window.__pbWhisperAvailable && canRecord) { initWhisper(btn); return; }
            btn.style.display = 'none';
            return;
        }
        var recognition = new SR();
        recognition.lang = window.__pbMicLang || 'en-US';
        recognition.continuous = false;
        recognition.interimResults = true;
        var listening = false;
        var baseText = '';
        recognition.onresult = function(e) {
            var t = '';
            for (var i = e.resultIndex; i < e.results.length; i++) t += e.results[i][0].transcript;
            var ta = getTextarea();
            if (ta) setVueValue(ta, baseText + t);
        };
        function stopListening() {
            listening = false;
            var b = getMicBtn();
            if (b) {
                b.classList.remove('mic-active');
                var ic = getIcon(b);
                if (ic) ic.textContent = 'mic';
            }
        }
        recognition.onend = stopListening;
        recognition.onerror = stopListening;
        btn.addEventListener('click', function(e) {
            e.stopPropagation();
            if (listening) { recognition.stop(); return; }
            var ta = getTextarea();
            baseText = ta ? ta.value : '';
            if (baseText && !baseText.endsWith(' ')) baseText += ' ';
            try {
                recognition.start();
                listening = true;
                btn.classList.add('mic-active');
                var ic = getIcon(btn);
                if (ic) ic.textContent = 'mic_none';
            } catch(ex) { stopListening(); }
        });
    }
    waitForBtn();
})();
</script>""")

    # ── Doc-link bridge ───────────────────────────────────────────────────────
    _doc_handler = ui.element("div").style("display:none;")

    def _known_result(doc_id: int) -> DocumentResult | None:
        """This conversation's search hit for ``doc_id`` — it carries the matched passages."""
        return next((r for r in _rs["last_results"] if r.document.id == doc_id), None)

    async def open_doc_by_id(doc_id: int) -> None:
        try:
            doc = await _scoped_pl().get_document(doc_id)
        except Exception:
            ui.notify(_("Document #{id} not found or no access.").format(id=doc_id), type="warning")
            return
        # A #id link in an answer opens the document with the passages the
        # search matched, so the dialog can mark them — a bare result has none.
        known = _known_result(doc_id)
        result = DocumentResult(
            document=doc,
            matched_chunks=known.matched_chunks if known else [],
            matched_pages=known.matched_pages if known else [],
            text_query=known.text_query if known else "",
        )
        try:
            await open_document(result)
        except Exception as exc:
            # Don't fail silently — a malformed sidecar must not swallow the click
            ui.notify(_("Document #{id} cannot be displayed: {err}").format(id=doc_id, err=exc), type="negative")

    async def _handle_doc_open(e) -> None:
        try:
            args = e.args
            if isinstance(args, (list, tuple)):
                args = args[0] if args else None
            await open_doc_by_id(int(args))
        except (TypeError, ValueError):
            pass

    _doc_handler.on("docOpen", _handle_doc_open)
    _doc_listener_id = list(_doc_handler._event_listeners.keys())[0]

    # ── Citations → "Source" tab ──────────────────────────────────────────────
    def _render_preview() -> None:
        for host in _drawer["preview_hosts"]:
            host.clear()
            with host:
                _preview_body()

    def _preview_body() -> None:
        st = _rs.get("preview")
        if not st:
            with ui.column().classes("w-full h-full items-center justify-center gap-2 p-6"):
                ui.icon("format_quote", size="xl").classes("text-gray-600")
                ui.label(
                    _("Click a reference number in an answer to see its source here.")
                ).classes("text-gray-500 text-sm text-center")
            return
        if st.get("loading"):
            with ui.column().classes("w-full h-full items-center justify-center"):
                ui.spinner(size="lg").classes("text-gray-400")
            return
        if st.get("personal"):
            _personal_body(st["personal"])
            return
        t = st["target"]
        total = max(t.page_count, 1)
        ratios = t.ratios if len(t.ratios) >= total else [1 / 1.414] * total
        # Every page of the document, one under the other; each reserves its
        # space from the PDF's page size so a lazy image never moves the view.
        with ui.column().classes("pb-src w-full h-full gap-0 no-wrap").style("min-width:0;"):
            with ui.row().classes("pb-src-head w-full items-center no-wrap gap-1"):
                ui.label(f"#{t.doc_id} · {t.title}").classes(
                    "pb-src-title text-sm text-gray-200 font-semibold"
                ).tooltip(t.title)
                ui.button(color=None, icon="chevron_left").props(
                    "flat dense round size=sm"
                ).on("click", js_handler="() => window.__pbSrcStep(-1)")
                pageno = ui.label(
                    _("Page {n} of {total}").format(n=t.page, total=total)
                ).classes("pb-src-pageno text-xs text-gray-400").style("white-space:nowrap;")
                pageno._props["data-fmt"] = _("Page {n} of {total}").replace(
                    "{total}", str(total)
                )
                ui.button(color=None, icon="chevron_right").props(
                    "flat dense round size=sm"
                ).on("click", js_handler="() => window.__pbSrcStep(1)")
                ui.button(
                    color=None, icon="open_in_full", on_click=lambda: open_doc_by_id(t.doc_id)
                ).props("flat dense round size=sm").tooltip(_("Open document"))
            with ui.element("div").classes("pb-src-scroll"):
                for n in range(1, total + 1):
                    if n == t.page and t.passage:
                        ui.label(t.passage).classes("pb-src-quote")
                        if not t.boxes:
                            ui.label(
                                _("The passage could not be located on the page image.")
                            ).classes("text-xs text-gray-500 px-3")
                    with ui.element("div").classes("pb-src-page").style(
                        f"aspect-ratio:{ratios[n - 1]:.4f};"
                    ) as frame:
                        frame._props["data-page"] = str(n)
                        img = ui.element("img").classes("pb-src-img")
                        # A small render, and only near the screen: the
                        # page viewer's observer sets `src` from `data-pb-src`.
                        url = doc_image_service.image_url(t.doc_id, n, small=True)
                        img._props["data-pb-src"] = url
                        if abs(n - t.page) <= 1:
                            img._props["src"] = url
                        img._props["alt"] = ""
                        if n == t.page:
                            marks = [(b, "pb-src-hl is-other") for b in t.other_boxes]
                            marks += [(b, "pb-src-hl") for b in t.boxes]
                            for box, cls in marks:
                                x, y, w, h = box
                                if box in t.pictures:
                                    cls += " is-pic"
                                ui.element("div").classes(cls).style(
                                    f"left:{x * 100:.2f}%; top:{y * 100:.2f}%;"
                                    f"width:{w * 100:.2f}%; height:{h * 100:.2f}%;"
                                )

    async def _open_citation(
        doc_id: int, page: int, claim: str, other_claims: list[str] = ()
    ) -> None:
        _rs["preview"] = {"loading": True}
        _render_preview()
        _show_drawer_tab("preview")
        if _src_overlay is not None:
            _src_overlay.classes(add="open")
        if not _s["docs_visible"]:
            _set_docs_visible(True)
        known = _known_result(doc_id)
        hints = [
            chunk for chunk, p in zip(known.matched_chunks, known.matched_pages or [])
            if not page or p in (0, page)
        ] if known else []
        try:
            target = await citations.locate(
                doc_id, page or None, claim, get_session_token(), hints, other_claims
            )
        except Exception as exc:
            _log.warning("citation #%s p%s failed: %s", doc_id, page, exc)
            target = None
        if target is None:
            _rs["preview"] = None
            _render_preview()
            ui.notify(
                _("Document #{id} not found or no access.").format(id=doc_id), type="warning"
            )
            return
        _rs["preview"] = {"target": target}
        _render_preview()
        ui.run_javascript(
            f"window.__pbScrollToHighlight && window.__pbScrollToHighlight({target.page})"
        )

    async def _open_fact(doc_id: int, page: int, fact: str) -> None:
        """A verified fact's check mark: the page it was found on, the fact marked."""
        _rs["preview"] = {"loading": True}
        _render_preview()
        _show_drawer_tab("preview")
        if _src_overlay is not None:
            _src_overlay.classes(add="open")
        if not _s["docs_visible"]:
            _set_docs_visible(True)
        try:
            target = await citations.locate_fact(doc_id, page, fact, get_session_token())
        except Exception as exc:
            _log.warning("fact #%s p%s failed: %s", doc_id, page, exc)
            target = None
        if target is None:
            _rs["preview"] = None
            _render_preview()
            ui.notify(_("Document #{id} not found or no access.").format(id=doc_id), type="warning")
            return
        _rs["preview"] = {"target": target}
        _render_preview()
        ui.run_javascript(
            f"window.__pbScrollToHighlight && window.__pbScrollToHighlight({target.page})"
        )

    def _personal_body(p: dict) -> None:
        """An email or calendar entry in the Source tab: its headings, then its
        text with the cited passage marked — plain text, never its HTML."""
        with ui.column().classes("pb-src w-full h-full gap-0 no-wrap").style("min-width:0;"):
            with ui.row().classes("pb-src-head w-full items-center no-wrap gap-1"):
                ui.icon(p["icon"], size="xs").classes("text-gray-400")
                ui.label(p["title"]).classes("pb-src-title text-sm text-gray-200 font-semibold").tooltip(p["title"])
            with ui.element("div").classes("pb-src-scroll"):
                if p.get("missing"):
                    ui.label(p["missing"]).classes("text-sm text-gray-400 p-4")
                    return
                rows = "".join(
                    f'<div class="pb-pers-row"><span class="k">{_html.escape(k)}</span>'
                    f'<span class="v">{_html.escape(v)}</span></div>'
                    for k, v in p["rows"] if v)
                if p.get("attachments"):
                    rows += (f'<div class="pb-pers-row"><span class="k">{_html.escape(_("Attachments"))}</span>'
                             f'<span class="v">{_html.escape(", ".join(p["attachments"]))}</span></div>')
                ui.html(f'<div class="pb-pers-head">{rows}</div>'
                        f'<div class="pb-pers-body">{p["html"]}</div>').classes("pb-pers w-full")
                if not p.get("marked"):
                    ui.label(_("The passage could not be located in the text.")).classes(
                        "text-xs text-gray-500 px-3 pb-3")

    async def _open_personal(ref: str, claim: str = "", others: list[str] = (), fact: str = "") -> None:
        """A cited email or calendar entry, fetched live with the user's own
        credentials (`services/personal_refs`); the passage marked in code."""
        _rs["preview"] = {"loading": True}
        _render_preview()
        _show_drawer_tab("preview")
        if _src_overlay is not None:
            _src_overlay.classes(add="open")
        if not _s["docs_visible"]:
            _set_docs_visible(True)
        rec = _personal_records().get(ref) or personal_refs.recalled(_username, ref) or {}
        is_mail = personal_refs.kind_of(ref) == "mail"
        title = rec.get("subject") or (_("Email") if is_mail else _("Calendar entry"))
        view: dict | None = None
        missing = ""
        try:
            creds = load_credentials(_username, get_session_token() or "")
            if is_mail:
                cfg = creds.get("imap") or {}
                if not (cfg.get("host") and cfg.get("username") and cfg.get("password")):
                    missing = _("No email account is set up in the settings.")
                else:
                    from services.imap_service import fetch_email

                    view = await fetch_email(cfg["host"], int(cfg.get("port", 993)), cfg["username"],
                                             cfg["password"], bool(cfg.get("use_ssl", True)),
                                             rec.get("folder", ""), rec.get("message_id", ""))
                    missing = "" if view else _("This email is no longer in the mailbox.")
            else:
                cfg = creds.get("calendar") or {}
                if not cfg:
                    missing = _("No calendar is set up in the settings.")
                else:
                    from services.caldav_service import fetch_event

                    view = await fetch_event(cfg, rec.get("uid", ""), rec.get("start_raw", ""))
                    missing = "" if view else _("This calendar entry no longer exists.")
        except Exception as exc:  # noqa: BLE001 — the server may be away
            _log.warning("source %s could not be fetched: %s", ref, exc)
            missing = _("The source could not be loaded: {e}").format(e=type(exc).__name__)
        if view is None:
            _rs["preview"] = {"personal": {"icon": "mail" if is_mail else "event", "title": title,
                                           "missing": missing}}
            _render_preview()
            return
        if is_mail:
            title = view.get("subject") or title
            text = f"{view.get('subject', '')}\n\n{view.get('body', '')}"
            rows = [(_("From"), view.get("from", "")), (_("To"), view.get("to", "")),
                    (_("Cc"), view.get("cc", "")), (_("Date"), view.get("date", "")),
                    (_("Folder"), view.get("folder", ""))]
        else:
            title = view.get("summary") or title
            start, end = view.get("dtstart", ""), view.get("dtend", "")
            text = f"{view.get('summary', '')}\n\n{view.get('description', '')}"
            rows = [(_("When"), f"{start} – {end}" if end and end != start else start),
                    (_("Location"), view.get("location", "")), (_("Organizer"), view.get("organizer", "")),
                    (_("Status"), view.get("status", ""))]
        if fact:
            marks = personal_refs.fact_spans(text, fact)
            other = []
        else:
            marks = personal_refs.passage_spans(text, claim) if claim else []
            other = [sp for c in others for sp in personal_refs.passage_spans(text, c)]
        _rs["preview"] = {"personal": {
            "icon": "mail" if is_mail else "event", "title": title, "rows": rows,
            "attachments": view.get("attachments") or [],
            "html": personal_refs.marked_html(text, marks, other), "marked": bool(marks),
        }}
        _render_preview()
        ui.run_javascript("window.__pbScrollToMark && window.__pbScrollToMark()")

    _render_preview()  # the empty state, until a reference is clicked

    _cite_handler = ui.element("div").style("display:none;")

    async def _handle_cite_open(e) -> None:
        try:
            args = e.args
            if isinstance(args, (list, tuple)):
                args = args[0] if args else None
            data = json.loads(args) if isinstance(args, str) else (args or {})
            pm = re.match(r"((?:mail|cal)-[a-z2-7]{6})", str(data.get("c", "")))
            if pm:  # an email or calendar entry (services/personal_refs)
                await _open_personal(
                    pm.group(1), str(data.get("claim", ""))[:500],
                    [str(c)[:500] for c in (data.get("others") or [])[:8]],
                    fact=str(data.get("fact") or "")[:120])
                return
            doc_s, _sep, page_s = str(data.get("c", "")).partition("-")
            if data.get("fact"):
                await _open_fact(int(doc_s), int(page_s or 0), str(data["fact"])[:120])
                return
            others = [str(c)[:500] for c in (data.get("others") or [])[:8]]
            await _open_citation(
                int(doc_s), int(page_s or 0), str(data.get("claim", ""))[:500], others
            )
        except (TypeError, ValueError, json.JSONDecodeError):
            pass

    _cite_handler.on("citeOpen", _handle_cite_open)
    _cite_listener_id = list(_cite_handler._event_listeners.keys())[0]

    _vault_handler = ui.element("div").style("display:none;")

    async def _handle_vault_open(e) -> None:
        try:
            args = e.args
            if isinstance(args, (list, tuple)):
                args = args[0] if args else None
            await open_vault_note(str(args))
        except Exception:
            ui.notify(_("Note could not be opened."), type="warning")

    _vault_handler.on("vaultOpen", _handle_vault_open)
    _vault_listener_id = list(_vault_handler._event_listeners.keys())[0]

    ui.add_head_html(_IMGBOX_JS.replace("__LABELS__", json.dumps({
        "in": _("Zoom in"), "out": _("Zoom out"), "fit": _("Fit"), "close": _("Close"),
        "dl": _("Download picture"),
        "page": _("Show the page"), "loading": _("Loading description…"),
    })))
    ui.add_head_html(f"""<script>
// Delegated handler for data-vault-id / data-doc-id links (survives innerHTML injection)
document.addEventListener('click', function(e) {{
    var v = e.target.closest('[data-vault-id]');
    if (v) {{
        e.preventDefault();
        console.log('[PaperSage] vault link click, id=', v.getAttribute('data-vault-id'));
        window.__openVaultNote(v.getAttribute('data-vault-id'));
        return;
    }}
    var fct = e.target.closest('[data-fact]');
    if (fct) {{ e.preventDefault(); e.stopPropagation(); window.__openFact(fct); return; }}
    var c = e.target.closest('[data-cite]');
    if (c) {{ e.preventDefault(); window.__openCite(c); return; }}
    var d = e.target.closest('[data-doc-id]');
    if (d) {{ e.preventDefault(); window.__openDocById(d.getAttribute('data-doc-id')); return; }}
    var more = e.target.closest('.chat-img-cap .pb-cap-more');
    if (more) {{ e.preventDefault(); window.__pbCapToggle(more.closest('.chat-img-cap')); return; }}
    var img = e.target.closest('.chat-md img[src^="/api/doc-image/"]');
    if (img) {{ e.preventDefault(); window.__pbImgBox(img); return; }}
    // A web source in an answer opens beside the chat, never in its place.
    var ext = e.target.closest('.chat-md a[href^="http"]');
    if (ext) {{ e.preventDefault(); window.open(ext.getAttribute('href'), '_blank', 'noopener'); return; }}
}});
window.__openDocById = function(docId) {{
    if (!window.socket || !window.did_handshake) {{
        setTimeout(function() {{ window.__openDocById(docId); }}, 100);
        return;
    }}
    window.socket.emit('event', {{
        id: {_doc_handler.id},
        client_id: window.clientId,
        listener_id: {json.dumps(_doc_listener_id)},
        args: [String(docId)]
    }});
}};
// The claim of a citation is the sentence its marker stands behind — read from
// the rendered bubble, so the server needs no copy of the message text.
window.__citeClaim = function(el) {{
    var md = el.closest('.chat-md');
    var sup = el;
    if (!el.classList.contains('pb-cite')) {{
        sup = md && md.querySelector('sup.pb-cite[data-n="' + el.getAttribute('data-n') + '"]');
        if (!sup) return '';
    }}
    var block = sup.closest('tr') || sup.closest('p,li,blockquote,h1,h2,h3,h4,h5,dd') || md;
    if (!block) return '';
    var walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT);
    var parts = [], n;
    while ((n = walker.nextNode())) {{
        if (n.parentElement && n.parentElement.closest('.pb-cite')) continue;
        if (sup.compareDocumentPosition(n) & Node.DOCUMENT_POSITION_FOLLOWING) break;
        parts.push(n.nodeValue);
    }}
    var text = parts.join(' ').replace(/\\s+/g, ' ').trim();
    var sents = text.split(/(?<=[.!?])\\s+/).filter(Boolean);
    var claim = sents.pop() || '';
    if (claim.length < 30 && sents.length) claim = sents.pop() + ' ' + claim;
    return claim.slice(-400);
}};
// The findings page beside the dock: open a source of the finding here.
window.__pbOpenCiteData = function(c, claim) {{
    if (!window.socket || !window.did_handshake) {{
        setTimeout(function() {{ window.__pbOpenCiteData(c, claim); }}, 100);
        return;
    }}
    window.socket.emit('event', {{
        id: {_cite_handler.id}, client_id: window.clientId, listener_id: {json.dumps(_cite_listener_id)},
        args: [JSON.stringify({{c: c, claim: claim || '', others: []}})]
    }});
}};
window.addEventListener('message', function(e) {{
    if (e.origin !== window.location.origin || !e.data || e.data.type !== 'pb-open-cite') return;
    window.__pbOpenCiteData(String(e.data.c || ''), String(e.data.claim || ''));
}});
// A verified fact's check mark: its page, the fact marked (services/fact_check).
window.__openFact = function(el) {{
    if (!window.socket || !window.did_handshake) {{
        setTimeout(function() {{ window.__openFact(el); }}, 100);
        return;
    }}
    document.querySelectorAll('.pb-cite.is-active,.pb-cite-item.is-active,.pb-fact.is-active').forEach(function(x) {{
        x.classList.remove('is-active');
    }});
    el.classList.add('is-active');
    // A touch screen shows no title tooltip: the tap says it for a moment.
    if (window.matchMedia('(hover: none)').matches) {{
        document.querySelectorAll('.pb-fact-tip').forEach(function(t) {{ t.remove(); }});
        var r = el.getBoundingClientRect(), tip = document.createElement('div');
        tip.className = 'pb-fact-tip';
        tip.textContent = el.getAttribute('title') || '';
        document.body.appendChild(tip);
        var left = Math.max(8, Math.min(window.innerWidth - tip.offsetWidth - 8, r.left + r.width / 2 - tip.offsetWidth / 2));
        tip.style.left = left + 'px';
        tip.style.top = Math.max(8, r.top - tip.offsetHeight - 6) + 'px';
        setTimeout(function() {{ tip.classList.add('is-gone'); }}, 1600);
        setTimeout(function() {{ tip.remove(); }}, 2000);
    }}
    window.socket.emit('event', {{
        id: {_cite_handler.id}, client_id: window.clientId, listener_id: {json.dumps(_cite_listener_id)},
        args: [JSON.stringify({{c: el.getAttribute('data-fact'), fact: el.getAttribute('data-fact-q') || ''}})]
    }});
}};
window.__openCite = function(el) {{
    if (!window.socket || !window.did_handshake) {{
        setTimeout(function() {{ window.__openCite(el); }}, 100);
        return;
    }}
    document.querySelectorAll('.pb-cite.is-active,.pb-cite-item.is-active').forEach(function(x) {{
        x.classList.remove('is-active');
    }});
    var md = el.closest('.chat-md');
    // A picture's place: its description is the claim, so the picture is
    // what gets marked on the page (citations.best_pictures).
    var cap = el.classList.contains('pb-cap-src') && el.closest('.chat-img-cap');
    var claim = cap ? (cap.getAttribute('data-full') || (cap.querySelector('.pb-cap-t') || {{}}).textContent || '')
                    : window.__citeClaim(el);
    var cite = el.getAttribute('data-cite');
    // The tapped number, and the source box's chip of its page.
    if (md) md.querySelectorAll('sup.pb-cite[data-n="' + el.getAttribute('data-n') + '"],'
                                + '.pb-cite-item[data-cite="' + cite + '"]').forEach(function(x) {{
        x.classList.add('is-active');
    }});
    window.socket.emit('event', {{
        id: {_cite_handler.id},
        client_id: window.clientId,
        listener_id: {json.dumps(_cite_listener_id)},
        args: [JSON.stringify({{
            c: cite,
            claim: claim,
            // Other sentences citing the same page: their passages are marked
            // too, fainter (`is-other`), so the page shows everything taken from it.
            others: md ? Array.prototype.map.call(
                md.querySelectorAll('sup.pb-cite[data-cite="' + cite + '"]'),
                window.__citeClaim).filter(function(x) {{ return x && x !== claim; }}) : []
        }})]
    }});
}};
// The Source tab: bring the cited passage into view, track and step pages.
// The Source pane on screen. There is one per host (desktop panel, phone
// drawer, dock overlay) and the hidden ones still have an offsetParent: the
// phone drawer waits off-screen, the desktop panel has no width. Picking the
// first one scrolled a pane nobody saw, and the passage never came into view.
window.__pbSrcHost = function() {{
    var best = null, area = 0, vw = window.innerWidth, vh = window.innerHeight;
    document.querySelectorAll('.pb-src-scroll').forEach(function(x) {{
        var r = x.getBoundingClientRect();
        var w = Math.min(r.right, vw) - Math.max(r.left, 0);
        var h = Math.min(r.bottom, vh) - Math.max(r.top, 0);
        if (w > 0 && h > 0 && w * h > area) {{ area = w * h; best = x; }}
    }});
    return best;
}};
window.__pbScrollToMark = function(tries) {{
    tries = tries || 0;
    var host = window.__pbSrcHost();
    var m = host && (host.querySelector('mark.pb-mark:not(.is-other)') || host.querySelector('mark.pb-mark'));
    if (!m) {{
        if (tries < 40) setTimeout(function() {{ window.__pbScrollToMark(tries + 1); }}, 100);
        return;
    }}
    var off = m.getBoundingClientRect().top - host.getBoundingClientRect().top;
    host.scrollTop = Math.max(0, host.scrollTop + off - host.clientHeight / 3);
}};
window.__pbScrollToHighlight = function(page, tries) {{
    tries = tries || 0;
    var host = window.__pbSrcHost();
    var frame = host && host.querySelector('.pb-src-page[data-page="' + page + '"]');
    if (!frame || !frame.offsetHeight) {{
        if (tries < 60) setTimeout(function() {{ window.__pbScrollToHighlight(page, tries + 1); }}, 100);
        return;
    }}
    var hl = frame.querySelector('.pb-src-hl:not(.is-other)') || frame.querySelector('.pb-src-hl');
    var quote = host.querySelector('.pb-src-quote');
    var top = host.getBoundingClientRect().top;
    if (hl) {{
        var off = hl.getBoundingClientRect().top - top;
        host.scrollTop = Math.max(0, host.scrollTop + off - host.clientHeight / 3);
    }} else {{
        host.scrollTop += (quote || frame).getBoundingClientRect().top - top - 8;
    }}
    window.__pbSrcTrack(host);
}};
window.__pbSrcCurrent = function(host) {{
    var line = host.getBoundingClientRect().top + host.clientHeight / 3, cur = 1;
    host.querySelectorAll('.pb-src-page').forEach(function(p) {{
        if (p.getBoundingClientRect().top <= line) cur = +p.getAttribute('data-page');
    }});
    return cur;
}};
window.__pbSrcTrack = function(host) {{
    var label = host.closest('.pb-src').querySelector('.pb-src-pageno');
    var fmt = label && label.getAttribute('data-fmt');
    if (fmt) label.textContent = fmt.replace('{{n}}', window.__pbSrcCurrent(host));
}};
window.__pbSrcStep = function(step) {{
    var host = window.__pbSrcHost();
    if (!host) return;
    var frame = host.querySelector(
        '.pb-src-page[data-page="' + (window.__pbSrcCurrent(host) + step) + '"]');
    if (frame) host.scrollTo({{
        top: host.scrollTop + frame.getBoundingClientRect().top - host.getBoundingClientRect().top,
        behavior: 'smooth'}});
}};
document.addEventListener('scroll', function(e) {{
    var t = e.target;
    if (t && t.classList && t.classList.contains('pb-src-scroll')) window.__pbSrcTrack(t);
}}, true);
// Source boxes rendered before their documents' titles were known.
window.__pbDocTitles = window.__pbDocTitles || {{}};
window.__pbFillCiteTitles = function(map) {{
    Object.assign(window.__pbDocTitles, map || {{}});
    document.querySelectorAll('.pb-cite-title').forEach(function(el) {{
        var t = window.__pbDocTitles[el.getAttribute('data-doc')];
        if (!el.textContent && t) el.textContent = t;
    }});
}};
window.__openVaultNote = function(noteId) {{
    console.log('[PaperlessBrain] __openVaultNote called, noteId=', noteId, 'socket=', !!window.socket, 'handshake=', window.did_handshake);
    if (!window.socket || !window.did_handshake) {{
        console.log('[PaperlessBrain] socket not ready, retrying...');
        setTimeout(function() {{ window.__openVaultNote(noteId); }}, 100);
        return;
    }}
    console.log('[PaperlessBrain] emitting socket event, element_id={_vault_handler.id}, listener_id={_vault_listener_id}');
    window.socket.emit('event', {{
        id: {_vault_handler.id},
        client_id: window.clientId,
        listener_id: {json.dumps(_vault_listener_id)},
        args: [JSON.stringify(noteId)]
    }});
    console.log('[PaperlessBrain] socket event emitted');
}};
</script>""")

    # ── Mobile layout fix ─────────────────────────────────────────────────────
    ui.add_head_html("""<script>
(function fixMobileChat() {
    function applyLayout() {
        var header = document.querySelector('.q-header');
        var headerBottom = header ? header.getBoundingClientRect().bottom : 52;
        var col = document.querySelector('.chat-main-col');
        if (col) col.style.setProperty('top', headerBottom + 'px', 'important');
        ['.chat-docs-mobile', '.chat-docs-scrim', '.chat-history-drawer', '.chat-history-scrim'].forEach(function(sel) {
            var el = document.querySelector(sel);
            if (el) el.style.setProperty('top', headerBottom + 'px', 'important');
        });
        var vv = window.visualViewport;
        if (vv && col) {
            var kbHeight = Math.max(0, window.innerHeight - (vv.offsetTop + vv.height));
            col.style.setProperty('bottom', kbHeight + 'px', 'important');
        }
    }
    setTimeout(applyLayout, 300);
    window.addEventListener('resize', applyLayout);
    if (window.visualViewport) {
        window.visualViewport.addEventListener('resize', applyLayout);
        window.visualViewport.addEventListener('scroll', applyLayout);
    }
})();
</script>""")

    # ── Sync-block watcher ────────────────────────────────────────────────────
    def _update_sync_block() -> None:
        syncing = sync_state.is_running[0] and _chat_uses_local_lane()
        sync_banner.set_visibility(syncing)
        # An empty model registry blocks permanently, not until sync finishes —
        # but it disables the same two controls, so it rides the same watcher.
        blocked = syncing or not _reg_backends
        if not _s["running"]:
            input_field.set_enabled(not blocked)
            send_btn.set_enabled(not blocked)

    _update_sync_block()  # apply before the first tick, not 2 s later
    ui.timer(2.0, _update_sync_block)

    # ── Callbacks (defined after layout so layout elements are in scope) ───────

    def _pinned_ids() -> set[int]:
        return {d["id"] for d in _s["pinned_docs"]}

    def _set_finding_ctx(fid: str | None) -> None:
        """The finding this conversation is about ("Chat about this"), or None.
        Kept in user storage next to `chat_conv_id`, so a reload keeps it."""
        f = None
        if fid and proactive_enabled():
            from proactive import findings as _findings

            f = _findings.get(_username, fid)  # the user's own ledger only
        _s["finding_ctx"] = (
            {"id": f.finding_id, "title": f.title, "text": f.body}
            if f else None
        )
        if f:
            _cstore["chat_finding"] = f.finding_id
        else:
            _cstore.pop("chat_finding", None)
        _render_ctx_bar()

    def _render_ctx_bar() -> None:
        """One bar above the input: the finding or the dossier this
        conversation is about (a finding wins — it is the narrower context)."""
        finding_bar.clear()
        fc, dc, oc = _s.get("finding_ctx"), _s.get("dossier_ctx"), _s.get("overview_ctx")
        finding_row.set_visibility(bool(fc or dc or oc))
        if fc and _embed:
            # In the dock the finding is right above: no way "back", just what
            # this conversation is about.
            with finding_bar:
                ui.icon("lightbulb", size="xs").classes("text-gray-400 flex-shrink-0")
                ui.label(_("About: {name}").format(name=fc["title"])).classes(
                    "text-xs text-gray-400 truncate flex-1 min-w-0")
        elif fc:
            with finding_bar:
                ui.button(
                    _("Back to finding"), icon="arrow_back",
                    on_click=lambda i=fc["id"]: _go(f"/findings/{i}"),
                ).props("flat dense no-caps").classes("pb-accent-text text-xs flex-shrink-0")
                ui.label(fc["title"]).classes("text-xs text-gray-400 truncate flex-1 min-w-0")
                ui.button(icon="close", on_click=lambda: _set_finding_ctx(None)).props(
                    "flat dense dark"
                ).classes("text-gray-400 flex-shrink-0").tooltip(_("Remove finding from the chat"))
        elif dc:
            with finding_bar:
                ui.icon("folder_open", size="xs").classes("text-gray-400 flex-shrink-0")
                ui.label(_("About: {name}").format(name=dc["title"])).classes(
                    "text-xs text-gray-400 truncate flex-1 min-w-0")
                if not _embed:
                    ui.button(icon="close", on_click=lambda: _set_dossier_ctx(None)).props(
                        "flat dense dark"
                    ).classes("text-gray-400 flex-shrink-0").tooltip(_("Remove dossier from the chat"))
        elif oc:
            with finding_bar:
                ui.icon("lightbulb", size="xs").classes("text-gray-400 flex-shrink-0")
                ui.label(_("About: the findings overview")).classes(
                    "text-xs text-gray-400 truncate flex-1 min-w-0")
                if not _embed:
                    ui.button(icon="close", on_click=lambda: _set_overview_ctx(False)).props(
                        "flat dense dark"
                    ).classes("text-gray-400 flex-shrink-0").tooltip(_("Remove the overview from the chat"))

    def _go(path: str) -> None:
        """Navigate — out of the dock, the whole window goes."""
        if _embed:
            ui.run_javascript(f"window.top.location.href={json.dumps(path)}")
        else:
            ui.navigate.to(path)

    def _set_dossier_ctx(pbrain_id: str | None) -> None:
        d = None
        if pbrain_id and _dossiers_on:
            from proactive import dossiers as _dossiers

            d = _dossiers.by_id(_username, pbrain_id)
        _s["dossier_ctx"] = (
            {"id": d.pbrain_id, "topic": d.topic, "title": d.display, "text": _dossiers.context_text(d)}
            if d else None
        )
        _render_ctx_bar()

    def _set_overview_ctx(on: bool) -> None:
        _s["overview_ctx"] = bool(on and proactive_enabled())
        _render_ctx_bar()

    def _conv_context() -> str | None:
        # A finding is the narrower context: a conversation about one finding
        # of a dossier is not the dossier's conversation the dock reopens.
        if _s.get("finding_ctx"):
            return f"finding:{_s['finding_ctx']['id']}"
        if _s.get("dossier_ctx"):
            return f"dossier:{_s['dossier_ctx']['id']}"
        if _s.get("overview_ctx"):
            return OVERVIEW_CTX
        return None

    # ── Save to dossier (app_ui/dossier_save.py) ──────────────────────────────
    async def _read_selection(bubble_el) -> str:
        """The text selected in this answer when its "…" (or the dock's save)
        button was pressed — the menu click itself collapses the selection."""
        try:
            picked = await ui.run_javascript(
                "(function(){var s=window.__pbSelSnap;window.__pbSelSnap=null;"
                "return (s&&s.id===" + json.dumps(bubble_el.html_id) + ")?s.text:'';})()",
                timeout=2.0)
        except Exception:
            picked = ""
        return (picked or "").strip()

    async def _open_dossier_dialog(idx: int, picked: str = "", *, start_mode: str = "answer") -> None:
        msgs = _s["messages"]
        if not (0 <= idx < len(msgs)) or msgs[idx].get("role") != "assistant":
            ui.notify(_("This answer is no longer in the conversation."), type="warning")
            return
        from app_ui.dossier_save import open_save_dialog
        from services.dossier_merge import merge_provenance

        prov = _s["turn_meta"].get(idx) or {}
        conv = msgs[: idx + 1]
        conv_prov = merge_provenance([_s["turn_meta"].get(i) or {} for i in range(idx + 1)
                                      if msgs[i].get("role") == "assistant"])
        await open_save_dialog(
            user=_username, token=get_session_token() or "",
            answer=msgs[idx]["content"], selection=picked,
            provenance=prov, conv_id=_s.get("conv_id") or "", msg_index=idx,
            preselect=(_s.get("dossier_ctx") or {}).get("topic") or "",
            models=_reg_models, default_model=_s.get("chat_model_name", ""),
            on_saved=_on_insight_saved, conversation=conv, conv_provenance=conv_prov,
            start_mode=start_mode,
        )

    def _save_action(idx: int, bubble_el):
        """The dock's own "Save to dossier" button."""
        async def _click() -> None:
            await _open_dossier_dialog(idx, await _read_selection(bubble_el))

        return _click

    def _conv_title() -> str:
        conv = _chat_hist.get_conversation(_s["conv_id"], _username) if _s.get("conv_id") and _username else None
        return ((conv or {}).get("title") or "").strip()

    def _answer_to_paperless(content: str, picked: str) -> None:
        from services.dossier_merge import plain_refs
        from services.web_citations import plain_web_refs

        text = plain_refs(plain_web_refs((picked or content or "").strip()))
        if not text:
            ui.notify(_("Nothing to save yet."), type="info")
            return
        title = _conv_title() or " ".join(text.split())[:80]
        slug = re.sub(r"[^A-Za-z0-9]+", "_", title).strip("_")[:30] or "Chat"
        _open_pdf_dialog(title, text + "\n", slug)

    def _save_answer_action(idx: int, bubble_el, content: str):
        """The answer's "Save…": the selected text if there is one, else the
        answer — to memory, a dossier or Paperless (app_ui/save_chooser.py)."""
        async def _click() -> None:
            from app_ui import save_chooser

            picked = await _read_selection(bubble_el)
            where = await save_chooser.choose(
                "selection" if picked else "answer",
                dossiers_on=_dossiers_on and idx >= 0, memory_on=bool(_username))
            if where == save_chooser.MEMORY:
                from app_ui.memory_save import open_memory_dialog

                await open_memory_dialog(user=_username, answer=content, selection=picked)
            elif where == save_chooser.DOSSIER:
                await _open_dossier_dialog(idx, picked)
            elif where == save_chooser.PAPERLESS:
                _answer_to_paperless(content, picked)

        return _click

    async def _save_conversation() -> None:
        """The conversation's "Save…": the whole chat, to a dossier or Paperless."""
        from app_ui import save_chooser

        msgs = _s["messages"]
        last = max((i for i, m in enumerate(msgs) if m.get("role") == "assistant"
                    and isinstance(m.get("content"), str) and m["content"].strip()), default=-1)
        if last < 0:
            ui.notify(_("Nothing to save yet."), type="info")
            return
        where = await save_chooser.choose("conversation", dossiers_on=_dossiers_on, memory_on=False)
        if where == save_chooser.DOSSIER:
            await _open_dossier_dialog(last, start_mode="conversation")
        elif where == save_chooser.PAPERLESS:
            _save_chat_to_paperless()

    def _prompt_parts(system: str, te, exp, llm_messages: list[dict], tools: list[dict]) -> list[dict]:
        """What the model is given this turn, in parts, for the tool history:
        the system prompt, the expert's additions to it, this question's
        context, the earlier messages and the tool definitions."""
        from config.chat_prompts import CUSTOM_INSTRUCTIONS_HEADER, MAX_CUSTOM_INSTRUCTIONS_CHARS

        titles = {"scope": _("Expert scope"), "briefing": _("Expert briefing"), "map": _("Archive map"),
                  "skills": _("Skills")}
        icons = {"scope": "filter_alt", "briefing": "school", "map": "map", "skills": "construction"}
        kinds = list(getattr(te, "kinds", []) or [])
        extra: list[tuple[str, str, str]] = []  # (title, icon, text), in prompt order
        for k, b in enumerate(te.blocks or []):
            if b and b.strip():
                kind = kinds[k] if k < len(kinds) else ""
                extra.append((titles.get(kind, _("Expert block")), icons.get(kind, "school"), b))
        if (te.personality or "").strip():
            extra.append((_("Personality"), "person",
                          f"{CUSTOM_INSTRUCTIONS_HEADER}\n\n"
                          f"{te.personality.strip()[:MAX_CUSTOM_INSTRUCTIONS_CHARS]}"))
        base = system
        for _t, _i, piece in extra:
            base = base.replace("\n\n" + piece, "", 1)
        out = [{"title": _("System prompt"), "text": base, "icon": "article",
                "note": _("The blocks below are part of it, shown on their own: they depend on you and "
                          "the expert{name}.").format(name=f" ({exp.name})" if exp.name else "") if extra else ""}]
        for title, icon, text in extra:
            out.append({"title": title, "text": text, "icon": icon})
        last, own = llm_messages[-1], (_s["messages"][-1] if _s["messages"] else {})
        lc, oc = str(last.get("content") or ""), str(own.get("content") or "")
        if lc != oc and lc.endswith(oc):
            out.append({"title": _("Context of this question"), "text": lc[: len(lc) - len(oc)].rstrip(),
                        "icon": "push_pin",
                        "note": _("Put in front of the question: an opened finding or dossier, pinned documents.")})
        earlier = llm_messages[:-1]
        if earlier:
            out.append({"title": _("Earlier messages ({n})").format(n=len(earlier)), "icon": "forum",
                        "text": "\n\n".join(f"── {m.get('role')} ──\n{m.get('content') or ''}" for m in earlier),
                        "note": _("Only questions and answers: the tool results of earlier turns are not "
                                  "sent again.")})
        out.append({"title": _("Tool definitions ({n})").format(n=len(tools)), "icon": "build",
                    "text": json.dumps(tools, ensure_ascii=False, indent=2)})
        return out

    def _answer_menu(idx: int, bubble_el, content: str, *, inline: bool = False) -> None:
        """The answer's "…" menu (and, in the dock, "Save to dossier"). With
        `inline` it goes into the caller's row — the live bubble's footer,
        beside the tool history button."""
        if _embed and content and _dossiers_on and idx >= 0:
            _answer_menu_embed(idx, bubble_el, content, inline=inline)
            return
        _answer_menu_full(idx, bubble_el, content, inline=inline)

    def _sel_snapshot_js(bubble_el) -> str:
        return ("() => { var s = window.getSelection(); var el = document.getElementById("
                + json.dumps(bubble_el.html_id) + ");"
                " window.__pbSelSnap = (s && !s.isCollapsed && el && el.contains(s.anchorNode))"
                " ? {id: el.id, text: s.toString()} : null; }")

    def _answer_menu_embed(idx: int, bubble_el, content: str, *, inline: bool = False) -> None:
        """In the findings dock, saving to the dossier is what an answer is
        for: its own button, next to the "…" menu with the rest."""
        from contextlib import nullcontext

        with (nullcontext() if inline else ui.row().classes("justify-end items-center w-full mt-1 gap-1 no-wrap")):
            sv = ui.button(_("Save to dossier"), icon="create_new_folder", color=None).props(
                "flat dark dense no-caps").classes("text-gray-500 text-xs").tooltip(
                _("Select text first to save only that part"))
            sv.on("mousedown", js_handler=_sel_snapshot_js(bubble_el))
            sv.on_click(_save_action(idx, bubble_el))
            _answer_menu_full(idx, bubble_el, content, inline=True)

    def _answer_menu_full(idx: int, bubble_el, content: str, *, inline: bool = False) -> None:
        """One "…" button under an answer: Markdown, CSV per table, "Save…".
        Four buttons in a row did not line up and crowded a phone.
        The tool history is its own icon beside it (live, from the turn's start)."""
        csvs = _extract_markdown_csvs(content) if content else []
        if not (content or csvs):
            return

        def _dl_md() -> None:
            ui.download(content.encode("utf-8"), _("answer.md"), media_type="text/markdown")

        def _item(icon: str, label: str, on_click) -> None:
            with ui.menu_item(on_click=on_click):
                with ui.row().classes("items-center gap-2 no-wrap"):
                    ui.icon(icon, size="1.1rem").classes("text-gray-500")
                    ui.label(label).classes("text-sm")

        from contextlib import nullcontext

        with (nullcontext() if inline else ui.row().classes("justify-end w-full mt-1")):
            # color=None: icons inherit the text colour (no accent on a tool button).
            btn = ui.button(icon="more_horiz", color=None).props("flat dark dense round").classes(
                "text-gray-600").tooltip(_("More"))
            btn.on("mousedown", js_handler=_sel_snapshot_js(bubble_el))
            with btn, ui.menu().props("auto-close"):
                if content:
                    _item("download", _("Download answer as Markdown"), _dl_md)
                    _item("description", _("Download answer as Word"),
                          lambda c=content: _dl_word(c, _conv_title() or _("Answer")))
                for ci, csv_bytes in enumerate(csvs):
                    multi = len(csvs) > 1

                    def _dl_csv(_b=csv_bytes, _n=ci + 1, _m=multi):
                        ui.download(_b, f"tabelle_{_n}.csv" if _m else "tabelle.csv", media_type="text/csv")

                    _item("table_view", _("Table {n} as CSV").format(n=ci + 1) if multi
                          else _("Download table as CSV"), _dl_csv)
                if content and idx >= 0:
                    # One "Save…": memory, dossier or Paperless (app_ui/save_chooser.py).
                    _item("save", _("Save …"), _save_answer_action(idx, bubble_el, content))
                if content and not _embed:
                    _item("forward_to_inbox", _("Continue in a new chat"), lambda c=content: _continue_new(c))
                if content and idx >= 0 and not _embed and _username:
                    _item("speed", _("Use as benchmark test"), lambda c=content, i=idx: _bench_from_answer(i, c))

    async def _bench_from_answer(idx: int, content: str) -> None:
        """A benchmark test drafted from this answer (app_ui/benchmark_case_dialog.py):
        the question before it, the facts the fact check confirmed, the cited
        documents. The user edits it; nothing is saved before Save."""
        from app_ui.benchmark_case_dialog import from_answer, open_case_dialog

        question = ""
        for m in reversed(_s["messages"][:idx]):
            if m.get("role") == "user" and not chat_edit.is_note(m):
                question = strip_for_title(m.get("content") or "")
                break
        verified = [v.text for v in _facts_for(content)]
        await open_case_dialog(from_answer(question, content, verified), owner=_username, token=_token)

    def _on_insight_saved(topic: str) -> None:
        if _embed:
            # The findings page around the dock re-reads the dossier.
            ui.run_javascript(
                "window.parent.postMessage({type:'pb-insight-saved',topic:" + json.dumps(topic)
                + "}, window.location.origin)")

    # ── Expert switching ──────────────────────────────────────────────────────
    def _apply_expert(eid: str) -> None:
        """Set the active expert without asking (load / new conversation)."""
        if eid not in {e.expert_id for e in _experts_mod.list_experts(_username)}:
            eid = _experts_mod.UNIVERSAL_ID
        _s["expert_id"] = eid
        if _expert_sel is not None and _expert_sel.value != eid:
            _expert_sel.set_value(eid)
        _render_library_all()

    def _on_expert_pick(e) -> None:
        eid = e.value
        if not eid or eid == _s.get("expert_id"):
            return
        prev = _s.get("expert_id")
        if not _s["messages"]:
            _switch_expert(eid)
            return
        # An expert is fixed per conversation: earlier turns may hold documents
        # outside the new expert's scope.
        with ui.dialog() as dlg, ui.card().style("background:var(--c-surface); min-width:280px;"):
            ui.label(_("Start a new conversation with this expert?")).classes("text-sm text-gray-200")
            ui.label(_("An expert is fixed per conversation, so earlier answers cannot leak into a narrower scope.")).classes(
                "text-xs text-gray-400")
            with ui.row().classes("justify-end gap-2 mt-2 w-full"):
                def _cancel() -> None:
                    dlg.close()
                    _expert_sel.set_value(prev)

                def _ok() -> None:
                    dlg.close()
                    _new_conv()
                    _switch_expert(eid)

                ui.button(_("Cancel"), on_click=_cancel).props("flat dense no-caps").classes("text-gray-400")
                ui.button(_("New conversation"), on_click=_ok).props("unelevated dense no-caps").classes(
                    "bg-primary text-white")
        dlg.open()

    def _switch_expert(eid: str) -> None:
        _s["expert_id"] = eid
        if not _embed:
            set_pref("chat_expert_id", eid)
        elif _s.get("dossier_ctx") and _dossiers_on:
            # Picked in a dossier's dock: that dossier's chat starts with it
            # (Universal too, explicitly — "" would mean the user's default).
            from proactive import dossiers as _dossiers

            _s["dock_expert"] = eid
            asyncio.ensure_future(_dossiers.set_expert(_username, _s["dossier_ctx"]["topic"], eid))
        ex = _expert()
        if ex.default_model and any(m["name"] == ex.default_model for m in _reg_models) and _chat_model_sel is not None:
            _chat_model_sel.set_value(ex.default_model)
        _render_library_all()

    def _refresh_pinned_chips() -> None:
        pinned_chips_container.clear()
        has_pins = bool(_s["pinned_docs"])
        pinned_row.set_visibility(has_pins)
        if not has_pins:
            return
        with pinned_chips_container:
            for _pd in list(_s["pinned_docs"]):
                _title = _pd["title"][:22] + ("…" if len(_pd["title"]) > 22 else "")

                def _make_unpin(entry=_pd):
                    def _unpin() -> None:
                        if entry in _s["pinned_docs"]:
                            _s["pinned_docs"].remove(entry)
                        _sync_pin_storage()
                        _refresh_pinned_chips()
                        _render_results()

                    return _unpin

                with (
                    ui.row()
                    .classes("items-center gap-0 rounded-full px-2")
                    .style("background:var(--c-accent-soft); height:22px;")
                ):
                    ui.label(f"#{_pd['id']} {_title}").classes(
                        "text-xs pb-accent-text"
                    )
                    ui.button(icon="close", on_click=_make_unpin()).props(
                        "flat dense dark"
                    ).classes("pb-accent-text").style(
                        "width:16px; height:16px; font-size:10px; padding:0; min-height:0;"
                    )

    def _sync_pin_storage() -> None:
        set_pref("pinned_doc_ids", [d["id"] for d in _s["pinned_docs"]])
        set_pref("pinned_docs_cache", list(_s["pinned_docs"]))

    def _on_pin(result: DocumentResult) -> None:
        doc_id = result.document.id
        if doc_id in _pinned_ids():
            _s["pinned_docs"] = [d for d in _s["pinned_docs"] if d["id"] != doc_id]
            ui.notify(f"#{doc_id} gelöst", timeout=1500)
        else:
            _s["pinned_docs"].append({"id": doc_id, "title": result.document.title})
            ui.notify(f"#{doc_id} angeheftet", type="positive", timeout=1500)
        _sync_pin_storage()
        _refresh_pinned_chips()
        _render_results()

    def _toggle_tools_panel() -> None:
        _s["tools_panel_open"] = not _s["tools_panel_open"]
        tools_panel.set_visibility(_s["tools_panel_open"])
        tools_toggle_btn.classes(
            remove="text-gray-400 pb-accent-text",
            add="pb-accent-text" if _s["tools_panel_open"] else "text-gray-400",
        )

    def _send_quick(text: str) -> None:
        if not _s["running"]:
            input_field.set_value(text)
            asyncio.ensure_future(do_send())

    _RESULT_SECTIONS = [
        ("docs", _("Documents"), "description"),
        ("brain", _("Memory"), "psychology"),
        ("vault", _("Notes"), "book"),
        ("web", _("Web search"), "public"),
    ]

    def _tab_counts() -> dict[str, int]:
        return {
            "docs": len(_rs["last_results"]),
            "brain": len(_rs["brain_results"]),
            "vault": len(_rs["vault_results"]),
            "web": len(_rs["web_results"]),
        }

    def _update_results_btn(pulse: bool = False) -> None:
        total = sum(_tab_counts().values())
        if total:
            docs_badge.set_text("99+" if total > 99 else str(total))
            docs_badge.style(remove="display:none;")
            docs_edge_handle.classes(add="has-results")
        else:
            docs_badge.style(add="display:none;")
            docs_edge_handle.classes(remove="has-results pulse")
        if pulse and total and not _s["docs_visible"]:
            docs_edge_handle.classes(add="pulse")

    def _merge_doc_hits(hits: list[DocumentResult]) -> None:
        """A document the model read joins the results at the top. One a search
        already found stays as it is — its entry carries the matched passages."""
        known = {r.document.id for r in _rs["last_results"]}
        fresh = [h for h in hits if h.document.id not in known]
        _rs["last_results"] = fresh + _rs["last_results"]

    def _render_results(activate: str | None = None, pulse: bool = False) -> None:
        if activate:
            # New hits belong to a new turn — leave an earlier answer's source.
            _show_drawer_tab("results")
            # Relevant category jumps to the top and expands; all others collapse
            _order = _rs["section_order"]
            if activate in _order:
                _order.remove(activate)
            _order.insert(0, activate)
            _rs["expanded"] = {activate}
        for _n in _rs["vault_results"]:
            if _n.title and _n.pbrain_id:
                _rs["vault_index"][_n.title.lower()] = _n.pbrain_id
        counts = _tab_counts()
        _pids = _pinned_ids()
        _meta = {key: (label, icon) for key, label, icon in _RESULT_SECTIONS}

        def _on_exp_change(e, k) -> None:
            if e.value:
                _rs["expanded"].add(k)
            else:
                _rs["expanded"].discard(k)

        def _fill(container) -> None:
            container.clear()
            with container:
                if not any(counts.values()):
                    _placeholder()
                    return
                # Accordion sections instead of tabs — QTabPanels + clear()
                # silently fails in NiceGUI, and stacked expansions let the
                # relevant category float to the top on new results.
                # height:auto beats nicegui-scroll-area's default 16rem height,
                # so the absolute inset actually stretches to the full panel.
                with ui.scroll_area().classes("chat-results-scroll").style(
                    "position:absolute; top:0; left:0; right:0; bottom:0;"
                    "height:auto; width:auto;"
                ):
                    with ui.column().classes("w-full gap-2 p-2").style(
                        "flex-wrap:nowrap;"
                    ):
                        for key in _rs["section_order"]:
                            label, icon = _meta[key]
                            has = counts[key] > 0
                            exp = (
                                ui.expansion(
                                    value=(has and key in _rs["expanded"])
                                )
                                .classes(
                                    "w-full chat-results-exp"
                                    + (" has-hits" if has else "")
                                )
                                .props("dense" + ("" if has else " disable"))
                            )
                            with exp.add_slot("header"):
                                with ui.row().classes(
                                    "items-center gap-2 no-wrap w-full"
                                ):
                                    ui.icon(icon, size="xs").classes(
                                        "text-gray-300" if has else "text-gray-600"
                                    )
                                    ui.label(label).classes(
                                        "text-xs "
                                        + (
                                            "text-gray-200 font-semibold"
                                            if has
                                            else "text-gray-600"
                                        )
                                    )
                                    ui.label(str(counts[key])).classes("tab-count")
                            exp.on_value_change(
                                lambda e, k=key: _on_exp_change(e, k)
                            )
                            with exp:
                                if key == "web":
                                    with ui.column().classes("gap-3 p-3 w-full"):
                                        for r in _rs["web_results"]:
                                            _render_web_card(r)
                                else:
                                    with ui.row().classes(
                                        "flex-wrap gap-4 p-3 doc-cards-row"
                                    ):
                                        if key == "docs":
                                            for r in _rs["last_results"]:
                                                _render_card(
                                                    r,
                                                    open_document,
                                                    open_cluster,
                                                    on_pin=_on_pin,
                                                    is_pinned=r.document.id in _pids,
                                                )
                                        elif key == "vault":
                                            for n in _rs["vault_results"]:
                                                _render_vault_card(n)
                                        elif key == "brain":
                                            for f in _rs["brain_results"]:
                                                _render_brain_card(f)

        _fill(_rs["right_panel"])
        _fill(mobile_docs_inner)
        _update_results_btn(pulse=pulse)

    def _clear_chat() -> None:
        # Delete current conversation from DB if it exists
        if _s.get("conv_id") and _username:
            _chat_hist.delete_conversation(_s["conv_id"], _username)
        _new_conv()

    def _dl_conversation() -> None:
        from app_ui.chat_export import conversation_markdown

        md = conversation_markdown(
            _s["messages"], you=_("You"), assistant=_expert().name or "PaperlessBrain")
        if not md:
            ui.notify(_("Nothing to download yet."), type="info")
            return
        ui.download(md.encode("utf-8"), _("conversation.md"), media_type="text/markdown")

    async def _dl_word(markdown: str, title: str) -> None:
        """A Word copy of an answer or the conversation (services/docx_export)."""
        from datetime import datetime

        from services.docx_export import DOCX_MEDIA_TYPE, filename, markdown_to_docx
        from werkbank.settings_store import get_archive_language

        try:
            data = await asyncio.to_thread(
                markdown_to_docx, markdown, title, username=_username,
                model_name=_s.get("chat_model_name", ""), dt=datetime.now(), lang=get_archive_language())
        except Exception as exc:  # noqa: BLE001 — say why
            _log.warning("Word export failed", exc_info=True)
            ui.notify(_("Could not create the Word document: {err}").format(err=exc), type="negative")
            return
        ui.download(data, filename(title), media_type=DOCX_MEDIA_TYPE)

    async def _dl_conversation_word() -> None:
        from app_ui.chat_export import conversation_markdown

        md = conversation_markdown(
            _s["messages"], you=_("You"), assistant=_expert().name or "PaperlessBrain")
        if not md:
            ui.notify(_("Nothing to download yet."), type="info")
            return
        head, _sep, rest = md.partition("\n")
        # The export's date line: the Word document's own meta line has it.
        rest = re.sub(r"^\s*\*[^*\n]+\*\s*\n", "", rest, count=1)
        await _dl_word(rest.lstrip("\n"), _conv_title() or head.removeprefix("# ").strip())

    def _open_pdf_dialog(title: str, content: str, slug: str) -> None:
        """Review and save to Paperless — opened from the conversation menu
        ("Save chat to Paperless"). Was the generate_chat_pdf tool's dialog;
        a button does not need a model to decide when to show it."""
        _pp = {"title": title, "content_markdown": content, "filename_topic": slug}
        _pp_username = ng_app.storage.user.get("paperless_user") or ""
        _pp_model = _s.get("chat_model_name") or "AI"

        _dlg_host.clear()  # the previous one, closed
        with _dlg_host:
            with ui.dialog().props("persistent") as _pdf_dlg:
                with ui.card().style(
                    "background:var(--c-surface); width:min(540px, 95vw); max-width:min(760px, 95vw); max-height:90vh; overflow-y:auto;"
                ):
                    with ui.row().classes("items-center justify-between mb-2"):
                        ui.label(_("Save document to Paperless")).classes(
                            "text-base font-semibold text-gray-100"
                        )
                        ui.button(icon="close", on_click=_pdf_dlg.close).props(
                            "flat dark dense"
                        ).classes("text-gray-400")
                    ui.separator()

                    ui.label(_("Title")).classes(
                        "text-xs text-gray-400 mt-3 mb-1 font-semibold"
                    )
                    _pdf_title = (
                        ui.input(value=_pp.get("title", ""))
                        .props("outlined dark dense")
                        .classes("w-full")
                    )

                    _pdf_edit_mode = [False]
                    with ui.row().classes("items-center justify-between mt-3 mb-1"):
                        ui.label(_("Content")).classes(
                            "text-xs text-gray-400 font-semibold"
                        )
                        _pdf_mode_btn = ui.button(
                            _("Edit"), icon="edit"
                        ).props("flat dark dense").classes("text-xs text-gray-500")

                    _pdf_content = (
                        ui.textarea(value=_pp.get("content_markdown", ""))
                        .props("outlined dark dense")
                        .classes("w-full")
                        .style("min-height:220px; font-size:0.78rem; font-family:monospace;")
                    )
                    _pdf_content.set_visibility(False)

                    _pdf_preview = (
                        ui.markdown(
                            escape_intraword_underscores(
                                _pp.get("content_markdown", "")
                            ),
                            sanitize=False,
                            extras=_MD_EXTRAS,
                        )
                        .classes("chat-md w-full")
                        .style(
                            "min-height:220px; padding:10px 12px; border:1px solid var(--c-border);"
                            "border-radius:4px; overflow-y:auto; background:var(--c-bg);"
                        )
                    )

                    def _toggle_pdf_mode():
                        if not _pdf_edit_mode[0]:
                            # → edit
                            _pdf_edit_mode[0] = True
                            _pdf_preview.set_visibility(False)
                            _pdf_content.set_visibility(True)
                            _pdf_mode_btn.set_text(_("Preview"))
                            _pdf_mode_btn.props("icon=visibility")
                        else:
                            # → preview
                            _pdf_edit_mode[0] = False
                            _pdf_preview.set_content(
                                escape_intraword_underscores(_pdf_content.value)
                            )
                            _pdf_content.set_visibility(False)
                            _pdf_preview.set_visibility(True)
                            _pdf_mode_btn.set_text(_("Edit"))
                            _pdf_mode_btn.props("icon=edit")

                    _pdf_mode_btn.on_click(_toggle_pdf_mode)

                    _pdf_status = ui.label("").classes("text-xs mt-2")

                    async def _do_save_pdf():
                        _pdf_status.set_text(_("Creating PDF…"))
                        _pdf_status.classes(
                            remove="text-red-400 text-green-400",
                            add="text-gray-400",
                        )
                        await asyncio.sleep(0)
                        try:
                            # Imported here (not at module level) to keep the
                            # chat page import-light — but inside the try, so an
                            # import failure surfaces in the UI instead of
                            # killing the handler silently.
                            from services.doc_image_service import embed_images
                            from services.session_auth import get_session_token
                            from werkbank.export import upload_pdf as _upload_pdf

                            _pl = _scoped_pl()
                            _pdf_status.set_text(_("Uploading…"))
                            await asyncio.sleep(0)
                            _pdf_md = await embed_images(
                                _pdf_content.value, get_session_token()
                            )
                            _upload_task_id, _filename = await _upload_pdf(
                                content_markdown=_pdf_md,
                                title=_pdf_title.value,
                                username=_pp_username,
                                model_name=_pp_model,
                                filename_slug=_pp.get("filename_topic", "Dokument"),
                                paperless_client=_pl,
                            )
                            _pdf_status.set_text(
                                _("Saved as: {filename}").format(filename=_filename)
                            )
                            _pdf_status.classes(
                                remove="text-gray-400 text-red-400",
                                add="text-green-400",
                            )
                        except Exception as _ex:
                            _pdf_status.set_text(_("Error: {err}").format(err=_ex))
                            _pdf_status.classes(
                                remove="text-gray-400 text-green-400",
                                add="text-red-400",
                            )

                    with ui.row().classes("justify-end gap-2 mt-3"):
                        ui.button(_("Cancel"), on_click=_pdf_dlg.close).props(
                            "flat dark dense"
                        ).classes("text-gray-400")
                        ui.button(
                            _("Save to Paperless"),
                            icon="save",
                            on_click=_do_save_pdf,
                        ).props("unelevated dark").classes("text-white")

        _pdf_dlg.open()

    def _save_chat_to_paperless() -> None:
        from app_ui.chat_export import conversation_markdown

        md = conversation_markdown(
            _s["messages"], you=_("You"), assistant=_expert().name or "PaperlessBrain")
        if not md:
            ui.notify(_("Nothing to save yet."), type="info")
            return
        head, _sep, rest = md.partition("\n")
        title = _conv_title() or head.removeprefix("# ").strip()
        slug = re.sub(r"[^A-Za-z0-9]+", "_", title).strip("_")[:30] or "Chat"
        _open_pdf_dialog(title, rest.lstrip("\n"), slug)

    def _open_research_dialog(title: str, request: str) -> None:
        """Hand the conversation's question to the Werkbank — opened from the
        conversation menu ("Deep research from this chat"). The brief step
        turns the request into the run's assignment."""
        _kp = {"title": title, "request": request}
        _wb_username = ng_app.storage.user.get("paperless_user") or ""
        _wb_token    = get_session_token() or ""

        _dlg_host.clear()  # the previous one, closed
        with _dlg_host:
            with ui.dialog().props("persistent") as _kanban_dlg:
                with ui.card().style(
                    "background:var(--c-surface);width:min(560px,95vw);max-height:90vh;overflow-y:auto;"
                ):
                    ui.label(_("Start deep research")).classes(
                        "text-base font-semibold text-gray-100 mb-1"
                    )
                    ui.label(
                        _("Review and adjust the task, then choose the model.")
                    ).classes("text-xs text-gray-500 mb-3")

                    _kb_title = ui.input(
                        _("Title"), value=_kp.get("title", "")
                    ).props("outlined dark dense").classes("w-full mb-2")

                    _kb_request = ui.textarea(
                        _("Task"), value=_kp.get("request", "")
                    ).props("outlined dark").classes("w-full").style(
                        "min-height:140px;font-family:monospace;font-size:12px;"
                        "background:var(--c-bg);color:var(--c-text-2);"
                    )

                    from services.model_registry import get_models as _get_wb_models
                    _wb_models = [
                        m for m in _get_wb_models(_wb_username, _wb_token)
                        if m.get("enabled", True)
                    ]
                    _kb_model = model_select(
                        _wb_models,
                        _wb_models[0]["name"] if _wb_models else None,
                        label=_("Model"),
                    ).props("outlined dark dense").classes("w-full mt-2")

                    _kb_status = ui.label("").classes("text-xs mt-2")

                    async def _start_kanban_task():
                        from werkbank.v2 import pipeline as _wb2
                        from werkbank.v2 import store as _wb2_store
                        try:
                            _kb_status.set_text(_("Formulating the assignment…"))
                            _kb_status.classes(add="text-gray-400", remove="text-red-400 text-green-400")
                            _wb2.register_token(_wb_username, _wb_token)
                            # The chat LLM already reformulated the request, but the
                            # brief is what both critics measure the run against — it
                            # carries the acceptance criteria, and skipping it would
                            # leave the run with nothing to be held to.
                            _brief = await _wb2.make_brief(
                                _kb_request.value.strip(), _wb_username, _kb_model.value
                            )
                            _run_id = _wb2.create_run(_brief, _wb_username, _kb_model.value)
                            _wb2_store.set_run_status(_run_id, _wb_username, "running")
                            # Detached: the run outlives this dialog and this page.
                            async def _go(rid=_run_id, who=_wb_username, m=_kb_model.value):
                                # A failure must reach the run row with its reason;
                                # a bare task left it "running" forever.
                                try:
                                    await _wb2.start_run(rid, who, m)
                                except Exception as exc:  # noqa: BLE001
                                    _wb2.fail_run(rid, who, exc)

                            _task = asyncio.create_task(_go())
                            _wb2_runs.add(_task)
                            _task.add_done_callback(_wb2_runs.discard)
                            _kb_status.set_text(_("Run started — open it under AI deep research."))
                            _kb_status.classes(add="text-green-400", remove="text-gray-400 text-red-400")
                            await asyncio.sleep(1.5)
                            _kanban_dlg.close()
                        except Exception as _ex:
                            _kb_status.set_text(_("Error: {err}").format(err=_ex))
                            _kb_status.classes(add="text-red-400", remove="text-gray-400 text-green-400")

                    with ui.row().classes("justify-end gap-2 mt-4"):
                        ui.button(_("Cancel"), on_click=_kanban_dlg.close).props(
                            "flat dark dense"
                        ).classes("text-gray-400")
                        ui.button(
                            _("Start task"), icon="auto_awesome",
                            on_click=_start_kanban_task,
                        ).props("unelevated dark").classes("bg-primary text-white")

        _kanban_dlg.open()

    def _research_from_chat() -> None:
        last = next((m["content"] for m in reversed(_s["messages"])
                     if m.get("role") == "user" and isinstance(m.get("content"), str)
                     and m["content"].strip()), "")
        last = strip_for_title(last)
        title = " ".join(last.split())[:60]
        _open_research_dialog(title, last.strip())

    _MAX_ATTACHMENTS = 5

    async def _on_attach(e) -> None:
        """Read an uploaded file now, so sending is instant: its text goes into
        the next message (services/chat_attachments.py) — never to Paperless."""
        attach_upload.reset()  # otherwise the picker keeps the file and won't re-fire
        files = _s.setdefault("attachments", [])
        if len([f for f in files if f["state"] != "error"]) >= _MAX_ATTACHMENTS:
            ui.notify(_("At most {n} files per message.").format(n=_MAX_ATTACHMENTS), type="warning")
            return
        name = e.file.name or "file"
        entry = {"name": name, "state": "reading", "note": _("reading …"), "att": None}
        files.append(entry)
        _render_attachments.refresh()

        def _progress(done: int, total: int) -> None:
            entry["note"] = _("vision model, page {d} of {t} …").format(d=min(done + 1, total), t=total)
            _render_attachments.refresh()

        try:
            # Scans and pictures are read by the chat's own model, never the ingestion model.
            _backend = _reg_backends.get(_s.get("chat_model_name", ""))
            att = await attachments.extract(
                await e.file.read(), name, e.file.content_type or "",
                vision=_backend.vision_client() if _backend else None,
                on_progress=_progress, _=_,
            )
        except attachments.AttachmentError as exc:
            entry.update(state="error", note=str(exc))
        except Exception:  # noqa: BLE001 — a file must never break the page
            _log.warning("could not read an uploaded file", exc_info=True)
            entry.update(state="error", note=_("could not be read"))
        else:
            note = _pages_label(att.pages)
            if att.truncated:
                note += " · " + _("shortened")
            entry.update(state="ready", att=att, note=note)
        if entry in files:
            _render_attachments.refresh()

    def _drop_attachment(entry: dict) -> None:
        files = _s.setdefault("attachments", [])
        if entry in files:
            files.remove(entry)
        _render_attachments.refresh()

    def _compose(kind: str) -> None:
        """Letter or email dialog — drafted from this conversation by one
        model call without tools (app_ui/compose_dialogs.py)."""
        from app_ui import compose_dialogs as _cd

        _u = ng_app.storage.user.get("paperless_user") or ""
        _t = get_session_token() or ""
        backend = _reg_backends.get(_s.get("chat_model_name", ""))
        has_chat = any(isinstance(m.get("content"), str) and m["content"].strip()
                       for m in _s["messages"])

        async def _draft(k: str, instruction: str) -> dict:
            if backend is None:
                raise RuntimeError(_("No model selected"))
            system, request = _cd.build_draft_request(k, _s["messages"], instruction)
            parts: list[str] = []
            async for ev in backend.run_turn(
                system=system, messages=[{"role": "user", "content": request}],
                tools=[], temperature=0.2, max_iterations=1,
            ):
                if isinstance(ev, TextTokenEvent):
                    parts.append(ev.text)
            return _cd.parse_draft("".join(parts), k)

        async def _email_chat(system: str, msgs: list[dict]):
            async for ev in backend.run_turn(
                system=system, messages=msgs, tools=[], temperature=0.3, max_iterations=1,
            ):
                if isinstance(ev, TextTokenEvent):
                    yield ev.text

        if kind == "email":
            # A conversation of its own; the model asks back and decides when
            # the draft is ready (compose_dialogs.open_email_dialog).
            _cd.open_email_dialog(_dlg_host, _, chat_fn=_email_chat if backend is not None else None,
                                  context=list(_s["messages"]))
            return
        draft_fn = _draft if backend is not None else None
        sender = (load_credentials(_u, _t) if _u and _t else {}).get("sender_profile", {})
        run = _cd.open_letter_dialog(_dlg_host, _, sender=sender, draft_fn=draft_fn)
        if run is not None and has_chat:
            asyncio.ensure_future(run())

    async def _scroll_bottom() -> None:
        messages_scroll.scroll_to(percent=1.0)
        await asyncio.sleep(0.05)
        messages_scroll.scroll_to(percent=1.0)

    def _persist_turn(turn: dict) -> None:
        """Store what this turn added — once, and even when the page that ran
        it is gone (the user went to another module): the answer must land in
        the conversation whatever happens to its bubble."""
        if turn.get("persisted") or turn.get("save_start") is None:
            return
        turn["persisted"] = True
        start = turn["save_start"]
        try:
            # Only while this browser still has this conversation open: a page
            # opened meanwhile may have switched to another one.
            if _cstore.get("chat_conv_id") in (None, _s.get("conv_id")):
                _cstore["chat_history"] = list(_s["messages"])
                _cstore.pop("chat_fresh", None)
                _cstore["chat_token_count"] = _s["total_tokens"]
                _cstore["chat_context_window"] = _s["context_window"]
                _cstore["chat_ctx_base"] = _s.get("ctx_base_chars") or 0
        except Exception:
            _log.warning("could not update the browser's chat state", exc_info=True)
        new_msgs = _s["messages"][start:]
        if not (new_msgs and _username):
            return
        if not _s.get("conv_id"):
            first_user = next(
                (attachments.strip_for_title(m["content"]) for m in _s["messages"] if m["role"] == "user"),
                _("New conversation"),
            )
            _s["conv_id"] = _chat_hist.create_conversation(
                _username, first_user[:60], expert_id=_s.get("expert_id"),
                context=_conv_context(),
            )
            _cstore["chat_conv_id"] = _s["conv_id"]
            try:
                _refresh_history_list()
            except Exception:
                pass  # the page is gone; the conversation is stored
        _chat_hist.append_messages(_s["conv_id"], _username, new_msgs)
        for _mi, _meta in list(_s["turn_meta"].items()):
            if _mi >= start and _meta.get("_unsaved"):
                _meta.pop("_unsaved", None)
                try:
                    _chat_hist.set_turn_meta(_s["conv_id"], _username, _mi, _meta)
                except Exception:
                    _log.warning("could not store turn provenance", exc_info=True)
        _maybe_retitle()

    def _maybe_retitle() -> None:
        """After the first and the third answer the conversation's model names
        it (`services/chat_titles`) — one call without tools, in the
        background; a title the user set by hand is never replaced."""
        from services import chat_titles

        conv, msgs = _s.get("conv_id"), list(_s["messages"])
        if not (conv and _username and msgs) or msgs[-1].get("role") != "assistant":
            return  # stopped or failed: no answer to name it by
        if not chat_titles.due(chat_titles.answer_count(msgs)):
            return
        backend = _reg_backends.get(_s.get("chat_model_name", ""))
        request = chat_titles.build_request(msgs)
        if backend is None or not request:
            return

        async def _run() -> None:
            parts: list[str] = []
            try:
                async for ev in backend.run_turn(
                    system=chat_titles.SYSTEM, messages=[{"role": "user", "content": request}],
                    tools=[], temperature=0.2, max_iterations=1,
                ):
                    if isinstance(ev, TextTokenEvent):
                        parts.append(ev.text)
            except Exception:  # noqa: BLE001 — a title is a nicety; the first message stays the name
                _log.info("the model wrote no conversation title", exc_info=True)
                return
            title = chat_titles.clean("".join(parts))
            if title and await asyncio.to_thread(_chat_hist.set_auto_title, conv, _username, title):
                try:
                    _refresh_history_list()
                except Exception:  # noqa: BLE001 — the page is gone; the title is stored
                    pass

        asyncio.ensure_future(_run())

    async def do_send() -> None:
        live = _s.get("adopted")
        if live and not live["done"]:
            ui.notify(_("The previous answer is still being written."), type="info")
            return
        turn: dict = {"save_start": None, "persisted": False}
        try:
            await _do_send_inner(turn)
        finally:
            try:
                _persist_turn(turn)
            except Exception:
                _log.warning("could not store the chat turn", exc_info=True)
            # A refused send (empty, or a turn already running) touches nothing.
            if turn.get("started"):
                _model_use.end(_username, turn.get("model"))
                _s["running"] = False
                _s["stop_requested"] = False
                entry = _LIVE_TURNS.get(_username)
                if entry is not None and entry.get("state") is _s:
                    entry["done"] = True
                    _LIVE_TURNS.pop(_username, None)

    async def _do_send_inner(_turn: dict) -> None:
        text = input_field.value.strip()
        _files = _s.setdefault("attachments", [])
        if (not text and not _files) or _s["running"]:
            return
        if any(f["state"] == "reading" for f in _files):
            ui.notify(_("The attached file is still being read."), type="info")
            return
        # Checked before any state is mutated. The backend lookup further down
        # happens only after the user bubble is rendered and the button has been
        # switched to "stop", so failing there leaves the UI stuck mid-turn.
        if not _reg_backends:
            ui.notify(
                _("No chat model configured — add one in Settings > AI Models."),
                type="negative",
            )
            return
        if sync_state.is_running[0] and _chat_uses_local_lane():
            ui.notify(_("Sync is currently running — please wait"), type="warning")
            return
        if _s["asking_model"]:
            return
        _s["asking_model"] = True
        try:
            _answer, _stay = await _ask_model_in_use(_s["chat_model_name"])
        finally:
            _s["asking_model"] = False
        if _answer is None:
            return  # dismissed: the message stays in the input
        if _answer == "stay":
            _use_model(_stay)
        _s["running"] = True
        _turn["started"] = True
        _turn["model"] = _reg_model(_s["chat_model_name"])
        # (`_username` is re-bound further down in this function.)
        _model_use.begin(ng_app.storage.user.get("paperless_user") or "", _turn["model"])
        _s["stop_requested"] = False
        # do_send runs as a background task with no UI slot (see `_handle_send_or_stop`):
        # a bare `ui.run_javascript` raised here and every send ended before it began.
        input_field.client.run_javascript("window.__pbDraftClear && window.__pbDraftClear()")  # layout.DRAFT_JS
        _rs["vault_index"] = {}    # reset per-turn vault link index
        _rs["brain_results"] = []  # reset brain fact cards
        _rs["web_results"] = []    # reset web result cards (accumulate per turn)
        docs_edge_handle.classes(remove="pulse")  # allow pulse re-trigger this turn
        _current_owner.set(ng_app.storage.user.get("paperless_user"))
        bind_user(ng_app.storage.user.get("paperless_user") or "")  # the turn outlives its page
        _current_token.set(get_session_token())
        _web_fetch_mode.set(_s["web_fetch_mode"])

        input_field.set_value("")
        send_btn.props(add="icon=stop color=red")
        _msg_save_start = len(_s["messages"])  # track index for auto-save

        # Uploaded files travel inside the stored message (chat_attachments):
        # the model sees them on every later question too.
        _ready = [f["att"] for f in _files if f["state"] == "ready"]
        if _ready and not text:
            text = _("What is in this document?")
        content = attachments.compose(text, _ready)
        _files.clear()
        _render_attachments.refresh()

        # Render user bubble (always shows clean text, no pin prefix)
        with messages_container:
            _user_bubble(content)

        _earlier_user = [attachments.strip_for_title(str(m.get("content") or ""))
                         for m in _s["messages"] if m.get("role") == "user"]
        _s["messages"].append({"role": "user", "content": content})
        _question = attachments.strip_for_title(content)  # for the tool history's heading
        await _scroll_bottom()
        await asyncio.sleep(0)

        # The prompt is stored before the model is asked: a user who goes to
        # another module and comes back finds it — and the answer once it lands.
        # (`_username` is re-bound further down in this function, so here it is
        # read from the session.)
        _u = ng_app.storage.user.get("paperless_user") or ""
        if _u:
            try:
                if not _s.get("conv_id"):
                    _s["conv_id"] = _chat_hist.create_conversation(
                        _u, attachments.strip_for_title(content)[:60], expert_id=_s.get("expert_id"),
                        context=_conv_context(),
                    )
                    _refresh_history_list()
                _chat_hist.append_messages(_s["conv_id"], _u, _s["messages"][_msg_save_start:])
                _msg_save_start = len(_s["messages"])
                _cstore["chat_conv_id"] = _s["conv_id"]
                _cstore["chat_history"] = list(_s["messages"])
                _cstore.pop("chat_fresh", None)
            except Exception:
                _log.warning("could not store the prompt before the turn", exc_info=True)
        _turn["save_start"] = _msg_save_start

        # Sync vault before any brain/vault retrieval this turn — but only AFTER
        # the user bubble is rendered and the input is cleared, so a slow sync
        # doesn't look like a swallowed message (double-Enter then aborted the
        # turn into an empty bubble). force=True: exactly one sync per turn; the
        # cooldown gate would only cause flaky misses of fresh Obsidian edits.
        # The git scan is near-free when nothing changed, and the per-user lock
        # still serializes against other syncs.
        _turn_username = ng_app.storage.user.get("paperless_user", "")
        if _turn_username:
            from vault.sync import sync_user as _vault_sync

            _sync_task = asyncio.ensure_future(_vault_sync(_turn_username, force=True))
            try:
                await asyncio.wait_for(asyncio.shield(_sync_task), timeout=0.4)
            except asyncio.TimeoutError:
                # Sync has real work to do — tell the user instead of stalling silently
                with messages_container:
                    with ui.row().classes("justify-start w-full items-center gap-2") as _sync_row:
                        ui.spinner(size="xs").classes("pb-accent-text")
                        ui.label(_("📓 Synchronizing vault …")).classes(
                            "text-xs pb-accent-text"
                        )
                await _scroll_bottom()
                try:
                    await _sync_task
                except Exception:
                    pass  # vault sync failure must never block the chat turn
                _sync_row.delete()
            except Exception:
                pass  # vault sync failure must never block the chat turn

        # Inject pinned-doc context into LLM messages without polluting stored history
        # Notes framed as notes, neighbours of one role joined (an edited
        # conversation can have two questions in a row) — services/chat_edit.
        llm_messages = chat_edit.for_model(_s["messages"])
        if _s.get("finding_ctx"):
            _fc = _s["finding_ctx"]
            llm_messages[-1] = {
                "role": "user",
                "content": (
                    "[The user opened this chat from a PaperlessBrain finding. The finding is "
                    "the system's own note, not evidence: cite the documents it names, never "
                    "the finding. " + _CTX_READ_ONLY + "]\n<finding>\n# " + _fc["title"] + "\n\n"
                    + _fc["text"][:FINDING_CTX_CHARS] + "\n</finding>\n\n"
                    + llm_messages[-1]["content"]
                ),
            }
        if _s.get("dossier_ctx"):
            _dc = _s["dossier_ctx"]
            llm_messages[-1] = {
                "role": "user",
                "content": (
                    "[The user is looking at this PaperlessBrain dossier. It is the system's own "
                    "summary — a map, not evidence: use its document ids to decide what to read, "
                    "cite the documents, never the dossier. " + _CTX_READ_ONLY + "]\n<dossier>\n# " + _dc["title"] + "\n\n"
                    + _dc["text"][:FINDING_CTX_CHARS] + "\n</dossier>\n\n"
                    + llm_messages[-1]["content"]
                ),
            }
        if _s.get("overview_ctx"):
            # Built fresh every turn: the inbox changes while the user chats.
            from app_ui.findings_view import overview_context_text

            try:
                _ov = overview_context_text(_turn_username)
            except Exception:  # noqa: BLE001 — the overview must never cost the answer
                _log.warning("findings overview for the chat failed", exc_info=True)
                _ov = ""
            if _ov:
                llm_messages[-1] = {
                    "role": "user",
                    "content": (
                        "[The user is looking at the overview of their PaperlessBrain findings. "
                        "Findings and dossiers are the system's own notes — a map, not evidence: "
                        "use their document ids to decide what to read, cite the documents, never "
                        "a finding or dossier. " + _CTX_READ_ONLY + "]\n<findings_overview>\n"
                        + _ov[:FINDING_CTX_CHARS] + "\n</findings_overview>\n\n"
                        + llm_messages[-1]["content"]
                    ),
                }
        if _s["pinned_docs"]:
            _pin_prefix = (
                "[Angeheftete Dokumente: "
                + ", ".join(f'#{d["id"]} "{d["title"]}"' for d in _s["pinned_docs"])
                + "]\n\n"
            )
            llm_messages[-1] = {
                "role": "user",
                "content": _pin_prefix + llm_messages[-1]["content"],
            }

        # Create assistant bubble with streaming label
        streaming_label: list = [None]
        status_badge: list = [None]
        bubble: list = [None]
        foot: list = [None]       # the bubble's footer row
        menu_slot: list = [None]  # where the "…" menu goes when the answer is done
        busy_dots: list = [None]  # animated in the footer for the whole turn

        with messages_container:
            with ui.row().classes("justify-start w-full"):
                with ui.element("div").classes("chat-bubble").style(
                    "background:var(--c-surface);border-radius:0 12px 12px 12px;"
                    "padding:10px 14px;max-width:85%;min-width:0;font-size:0.875rem;color:var(--c-text-2);"
                    "display:flex;flex-direction:column;gap:6px;"
                ) as b:
                    bubble[0] = b
                    # The live steps (`_live_steps`), while the loop works; the busy
                    # dots are in the footer. Gone when the answer is done.
                    status_badge[0] = ui.html("", sanitize=False).style("display:none;")
                    streaming_label[0] = ui.markdown(
                        "", sanitize=False, extras=_MD_EXTRAS
                    ).classes("chat-md")
                    # Footer: the tool history button from the first moment (the
                    # history grows while the model works); the "…" menu joins it
                    # on the left once the answer is finished.
                    with ui.row().classes("justify-end items-center w-full mt-1 gap-1 no-wrap") as _f:
                        foot[0] = _f
                        # Busy until the answer is finished: the dots at the top
                        # give way to the tool label at the first tool call.
                        busy_dots[0] = ui.html(
                            '<div class="typing-dots"><span></span><span></span><span></span></div>',
                            sanitize=False).classes("mr-auto")
                        menu_slot[0] = ui.row().classes("items-center gap-1 no-wrap")

        await _scroll_bottom()
        await asyncio.sleep(0)

        accumulated = [""]
        if _u and not _embed and _s.get("conv_id"):
            _LIVE_TURNS[_u] = {"conv_id": _s["conv_id"], "acc": accumulated,
                                      "state": _s, "done": False}

        def _build_display() -> str:
            # Pictures stream in as the tools return, so they show up while the
            # answer is still being written; on finish they become part of the
            # stored message text (below), which is what makes them survive a reload.
            return escape_intraword_underscores(
                rich_captions(with_images(accumulated[0], _shown_images, _))
            )

        _iter = [1]
        _tool_calls = [0]  # actual tool invocations, ≥ _iter when calls run in parallel
        # TODO i18n-plural
        _calls_lbl = _("{n} calls")
        _tool_trace: list[dict] = []
        _model_calls: list[dict] = []  # ModelCallEvent per model request, for the tool history
        _transcript: list = [None]     # TranscriptEvent: what the model was sent, for the download
        _thinking_by_round: dict[int, str] = {}  # the model's thinking per round, for the tool history
        _shown_images: list[ImageDisplayEvent] = []  # show_document_image, in call order

        # The tool history, live: it holds the lists above and redraws itself
        # (when open) as events arrive.
        # One record per answer: the live bubble, a /chat page opened again
        # mid-turn (`_adopt_live`) and the stored answer after a reload all show
        # its history (`tool_trace.keep`, process memory only).
        from app_ui import tool_trace as _tt

        _trace_rec = {"trace": _tool_trace, "calls": _model_calls, "transcript": _transcript,
                      "thinking": _thinking_by_round, "answer": accumulated, "prompt": [],
                      "model": _s.get("chat_model_name", ""), "question": _question,
                      "iteration": 0, "done": False}
        _live_entry = _LIVE_TURNS.get(_u) if _u else None
        if _live_entry is not None and _live_entry.get("state") is _s:
            _live_entry["trace_rec"] = _trace_rec
        with bubble[0]:
            _tv = _tt.view_for(_trace_rec)
        with foot[0]:
            _tv_btn = ui.button(icon="info_outline", color=None, on_click=_tv.open).props(
                "flat dark dense round").classes("text-gray-600").tooltip(_("Behind the answer"))

        # The live steps at the top of the bubble: the current one at the bottom
        # with a spinner, the three before it above, done and fading (the oldest barely) — stations on
        # one line. Only tool calls are stations of their own, numbered as the turn's calls: "Thinking"
        # holds the next number and turns into the tool call it leads to (or into "Writing the
        # answer", which has none). Only while the loop works; the history keeps everything.
        _live_steps: list[dict] = []

        def _render_steps() -> None:
            meta = _("Round {n}").format(n=_iter[0]) + " · " + _calls_lbl.format(n=_tool_calls[0])
            status_badge[0].set_content(live_steps_html(_live_steps, meta))
            status_badge[0].style("display:block;")

        def _set_status(label: str, hint: str = "", kind: str = "tool") -> None:
            if push_live_step(_live_steps, label, hint, kind):
                _render_steps()

        def _step_finished() -> None:
            if _live_steps and not _live_steps[-1]["done"]:
                _live_steps[-1]["done"] = True
                _render_steps()

        def _tv_update() -> None:
            try:
                with bubble[0]:
                    _tv.update()
            except Exception:  # noqa: BLE001 — the history must never cost the answer
                _log.warning("tool history update failed", exc_info=True)

        backend = _reg_backends.get(
            _s["chat_model_name"],
            next(iter(_reg_backends.values())) if _reg_backends else None,
        )
        if backend is None:
            # Reachable only if the registry emptied mid-turn (model deleted in
            # another tab). do_send has already switched the button to "stop" and
            # rendered the user bubble, so both have to be undone here — leaving
            # them is what made this look like a request hanging forever.
            ui.notify(_("No model configured — please set one up in Settings > AI Models."), type="negative")
            _s["running"] = False
            send_btn.props(remove="icon=stop color=red")
            send_btn.props(add="icon=send color=primary")
            _update_sync_block()
            return

        _username = ng_app.storage.user.get("paperless_user") or ""
        # The language the user actually wrote in decides the answer language;
        # the UI language is only the fallback when the message is too short to
        # tell. Resolved here so both the system prompt and the post-tool
        # reminder name the same language.
        # A short follow-up ("und #937?") keeps the conversation's language,
        # and "antworte auf Deutsch" beats the language the request is written in.
        _lang = conversation_language(
            text,
            _earlier_user,
            default=get_pref("language", DEFAULT_LANG),
        )
        # Build the prompt from only the ACTIVE tool groups — the model is never
        # told to use a tool that was filtered out of its tool list.
        _exp = _expert()
        try:
            # Skills loaded with use_skill in earlier turns: their bodies came
            # in a tool result, and the history keeps only answer text.
            _loaded_skills = {n for _m in (_s.get("turn_meta") or {}).values()
                              for n in (_m.get("skills") or [])}
            _te = await _expert_prompt.for_turn(
                _username, get_session_token() or "", _exp,
                ctx_window=int(_s.get("context_window") or _get_model_ctx_win() or 0),
                loaded_skills=_loaded_skills, _=_, pooled=not _embed,
            )
        except Exception:  # skills/briefing are extras; the turn still runs
            _log.warning("expert prompt blocks failed", exc_info=True)
            _te = _expert_prompt.TurnExpert(personality=_exp.personality or "")
        # The scope narrows every document tool of this turn (expert_scope),
        # and the user's source tag narrows it further (services/source_tag).
        _current_scope.set(_pooled(None if _exp.builtin else _exp.scope))
        _current_skills.set(_te.skills)
        _system = build_system_prompt(
            _active_groups(),
            _username,
            _lang,
            custom_instructions=_te.personality,
            archive_language=get_archive_language(),
            expert_blocks=_te.blocks,
        )

        def _host_starting_hint() -> asyncio.Task | None:
            """A local model's host may be asleep behind a wake-on-request
            proxy, which holds the request while the host boots. Say so instead
            of a silent wait: right away when `/proxy/status` reports
            asleep/waking, after ~5 s without output from a plain server, never
            when the proxy says the host is up (then it is the prompt being
            read). The caller cancels it at the model's first output — not at
            the round's start, which comes before the request is even sent."""
            m = next((m for m in _reg_models if m["name"] == _s["chat_model_name"]), None)
            if not m or m.get("backend") == "anthropic" or m.get("lane") != "local":
                return None
            import time as _time

            from services import model_host

            async def _hint() -> None:
                started = _time.monotonic()
                st = await model_host.proxy_status(m.get("base_url", ""))
                if st and st.get("host") == "up":
                    return
                if not (st and st.get("host") in ("asleep", "waking")):
                    await asyncio.sleep(max(0.0, 5.0 - (_time.monotonic() - started)))
                while True:
                    activity_label.set_text(_("The model host is starting… {s} s").format(
                        s=int(_time.monotonic() - started)))
                    activity_row.set_visibility(True)
                    await asyncio.sleep(1)

            return asyncio.create_task(_hint())

        async def _require_local_host() -> None:
            """A local model whose endpoint accepts no connection at all — a plain
            Ollama on a machine that is off — fails now, with its name, instead
            of after the connect timeout behind "The model host is starting…".
            A wake-on-request proxy always accepts, so a sleeping host behind
            one still gets woken."""
            m = next((m for m in _reg_models if m["name"] == _s["chat_model_name"]), None)
            if not m or m.get("backend") == "anthropic" or m.get("lane") != "local":
                return
            from services import model_host

            if not await model_host.reachable(m.get("base_url", "")):
                raise UserFacingError(_(
                    "The model host {host} does not answer. Switch it on, or pick another model "
                    "for this chat.").format(host=_host_label(m.get("base_url", ""))))

        _turn_tools = _active_tools(use_skill=_te.needs_use_skill)
        # The part of every request that is not the stored conversation: the
        # system prompt, the tool definitions and this turn's context prefixes.
        _s["ctx_base_chars"] = (
            len(_system) + len(json.dumps(_turn_tools, ensure_ascii=False))
            + max(0, sum(len(str(m.get("content", ""))) for m in llm_messages)
                  - sum(len(str(m.get("content", ""))) for m in _s["messages"])))
        _update_context_progress()
        try:
            _trace_rec["prompt"].extend(_prompt_parts(_system, _te, _exp, llm_messages, _turn_tools))
            _tv_update()
        except Exception:  # noqa: BLE001 — the history must never cost the answer
            _log.warning("prompt parts for the tool history failed", exc_info=True)
        _starting = _host_starting_hint()
        # Stop while nothing arrives (a request held by the host, a model that
        # never answers) cancels the turn; see `_request_stop`.
        _s["turn_task"] = asyncio.current_task()
        _turn_t0 = time.monotonic()
        _log.info("[chat-turn] %s conv=%s start model=%s", _username, _s.get("conv_id"),
                  _s.get("chat_model_name"))
        _s["last_event_at"] = time.monotonic()
        _s["in_tool"] = False
        try:
            await _require_local_host()
            async for event in backend.run_turn(
                llm_messages,
                _system,
                None,  # the model's own sampling settings (services/sampling.py)
                tools=_turn_tools,
                max_iterations=_s["max_iterations"],
                answer_language=_lang,
            ):
                # Only output from the model ends the "host is starting" wait:
                # the round's start, the transcript and retrieval events come
                # before or beside the request and say nothing about the host.
                _s["last_event_at"] = time.monotonic()
                if _starting is not None and isinstance(
                        event, (ThinkingEvent, TextTokenEvent, ToolCallEvent, ModelCallEvent, DoneEvent)):
                    _starting.cancel()
                    _starting = None
                    activity_row.set_visibility(False)
                if _s["stop_requested"]:
                    break
                if isinstance(event, ThinkingEvent):
                    # "Thinking" shows once the model actually thinks, not while
                    # its host boots or the request waits in a proxy.
                    if not (_live_steps and _live_steps[-1]["label"] == _("💭 Thinking …")) and not accumulated[0]:
                        _set_status(_("💭 Thinking …"), kind="think")
                    _thinking_by_round[_iter[0]] = _thinking_by_round.get(_iter[0], "") + event.text
                    _tv_update()

                elif isinstance(event, TextTokenEvent):
                    if not accumulated[0]:
                        _set_status(_("✍️ Writing the answer …"), kind="write")
                    accumulated[0] += event.text
                    streaming_label[0].set_content(_build_display())
                    messages_scroll.scroll_to(percent=1.0)
                    await asyncio.sleep(0)

                elif isinstance(event, IterationEvent):
                    _iter[0] = event.iteration
                    _tv.iteration = _trace_rec["iteration"] = event.iteration
                    _tv_update()

                elif isinstance(event, ToolCallEvent):
                    _s["in_tool"] = True
                    _tool_calls[0] += 1
                    _tool_trace.append(
                        {
                            "iter": _iter[0],
                            "name": event.tool_name,
                            "label": event.label,
                            "input": event.tool_input,
                            "output": "",
                        }
                    )
                    _set_status(event.label, _activity_hint(event.tool_name, event.tool_input))
                    _tv_update()
                    await asyncio.sleep(0)

                elif isinstance(event, ToolResultEvent):
                    _s["in_tool"] = False
                    if _tool_trace:
                        # "output" stays capped: provenance, web links and skills
                        # read it, and did so at this length. The dialog and the
                        # download show the whole result.
                        _tool_trace[-1]["output"] = event.tool_output[:2000]
                        _tool_trace[-1]["output_full"] = event.tool_output
                        _tool_trace[-1]["duration_ms"] = event.duration_ms
                        _tv_update()
                    _step_finished()
                    # Every tool of the round is back: the model works now, not
                    # the last tool ("Calculating …" stayed up for the answer).
                    if all(t.get("duration_ms") is not None for t in _tool_trace if t["iter"] == _iter[0]):
                        _set_status(_("💭 Thinking …"), kind="think")

                elif isinstance(event, ModelCallEvent):
                    _model_calls.append(dataclasses.asdict(event))
                    _tv_update()

                elif isinstance(event, TranscriptEvent):
                    _transcript[0] = event

                elif isinstance(event, DocsRetrievedEvent):
                    if event.merge:
                        _merge_doc_hits(event.results)
                    else:
                        _rs["last_results"] = event.results
                    _render_results(activate="docs", pulse=True)
                    await asyncio.sleep(0)

                elif isinstance(event, VaultNotesRetrievedEvent):
                    _rs["vault_results"] = event.notes
                    _render_results(activate="vault", pulse=True)
                    await asyncio.sleep(0)

                elif isinstance(event, BrainFactsRetrievedEvent):
                    _rs["brain_results"] = event.facts
                    _render_results(activate="brain", pulse=True)
                    await asyncio.sleep(0)

                elif isinstance(event, WebResultsRetrievedEvent):
                    _seen_urls = {w.url for w in _rs["web_results"]}
                    _rs["web_results"].extend(
                        w for w in event.results if w.url not in _seen_urls
                    )
                    _render_results(activate="web", pulse=True)
                    await asyncio.sleep(0)

                elif isinstance(event, ImageDisplayEvent):
                    _key = (event.doc_id, event.page, event.index)
                    if _key not in {(e.doc_id, e.page, e.index) for e in _shown_images}:
                        _shown_images.append(event)
                        streaming_label[0].set_content(_build_display())

                elif isinstance(event, OffloadEvent):
                    # Slow because the model does not fit the GPU — not the
                    # connection. Said once per turn, while it still matters.
                    # The turn runs as a background task, which has no UI slot:
                    # a bare ui.notify raised and ended the answer.
                    try:
                        with messages_container:
                            ui.notify(
                                _("{model} runs partly on the CPU of its host ({pct} %), which makes it slow: "
                                  "{others} also take room in the GPU's memory. Unloading them makes it faster.").format(
                                    model=event.model, pct=event.cpu_percent, others=", ".join(event.others)),
                                type="warning", timeout=12000, multi_line=True)
                    except Exception:  # noqa: BLE001 — a hint must never cost the answer
                        _log.warning("offload notice could not be shown", exc_info=True)

                elif isinstance(event, DoneEvent):
                    status_badge[0].style("display:none;")
                    activity_row.set_visibility(False)
                    if event.input_tokens:
                        _s["total_tokens"] += event.input_tokens
                        _s["current_ctx_tokens"] = event.input_tokens
                    if event.context_window:
                        _s["context_window"] = event.context_window
                    _update_context_progress()

        except asyncio.CancelledError:
            if not _s.get("stop_cancel"):
                raise
            # The user's stop, not a shutdown: the turn ends like a stop.
            asyncio.current_task().uncancel()
            _s["stop_requested"] = True

        except Exception as e:
            error_text = _turn_error_text(e, _)
            accumulated[0] = accumulated[0] or error_text
            streaming_label[0].set_content(escape_intraword_underscores(accumulated[0]))

        finally:
            _s["turn_task"] = None
            _s["stop_cancel"] = False
            # What the user should have seen: an answer that streamed to a page
            # whose socket was gone shows up here as chars > 0, client gone.
            try:
                _connected = bool(messages_container.client.has_socket_connection)
            except Exception:  # noqa: BLE001
                _connected = None
            _log.info("[chat-turn] %s conv=%s end after %.1f s: %d chars, stopped=%s, page connected=%s",
                      _username, _s.get("conv_id"), time.monotonic() - _turn_t0, len(accumulated[0] or ""),
                      _s["stop_requested"], _connected)
            if _starting is not None:
                _starting.cancel()
            status_badge[0].style("display:none;")
            try:
                busy_dots[0].delete()
            except Exception:  # noqa: BLE001 — the page may be gone; the answer is stored below
                pass
            activity_row.set_visibility(False)
            _personal_now: dict = {}
            if _shown_images:
                accumulated[0] = with_images(accumulated[0], _shown_images, _)
            if accumulated[0]:
                # [^Cleveland Clinic] → a link to the page a web tool returned.
                try:
                    accumulated[0] = web_citations.link_web_refs(accumulated[0], _tool_trace)
                except Exception as exc:
                    _log.warning("web citation linking failed: %s", exc)
                # ![…](url) of a picture web_page_images listed → the app's own
                # route; any other external picture → its description only.
                try:
                    from services import web_images

                    accumulated[0] = web_images.link_images(accumulated[0], _username, _tool_trace)
                except Exception as exc:
                    _log.warning("web picture linking failed: %s", exc)
                # A marker behind a fact from another page of the same document
                # is pointed at that page before the answer is stored.
                try:
                    accumulated[0] = await asyncio.to_thread(
                        citations.repair_pages, accumulated[0])
                except Exception as exc:
                    _log.warning("citation page repair failed: %s", exc)
                # [^mail-…] / [^cal-…]: kept only for an item a tool returned
                # (this turn or earlier in the conversation); the rest removed.
                try:
                    accumulated[0], _personal_now = personal_refs.resolve(
                        accumulated[0], _username, _tool_trace, _personal_records())
                except Exception as exc:
                    _log.warning("email/calendar reference check failed: %s", exc)
                    _personal_now = {}
            if not accumulated[0] and not _s["stop_requested"]:
                # Not saved: it is no answer. But an empty bubble looks like a hang.
                streaming_label[0].set_content(
                    "*" + _("The model ended without an answer. Please send your message again.") + "*"
                )
            if accumulated[0]:
                await _resolve_vault_wiki_links(
                    accumulated[0], _rs.setdefault("vault_index", {}), _username
                )
                # What the answer rests on, from this turn's tool log — kept so
                # "Save to dossier" names real sources, after a reload too.
                try:
                    _prov = _dossier_merge.provenance(
                        accumulated[0], _tool_trace, model=_s.get("chat_model_name", ""),
                        expert="" if _exp.builtin else _exp.name,
                    )
                except Exception:
                    _log.warning("provenance failed", exc_info=True)
                    _prov = {}
                # Every document a tool returned — what the answer's facts may
                # be checked against (services/fact_check).
                _read = _dossier_merge.returned_ids(_tool_trace)
                if _read:
                    _prov["read"] = _read
                _loaded_now = _skills_mod.loaded_names(_tool_trace)
                if _loaded_now:
                    _prov["skills"] = _loaded_now
                if _personal_now:
                    _prov["personal"] = _personal_now
                    # Hard facts against the text the tool showed — checked now,
                    # stored as positions; the email's text is not kept.
                    try:
                        _pf = personal_refs.verify_facts(accumulated[0], {
                            r: personal_refs.recalled_text(_username, r) for r in _personal_now})
                    except Exception:
                        _log.warning("email/calendar fact check failed", exc_info=True)
                        _pf = []
                    if _pf:
                        _prov["personal_facts"] = _pf
                streaming_label[0].set_content(
                    _inject_doc_links(
                        accumulated[0],
                        _rs.get("vault_index"),
                        await _resolve_cite_titles([accumulated[0]]),
                        facts=await asyncio.to_thread(_facts_for, accumulated[0], _prov),
                        personal={**_personal_records(), **_personal_now},
                    )
                )
                _s["messages"].append({"role": "assistant", "content": accumulated[0]})
                if _prov:
                    _prov["_unsaved"] = True
                    _s["turn_meta"][len(_s["messages"]) - 1] = _prov
                _update_context_progress()  # re-estimate now that assistant msg is in history
            _md_raw = accumulated[0]

            # ── Footer: the "…" menu joins the tool history button ──
            _tv.running = False
            _trace_rec["done"] = True
            _tv_update()
            if (_s.get("conv_id") and (_tool_trace or _model_calls) and _s["messages"]
                    and _s["messages"][-1].get("role") == "assistant"):
                _tt.keep((_u, _s["conv_id"], len(_s["messages"]) - 1), _trace_rec)
            if not (_tool_trace or _model_calls) and not _tv_btn.is_deleted:
                # A stopped turn may have cleared the bubble around it already.
                try:
                    _tv_btn.delete()
                except ValueError:
                    pass
            if _md_raw:
                with menu_slot[0]:
                    _answer_menu(len(_s["messages"]) - 1, bubble[0], _md_raw, inline=True)

            send_btn.props(add="icon=send color=primary")
            _s["running"] = False
            _s["stop_requested"] = False
            _persist_turn(_turn)
            messages_scroll.scroll_to(percent=1.0)

    def _adopt_live(live: dict) -> None:
        """Show a turn another (left) /chat page is still running: its
        conversation, plus the answer as it streams. When it is done, the
        conversation is reloaded from the store — the answer with its sources."""
        _load_conv(live["conv_id"])
        _s["adopted"] = live
        send_btn.props(add="icon=stop color=red")
        with messages_container:
            with ui.row().classes("justify-start w-full"):
                with ui.element("div").classes("chat-bubble").style(
                    "background:var(--c-surface-3); border-radius:0 12px 12px 12px;"
                    "padding:10px 14px; max-width:85%;min-width:0; font-size:0.875rem; color:var(--c-text-2);"
                    "display:flex; flex-direction:column; gap:6px;"
                ):
                    with ui.row().classes("items-center gap-2"):
                        ui.spinner(size="xs").classes("pb-accent-text")
                        ui.label(_("The answer is still being written …")).classes("text-xs pb-accent-text")
                    live_md = ui.markdown("", sanitize=False, extras=_MD_EXTRAS).classes("chat-md")
                    # The turn's history, still growing — the same record the
                    # page that started the turn shows.
                    _rec = live.get("trace_rec")
                    live_tv = _tool_trace_mod.view_for(_rec) if _rec else None
                    if live_tv is not None:
                        with ui.row().classes("justify-end w-full"):
                            ui.button(icon="info_outline", color=None, on_click=live_tv.open).props(
                                "flat dark dense round").classes("text-gray-600").tooltip(_("Behind the answer"))
        _scroll_bottom_later()
        seen = [""]

        def _tick() -> None:
            if live_tv is not None and _rec is not None:
                live_tv.running = not _rec.get("done")
                live_tv.iteration = _rec.get("iteration", 0)
                live_tv.update()
            text = live["acc"][0] or ""
            if text != seen[0] and not live_md.is_deleted:
                seen[0] = text
                live_md.set_content(escape_intraword_underscores(text))
                messages_scroll.scroll_to(percent=1.0)
            if not live["done"]:
                return
            live_timer.deactivate()
            _s.pop("adopted", None)
            send_btn.props(remove="icon=stop color=red")
            send_btn.props(add="icon=send color=primary")
            if _s.get("conv_id") == live["conv_id"]:
                _load_conv(live["conv_id"])
                try:
                    _cstore["chat_history"] = list(_s["messages"])
                except Exception:
                    pass
            _refresh_history_list()

        live_timer = ui.timer(0.5, _tick)

    # ── Restore or initialize chat ────────────────────────────────────────────
    # Per-user setting: open the last conversation (default) or a fresh one.
    # "Last" means this browser's open chat, else the user's most recent
    # conversation — so a second device opens where the first one left off.
    if _embed and dossier:
        # The dock: this dossier's latest conversation — as long as it is with
        # the dossier's expert. A conversation with another one (the default
        # was changed since) stays in the history; a fresh one starts.
        _ctx_key = f"dossier:{dossier}"
        _want_expert = expert if expert in _known_experts else _experts_mod.default_id(_username)
        _s["dock_expert"] = _want_expert
        _dconv = next((c for c in _chat_hist.list_conversations(_username)
                       if c.get("context") == _ctx_key), None) if _username else None
        if _dconv and (_dconv.get("expert_id") or _experts_mod.UNIVERSAL_ID) != _want_expert:
            _dconv = None
        if _dconv:
            _cstore["chat_conv_id"] = _dconv["id"]
            _load_conv(_dconv["id"])
        else:
            _set_dossier_ctx(dossier)
            _cstore["chat_fresh"] = True
            _apply_expert(_want_expert)
        if _s.get("dossier_ctx") is None:
            _set_dossier_ctx(dossier)
    if _embed and overview and not dossier and not finding:
        # The dock on the findings overview: the latest overview conversation
        # (with the user's default expert), else a new one.
        _want_expert = _experts_mod.default_id(_username)
        _s["dock_expert"] = _want_expert
        _oconv = next((c for c in _chat_hist.list_conversations(_username)
                       if c.get("context") == OVERVIEW_CTX), None) if _username else None
        if _oconv and (_oconv.get("expert_id") or _experts_mod.UNIVERSAL_ID) != _want_expert:
            _oconv = None
        if _oconv:
            _cstore["chat_conv_id"] = _oconv["id"]
            _load_conv(_oconv["id"])
        else:
            _cstore["chat_fresh"] = True
            _apply_expert(_want_expert)
        _set_overview_ctx(True)
    # A turn still running from before the user left /chat comes first,
    # whatever "open with" says: the user should see the answer arrive.
    _live = (_LIVE_TURNS.get(_username) if _username and not _embed
             and not (conv or dossier or expert or finding) else None)
    if _live is not None and (_live["done"] or _live.get("state") is _s):
        _live = None
    if _live is not None:
        _adopt_live(_live)
    else:
        if get_pref("chat_on_open", "last") == "new" and not _embed:
            for _k in ("chat_history", "chat_token_count", "chat_context_window", "chat_conv_id", "chat_fresh"):
                _cstore.pop(_k, None)
        _saved = _cstore.get("chat_history") or []
        _latest = None
        if (
            not _saved
            and _username
            and get_pref("chat_on_open", "last") == "last"
            and not _cstore.get("chat_fresh")
            and not _embed
        ):
            _convs = _chat_hist.list_conversations(_username)
            _latest = _convs[0]["id"] if _convs else None
        if _latest:
            _load_conv(_latest)
            messages_scroll.scroll_to(percent=1.0)
        elif _saved:
            _s["messages"] = list(_saved)
            _s["total_tokens"] = _cstore.get("chat_token_count", 0)
            _s["context_window"] = _cstore.get("chat_context_window", 0)
            _s["ctx_base_chars"] = _cstore.get("chat_ctx_base", 0)
            _s["current_ctx_tokens"] = _s["total_tokens"]
            # Restore conv_id so messages are linked to existing conversation, not new
            _stored_conv_id = _cstore.get("chat_conv_id")
            if _stored_conv_id and _username:
                _known_ids = {c["id"] for c in _chat_hist.list_conversations(_username)}
                if _stored_conv_id in _known_ids:
                    _s["conv_id"] = _stored_conv_id
                    _s["turn_meta"] = _chat_hist.load_turn_meta(_stored_conv_id, _username)
                    _apply_expert((_chat_hist.get_conversation(_stored_conv_id, _username) or {}).get("expert_id")
                                  or _experts_mod.UNIVERSAL_ID)
            with messages_container:
                for _mi, _msg in enumerate(_s["messages"]):
                    _render_stored_msg(_msg, _mi)
                _fill_titles_later(_s["messages"])
            _update_context_progress()
            messages_scroll.scroll_to(percent=1.0)
        elif not (_embed and _s["messages"]):
            with messages_container:
                _welcome_msg()
    if conv and not _embed and _username:
        # "Continue in the full chat" from the findings dock: that conversation.
        if conv != _s.get("conv_id") and any(c["id"] == conv for c in _chat_hist.list_conversations(_username)):
            _load_conv(conv)
            messages_scroll.scroll_to(percent=1.0)
        ui.run_javascript("history.replaceState(null, '', '/chat')")
    elif dossier and not _embed:
        # The dock had no conversation yet: a new one about the dossier.
        _new_conv()
        _set_dossier_ctx(dossier)
        ui.run_javascript("history.replaceState(null, '', '/chat')")
    if expert in _known_experts and not _embed and expert != _s.get("expert_id"):
        # "Chat with this expert" from /experts: a new conversation with it.
        _new_conv()
        _switch_expert(expert)
    if expert and not _embed:
        ui.run_javascript("history.replaceState(null, '', '/chat')")
    if finding and proactive_enabled():
        # "Chat about this" on a finding: a new conversation, its documents pinned.
        from proactive import findings as _findings

        _f = _findings.get(_username, finding)
        if _f is not None and _embed:
            # The dock: the finding's own conversation — its latest one, if it
            # is with the expert the dock opens with — else a fresh one. A
            # reload of the frame must come back to it: NiceGUI reloads a page
            # whose socket timed out on reconnect (a phone back from standby on
            # a train), and a fresh conversation there was an empty dock.
            # Its documents are not pinned — pins are the user's, kept across
            # every chat, and each finding of the inbox left its documents
            # behind. The finding's text (with its document references) is the
            # context.
            _want = _s.get("dock_expert") or _experts_mod.default_id(_username)
            _fconv = next((c for c in _chat_hist.list_conversations(_username)
                           if c.get("context") == f"finding:{finding}"), None) if _username else None
            if _fconv and (_fconv.get("expert_id") or _experts_mod.UNIVERSAL_ID) == _want:
                _cstore["chat_conv_id"] = _fconv["id"]
                _load_conv(_fconv["id"])
                messages_scroll.scroll_to(percent=1.0)
            else:
                _new_conv()
        elif _f is not None:
            _new_conv()
            async def _title(d: int) -> str:
                try:
                    return (await _scoped_pl().get_document(d)).title
                except Exception:
                    return ""  # no access or gone: not pinned

            _new = [d for d in _f.doc_ids if d not in _pinned_ids()]
            for _d, _t in zip(_new, await asyncio.gather(*(_title(d) for d in _new))):
                if _t:
                    _s["pinned_docs"].append({"id": _d, "title": _t})
            _sync_pin_storage()
        _set_finding_ctx(finding)
        if not _embed:
            # A reload must not start yet another conversation. Never in the
            # dock: its frame reloads to its own URL, and `/chat` there was the
            # full chat with the app header, in a frame the findings page sized.
            ui.run_javascript("history.replaceState(null, '', '/chat')")
    else:
        _set_finding_ctx(_cstore.get("chat_finding"))
    _refresh_pinned_chips()
    _refresh_history_list()


    # ── History drawer drag-resize ────────────────────────────────────────────
    ui.add_head_html("""<script>
(function initHistResize() {
    function setup() {
        var handle = document.querySelector('.chat-hist-resize');
        var drawer = document.querySelector('.chat-history-drawer');
        if (!handle || !drawer) { setTimeout(setup, 600); return; }
        var dragging = false;
        var root = document.documentElement;
        function setW(x) {
            var w = Math.max(180, Math.min(420, x));
            root.style.setProperty('--hist-w', w + 'px');
            return w;
        }
        try { var saved = parseInt(localStorage.getItem('pb_hist_w') || '', 10); if (saved) setW(saved); } catch (e) {}
        function keep() {
            try { localStorage.setItem('pb_hist_w', String(parseInt(getComputedStyle(root).getPropertyValue('--hist-w'), 10))); } catch (e) {}
        }
        handle.addEventListener('mousedown', function(e) {
            dragging = true;
            handle.classList.add('dragging');
            document.body.classList.add('pb-hist-dragging');
            document.body.style.cursor = 'col-resize';
            document.body.style.userSelect = 'none';
            e.preventDefault();
        });
        document.addEventListener('mousemove', function(e) {
            if (dragging) setW(e.clientX);
        });
        document.addEventListener('mouseup', function() {
            if (dragging) {
                dragging = false;
                handle.classList.remove('dragging');
                document.body.classList.remove('pb-hist-dragging');
                document.body.style.cursor = '';
                document.body.style.userSelect = '';
                keep();
            }
        });
        handle.addEventListener('touchmove', function(e) {
            setW(e.touches[0].clientX);
            e.preventDefault();
        }, {passive: false});
        handle.addEventListener('touchend', keep);
    }
    setTimeout(setup, 400);
})();
</script>""")

    # ── Desktop: results panel open (a phone keeps it closed); a wide screen
    # docks the history drawer beside the chat and reopens it if the user
    # left it open (pref `chat_hist_open`). ─────────────────────────────────
    try:
        await ui.context.client.connected()
        _screen = await ui.run_javascript(
            "[window.matchMedia('(min-width:768px)').matches,"
            " window.matchMedia('(min-width:1024px)').matches, window.innerHeight]", timeout=3.0
        )
        _is_desktop, _is_wide = (bool(_screen[0]), bool(_screen[1])) if isinstance(_screen, list) else (False, False)
        if isinstance(_screen, list) and len(_screen) > 2 and isinstance(_screen[2], (int, float)):
            _s["view_h"] = int(_screen[2])  # how many conversation rows the drawer holds
        if _is_desktop:
            _set_docs_visible(True)
        _s["hist_dock"] = _is_wide
        if _is_wide and not _embed and get_pref("chat_hist_open", False):
            _set_history_visible(True)
        elif _s.get("history_visible"):
            _refresh_history_list()
    except Exception:
        pass
