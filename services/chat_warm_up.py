# services/chat_warm_up.py
"""Load a local chat model while the user is still typing.

The chat page calls `warm(...)` at the first keystroke (or when a dictation
starts), so a sleeping host boots and the model loads before the question is
sent. A model already in memory gets no request: a server with one slot would
drop the conversation's cached prompt for it, and the next answer would read
everything again. Cloud models have nothing to load. The inbox loads the
ingestion model the same way (`pipelines.inbox.warm_model`).
"""

from __future__ import annotations

import logging

from services import gpu_yield, inference_activity, model_host

log = logging.getLogger(__name__)

#: (host, model) being checked or loaded right now, for every page and user.
_in_flight: set[tuple[str, str]] = set()


def is_local(model: dict | None) -> bool:
    """A registry model (`model_registry.get_models`) this app can load."""
    return bool(model) and model.get("backend") != "anthropic" and model.get("lane") == "local" \
        and bool(model.get("base_url"))


async def _needed(base_url: str, model: str, api_key: str = "") -> bool:
    running = inference_activity.snapshot(inference_activity.host_of(base_url))["running"]
    if running:
        # Its own model: loaded or loading. Another one: loading ours now could
        # push it out of memory in the middle of someone's work.
        return False
    status = await model_host.proxy_status(base_url)
    if status and status.get("host") != "up":
        return True  # the request itself wakes the host
    loaded = await inference_activity.loaded_models(base_url, api_key)
    if loaded is None:
        return False  # says nothing about its memory, or is not reachable
    return not inference_activity.holds(loaded, model)


async def warm(model: dict | None, client, user: str = "", purpose: str = "chat") -> bool:
    """Load `model` (a registry entry) through `client` (its vision client,
    whose `warm_up` asks for one token). True when a load was requested and
    answered. Never raises: the question itself reports a broken host."""
    if not is_local(model):
        return False
    base_url, name = model["base_url"], model["model"]
    key = (inference_activity.host_of(base_url), name)
    if key in _in_flight:
        return False
    _in_flight.add(key)
    try:
        if not await _needed(base_url, name, model.get("api_key") or ""):
            return False
        inference_activity.purpose.set(purpose)
        inference_activity.user.set(user)
        # The worker starts no job with another model while this one loads.
        gpu_yield.touch()
        if purpose == "chat":
            gpu_yield.chat_touch()
        secs = await client.warm_up()
        if secs is not None:
            log.info("[chat-warm-up] %s ready after %.1f s", name, secs)
        return secs is not None
    except Exception:  # noqa: BLE001
        log.info("[chat-warm-up] %s failed", name, exc_info=True)
        return False
    finally:
        _in_flight.discard(key)
