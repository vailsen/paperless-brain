"""A short, human name for a browser from its User-Agent ("Chrome on Android").

Shown next to sessions, passkeys and sign-in requests so the user can tell
their devices apart. Best effort only — never used for any decision.
"""

from __future__ import annotations

import re

_SYSTEMS = (
    (r"Android", "Android"),
    (r"iPhone", "iPhone"),
    (r"iPad", "iPad"),
    (r"CrOS", "ChromeOS"),
    (r"Windows", "Windows"),
    (r"Mac OS X|Macintosh", "macOS"),
    (r"Linux", "Linux"),
)

_BROWSERS = (
    (r"Edg/", "Edge"),
    (r"OPR/|Opera", "Opera"),
    (r"SamsungBrowser", "Samsung Internet"),
    (r"Firefox/|FxiOS", "Firefox"),
    (r"Chrome/|CriOS", "Chrome"),
    (r"Safari/", "Safari"),
)


def describe(user_agent: str) -> str:
    ua = user_agent or ""
    system = next((name for pat, name in _SYSTEMS if re.search(pat, ua)), "")
    browser = next((name for pat, name in _BROWSERS if re.search(pat, ua)), "")
    if browser and system:
        return f"{browser} · {system}"
    return browser or system or "Browser"
