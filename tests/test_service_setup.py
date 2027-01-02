"""Where Docling and Whisper run: the admin's setting, seeded from `.env`."""

import asyncio
import json
import types

import httpx
import pytest

from config.settings import settings
from services import docling_reader as dr
from services import local_install, service_setup as ss, transcription, whisper_local
from werkbank import settings_store as ws


@pytest.fixture
def store(monkeypatch):
    """The settings table as a dict, and an empty .env."""
    rows: dict[str, str] = {}
    monkeypatch.setattr(ws, "get", lambda k: rows.get(k, ""))
    monkeypatch.setattr(ws, "set_value", rows.__setitem__)
    for name, value in {"docling_url": "", "docling_api_key": "", "whisper_url": "", "whisper_api_key": "",
                        "whisper_model": "whisper-1", "whisper_language": "", "admin_users": "alice",
                        "searxng_host": "http://localhost:8888"}.items():
        monkeypatch.setattr(settings, name, value)
    settings.model_fields_set.discard("searxng_host")
    monkeypatch.setattr(dr, "last_failure", None)
    return rows


_CLIENT = httpx.AsyncClient


def _http(monkeypatch, handler):
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda *a, **kw: _CLIENT(*a, **{**kw, "transport": httpx.MockTransport(handler)}))


def test_without_any_setting_docling_runs_here_and_whisper_is_off(store):
    assert ss.get(ss.DOCLING)["use"] == "local" and dr.endpoint() == ""
    assert ss.get(ss.WHISPER)["use"] == "off" and not transcription.is_configured()
    ss.adopt_env()
    assert store == {}


def test_env_is_taken_over_once_with_the_key_sealed(store, monkeypatch):
    monkeypatch.setattr(settings, "docling_url", "http://gpu:5001/")
    monkeypatch.setattr(settings, "whisper_url", "http://127.0.0.1:9000/v1")
    monkeypatch.setattr(settings, "whisper_api_key", "secret-key")
    monkeypatch.setattr(settings, "whisper_model", "large-v3-turbo")
    monkeypatch.setattr(settings, "whisper_language", "de")
    before = ss.get(ss.DOCLING), ss.get(ss.WHISPER)
    ss.adopt_env()
    assert (ss.get(ss.DOCLING), ss.get(ss.WHISPER)) == before
    assert before[0]["use"] == "remote" and dr.endpoint() == "http://gpu:5001"
    assert "secret-key" not in store[ss.WHISPER] and ss.key_of(ss.WHISPER) == "secret-key"
    # From here on .env says nothing.
    monkeypatch.setattr(settings, "whisper_url", "http://other/v1")
    monkeypatch.setattr(settings, "docling_url", "")
    ss.adopt_env()
    assert ss.get(ss.WHISPER)["url"] == "http://127.0.0.1:9000/v1" and dr.use() == "remote"


def test_without_an_admin_env_stays_in_charge(store, monkeypatch):
    monkeypatch.setattr(settings, "admin_users", "")
    monkeypatch.setattr(settings, "docling_url", "http://gpu:5001")
    ss.adopt_env()
    assert store == {} and dr.endpoint() == "http://gpu:5001"


def test_switching_keeps_address_and_key(store):
    ss.save(ss.DOCLING, use="remote", url="gpu:5001", key="k1")
    ss.save(ss.DOCLING, use="local")
    assert dr.endpoint() == ""
    ss.save(ss.DOCLING, use="remote")
    assert dr.endpoint() == "http://gpu:5001" and ss.key_of(ss.DOCLING) == "k1"
    ss.save(ss.DOCLING, key="")
    assert ss.key_of(ss.DOCLING) == "" and not ss.get(ss.DOCLING)["has_key"]


@pytest.mark.parametrize("changes", [{"use": "remote"}, {"use": "x"}, {"use": "remote", "url": "ftp://x"},
                                     {"use": "remote", "url": "http://"}])
def test_nonsense_is_not_stored(store, changes):
    with pytest.raises(ValueError):
        ss.save(ss.WHISPER, **changes)
    assert store == {}


def test_an_unreadable_row_falls_back(store):
    store[ss.DOCLING] = "{broken"
    assert ss.get(ss.DOCLING)["use"] == "local"


