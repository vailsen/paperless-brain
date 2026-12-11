"""Picture captions in the chat and the stop button's cancel."""

import asyncio
import time

from app_ui.chat_images import rich_captions, with_images
from services.chat_service import ImageDisplayEvent


def _id(s):
    return s


def test_caption_becomes_short_line_with_source_link():
    md = with_images("Answer.", [ImageDisplayEvent(doc_id=12, page=3, index=0, caption="Crack at the weld")], _id)
    out = rich_captions(md)
    assert '![Crack at the weld](/api/doc-image/12/3?i=0)' in out
    assert 'data-img="12/3/0"' in out
    assert '<span class="pb-cap-t">Crack at the weld</span>' in out
    # The place opens the Source pane at the page, and is no document link.
    assert 'data-cite="12-3">&num;12, page 3</a>' in out
    assert "#12" not in out.split("data-img")[1]


def test_a_whole_page_has_no_index():
    md = with_images("", [ImageDisplayEvent(doc_id=7, page=2, index=None, caption="Report – 2")], _id)
    assert 'data-img="7/2"' in rich_captions(md)


def test_text_without_pictures_is_unchanged():
    assert rich_captions("Plain *answer*.") == "Plain *answer*."


def test_stop_cancels_only_an_idle_turn():
    from app_ui.pages import chat

    async def run():
        async def turn():
            await asyncio.sleep(10)

        t = asyncio.ensure_future(turn())
        await asyncio.sleep(0)
        st = {"turn_task": t, "last_event_at": time.monotonic(), "in_tool": False}
        chat._request_stop(st)  # events just arrived: the flag only
        assert st["stop_requested"] and not t.cancelled() and not st.get("stop_cancel")
        st["in_tool"] = True
        st["last_event_at"] = time.monotonic() - 60
        chat._request_stop(st)  # a running tool is never cut off
        await asyncio.sleep(0)
        assert not t.done()
        st["in_tool"] = False
        chat._request_stop(st)  # nothing for a while: cancelled
        await asyncio.sleep(0)
        assert st["stop_cancel"] and t.cancelled()

    asyncio.run(run())
