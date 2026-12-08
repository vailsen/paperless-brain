"""Settings > Documents: the source tag (`services/source_tag.py`).

One tag from those the user can see in Paperless. Empty = every document the
user can open is a source, as before. A tag deleted in Paperless stays chosen
and leaves nothing as a source, which the field says.
"""

from __future__ import annotations

from nicegui import ui

from config.settings import settings
from i18n import get_translator
from services import source_tag


def source_tag_setting(token: str) -> None:
    _ = get_translator()
    cur = source_tag.current()
    state = {"ready": False}

    sel = (
        ui.select({}, label=_("Only documents with this tag"), with_input=True, clearable=True,
                  value=None)
        .props("outlined dark dense options-dense")
        .classes("w-full")
        .style("max-width:420px")
    )
    note = ui.label("").classes("text-xs w-full").style("color:var(--c-warn)")
    note.set_visibility(False)

    def _on_change(e) -> None:
        if not state["ready"]:
            return
        value = e.value
        if value is None:
            source_tag.set_tag(None)
            note.set_visibility(False)
            ui.notify(_("Every document you can open is a source again."), type="positive")
            return
        name = str(sel.options.get(value, "") if isinstance(sel.options, dict) else "")
        source_tag.set_tag(int(value), name)
        note.set_visibility(False)
        ui.notify(_("Only documents tagged {tag} are sources now.").format(tag=name), type="positive")

    sel.on_value_change(_on_change)

    async def _load() -> None:
        from services.paperless import PaperlessClient

        try:
            tags = await PaperlessClient(settings.paperless_url, token).get_tag_map()
        except Exception:  # noqa: BLE001 — Paperless down: the current value only
            tags = {}
        opts = {int(i): n for i, n in sorted(tags.items(), key=lambda kv: str(kv[1]).casefold())}
        if cur and cur["id"] not in opts:
            opts[cur["id"]] = cur["name"] or f"#{cur['id']}"
            if tags:  # the list came back without it: deleted, or no longer visible
                note.set_text(_("This tag no longer exists in Paperless-ngx — no document is a "
                                "source until you choose another one or clear the field."))
                note.set_visibility(True)
        sel.set_options(opts, value=cur["id"] if cur else None)
        state["ready"] = True

    ui.timer(0.1, _load, once=True)