def test_docling_off_converts_nothing(store):
    ss.save(ss.DOCLING, use="off")
    with pytest.raises(RuntimeError):
        asyncio.run(dr.convert(b"", 1, 1, scan=False))
    with pytest.raises(RuntimeError):  # the inbox too
        asyncio.run(dr.convert(b"", 1, 1, scan=False, local=True))


def test_a_refused_key_is_remembered_and_cleared_by_the_next_success(store, monkeypatch):
    ss.save(ss.DOCLING, use="remote", url="http://gpu:5001", key="k1")
    seen = []
    _http(monkeypatch, lambda r: seen.append(r.headers.get("x-api-key")) or httpx.Response(401))
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(dr.convert(b"", 1, 1, scan=False))
    assert seen == ["k1"] and "key was refused" in dr.last_failure["text"]
    monkeypatch.setattr(dr, "_local_sync", lambda *a: "inbox")
    asyncio.run(dr.convert(b"", 1, 1, scan=False, local=True))
    assert dr.last_failure  # the inbox reads here: says nothing about the remote one

    async def ok(*_a):
        return "run"

    monkeypatch.setattr(dr, "_remote", ok)
    asyncio.run(dr.convert(b"", 1, 1, scan=False))
    assert dr.last_failure is None


@pytest.mark.parametrize("poll, health, expected", [
    (httpx.Response(404), httpx.Response(200), "ok"),
    (httpx.Response(401), httpx.Response(200), "key"),
    (httpx.Response(403), httpx.Response(200), "key"),
    (httpx.Response(503, json={"host": "asleep"}), httpx.Response(503), "asleep"),
    (httpx.Response(503, text="busy"), httpx.Response(503), "other"),
    (httpx.Response(404), httpx.Response(404), "other"),
])
def test_docling_check(monkeypatch, poll, health, expected):
    def answer(request):
        assert request.headers["x-no-wake"] == "1" and request.headers["x-api-key"] == "k"
        return health if request.url.path == "/health" else poll

    _http(monkeypatch, answer)
    assert asyncio.run(dr.check("http://gpu:5001", "k")) == expected


def test_whisper_check_sends_real_audio(monkeypatch):
    def answer(request):
        assert request.headers["authorization"] == "Bearer k" and b"WAVE" in request.content
        return httpx.Response(200, json={"text": ""})

    _http(monkeypatch, answer)
    assert asyncio.run(transcription.check("http://w/v1", "k", "m")) == ""
    _http(monkeypatch, lambda r: httpx.Response(401))
    assert "API key" in asyncio.run(transcription.check("http://w/v1", "k", "m"))


def test_whisper_here_gets_model_and_language(store, monkeypatch):
    ss.save(ss.WHISPER, use="local", local_model="small", language="de")
    seen = []
    monkeypatch.setattr(whisper_local, "transcribe", lambda *a: seen.append(a) or "Hallo")
    assert asyncio.run(transcription.transcribe(b"x", "a.webm", "audio/webm")) == "Hallo"
    asyncio.run(transcription.transcribe(b"x", "a.webm", "audio/webm", language="auto"))
    assert seen == [(b"x", "small", "de"), (b"x", "small", "")]


def test_whisper_without_its_model_downloads_it_and_says_so(store, monkeypatch, tmp_path):
    ss.save(ss.WHISPER, use="local")
    started = []
    monkeypatch.setattr(local_install, "_repo_dir", lambda repo: tmp_path / "none")
    monkeypatch.setattr(local_install, "start", lambda key, fn: started.append(key))
    with pytest.raises(transcription.TranscriptionError, match="still being downloaded"):
        asyncio.run(transcription.transcribe(b"x", "a.webm", "audio/webm"))
    assert started == ["whisper:large-v3-turbo"]


def test_a_half_finished_download_is_not_installed(monkeypatch, tmp_path):
    monkeypatch.setattr(local_install, "_repo_dir", lambda repo: tmp_path)
    snap = tmp_path / "snapshots" / "abc"
    snap.mkdir(parents=True)
    (snap / "config.json").write_text("{}")
    (snap / "tokenizer.json").write_text("{}")
    assert not whisper_local.installed("small")
    (snap / "model.bin").write_bytes(b"x")
    assert whisper_local.installed("small")


