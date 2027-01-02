"""App-side registration of the proactive system.

`register()` runs at app start and when an admin changes the switch. While the
proactive system is off it does nothing: no page, no route, no tool, no DB
file; switched off later, the routes are taken away again. Every proactive page
and endpoint of the app is imported from here and nowhere else, so the switch
has one place to hold.
"""

from __future__ import annotations

import logging

log = logging.getLogger("proactive.app")

#: Where the routes of the modules below live.
_PATHS = ("/findings", "/api/internal/proactive/", "/api/push/")
#: Those routes, kept while they are switched off.
_routes: list = []


def register() -> bool:
    from config.proactive import proactive_settings

    cfg = proactive_settings()  # invalid config → the app refuses to start, loudly
    from nicegui import app

    routes = app.router.routes
    if not cfg.proactive_enabled:
        gone = [r for r in routes if getattr(r, "path", "").startswith(_PATHS)]
        if gone:
            _routes[:] = gone
            routes[:] = [r for r in routes if r not in gone]
        return False
    import app_ui.pages.findings  # noqa: F401 — /findings, /findings/{id} (+ ?action=)
    import proactive.internal_api  # noqa: F401 — signed worker → app calls
    import proactive.push_routes  # noqa: F401 — /api/push/subscribe, /unsubscribe

    routes.extend(r for r in _routes if r not in routes)
    print("[startup] proactive system enabled", flush=True)
    return True
