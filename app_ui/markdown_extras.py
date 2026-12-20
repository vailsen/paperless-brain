"""How Markdown and formulas are rendered on screen — one setting for every view.

LaTeX is rendered as MathML (`latex2mathml`, the `latex` extra of markdown2):
the chat prompt and the extraction prompt both ask for `$…$` inline and
`$$…$$` on a line of its own. Exports (PDF, Word) do not render formulas yet:
WeasyPrint draws no MathML.
"""

from __future__ import annotations

import html
import logging
import re

log = logging.getLogger(__name__)

# ui.markdown default extras + LaTeX ($$...$$ → MathML via latex2mathml)
# `task_list`: "- [ ] foo" becomes a real checkbox instead of a bullet with
# literal brackets. Vault notes carry Obsidian task lines, and the model
# writes checklists back in the same syntax.
# cuddled-lists: models write a list right under a bold heading line, with no
# blank line in between — without it the items run on as one paragraph.
MD_EXTRAS = ["fenced-code-blocks", "tables", "latex", "task_list", "cuddled-lists", "strike"]

_BLOCK_RE = re.compile(r"\$\$([^$<]{1,2000}?)\$\$")
# Inline: no space inside the dollars at either end, and something only a
# formula has — a backslash command, ^, _, = or braces. "costs $5 and $10" is
# money, not mathematics (a document's own text may carry dollar prices).
_INLINE_RE = re.compile(r"(?<![\w$])\$(?!\s)([^$<\n]{1,300}?)(?<!\s)\$(?![\w$])")
_MATHY_RE = re.compile(r"\\[a-zA-Z]+|[\^_={}]")


def _mathml(latex: str, display: str) -> str | None:
    try:
        from latex2mathml.converter import convert

        return convert(latex, display=display)
    except Exception:  # noqa: BLE001 — an unparseable formula stays as written
        return None


def math_in_html(escaped: str) -> str:
    """Formulas in already-escaped text (a document's page text) as MathML.

    A formula a highlight mark runs through (a `<` inside) stays as written."""
    def block(m: re.Match) -> str:
        out = _mathml(html.unescape(m.group(1)).strip(), "block")
        return out if out else m.group(0)

    def inline(m: re.Match) -> str:
        body = html.unescape(m.group(1))
        if not _MATHY_RE.search(body):
            return m.group(0)
        out = _mathml(body, "inline")
        return out if out else m.group(0)

    return _INLINE_RE.sub(inline, _BLOCK_RE.sub(block, escaped or ""))
