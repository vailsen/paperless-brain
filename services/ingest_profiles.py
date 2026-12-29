"""How ingestion reads a document — the admin's profiles.

A profile names a reading mode and a handful of switches and thresholds:

- **Hybrid** (`mode="hybrid"`, docs/hybrid-ingestion-plan.md): Docling reads
  born-digital pages from their text layer and scans with OCR plus a number
  check; only the pages Docling cannot read well, and the pictures worth a
  look, go to the vision model. One text-only call per document writes the
  summaries, actions and cross-references.
- **Vision only** (`mode="vision"`): every page through the vision pass — the
  pipeline before hybrid ingestion.

Both are shipped and cannot be changed or deleted; the admin copies one and
fine-tunes the copy. One profile is active for every ingest; a user's ingest
dialog may pick another for single documents.

A new install starts with Hybrid; an archive read before 0.30 stays on what it
has, and the admin is asked once on the dashboard (`settle_default`,
`switch_notice`): Hybrid may put Docling on this server's CPU, which is theirs
to decide. The old shipped "Default" and
"Thorough" are migrated on first read (`_migrate`): an install on "Default"
gets "Vision only" (nothing changes until the admin switches), "Thorough"
becomes an admin copy of "Vision only" with both close looks on.

Stored as JSON in the global settings (`werkbank.settings_store`), never
per user: one model host, one archive index.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, fields

PROFILES_KEY = "ingest_profiles"
ACTIVE_KEY = "ingest_profile_active"
#: "" = not decided yet, "ask" = the admin sees the switch notice, "done".
SETTLED_KEY = "ingest_profile_settled"

#: The page render before profiles existed (`PDFExtractor.TARGET_LONG_SIDE_PX`).
DEFAULT_LONG_SIDE = 2600
MIN_LONG_SIDE, MAX_LONG_SIDE = 1000, 4000
#: `picture_context.PHOTO_MIN_AREA`, as a percentage of the page.
DEFAULT_PHOTO_MIN_PCT = 4.0


#: Hybrid thresholds, measured 2026-12-18 on 20 documents (test bench).
DEFAULT_MIN_SCAN_SCORE = 50
DEFAULT_MIN_OCR = 0.85
DEFAULT_MIN_PARSE = 0.80
DEFAULT_MIN_LAYOUT = 0.65
DEFAULT_MIN_COVER = 0.6
DEFAULT_CHECK_MIN_ITEMS = 8
DEFAULT_CHECK_MAX_RATE = 0.25
DEFAULT_FIGURE_MIN_PCT = 2.0

MODES = ("hybrid", "vision")


@dataclass
class Profile:
    id: str
    name: str
    # "vision" for a profile stored before hybrid ingestion: it read every page so.
    mode: str = "vision"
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
    # ── hybrid only ──
    # A scan page below this score (services/scan_quality.py) goes to vision.
    min_scan_score: int = DEFAULT_MIN_SCAN_SCORE
    # Docling's OCR confidence below this: vision.
    min_ocr: float = DEFAULT_MIN_OCR
    # Docling's parse / layout score below these: vision.
    min_parse: float = DEFAULT_MIN_PARSE
    min_layout: float = DEFAULT_MIN_LAYOUT
    # Docling must keep this share of a born-digital page's letters, else vision.
    min_cover: float = DEFAULT_MIN_COVER
    # The number check on OCR pages (services/number_check.py), and when its
    # result sends the page to vision: at least `check_min_items` number rows
    # and at least `check_max_rate` of them changed (handwriting).
    number_check: bool = True
    check_min_items: int = DEFAULT_CHECK_MIN_ITEMS
    check_max_rate: float = DEFAULT_CHECK_MAX_RATE
    # Pictures Docling found (charts, drawings, photos, stamps) get a vision
    # look at their crop; off = their caption only.
    figure_vision: bool = True
    # Smaller pictures (percent of the page) are left out.
    figure_min_pct: float = DEFAULT_FIGURE_MIN_PCT
    builtin: bool = False


HYBRID = Profile("hybrid", "Hybrid", mode="hybrid", close_look_charts=True,
                 close_look_photos=True, builtin=True)
VISION = Profile("vision", "Vision only", mode="vision", builtin=True)
BUILTIN = (HYBRID, VISION)
_BUILTIN_IDS = {p.id for p in BUILTIN}
#: The shipped profiles before hybrid ingestion (`_migrate`).
_OLD_DEFAULT, _OLD_THOROUGH = "default", "thorough"
#: What reads when the choice is missing or broken. A healthy install always has
#: a stored choice (`settle_default`), so this never decides for a new one.
_FALLBACK = VISION


def _clamp(v, lo, hi, default):
    try:
        return max(lo, min(hi, type(default)(v)))
    except (TypeError, ValueError):
        return default


def _clean(p: Profile) -> Profile:
    p.page_long_side = max(MIN_LONG_SIDE, min(MAX_LONG_SIDE, int(p.page_long_side or DEFAULT_LONG_SIDE)))
    p.photo_min_pct = max(0.0, min(100.0, float(p.photo_min_pct)))
    p.mode = p.mode if p.mode in MODES else "vision"
    p.min_scan_score = _clamp(p.min_scan_score, 0, 100, DEFAULT_MIN_SCAN_SCORE)
    p.min_ocr = _clamp(p.min_ocr, 0.0, 1.0, DEFAULT_MIN_OCR)
    p.min_parse = _clamp(p.min_parse, 0.0, 1.0, DEFAULT_MIN_PARSE)
    p.min_layout = _clamp(p.min_layout, 0.0, 1.0, DEFAULT_MIN_LAYOUT)
    p.min_cover = _clamp(p.min_cover, 0.0, 1.0, DEFAULT_MIN_COVER)
    p.check_min_items = _clamp(p.check_min_items, 1, 1000, DEFAULT_CHECK_MIN_ITEMS)
    p.check_max_rate = _clamp(p.check_max_rate, 0.0, 1.0, DEFAULT_CHECK_MAX_RATE)
    p.figure_min_pct = _clamp(p.figure_min_pct, 0.0, 100.0, DEFAULT_FIGURE_MIN_PCT)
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


def _migrate() -> None:
    """Once: the old shipped profiles' choices onto the new ones. "Default"
    (no close look) → "Vision only"; "Thorough" → an admin copy of "Vision
    only" with both close looks on, made active if it was."""
    from werkbank.settings_store import get, set_value

    active = get(ACTIVE_KEY) or ""
    if active == _OLD_DEFAULT:
        set_value(ACTIVE_KEY, VISION.id)
    elif active == _OLD_THOROUGH:
        custom = _custom(migrate=False)
        copy = next((c for c in custom if c.id == _OLD_THOROUGH), None)
        if copy is None:
            copy = Profile(_OLD_THOROUGH, "Thorough", mode="vision",
                           close_look_charts=True, close_look_photos=True)
            _store(custom + [copy])
        set_value(ACTIVE_KEY, copy.id)


