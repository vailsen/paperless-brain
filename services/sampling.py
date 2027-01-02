"""Sampling settings of a chat model: what the user overrides, what the model brings.

A model is tuned for its own sampling values, and whoever packaged it usually
set them (an Ollama Modelfile: Qwen temperature 1, top_k 20; Gemma top_k 64).
So **an empty field sends nothing** and the model's own value applies; only a
value the user typed is sent. A fixed app default (it was 0.3) overrode exactly
the one value every model agreed on.

Only what an OpenAI-compatible endpoint honours per request is an override
(`OVERRIDES`). Ollama's `/v1` ignores `top_k`, `min_p` and `repeat_penalty`
(measured on 0.40.21: `top_k=1` at temperature 1.5 still varied), so those are
shown as the model's values (`READ_ONLY`), changed in the Modelfile — an
override the server drops would be recorded as a setting that never applied.

Chat and benchmark read the same model entry, so a benchmark measures what the
chat runs. The Anthropic backend sends none of them (the API rejects them).
"""

from __future__ import annotations

import re

import httpx

#: Overrides an OpenAI-compatible request carries: key → (min, max).
OVERRIDES: dict[str, tuple[float, float]] = {
    "temperature": (0.0, 2.0),
    "top_p": (0.0, 1.0),
    "presence_penalty": (-2.0, 2.0),
    "frequency_penalty": (-2.0, 2.0),
}
#: What a model brings that no per-request field changes on Ollama.
READ_ONLY = ("top_k", "min_p", "repeat_penalty")

_SHORT = {"temperature": "T", "top_p": "top_p", "presence_penalty": "presence",
          "frequency_penalty": "frequency", "top_k": "top_k", "min_p": "min_p",
          "repeat_penalty": "repeat"}


def overrides(model: dict | None) -> dict[str, float]:
    """The values the user set for this model — only those are sent."""
    out: dict[str, float] = {}
    for k, (lo, hi) in OVERRIDES.items():
        v = (model or {}).get(k)
        if v is None or v == "":
            continue
        try:
            out[k] = min(max(float(v), lo), hi)
        except (TypeError, ValueError):
            continue
    return out


def fmt(v: float) -> str:
    return f"{v:g}"


def label(sent: dict | None, think: bool | None = None) -> str:
    """"T 0.6 · top_p 0.9 · thinking off" — what a run sent; "" for nothing."""
    parts = [f"{_SHORT[k]} {fmt(sent[k])}" for k in OVERRIDES if k in (sent or {})]
    if think is not None:
        parts.append("thinking on" if think else "thinking off")
    return " · ".join(parts)


def defaults_label(defaults: dict | None) -> str:
    """The model's own values, e.g. "T 1 · top_p 0.95 · top_k 20"."""
    keys = [*OVERRIDES, *READ_ONLY]
    return " · ".join(f"{_SHORT[k]} {fmt(defaults[k])}" for k in keys if k in (defaults or {}))


def parse_parameters(text: str) -> dict[str, float]:
    """Ollama's `/api/show` "parameters" text → the sampling values in it."""
    out: dict[str, float] = {}
    wanted = {*OVERRIDES, *READ_ONLY}
    for line in (text or "").splitlines():
        m = re.match(r"\s*(\w+)\s+(\S+)", line)
        if m and m.group(1) in wanted:
            try:
                out[m.group(1)] = float(m.group(2).strip('"'))
            except ValueError:
                pass
    return out


async def model_defaults(base_url: str, model: str, timeout: float = 4.0, api_key: str = "") -> dict[str, float] | None:
    """The model's own sampling values from Ollama's `/api/show`; None when the
    server is no Ollama (a gateway has no such call) or cannot be asked. Never
    wakes a sleeping host for it: the values are a hint, not worth a boot."""
    from services import model_host

    server = re.sub(r"/v1/?$", "", (base_url or "").rstrip("/"))
    if not server or not model:
        return None
    try:
        with model_host.no_wake():
            headers = {**model_host.headers(), **model_host.auth(api_key)}
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(f"{server}/api/show", json={"model": model}, headers=headers)
        if resp.status_code != 200:
            return None
        data = resp.json()
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict) or "parameters" not in data and "model_info" not in data:
        return None
    return parse_parameters(data.get("parameters") or "")
