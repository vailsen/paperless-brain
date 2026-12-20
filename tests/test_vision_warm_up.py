"""The ingestion run loads the model while Docling converts (`warm_up`)."""

import asyncio

import httpx

from services.vision import AnthropicVisionClient, OpenAICompatibleVisionClient


def test_openai_compatible_warm_up_asks_one_token(monkeypatch):
    sent = {}

    async def fake_post(self, payload, timeout):
        sent.update(payload)
        return {"choices": [{"message": {"content": "OK"}}]}

    monkeypatch.setattr(OpenAICompatibleVisionClient, "_post", fake_post)
    c = OpenAICompatibleVisionClient("http://host/v1", "m")
    assert asyncio.run(c.warm_up()) is not None
    assert sent["max_tokens"] == 1 and sent["model"] == "m"


def test_warm_up_never_raises(monkeypatch):
    async def boom(self, payload, timeout):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(OpenAICompatibleVisionClient, "_post", boom)
    assert asyncio.run(OpenAICompatibleVisionClient("http://host/v1", "m").warm_up()) is None


def test_cloud_model_has_nothing_to_load():
    assert asyncio.run(AnthropicVisionClient("claude", "key").warm_up()) is None
