"""Pictures from ``show_document_image`` as part of a chat answer.

The tool only emits an event; this turns the events of one turn into Markdown
appended to the answer. Markdown rather than HTML because the result becomes the
stored message: it is replayed to the model on the next turn, where an image
line reads as what it is, and it re-renders unchanged after a reload.
"""

import re
from typing import Callable

from services.doc_image_service import image_url

# Hard cap on pictures per answer. The tool description asks for at most 3; a
# model that ignores it must not be able to fill the screen with pages.
MAX_IMAGES_PER_ANSWER = 6

# Characters that would end the alt text, start a link or become a document
# link (#123) inside it.
_ALT_UNSAFE = re.compile(r"[\[\]()#*_`<>|]")


def with_images(text: str, shown: list, _: Callable[[str], str]) -> str:
    """``text`` with one image block per shown picture appended.

    ``shown`` holds ImageDisplayEvents in call order. A picture whose URL is
    already in the text is not added twice. The caption line carries ``#ID``,
    which the chat's link injection turns into the usual document link.
    """
    blocks = []
    for ev in (shown or [])[:MAX_IMAGES_PER_ANSWER]:
        url = image_url(ev.doc_id, ev.page, ev.index)
        if url in (text or ""):
            continue
        alt = " ".join(_ALT_UNSAFE.sub(" ", ev.caption or "").split()) or _("Document page")
        where = _("#{doc}, page {page}").format(doc=ev.doc_id, page=ev.page)
        blocks.append(f'![{alt}]({url})\n<span class="chat-img-cap">{alt} · {where}</span>')
    if not blocks:
        return text
    return ((text or "").rstrip() + "\n\n" + "\n\n".join(blocks)).strip()


# The stored block: the picture, then its caption line "alt · #12, page 3".
_BLOCK_RE = re.compile(
    r"(!\[[^\]]*\]\(/api/doc-image/(\d+)/(\d+)(?:\?i=(\d+))?\))\n"
    r'<span class="chat-img-cap">(.*?)</span>'
)


def rich_captions(text: str) -> str:
    """The caption lines of ``with_images`` as the chat shows them: the short
    description on one line with an expand control (the whole description is
    fetched on demand, `/api/doc-image-info`), and the place — "#12, page 3" —
    as a link that opens the page in the Source pane (``data-cite``, the
    citations' own handler), not the document dialog.

    Render time only: the stored message keeps the plain line, which reads as
    what it is when the model sees it again, and older answers get the same
    caption."""

    def _sub(m: re.Match) -> str:
        img, doc, page, idx, cap = m.groups()
        short, sep, where = cap.rpartition(" · ")
        if not sep:
            short, where = cap, ""
        # '#' as an entity: the document-link pass must leave the place alone.
        where = where.replace("#", "&num;")
        key = f"{doc}/{page}" + (f"/{idx}" if idx is not None else "")
        src = (f'<a href="#" class="pb-cap-src" data-cite="{doc}-{page}">{where}</a>'
               if where else "")
        return (f'{img}\n<span class="chat-img-cap" data-img="{key}">'
                f'<span class="pb-cap-t">{short}</span>'
                f'<a href="#" class="pb-cap-more" aria-expanded="false"></a>{src}</span>')

    return _BLOCK_RE.sub(_sub, text or "")
