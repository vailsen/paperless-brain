"""How thoroughly ingestion reads a document — the admin's profiles.

A profile is a handful of switches over the costly, optional steps of
`pipelines.ingest`; the page pass itself (text, tables, pictures found and
described) always runs. Two profiles are shipped and cannot be changed or
deleted: "Default" (no close look) and "Thorough" (everything, the behaviour
before profiles existed). The admin may add their own; one is active for every
ingest, whoever's sync triggered it.

Stored as JSON in the global settings (`werkbank.settings_store`), never
per user: one model host, one archive index.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, fields

PROFILES_KEY = "ingest_profiles"
ACTIVE_KEY = "ingest_profile_active"

#: The page render before profiles existed (`PDFExtractor.TARGET_LONG_SIDE_PX`).
DEFAULT_LONG_SIDE = 2600
MIN_LONG_SIDE, MAX_LONG_SIDE = 1000, 4000
#: `picture_context.PHOTO_MIN_AREA`, as a percentage of the page.
DEFAULT_PHOTO_MIN_PCT = 4.0


@dataclass
class Profile:
    id: str
    name: str
    # A second, high-resolution look at charts, diagrams and drawings
    # (`picture_context.refine_details`): one vision call per picture.
    close_look_charts: bool = False
    # The same for photos at least `photo_min_pct` % of the page.
    close_look_photos: bool = False
    photo_min_pct: float = DEFAULT_PHOTO_MIN_PCT
    # One text-only call per document with pictures: each gets a sentence
    # tying it to the document (`picture_context.add_context`).
    picture_context: bool = True
    # The long side, in pixels, each page is rendered at for the vision model.
    page_long_side: int = DEFAULT_LONG_SIDE
    builtin: bool = False


DEFAULT = Profile("default", "Default", builtin=True)
THOROUGH = Profile(
    "thorough", "Thorough", close_look_charts=True, close_look_photos=True, builtin=True,
)
BUILTIN = (DEFAULT, THOROUGH)
_BUILTIN_IDS = {p.id for p in BUILTIN}


def _clean(p: Profile) -> Profile:
    p.page_long_side = max(MIN_LONG_SIDE, min(MAX_LONG_SIDE, int(p.page_long_side or DEFAULT_LONG_SIDE)))
    p.photo_min_pct = max(0.0, min(100.0, float(p.photo_min_pct)))
    p.name = (p.name or "").strip()[:60] or p.id
    return p


def _from_dict(d: dict) -> Profile | None:
    known = {f.name for f in fields(Profile)}
    try:
        p = Profile(**{k: v for k, v in d.items() if k in known})
    except TypeError:
        return None
    p.builtin = False
    return _clean(p)


def _custom() -> list[Profile]:
    from werkbank.settings_store import get

    try:
        raw = json.loads(get(PROFILES_KEY) or "[]")
    except ValueError:
        return []
    out = []
    for d in raw if isinstance(raw, list) else []:
        p = _from_dict(d) if isinstance(d, dict) else None
        if p and p.id not in _BUILTIN_IDS:
            out.append(p)
    return out


def all_profiles() -> list[Profile]:
    return [*(Profile(**asdict(p)) for p in BUILTIN), *_custom()]


def get_profile(profile_id: str) -> Profile | None:
    return next((p for p in all_profiles() if p.id == profile_id), None)


def active_id() -> str:
    from werkbank.settings_store import get

    pid = get(ACTIVE_KEY) or DEFAULT.id
    return pid if get_profile(pid) else DEFAULT.id


def active() -> Profile:
    """The profile every ingest uses now. Never raises: Default on any trouble."""
    try:
        return get_profile(active_id()) or Profile(**asdict(DEFAULT))
    except Exception:  # noqa: BLE001
        return Profile(**asdict(DEFAULT))


def set_active(profile_id: str) -> None:
    from werkbank.settings_store import set_value

    if get_profile(profile_id) is None:
        raise ValueError(profile_id)
    set_value(ACTIVE_KEY, profile_id)


def _store(profiles: list[Profile]) -> None:
    from werkbank.settings_store import set_value

    set_value(PROFILES_KEY, json.dumps(
        [{k: v for k, v in asdict(p).items() if k != "builtin"} for p in profiles],
        ensure_ascii=False,
    ))


def _new_id(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:30] or "profile"
    pid, n = base, 2
    while pid in taken:
        pid, n = f"{base}-{n}", n + 1
    return pid


def save(profile: Profile) -> Profile:
    """Create (empty id) or update a custom profile. A shipped one is refused."""
    if profile.id in _BUILTIN_IDS:
        raise ValueError("a shipped profile cannot be changed")
    custom = _custom()
    p = _clean(Profile(**{**asdict(profile), "builtin": False}))
    if not p.id:
        p.id = _new_id(p.name, _BUILTIN_IDS | {c.id for c in custom})
    custom = [c for c in custom if c.id != p.id] + [p]
    _store(custom)
    return p


def delete(profile_id: str) -> None:
    """Remove a custom profile; if it was active, Default takes over."""
    if profile_id in _BUILTIN_IDS:
        raise ValueError("a shipped profile cannot be deleted")
    from werkbank.settings_store import get, set_value

    _store([c for c in _custom() if c.id != profile_id])
    if get(ACTIVE_KEY) == profile_id:
        set_value(ACTIVE_KEY, DEFAULT.id)


def wants_close_look(img: dict, profile: Profile) -> bool:
    """`picture_context.wants_close_look`, narrowed by the profile."""
    from services import picture_context as pc

    if not pc.wants_close_look(img, photo_min_area=profile.photo_min_pct / 100):
        return False
    if img.get("kind") in pc.DETAIL_KINDS:
        return profile.close_look_charts
    return profile.close_look_photos


def summary(profile: Profile) -> dict:
    """What a sidecar records about how it was read."""
    return {k: v for k, v in asdict(profile).items() if k != "builtin"}
