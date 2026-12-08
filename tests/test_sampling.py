"""Sampling settings: only what the user set is sent; the model's own values apply otherwise.

Chat and benchmark build their backend from the same model entry, and a
benchmark run records what it sent, so two settings of one model rank apart.
"""

from __future__ import annotations

import pytest

from services import sampling
from services.benchmark import store
from services.chat_service import OpenAICompatibleChatBackend
from tests.test_openai_message_roles import _FakeResponse, _run, _text_response


def test_overrides_keep_only_set_values():
    m = {"temperature": None, "top_p": "", "presence_penalty": 1.5, "frequency_penalty": 9, "top_k": 20}
    assert sampling.overrides(m) == {"presence_penalty": 1.5, "frequency_penalty": 2.0}


def test_zero_is_a_value_not_unset():
    assert sampling.overrides({"temperature": 0}) == {"temperature": 0.0}


def test_parse_ollama_parameters():
    text = ('num_ctx                        327680\npresence_penalty               0\n'
            'temperature                    1\ntop_k                          20\n'
            'top_p                          0.95\nstop                           "<|im_end|>"\nmin_p 0')
    assert sampling.parse_parameters(text) == {"presence_penalty": 0.0, "temperature": 1.0, "top_k": 20.0,
                                               "top_p": 0.95, "min_p": 0.0}


def test_labels():
    assert sampling.label({"top_p": 0.9, "temperature": 0.6}, False) == "T 0.6 · top_p 0.9 · thinking off"
    assert sampling.label({}) == ""
    assert sampling.defaults_label({"temperature": 1.0, "top_k": 20.0}) == "T 1 · top_k 20"


@pytest.fixture
def make_backend(monkeypatch):
    async def _no_probe(self):
        self.context_window = 8192

    monkeypatch.setattr(OpenAICompatibleChatBackend, "_ensure_ctx", _no_probe)
    monkeypatch.setattr("services.chat_service._yield_touch", lambda: None)
    monkeypatch.setattr("services.chat_service._tool_label", lambda name: name)

    def make(**kw):
        return OpenAICompatibleChatBackend(base_url="http://ollama.invalid/v1", api_key="", model="m", **kw)

    return make


def test_nothing_set_sends_no_sampling(make_backend, monkeypatch):
    sent = _run(make_backend(), monkeypatch, [_FakeResponse(_text_response("Hi.")), _FakeResponse(_text_response("Hi."))])
    assert not {"temperature", "top_p", "presence_penalty", "frequency_penalty"} & set(sent[0])


def test_overrides_are_sent_and_a_callers_temperature_wins(make_backend, monkeypatch):
    b = make_backend(sampling={"temperature": 0.6, "top_p": 0.8})
    sent = _run(b, monkeypatch, [_FakeResponse(_text_response("Hi.")), _FakeResponse(_text_response("Hi."))])
    assert sent[0]["temperature"] == 0.6 and sent[0]["top_p"] == 0.8
    sent = _run(b, monkeypatch, [_FakeResponse(_text_response("Hi.")), _FakeResponse(_text_response("Hi."))], temperature=0.2)
    assert sent[0]["temperature"] == 0.2 and sent[0]["top_p"] == 0.8


def test_two_settings_of_one_model_are_two_series():
    a = {"model_id": "qwen4", "settings": '{"sent": {"temperature": 0.3}, "think": null}'}
    b = {"model_id": "qwen4", "settings": '{"sent": {}, "think": null}'}
    legacy = {"model_id": "qwen4", "temperature": 0.3, "settings": None}
    assert store.series_key(a) != store.series_key(b)
    assert store.series_key(a) == store.series_key(legacy)  # an old run sent its 0.3 too
    assert store.run_settings(legacy)["sent"] == {"temperature": 0.3}


def test_a_resumed_run_keeps_its_settings():
    from services.benchmark.runner import _with_settings

    rm = {"model": "qwen4", "temperature": 1.0, "think": True}
    out = _with_settings(rm, {"sent": {"temperature": 0.3}, "think": False})
    assert out["temperature"] == 0.3 and out["think"] is False
    assert "top_p" not in _with_settings({"top_p": 0.5}, {"sent": {}})  # set later: not this run's


def test_thinking_off_reaches_ollama_as_reasoning_effort_none(make_backend, monkeypatch):
    """Ollama's /v1 ignores `think: false` (measured): thinking stayed on."""
    b = make_backend(think=False)
    b._ollama = True
    sent = _run(b, monkeypatch, [_FakeResponse(_text_response("Hi.")), _FakeResponse(_text_response("Hi."))])
    assert sent[0]["reasoning_effort"] == "none" and sent[0]["think"] is False
    other = make_backend(think=False)  # not Ollama: no effort value it may not know
    sent = _run(other, monkeypatch, [_FakeResponse(_text_response("Hi.")), _FakeResponse(_text_response("Hi."))])
    assert "reasoning_effort" not in sent[0]
    on = make_backend(think=True)
    on._ollama = True
    sent = _run(on, monkeypatch, [_FakeResponse(_text_response("Hi.")), _FakeResponse(_text_response("Hi."))])
    assert "reasoning_effort" not in sent[0]
