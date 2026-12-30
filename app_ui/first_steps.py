"""The "First steps" card on the dashboard: what a new user has to set up.

A fresh sign-in used to land on a dashboard that said nothing about a missing
model. The card lists the steps that are still needed, each with a button to
the place where it is done, and ticks them off by looking at the real settings.
Nothing is stored but whether the card is open (pref `first_steps`):

- unset: it opens by itself once something needed is missing (`needed`), so an
  installation that is already set up never sees it;
- "open": it stays, also when everything needed is done, until it is closed;
- "hidden": closed. The help dialog ("?") opens it again.
"""

from __future__ import annotations

from dataclasses import dataclass

from nicegui import ui

from i18n import get_translator
from services.user_prefs import get_pref, set_pref

PREF = "first_steps"


@dataclass(frozen=True)
class State:
    """What is set up, as far as this user is concerned."""

    has_model: bool
    chat_chosen: bool
    reading_model: bool
    is_admin: bool
    any_admin: bool
    indexed: int | None  # None: not counted yet


def steps(s: State) -> list[tuple[str, bool]]:
    """(step, done) in order. The two reading steps are the admin's; anyone
    else is only told that reading is not set up ("wait_admin")."""
    out = [("model", s.has_model), ("chat", s.has_model and s.chat_chosen)]
    if s.is_admin:
        out += [("reading_model", s.reading_model), ("read", bool(s.indexed))]
    elif not s.reading_model:
        out.append(("wait_admin", False))
    return out


def needed(s: State) -> bool:
    """Is something missing that opens the card by itself? Not the choice of a
    chat model (the first one is used), not what only the admin can do, and not
    an index that has not been counted."""
    if not s.has_model:
        return True
    return s.is_admin and (not s.reading_model or s.indexed == 0)


def finished(s: State) -> bool:
    """Everything this user can do is done."""
    return all(done for key, done in steps(s) if key != "wait_admin")


def visible(pref: str, s: State) -> bool:
    return pref == "open" or (pref != "hidden" and needed(s))


def current_state(username: str, token: str, indexed: int | None) -> State:
    from services import admin
    from services.model_registry import get_models
    from werkbank import settings_store as ws

    names = [m["name"] for m in get_models(username, token) if m.get("enabled", True)]
    return State(
        has_model=bool(names),
        # With a single model there is nothing to choose.
        chat_chosen=len(names) == 1 or get_pref("chat_model_name", "") in names,
        reading_model=bool(ws.get_ingest_model_name() or ws.get_ingest_model()),
        is_admin=admin.is_admin(username),
        any_admin=bool(admin.admin_names()),
        indexed=indexed,
    )


def reopen() -> None:
    """From the help dialog: show the card again, on the dashboard."""
    set_pref(PREF, "open")
    ui.navigate.to("/")


def _optional(_, username: str, token: str) -> list[tuple[str, str, bool]]:
    """(label, target, done) of what is worth setting up but never required."""
    from config.settings import settings
    from services import auth_store, model_choices
    from services.credential_store import load_credentials

    creds = load_credentials(username, token) if username and token else {}
    cal = creds.get("calendar") or {}
    out = [
        (_("Passkey"), "/settings?s=signin", bool(auth_store.passkeys(username))),
        (_("Model for memory maintenance"), "/settings?s=ai",
         bool(model_choices.get(username, "dream_model", token))),
        (_("Email"), "/settings?s=connect", bool((creds.get("imap") or {}).get("host"))),
        (_("Calendar"), "/settings?s=connect",
         bool(cal.get("url") or cal.get("ical_url") or any(cal.get("ical_urls") or []))),
    ]
    if settings.whisper_url:
        out.append((_("Voice memos"), "/settings?s=voice", bool(get_pref("voice_memos_enabled", True))))
    return out


