"""The CPU-offload warning comes only when other models hold GPU memory.

qwen4 35B-A3B (37 GB) does not fit a 32 GB GPU on its own; warning about that
told the user to do something nothing could fix."""

from __future__ import annotations

import asyncio

from services import chat_service as cs

GB = 1 << 30


class _Resp:
    status_code = 200

    def __init__(self, models):
        self._m = models

    def json(self):
        return {"models": self._m}


class _Client:
    def __init__(self, models):
        self._m = models

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, _url):
        return _Resp(self._m)


def _probe(monkeypatch, models):
    monkeypatch.setattr(cs.httpx, "AsyncClient", lambda **kw: _Client(models))
    return asyncio.run(cs._ollama_offload("http://ollama.invalid:11434/v1", "qwen4"))


def test_alone_and_too_big_names_no_other_model(monkeypatch):
    got = _probe(monkeypatch, [{"name": "qwen4", "size": 37 * GB, "size_vram": 23 * GB}])
    assert got == (38, [])


def test_another_model_in_gpu_memory_is_named(monkeypatch):
    got = _probe(monkeypatch, [{"name": "qwen4", "size": 37 * GB, "size_vram": 15 * GB},
                               {"name": "gemma4", "size": 9 * GB, "size_vram": 9 * GB},
                               {"name": "on-cpu", "size": 2 * GB, "size_vram": 0}])
    assert got == (59, ["gemma4"])
