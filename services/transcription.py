"""Speech-to-text via any OpenAI-compatible /v1/audio/transcriptions endpoint.

Not shipped with the app — the user points `WHISPER_URL` at their own service
(Speaches, hwdsl2/whisper-server, whisper.cpp --inference-path, Groq, OpenAI …).
Same bring-your-own-endpoint principle as the chat model registry: no hardcoded
provider, no bundled model, no new runtime dependency.
"""

import logging

import httpx

from config.settings import settings

_log = logging.getLogger(__name__)

# Transcription is CPU-bound on a self-hosted box. Measured reference: ~6s for
# 30s of speech on an 8-core CPU with large-v3-turbo, so this is generous
# headroom for a long memo rather than a tight bound.
_TIMEOUT = httpx.Timeout(connect=5.0, read=180.0, write=30.0, pool=5.0)


class TranscriptionError(Exception):
    """Raised with a message intended to be shown to the user."""


def is_configured() -> bool:
    return bool(settings.whisper_url.strip())


async def transcribe(
    audio: bytes,
    filename: str,
    content_type: str,
    language: str | None = None,
) -> str:
    """POST the recording, return the transcript text.

    The audio is forwarded exactly as the browser recorded it (usually
    webm/opus). Every service listed above runs the upload through ffmpeg, so
    no client-side transcoding is needed.

    ``language`` (ISO-639-1) overrides the server-wide ``WHISPER_LANGUAGE`` for
    this one request — the language a user speaks is a per-user fact, while the
    env var is only the installation's default. Pass ``"auto"`` to force
    detection even when a default is configured.
    """
    if not is_configured():
        raise TranscriptionError("No transcription service configured.")

    url = f"{settings.whisper_url.rstrip('/')}/audio/transcriptions"
    headers = {}
    if settings.whisper_api_key:
        headers["Authorization"] = f"Bearer {settings.whisper_api_key}"

    data = {"model": settings.whisper_model or "whisper-1"}
    lang = (language or "").strip() or settings.whisper_language
    # "auto" is not a language the API knows — omitting the field is how you ask
    # Whisper to detect one.
    if lang and lang.strip().lower() != "auto":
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
