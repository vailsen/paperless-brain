---
paths:
  - "services/model_host.py"
  - "services/gpu_yield.py"
  - "services/inference_activity.py"
  - "app_ui/inference_*.py"
  - "app_ui/background_pause.py"
  - "app_ui/pages/dashboard.py"
  - "proactive/gate.py"
  - "werkbank/llm_lane.py"
---

# Sleeping GPU host, GPU yield, compute status

### Sleeping GPU host, GPU yield

**paperless-brain has no power management.** No Wake-on-LAN, no idle shutdown, no power buttons (removed — a wake-on-request proxy in front of the GPU host does that; contract in docs/operations.md, "Sleeping GPU host"). Do not add any back. Leftover settings only log a warning once (`config/deprecations.py`).

`services/model_host.py` is all the app knows of that proxy: `proxy_status(url)` (`GET /proxy/status` → `{"host": "asleep|waking|up|shutting_down"}`, None for a plain server), `headers()` for local inference (`X-Idle-Profile: background` in the worker process, `X-No-Wake: 1` inside `no_wake()`), and `READ_TIMEOUT_S` (330 s: a held request waits for boot + model load — every local-inference read timeout must cover it). Requests to a local model host merge `model_host.headers()` into their own (llm_lane, vision, embeddings, chat stream).

The proactive gate (`proactive/gate.py`) decides by `/proxy/status`: with `may_wake` (inside a sweep window or a fresh user request) `asleep`/`waking` count as ready — the job's request wakes the host; otherwise only `up`. The worker runs a job outside a window inside `model_host.no_wake()`, so a host that fell asleep meanwhile is not woken. Without a proxy the gate probes the endpoint. The chat shows "The model host is starting…" (right away when the proxy says asleep/waking, after ~5 s without output from a plain server, never when the proxy says up) until the model's first output — thinking, text or a tool call, never the round's start, which comes before the request is sent; "Thinking" shows only once the model thinks; a Werkbank run checks its endpoint first (`pipeline.ensure_host`: a proxy counts as there, a plain server must answer).

`services/gpu_yield.py` is *not* power logic: the app stamps its inference requests (`touch()`, only in the app process) into `data/activity_state.json`; the worker starts no LLM job while `app_busy()` (within `APP_YIELD_S`). `chat_touch`/`chat_busy` are process-local (Werkbank runs, embedding syncs wait for a chatting user). The worker calls `set_role("worker")` at start.

**"Pause background work"** (dashboard, under the model host's compute lines, `app_ui/background_pause.py`; only with proactive on): any user pauses the worker's model jobs for 1 h, 3 h or until 07:00 (`gpu_yield.pause` / `paused`, same file). One model host, so one user's pause is everyone's; every dashboard shows who and "Resume now". While it holds the worker claims no LLM job, local or cloud; jobs without a model (reminders, polls) still run, the job already running finishes, and a pause past its end is simply over. It does not stop a sync, a chat or a Werkbank run the app is doing.

### Compute status

`services/inference_activity.py`, shown by `app_ui/inference_status.py` on the dashboard.
The dashboard never waits for its slowest service: the last answers (`dashboard._STATUS_CACHE`)
are painted at once and each row again as its own probe answers; the deadline access check
asks Paperless for ids only (`PaperlessClient.readable_ids`, never a cache — deadline text is
document content).
Ollama's `/api/ps` says what is loaded, never whether it generates — so every model
request of the app *and* the worker is bracketed with `inference_activity.track(base_url,
model)` (shared file `data/inference_activity.json`, `flock`, written at start and end
only). A new call path to a model goes through `track` too, or the dashboard calls the
host idle while it works. Tracking never fails a request.

**The row is "Local inference", not "Ollama"** (2026-12-16), and the app knows no engine or proxy
by name: any OpenAI-compatible endpoint. Up or not is the standard `/v1/models` (plus the
sleeping-host contract's asleep / waking, `model_host`). **What is in memory comes from that
same list**: a server that marks each model `"status": {"value": "loaded"}` (`"asleep"` when its
engine freed the VRAM) — llama.cpp's router, or a proxy in front of several engines that follows
it (wol-llm-proxy does, Basalt included) — else Ollama's `/api/ps`
(`inference_activity.loaded_models`). Never a proxy-specific field. Tokens/s is the app's own
timing of its requests (`track`), whatever answers.
**Every tracked request leaves a history line** (`data/inference_history.jsonl`,
`inference_activity.history`, 14 days, pruned under the same lock): start, duration, model,
purpose, user (`inference_activity.user`, else the chat turn's owner), tokens, ok. The
timeline button on that row opens `app_ui/inference_timeline.py` — a 24-hour track per day,
the five busiest models in validated colours (by name, so a colour stays), the rest grey, and
the same numbers as tables (by model / use; by user and the users in tooltips for an admin
only — `for_viewer` drops the field before anything is drawn).

A loaded model partly outside VRAM (`inference_activity.cpu_share`, from
`/api/ps` `size` vs `size_vram`) is what makes a fast model crawl: the dashboard
shows the share, the chat yields `OffloadEvent` once per turn, and every local
request logs `[chat-timing]` (prompt size, first token, tokens/s). **A chat turn
runs as a background task with no UI slot**: anything that creates UI from it
(`ui.notify` included) goes inside `with messages_container:` — a bare
`ui.notify` for that warning raised and ended every answer (0.20.x, hotfixed).

**The context ring is an estimate of what the model reads**: system prompt +
tool schemas of the last turn (`ctx_base_chars`) + the stored messages. Never
Ollama's `prompt_tokens` alone — it counts only the tokens it evaluated, not a
prefix reused from its cache (`chat_service.reported_or_estimate`).