def card(username: str, token: str, indexed: int | None, on_close) -> None:
    """Render the card, or nothing. `on_close` redraws the caller's refreshable."""
    if not username:
        return
    s = current_state(username, token, indexed)
    pref = get_pref(PREF, "")
    if not visible(pref, s):
        return
    if pref != "open":
        set_pref(PREF, "open")  # stays while the steps are worked through
    _ = get_translator()
    texts = {
        "model": (_("Add an AI model"),
                  _("Local or cloud, any OpenAI- or Anthropic-compatible service. It answers in the chat."),
                  _("Add model"), "/settings?s=ai"),
        "chat": (_("Choose the chat model"),
                 _("The model a new conversation starts with, under “Model per task”."),
                 _("Choose"), "/settings?s=ai"),
        "reading_model": (_("Choose the model that reads documents"),
                          _("One for the whole installation. It needs image input."),
                          _("Choose"), "/admin?s=reading"),
        "read": (_("Read your documents"),
                 _("Press “Read” in the documents card below. The chat can only search what has been read."),
                 "", ""),
        "wait_admin": (_("Reading documents is not set up yet"),
                       _("Your admin still has to choose the model that reads documents.") if s.any_admin else
                       _("No admin is named yet: set ADMIN_USERS in the server's .env and restart."),
                       "", ""),
    }

    def _close() -> None:
        set_pref(PREF, "hidden")
        on_close()

    done_all = finished(s)
    with ui.element("div").classes("dash-card w-full").style("padding:16px 20px; gap:12px;"):
        with ui.row().classes("w-full items-start gap-3 no-wrap"):
            with ui.column().classes("gap-0 flex-1 min-w-0"):
                ui.label(_("You are set up") if done_all else _("First steps")).classes(
                    "text-base font-semibold w-full").style("color:var(--c-text)")
                ui.label(_("Everything needed is in place. The rest is optional.") if done_all else
                         _("What PaperlessBrain needs before it can answer from your documents.")).classes(
                    "text-xs w-full").style("color:var(--c-text-2)")
            ui.button(_("Done") if done_all else _("Hide"), on_click=_close).props(
                "flat dense no-caps").classes("card-action-btn").tooltip(
                _("You find it again under “?” in the header."))
        first_open = True
        for key, done in steps(s):
            title, hint, action, target = texts[key]
            with ui.row().classes("w-full items-start gap-3 no-wrap"):
                ui.icon("check_circle" if done else
                        "hourglass_empty" if key == "wait_admin" else "radio_button_unchecked",
                        size="sm").classes("flex-shrink-0").style(
                    f"color:var({'--c-text-muted' if done else '--c-text-2'})")
                # On a phone the button wraps below the text instead of squeezing it.
                with ui.row().classes("flex-1 min-w-0 items-center gap-x-3 gap-y-1").style("flex-wrap:wrap;"):
                    with ui.column().classes("gap-0 min-w-0").style("flex:1 1 220px;"):
                        ui.label(title).classes("text-sm w-full").style(
                            "color:var(--c-text-muted)" if done else "color:var(--c-text); font-weight:600")
                        if not done:
                            ui.label(hint).classes("text-xs w-full").style("color:var(--c-text-2)")
                    # Nothing to choose from before there is a model. Only the
                    # next step is the primary action.
                    if action and not done and (s.has_model or key == "model"):
                        ui.button(action, on_click=lambda t=target: ui.navigate.to(t)).props(
                            "unelevated dense no-caps color=primary" if first_open else "flat dense no-caps"
                        ).classes("px-2" if first_open else "card-action-btn")
            if not done and key != "wait_admin":
                first_open = False
        with ui.row().classes("w-full items-center gap-x-4 gap-y-1").style("flex-wrap:wrap;"):
            ui.label(_("Optional:")).classes("text-xs").style("color:var(--c-text-muted)")
            for label, target, done in _optional(_, username, token):
                with ui.link(target=target).classes("no-underline"):
                    with ui.row().classes("items-center gap-1 no-wrap"):
                        if done:
                            ui.icon("check", size="xs").style("color:var(--c-text-muted)")
                        ui.label(label).classes("text-xs").style(
                            "color:var(--c-text-muted)" if done else
                            "color:var(--c-text-2); text-decoration:underline; text-underline-offset:2px")