def _custom(migrate: bool = True) -> list[Profile]:
    from werkbank.settings_store import get

    if migrate:
        try:
            if (get(ACTIVE_KEY) or "") in (_OLD_DEFAULT, _OLD_THOROUGH):
                _migrate()
        except Exception:  # noqa: BLE001
            pass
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

    _custom()  # migrates the old shipped choice first
    pid = get(ACTIVE_KEY) or _FALLBACK.id
    return pid if get_profile(pid) else _FALLBACK.id


def active() -> Profile:
    """The profile every ingest uses now. Never raises: Vision only on any trouble."""
    try:
        return get_profile(active_id()) or Profile(**asdict(_FALLBACK))
    except Exception:  # noqa: BLE001
        return Profile(**asdict(_FALLBACK))


def set_active(profile_id: str) -> None:
    from werkbank.settings_store import set_value

    if get_profile(profile_id) is None:
        raise ValueError(profile_id)
    set_value(ACTIVE_KEY, profile_id)


def settle_default(has_documents: bool) -> None:
    """Once, at the first start with this version: a new install (no choice, no
    document read) gets Hybrid; one that already read documents keeps its
    profile and, unless that is a hybrid one, asks the admin."""
    from werkbank.settings_store import get, set_value

    if get(SETTLED_KEY):
        return
    chosen = bool(get(ACTIVE_KEY))
    if not chosen and not has_documents:
        set_value(ACTIVE_KEY, HYBRID.id)
    elif not chosen:
        set_value(ACTIVE_KEY, _FALLBACK.id)
    set_value(SETTLED_KEY, "done" if active().mode == "hybrid" or not has_documents else "ask")


def switch_notice() -> bool:
    """Should an admin still be asked whether to switch to Hybrid?"""
    from werkbank.settings_store import get

    return get(SETTLED_KEY) == "ask" and active().mode != "hybrid"


def answer_switch(to_hybrid: bool) -> None:
    from werkbank.settings_store import set_value

    if to_hybrid:
        set_active(HYBRID.id)
    set_value(SETTLED_KEY, "done")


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
    """Remove a custom profile; if it was active, Vision only takes over."""
    if profile_id in _BUILTIN_IDS:
        raise ValueError("a shipped profile cannot be deleted")
    from werkbank.settings_store import get, set_value

    _store([c for c in _custom() if c.id != profile_id])
    if get(ACTIVE_KEY) == profile_id:
        set_value(ACTIVE_KEY, _FALLBACK.id)


def wants_close_look(img: dict, profile: Profile) -> bool:
    """`picture_context.wants_close_look`, narrowed by the profile."""
    from services import picture_context as pc

    # A picture the hybrid path already looked at from its crop.
    if img.get("close_look"):
        return False
    if not pc.wants_close_look(img, photo_min_area=profile.photo_min_pct / 100):
        return False
    if img.get("kind") in pc.DETAIL_KINDS:
        return profile.close_look_charts
    return profile.close_look_photos


def summary(profile: Profile) -> dict:
    """What a sidecar records about how it was read."""
    return {k: v for k, v in asdict(profile).items() if k != "builtin"}
