"""Typing in the chat loads a local model before the question is sent."""

import asyncio

import pytest

from services import chat_warm_up as cw

MODEL = {"backend": "openai_compatible", "lane": "local", "base_url": "http://host:11434/v1", "model": "qwen3"}


class Client:
    def __init__(self, fail=False):
        self.calls, self.fail = 0, fail

    async def warm_up(self):
        self.calls += 1
        await asyncio.sleep(0)
        if self.fail:
            raise RuntimeError("down")
        return 1.0


@pytest.fixture
def host(monkeypatch):
    state = {"running": [], "proxy": None, "loaded": []}

    async def proxy(_url):
        return state["proxy"]

    async def loaded(_url, _api_key=""):
        return state["loaded"]

    monkeypatch.setattr(cw.inference_activity, "snapshot", lambda _h: {"running": state["running"], "last": None})
    monkeypatch.setattr(cw.model_host, "proxy_status", proxy)
    monkeypatch.setattr(cw.inference_activity, "loaded_models", loaded)
    monkeypatch.setattr(cw.gpu_yield, "touch", lambda: None)
    monkeypatch.setattr(cw.gpu_yield, "chat_touch", lambda: None)
    return state


def _calls(model=MODEL):
    c = Client()
    asyncio.run(cw.warm(model, c))
    return c.calls


def test_a_model_not_in_memory_is_loaded(host):
    assert _calls() == 1
    host["loaded"] = [{"name": "other"}]
    assert _calls() == 1
    host["loaded"] = [{"name": "qwen3", "asleep": True}]
    assert _calls() == 1


def test_a_loaded_model_keeps_its_prompt_cache(host):
    host["loaded"] = [{"name": "qwen3:latest"}]
    assert _calls() == 0


def test_a_sleeping_host_is_woken(host):
    host["proxy"], host["loaded"] = {"host": "asleep"}, None
    assert _calls() == 1


def test_no_request_when_the_server_does_not_say_or_is_busy(host):
    host["loaded"] = None
    assert _calls() == 0
    host["loaded"], host["running"] = [], [{"model": "other"}]
    assert _calls() == 0


def test_cloud_models_are_left_alone(host):
    assert _calls({**MODEL, "lane": "api"}) == 0
    assert _calls({**MODEL, "backend": "anthropic"}) == 0
    assert _calls(None) == 0


def test_two_pages_load_once_and_a_failure_is_silent(host):
    async def go():
        c = Client()
        await asyncio.gather(cw.warm(MODEL, c), cw.warm(MODEL, c))
        assert c.calls == 1
        assert await cw.warm(MODEL, Client(fail=True)) is False
        assert await cw.warm(MODEL, c) is True  # not stuck after a failure

    asyncio.run(go())