def test_a_failed_download_says_why_and_can_be_repeated():
    def boom():
        raise OSError("no space left")

    def wait():
        for _ in range(200):
            if local_install.status("t")["state"] != "running":
                return local_install.status("t")
            asyncio.run(asyncio.sleep(0.01))

    local_install.start("t", boom)
    assert wait() == {"state": "failed", "error": "OSError: no space left"}
    local_install.start("t", lambda: None)
    assert wait()["state"] == "done"


def test_status_questions_carry_the_key(monkeypatch):
    from app_ui.pages import dashboard
    from proactive import gate
    from services import chat_service, inference_activity, model_registry, sampling

    seen = []

    def answer(request):
        seen.append((request.url.path, request.headers.get("authorization")))
        return httpx.Response(200, json={"data": [], "models": [], "parameters": ""})

    _http(monkeypatch, answer)

    async def connected(*_a):
        async def closed():
            return None
        return None, types.SimpleNamespace(close=lambda: None, wait_closed=closed)

    monkeypatch.setattr(asyncio, "open_connection", connected)

    async def ask():
        await inference_activity.loaded_models("http://h:1/v1", "k")
        await chat_service._fetch_ollama_ctx("http://h:1/v1", "m", "k")
        await chat_service._ollama_offload("http://h:1/v1", "m", "k")
        await sampling.model_defaults("http://h:1/v1", "m", api_key="k")
        await gate.probe("http://h:1", api_key="k")
        await dashboard._probe_endpoint("http://h:1", "k")

    asyncio.run(ask())
    assert {p for p, _a in seen} == {"/v1/models", "/api/ps", "/api/show", "/api/version"}
    assert {a for _p, a in seen} == {"Bearer k"}

    monkeypatch.setattr(model_registry, "get_models", lambda u, t: [
        {"base_url": "http://other:1/v1", "api_key": "wrong"}, {"base_url": "http://h:1/v1", "api_key": "k"}])
    assert dashboard._server_key("http://h:1", "alice", "t") == "k"
    assert dashboard._server_key("http://h:1") == ""


def test_an_operator_host_that_wants_a_key_does_not_stop_the_worker(monkeypatch):
    from proactive.gate import InferenceGate

    _http(monkeypatch, lambda r: httpx.Response(401))
    asyncio.run(InferenceGate(server="http://h:1", operator_models=["m"]).verify())


def test_stored_row_holds_no_plain_key(store):
    ss.save(ss.DOCLING, use="remote", url="http://gpu:5001", key="plain")
    assert json.loads(store[ss.DOCLING])["key"] not in ("", "plain")


def test_searxng_default_address_is_used_but_not_stored_and_off_means_off(store, monkeypatch):
    from proactive import web
    from services import chat_service, service_status
    from werkbank.v2 import registry

    assert ss.searxng_url() == "http://localhost:8888"
    ss.adopt_env()
    assert store == {}
    monkeypatch.setattr(settings, "searxng_host", "http://s:8888/")
    ss.adopt_env()
    monkeypatch.setattr(settings, "searxng_host", "http://ignored")
    assert ss.searxng_url() == "http://s:8888" and "web" in registry.user_capabilities("", "")

    _http(monkeypatch, lambda r: pytest.fail("no request while switched off"))
    ss.save(ss.SEARXNG, use="off")
    assert ss.searxng_url() == "" and "web" not in registry.user_capabilities("", "")
    assert asyncio.run(web._searx("q", max_results=1, language="")) == []
    assert "switched off" in asyncio.run(chat_service._tool_web_search({"query": "q"}))[0]
    assert asyncio.run(service_status.searxng()) is None


@pytest.mark.parametrize("answer, expected", [
    (httpx.Response(200, json={"results": []}), "ok"), (httpx.Response(403), "json"),
    (httpx.Response(200, text="<html>"), "other"), (httpx.Response(404), "other")])
def test_searxng_check(monkeypatch, answer, expected):
    from services.service_status import check_searxng

    _http(monkeypatch, lambda r: answer)
    assert asyncio.run(check_searxng("http://s")) == expected
