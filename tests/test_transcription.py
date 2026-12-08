"""Transcription client: request shape and error mapping.

Every failure has to reach the user as a sentence they can act on. A generic
"something went wrong" for a wrong API key or a service that is simply not
running turns a two-minute fix into a support question.
"""

import asyncio

import httpx
import pytest

from config.settings import settings
from services import transcription as T


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(settings, "whisper_url", "http://whisper.invalid/v1", raising=False)
    monkeypatch.setattr(settings, "whisper_api_key", "", raising=False)
    monkeypatch.setattr(settings, "whisper_model", "whisper-1", raising=False)
    monkeypatch.setattr(settings, "whisper_language", "", raising=False)


def _mock_transport(monkeypatch, handler):
    """Route every request through `handler` instead of the network."""
    transport = httpx.MockTransport(handler)
    original = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs["transport"] = transport
        return original(*args, **kwargs)

    monkeypatch.setattr(T.httpx, "AsyncClient", factory)


# ── Configuration gate ────────────────────────────────────────────────────────


def test_unconfigured_is_reported_not_attempted(monkeypatch):
    monkeypatch.setattr(settings, "whisper_url", "", raising=False)
    assert not T.is_configured()
    with pytest.raises(T.TranscriptionError):
        _run(T.transcribe(b"x", "a.webm", "audio/webm"))


# ── Request shape ─────────────────────────────────────────────────────────────


def test_posts_multipart_to_the_transcriptions_endpoint(monkeypatch, configured):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = request.content
        return httpx.Response(200, json={"text": "Klempner kommt Dienstag."})

    _mock_transport(monkeypatch, handler)
    assert _run(T.transcribe(b"audio-bytes", "memo.webm", "audio/webm")) == "Klempner kommt Dienstag."
    assert seen["url"] == "http://whisper.invalid/v1/audio/transcriptions"
    assert b"audio-bytes" in seen["body"]
    assert b"whisper-1" in seen["body"]
    # No key configured → no header at all, rather than an empty Bearer
    assert seen["auth"] is None


def test_api_key_and_language_are_sent_when_set(monkeypatch, configured):
    monkeypatch.setattr(settings, "whisper_api_key", "sk-abc", raising=False)
    monkeypatch.setattr(settings, "whisper_language", "de", raising=False)
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = request.content
        return httpx.Response(200, json={"text": "ok ok ok"})

    _mock_transport(monkeypatch, handler)
    _run(T.transcribe(b"x", "memo.webm", "audio/webm"))
    assert seen["auth"] == "Bearer sk-abc"
    assert b"de" in seen["body"]


def test_a_trailing_slash_on_the_url_does_not_double_up(monkeypatch, configured):
    monkeypatch.setattr(settings, "whisper_url", "http://whisper.invalid/v1/", raising=False)
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, json={"text": "ok ok ok"})

    _mock_transport(monkeypatch, handler)
    _run(T.transcribe(b"x", "memo.webm", "audio/webm"))
    assert seen["url"] == "http://whisper.invalid/v1/audio/transcriptions"


# ── Error mapping ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("status,fragment", [
    (401, "API key"),
    (403, "API key"),
    (413, "too large"),
    (500, "error"),
])
def test_http_errors_become_actionable_messages(monkeypatch, configured, status, fragment):
    _mock_transport(monkeypatch, lambda r: httpx.Response(status, text="nope"))
    with pytest.raises(T.TranscriptionError) as exc:
        _run(T.transcribe(b"x", "memo.webm", "audio/webm"))
    assert fragment in str(exc.value)


def test_an_unreachable_service_says_so(monkeypatch, configured):
    def handler(request):
        raise httpx.ConnectError("refused")

    _mock_transport(monkeypatch, handler)
    with pytest.raises(T.TranscriptionError) as exc:
        _run(T.transcribe(b"x", "memo.webm", "audio/webm"))
    assert "unreachable" in str(exc.value)


def test_a_timeout_says_so(monkeypatch, configured):
    def handler(request):
        raise httpx.ReadTimeout("slow")

    _mock_transport(monkeypatch, handler)
    with pytest.raises(T.TranscriptionError) as exc:
        _run(T.transcribe(b"x", "memo.webm", "audio/webm"))
    assert "timed out" in str(exc.value)


def test_a_non_json_response_does_not_raise_a_raw_parse_error(monkeypatch, configured):
    _mock_transport(monkeypatch, lambda r: httpx.Response(200, text="<html>oops</html>"))
    with pytest.raises(T.TranscriptionError) as exc:
        _run(T.transcribe(b"x", "memo.webm", "audio/webm"))
    assert "unreadable" in str(exc.value)


# ── Per-user dictation language ───────────────────────────────────────────────
# WHISPER_LANGUAGE is the installation's default; the language a user speaks is
# theirs. The override has to reach the request, and "auto" has to mean "detect"
# rather than being sent as a language code the API does not know.


def test_language_argument_overrides_the_env_default(monkeypatch, configured):
    monkeypatch.setattr(settings, "whisper_language", "de", raising=False)
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content
        return httpx.Response(200, json={"text": "ok ok ok"})

    _mock_transport(monkeypatch, handler)
    _run(T.transcribe(b"x", "memo.webm", "audio/webm", language="fr"))
    assert b'name="language"\r\n\r\nfr' in seen["body"]
    assert b'name="language"\r\n\r\nde' not in seen["body"]


def test_auto_omits_the_language_field_entirely(monkeypatch, configured):
    monkeypatch.setattr(settings, "whisper_language", "de", raising=False)
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content
        return httpx.Response(200, json={"text": "ok ok ok"})

    _mock_transport(monkeypatch, handler)
    _run(T.transcribe(b"x", "memo.webm", "audio/webm", language="auto"))
    assert b'name="language"' not in seen["body"]


def test_no_language_argument_keeps_the_env_default(monkeypatch, configured):
    monkeypatch.setattr(settings, "whisper_language", "de", raising=False)
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content
        return httpx.Response(200, json={"text": "ok ok ok"})

    _mock_transport(monkeypatch, handler)
    _run(T.transcribe(b"x", "memo.webm", "audio/webm"))
    assert b'name="language"\r\n\r\nde' in seen["body"]
