"""The look-at-the-page tools use the model running the turn, never the ingestion model."""
import asyncio

from services import chat_service as cs
from services.vision import AnthropicVisionClient, OpenAICompatibleVisionClient


def test_no_turn_no_vision():
    async def go():
        cs._current_backend.set(None)
        return cs._turn_vision()
    assert asyncio.run(go()) is None


def test_openai_compatible_backend_looks_itself():
    b = cs.OpenAICompatibleChatBackend(base_url="http://h:11434/v1/", api_key="k",
                                       model="basalt-qwen3.8-flash", sampling={"temperature": 0.2})
    v = b.vision_client()
    assert isinstance(v, OpenAICompatibleVisionClient)
    assert v.model == "basalt-qwen3.8-flash" and v._base_url == "http://h:11434/v1"


def test_claude_backend_looks_itself():
    b = cs.ClaudeChatBackend(api_key="sk-test", model="claude-sonnet-5-5")
    v = b.vision_client()
    assert isinstance(v, AnthropicVisionClient) and v.model == "claude-sonnet-5-5"


def test_run_turn_sets_the_backend():
    b = cs.OpenAICompatibleChatBackend(base_url="http://127.0.0.1:9/v1", api_key="", model="m")

    async def go():
        cs._current_backend.set(None)
        gen = b.run_turn([{"role": "user", "content": "hi"}], "sys", tools=[])
        try:
            await gen.__anext__()
        except Exception:  # noqa: BLE001 — no server; only the context matters
            pass
        finally:
            await gen.aclose()
        return cs._current_backend.get()
    assert asyncio.run(go()) is b
