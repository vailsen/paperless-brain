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


def test_a_vision_sum_gets_a_code_note():
    note = cs._vision_arithmetic_note("Längste Seite: **430 + 375 + 909 = 1714 cm**")
    assert "430 + 375 + 909 = 1714" in note and "calculate" in note
    assert cs._vision_arithmetic_note("3,07 m × 9,09 m ≈ **27,9 m²**")


def test_values_as_read_get_a_reminder_to_compute_and_check():
    note = cs._vision_arithmetic_note("rechts: 25, 500, 25, ~325, 55, 395, 14, 385, 60; außen ~875, 909")
    assert "unchecked" in note and "did arithmetic" not in note


def test_an_answer_without_figures_gets_no_note():
    for text in ("Gesamtbreite 11,61", "Ein Stempel der Stadt, rund, blau.", "Seite 2 von 5"):
        assert cs._vision_arithmetic_note(text) == ""


def test_vision_prompts_ask_to_read_not_to_compute():
    from services import vision

    assert "you do not calculate" in vision._READ_RULE
