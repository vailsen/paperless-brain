"""Speech to text: on this server (`services/whisper_local.py`) or through any
OpenAI-compatible /v1/audio/transcriptions endpoint (Speaches,
hwdsl2/whisper-server, whisper.cpp --inference-path, Groq, OpenAI …).

Optional and off until the admin picks one (`services/service_setup.py`).
"""

import asyncio
import io
import logging
import wave

import httpx

from services import service_setup, whisper_local

_log = logging.getLogger(__name__)

# Transcription is CPU-bound on a self-hosted box. Measured reference: ~6s for
# 30s of speech on an 8-core CPU with large-v3-turbo, so this is generous
# headroom for a long memo rather than a tight bound.
_TIMEOUT = httpx.Timeout(connect=5.0, read=180.0, write=30.0, pool=5.0)


class TranscriptionError(Exception):
    """Raised with a message intended to be shown to the user."""


def is_configured() -> bool:
    return service_setup.get(service_setup.WHISPER)["use"] != "off"


async def transcribe(
    audio: bytes,
    filename: str,
    content_type: str,
    language: str | None = None,
) -> str:
    """POST the recording, return the transcript text.

    The audio is forwarded exactly as the browser recorded it (usually
    webm/opus). Every service listed above decodes it itself, so no
    client-side transcoding is needed.

    ``language`` (ISO-639-1) overrides the admin's default for this one request
    — the language a user speaks is a per-user fact. Pass ``"auto"`` to force
    detection even when a default is set.
    """
    setup = service_setup.get(service_setup.WHISPER)
    if setup["use"] == "off":
        raise TranscriptionError("No transcription service configured.")

    lang = (language or "").strip() or setup["language"]
    # "auto" is not a language the API knows — omitting the field is how you ask
    # Whisper to detect one.
    if lang.strip().lower() == "auto":
        lang = ""
    if setup["use"] == "local":
        return await _local(audio, setup["local_model"], lang)
    return await _remote(audio, filename, content_type, setup, service_setup.key_of(service_setup.WHISPER), lang)


async def _local(audio: bytes, model: str, language: str) -> str:
    try:
        return await asyncio.to_thread(whisper_local.transcribe, audio, model, language)
    except whisper_local.NotReady as exc:
        raise TranscriptionError("The speech model is still being downloaded. Try again in a few minutes.") from exc
    except TimeoutError as exc:
        raise TranscriptionError("The transcription took too long.") from exc
    except ValueError as exc:
        _log.warning("local transcription: %s", exc)
        raise TranscriptionError("The recording could not be read.") from exc


def _silence() -> bytes:
    """One second of silence as WAV: what the admin's test sends."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * 16000)
    return buf.getvalue()


async def check(url: str, key: str, model: str) -> str:
    """The admin's test of a remote service: "" when it transcribes, else why not."""
    try:
        await _remote(_silence(), "test.wav", "audio/wav", {"url": url, "model": model}, key, "")
    except TranscriptionError as exc:
        return str(exc)
    return ""


async def _remote(audio: bytes, filename: str, content_type: str, setup: dict, key: str, lang: str) -> str:
    url = f"{setup['url'].rstrip('/')}/audio/transcriptions"
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    data = {"model": setup["model"] or "whisper-1"}
    if lang:
        data["language"] = lang

    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(
                url,
                headers=headers,
                data=data,
                files={"file": (filename, audio, content_type)},
            )
    except httpx.TimeoutException as exc:
        raise TranscriptionError("The transcription service timed out.") from exc
    except httpx.HTTPError as exc:
        _log.warning("transcription request to %s failed: %s", url, exc)
        raise TranscriptionError("The transcription service is unreachable.") from exc

    if resp.status_code == 401 or resp.status_code == 403:
        raise TranscriptionError("The transcription service rejected the API key.")
    if resp.status_code == 413:
        raise TranscriptionError("The recording is too large for the transcription service.")
    if resp.status_code >= 400:
        _log.warning("transcription failed: HTTP %s — %s", resp.status_code, resp.text[:400])
        raise TranscriptionError(
            f"The transcription service returned an error ({resp.status_code})."
        )

    try:
        body = resp.json()
    except ValueError as exc:
        raise TranscriptionError("The transcription service returned an unreadable response.") from exc

    return (body.get("text") or "").strip()
