# services/chat_model_use.py
"""Which local model each user is chatting with right now.

One GPU rarely holds two chat models. Two users on two models make the host
swap them with every question, and both wait for a load each time. So the chat
page asks here who else is chatting on the same host: a chat opened meanwhile
starts with that model, and choosing another one asks first
(`app_ui/model_in_use_dialog.py`).

Process-local, like the chat turns themselves (one web process). Only chats
count: ingestion and background jobs have their own rules (`gpu_yield`).
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from services import inference_activity
from services.chat_warm_up import is_local

#: A user reading an answer is still chatting; after this long without a
#: question (or a keystroke that loads the model) they are not.
IN_USE_S = 10 * 60.0


@dataclass
class _Use:
    model: str
    at: float
    turns: int = 0  # answers being written; one may take longer than IN_USE_S


_uses: dict[tuple[str, str], _Use] = {}  # (host, user) → use


def _host(model: dict) -> str:
    return inference_activity.host_of(model["base_url"])


def touch(user: str, model: dict | None) -> None:
    """`user` is writing to, or just got an answer from, this registry model."""
    if not user or not is_local(model):
        return
    use = _uses.setdefault((_host(model), user), _Use(model["model"], 0.0))
    use.model, use.at = model["model"], time.monotonic()


def begin(user: str, model: dict | None) -> None:
    """A turn starts; `end` it with the same arguments."""
    touch(user, model)
    if user and is_local(model):
        _uses[(_host(model), user)].turns += 1


def end(user: str, model: dict | None) -> None:
    if not user or not is_local(model):
        return
    use = _uses.get((_host(model), user))
    if use is not None:
        use.turns = max(0, use.turns - 1)
        use.at = time.monotonic()


def other_model(user: str, model: dict | None) -> str:
    """The model id someone else is chatting with on the host of `model`, when
    it is another one than `model`; else "". Somebody already using `model`
    means it is in play anyway: nothing to ask."""
    if not is_local(model):
        return ""
    host, now = _host(model), time.monotonic()
    active = [u for (h, who), u in _uses.items()
              if h == host and who != user and (u.turns or now - u.at < IN_USE_S)]
    if not active or any(inference_activity.same_model(u.model, model["model"]) for u in active):
        return ""
    return max(active, key=lambda u: (u.turns > 0, u.at)).model


async def conflict(user: str, model: dict | None, timeout: float = 4.0) -> str:
    """`other_model`, unless `model` is in memory already: then both fit and
    nothing is swapped. A server that does not say counts as a conflict."""
    other = other_model(user, model)
    if not other:
        return ""
    try:
        loaded = await asyncio.wait_for(inference_activity.loaded_models(model["base_url"], model.get("api_key") or ""), timeout)
    except TimeoutError:
        loaded = None
    if inference_activity.holds(loaded, model["model"]):
        return ""
    return other


def entry_for(models: list[dict], like: dict, model_id: str) -> dict | None:
    """The user's own registry entry for `model_id` on the host of `like`.
    Every user has their own registry, so there may be none."""
    host = _host(like)
    return next((m for m in models if is_local(m) and m.get("enabled", True)
                 and _host(m) == host and inference_activity.same_model(m["model"], model_id)), None)
