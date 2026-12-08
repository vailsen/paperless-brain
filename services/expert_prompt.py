"""What the active expert adds to a chat turn (docs/experts.md §5.1).

Blocks, in this order, all code-framed, placed by `build_system_prompt` before
the user's own personality text (which stays in the subordinated custom-
instructions slot):

1. scope   — which part of the archive this expert sees (names, not ids)
2. briefing — a map, not evidence (`services/briefings.py`)
3. skills  — inlined or listed for `use_skill`

The scope itself is enforced in the Paperless client
(`services/expert_scope.py`); the scope block only tells the model why some
documents are not there, so it says so instead of claiming they do not exist.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from services import briefings, skills

#: Universal expert: the code-made archive map of the whole archive, cached —
#: listing every document on every turn would cost more than the map is worth.
_MAP_TTL_S = 600
#: Keyed by (user, source tag id or None): the map of a pool is its own map.
_map_cache: dict[tuple[str, int | None], tuple[float, dict]] = {}


@dataclass
class TurnExpert:
    blocks: list[str] = field(default_factory=list)
    # What each block is, for the tool history: "scope" | "briefing" | "map" | "skills".
    kinds: list[str] = field(default_factory=list)
    personality: str = ""
    skills: list = field(default_factory=list)
    needs_use_skill: bool = False


def scope_block(expert) -> str:
    if expert.builtin or expert.scope.unrestricted:
        return ""
    names = expert.scope_names()
    labels = {"correspondents": "correspondents", "document_types": "document types", "tags": "tags (any of)",
              "exclude_correspondents": "NOT from correspondents",
              "exclude_document_types": "NOT of document types",
              "exclude_tags": "NOT tagged with any of"}
    lines = [f"- {labels[k]}: {', '.join(v)}" for k, v in names.items() if v]
    return (
        f"You are the expert \"{expert.name}\". You see only part of the user's archive — "
        "documents matching ALL of these:\n" + "\n".join(lines) + "\n"
        "Documents outside this scope are invisible to your tools; that is not evidence that "
        "they do not exist. If a question needs them, say that it is outside your scope and "
        "suggest asking the Universal expert."
    )


def pool_block(tag: dict | None) -> str:
    """The user's source tag (`services/source_tag.py`), told to the model so
    a missing document is not taken for one that does not exist."""
    if not tag:
        return ""
    return (
        f"Only documents tagged \"{tag['name']}\" are sources in this session; every other "
        "document is invisible to your tools. That is not evidence that it does not exist — "
        "if a question needs one, say that it is outside the documents available here."
    )


_filling: set[tuple[str, int | None]] = set()


def _universal_map(user: str, token: str, tag_id: int | None = None) -> dict:
    """The cached map, or {} while it is being built in the background — the
    first turn must not wait for a listing of the whole archive. ``tag_id``:
    the user's source tag, if it applies (a map of that pool only)."""
    key = (user, tag_id)
    hit = _map_cache.get(key)
    if hit and time.monotonic() - hit[0] < _MAP_TTL_S:
        return hit[1]
    if key not in _filling:
        _filling.add(key)
        import asyncio

        async def _fill() -> None:
            try:
                await _build_map(user, token, key[1])
            except Exception:
                pass
            finally:
                _filling.discard(key)

        asyncio.ensure_future(_fill())
    return hit[1] if hit else {}


def warm_map(user: str, token: str, pooled: bool = True) -> None:
    """Start building the map when the chat opens, not at the first turn."""
    from services import source_tag

    try:
        _universal_map(user, token, source_tag.tag_id(user) if pooled else None)
    except Exception:
        pass  # a convenience; the page must not fail on it


async def _build_map(user: str, token: str, tag_id: int | None = None) -> dict:
    from config.settings import settings
    from pipelines.search import _drop_no_ingest
    from services.expert_scope import Scope, scoped_client

    scope = Scope().requiring(tag_id) if tag_id is not None else None
    docs = _drop_no_ingest(await scoped_client(settings.paperless_url, token, scope).list_documents())
    m = briefings.archive_map(docs)
    _map_cache[(user, tag_id)] = (time.monotonic(), m)
    return m


async def for_turn(user: str, token: str, expert, *, ctx_window: int = 0,
                   loaded_skills: set[str] | frozenset[str] = frozenset(), _=lambda s: s,
                   pooled: bool = True) -> TurnExpert:
    """``pooled``: whether the user's source tag applies to this turn (not in
    the findings dock, which keeps the whole archive)."""
    out = TurnExpert(personality=expert.personality or "")
    def _add(block: str, kind: str) -> None:
        if block and block.strip():
            out.blocks.append(block)
            out.kinds.append(kind)

    from services import source_tag

    pool = source_tag.current(user) if pooled else None
    _add(scope_block(expert), "scope")
    _add(pool_block(pool), "scope")
    # A briefing was studied on the expert's whole scope: with a source tag
    # it would name documents outside the pool, so it stays out.
    b = None if pool else briefings.load(user, expert.expert_id)
    if b is not None:
        _add(briefings.prompt_block(b, ctx_window=ctx_window), "briefing")
    elif expert.builtin and token:
        try:
            _add(briefings.map_only_block(_universal_map(user, token, pool["id"] if pool else None), _), "map")
        except Exception:
            pass  # the map is a convenience; the turn must not fail on it
    out.skills = skills.resolve_all(user, expert.skills)
    block, out.needs_use_skill = skills.prompt_block(
        out.skills, ctx_window=ctx_window, loaded=loaded_skills)
    _add(block, "skills")
    return out
