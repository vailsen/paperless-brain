"""The modules of the app — one list for everything that names them.

The header, the phone's module menu, the user menu, the help dialog, the start
page and the "Modules" switches in Settings all read `visible_modules()`. The
header holds what is used daily (`place`): experts and the benchmark are set up
now and then and live in the user menu, the inbox opens from the dashboard's
documents card beside the reading queue. A module the user
hides is out of the way, not off: it leaves every menu, but its address still
opens (push links, citations, bookmarks) with a banner offering to show it
again, and nothing it does in the background stops.

Hiding is about the module's page only: what the module offers inside other
pages stays (experts in the chat's picker, "Deep research from this chat").
Chat and dashboard cannot be hidden.
"""

from __future__ import annotations

from dataclasses import dataclass

from i18n import N_


@dataclass(frozen=True)
class Module:
    key: str
    icon: str
    label: str  # N_() msgid, translated at render
    path: str
    optional: bool = True
    #: Hidden until the user shows it (Settings > General > Modules) — a tool
    #: few need every day, not a place to live in.
    default_hidden: bool = False
    #: Where its entry is: "header", "user" (the menu under the user's name)
    #: or "dashboard" (the documents card).
    place: str = "header"


MODULES: tuple[Module, ...] = (
    Module("dashboard", "dashboard", N_("Dashboard"), "/", optional=False),
    Module("chat", "chat", N_("Chat"), "/chat", optional=False),
    Module("inbox", "inbox", N_("Document inbox"), "/inbox", place="dashboard"),
    Module("findings", "lightbulb", N_("Findings"), "/findings"),
    Module("vault", "note_alt", N_("Note vault"), "/brain"),
    Module("research", "auto_awesome", N_("Deep research"), "/werkbank"),
    Module("experts", "psychology", N_("Experts"), "/experts", place="user"),
    Module("browser", "grid_view", N_("Browser"), "/browser"),
    Module("benchmark", "speed", N_("Benchmark"), "/benchmark", default_hidden=True, place="user"),
)
BY_KEY = {m.key: m for m in MODULES}
OPTIONAL = tuple(m.key for m in MODULES if m.optional)

#: Start page choice "the module used last" (`start_target`).
LAST = "last"


def available(m: Module) -> bool:
    """Installed at all — findings only with PROACTIVE_ENABLED, the inbox only
    with a no-ingest tag (what waits there carries it)."""
    if m.key == "inbox":
        from werkbank.settings_store import get_no_ingest_tag

        return bool((get_no_ingest_tag() or "").strip())
    if m.key == "findings":
        from config.proactive import is_enabled

        return is_enabled()
    return True


def hidden() -> set[str]:
    """The modules this user hid. Needs a page context.

    Before this list existed, Experts had a switch of its own
    (`experts_enabled`); a user who had turned it off has the Experts page
    hidden."""
    from services.user_prefs import get_pref

    shown = set(get_pref("shown_modules", None) or [])
    by_default = {m.key for m in MODULES if m.default_hidden} - shown
    raw = get_pref("hidden_modules", None)
    if raw is None:
        return by_default | (set() if get_pref("experts_enabled", True) else {"experts"})
    return by_default | {k for k in raw if k in OPTIONAL}


def set_hidden(keys) -> None:
    from services.user_prefs import set_pref

    clean = sorted(k for k in set(keys) if k in OPTIONAL)
    set_pref("hidden_modules", clean)
    # A module hidden by default is shown only by name.
    set_pref("shown_modules", sorted(m.key for m in MODULES if m.default_hidden and m.key not in clean))
    # Kept in step so the migration in `hidden()` never reads a stale value.
    set_pref("experts_enabled", "experts" not in clean)


def is_hidden(key: str) -> bool:
    try:
        return key in hidden()
    except Exception:  # noqa: BLE001 — no page context (tests, a worker): nothing hidden
        return False


def visible_modules() -> list[Module]:
    try:
        off = hidden()
    except Exception:  # noqa: BLE001 — outside a page: the full list
        off = set()
    return [m for m in MODULES if available(m) and m.key not in off]


def module_for_path(path: str) -> Module | None:
    """The module a page belongs to (`/findings/abc` → findings), or None for
    pages outside the modules (settings, admin, login)."""
    path = path or ""
    for m in MODULES:
        if m.path == "/":
            if path == "/":
                return m
        elif path == m.path or path.startswith(m.path + "/"):
            return m
    return None


def start_target(choice: str, last: str) -> str:
    """Where `/start` (the installed app, a fresh login) leads.

    `choice` is the user's start page (a module key or `LAST`), `last` the
    module they used last. Anything hidden, unavailable or unknown falls back
    to the dashboard."""
    key = last if choice == LAST else choice
    m = BY_KEY.get(key or "")
    if m is None or not available(m) or is_hidden(m.key):
        return "/"
    return m.path
