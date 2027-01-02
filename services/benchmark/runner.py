"""One benchmark run: every visible case, one headless chat turn each.

What a run measures is the model on the user's frozen archive, nothing else:

- **Only the snapshot exists** (`services.test_docs.set_run_ids`): every
  document tool goes through the scoped client, which sees exactly the ids the
  user's first run saw — test documents included, later uploads not.
- **Archive tools only** (`chat_service.BENCHMARK_TOOLS`, visual analysis included —
  it looks with the model under test): no memory, notes,
  web, email, calendar; no memory or note hints inside `search`; no manual
  deadlines in `get_actions`. The Universal expert without personality,
  briefing, archive map or skills — the prompt must not change with the archive.
- **No giving way**: a run does not yield to a chatting user, since a turn that
  waits would be timed as slow. It marks the GPU busy like a chat does
  (`gpu_yield`), so the worker starts nothing meanwhile.
- **One run at a time** in the process, and after a restart a run is stopped,
  never continued on its own (`store.reset_stale_runs`): each case costs calls.
- **Loading time is measured, never counted** (`_cold_load`): one token from
  another model on the same server first, so the tested one has to load again;
  the warm-up's time is the run's `load_ms`. Standard requests only. Not part
  of the completion time. A cloud model, or a server that keeps it loaded, has none.
- **The model is loaded before the clock starts** (`_warm_up`): one untimed
  request with the run's own system prompt and tools, so Ollama's model switch
  (and a sleeping host's boot) is not timed as the first test's answer, and
  the first test reads the same cached prompt prefix as every later one.
- **Stored answers are scored again** when the scoring or the judge changes
  (`rescore`, `score.SCORE_VERSION`, `judge.py`) — the answer is kept. The
  judge reads answers after the run (after a queue's last run), never
  between them.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from urllib.parse import urlparse

from config.settings import settings
from services import test_docs
from services.benchmark import score as scoring
from services.benchmark import store

log = logging.getLogger(__name__)

CASE_TIMEOUT_S = 900
WARM_UP_TIMEOUT_S = 600  # a model switch, or a sleeping host's boot + load
WARM_UP_STEP = "warm-up"
ANSWER_LANGUAGE = "en"  # the shipped set is English; refusals are detected in English


def answer_language(case: dict) -> str:
    """English is enforced only for the shipped set. A user's own test is
    answered in the language it is asked in: forced English turned "grau" into
    "grey" and failed a correct answer. Named in the post-tool reminder when the
    question settles it — written in it, or asking for one ("antworte auf
    deutsch") — as in the chat; else no reminder, and the system prompt decides."""
    if case.get("set_key"):
        return ANSWER_LANGUAGE
    from i18n import conversation_language

    return conversation_language(case.get("question") or "", default="")

_TASKS: dict[str, asyncio.Task] = {}
_QUEUES: dict[str, dict] = {}  # user → {"names": [...], "i": index of the model running now}
_STOP: set[str] = set()
_LIVE: dict[str, dict] = {}  # run_id → {"case": case_id, "started": t, "step": text}


class Busy(Exception):
    """A run is already going."""


class NoCases(Exception):
    """No case the user may run on their snapshot."""


def live(run_id: str) -> dict:
    return dict(_LIVE.get(run_id) or {})


def is_running(run_id: str) -> bool:
    t = _TASKS.get(run_id)
    return bool(t and not t.done())


def stop(run_id: str) -> None:
    _STOP.add(run_id)


async def check_snapshot(user: str, token: str) -> tuple[dict | None, set[int], int]:
    """(snapshot or None, the ids the user sees now, runs invalidated).

    A snapshot id the user can no longer open makes every earlier result
    incomparable: all runs are marked invalid and the snapshot is dropped."""
    from services.paperless import PaperlessClient

    current = await PaperlessClient(settings.paperless_url, token).visible_ids_fresh()
    snap = store.snapshot(user)
    invalidated = 0
    if snap and snap["ids"] - current:
        invalidated = store.invalidate(user)
        log.info("[benchmark] %s: %d snapshot document(s) gone — %d run(s) invalidated",
                 user, len(snap["ids"] - current), invalidated)
        snap = None
    return snap, current, invalidated


def fresh_start(user: str) -> int:
    """The user starts over: every run invalid, the next run takes a new snapshot."""
    return store.invalidate(user)


async def _settings(rm: dict) -> dict:
    """What this run sends (the user's overrides, thinking, output limit) and,
    from an Ollama server, the model's own values — so a run names the settings
    it measured, and the ranking keeps two settings of one model apart."""
    from services import sampling

    defaults = None
    if rm.get("backend") != "anthropic":
        defaults = await sampling.model_defaults(rm.get("base_url", ""), rm.get("model", ""),
                                                 api_key=rm.get("api_key") or "")
    return {"sent": sampling.overrides(rm) if rm.get("backend") != "anthropic" else {},
            "think": rm.get("think"),
            "max_output_tokens": int(rm.get("max_output_tokens") or 0) or None,
            "model_defaults": defaults}


def _with_settings(rm: dict, st: dict) -> dict:
    """The model entry as a run recorded it: a resumed run keeps the settings it
    started with, whatever the model's entry says today."""
    from services.sampling import OVERRIDES

    out = {k: v for k, v in rm.items() if k not in OVERRIDES}
    out.update(st.get("sent") or {})
    if "think" in st:
        out["think"] = st["think"]
    return out


def _model_fields(rm: dict) -> dict:
    host = urlparse(rm.get("base_url") or "").netloc
    if not host and rm.get("backend") == "anthropic":
        host = "api.anthropic.com"
    try:
        from services.embedding_registry import active_id

        emb = active_id()
    except Exception:  # noqa: BLE001
        emb = ""
    from config.version import __version__

    return {"model_name": rm.get("name", ""), "model_id": rm.get("model", ""), "backend": rm.get("backend", ""),
            "host": host, "temperature": sampling_temperature(rm), "embedding": emb,
            "app_version": __version__}


def sampling_temperature(rm: dict) -> float | None:
    from services.sampling import overrides

    return overrides(rm).get("temperature") if rm.get("backend") != "anthropic" else None


# `start(temperature=…)`: AS_SET keeps the model entry's value, None sends none
# (the model's own), a number is sent for this run only — the entry is not changed.
AS_SET = object()


def with_temperature(rm: dict, temperature) -> dict:
    """The model entry with this run's temperature (`AS_SET`: unchanged)."""
    if temperature is AS_SET:
        return rm
    return {**rm, "temperature": temperature}


def temperature_label(temperature) -> str:
    from services.sampling import fmt

    if temperature is AS_SET:
        return ""
    return "T –" if temperature is None else f"T {fmt(float(temperature))}"


async def start(user: str, token: str, model_name: str, *, resume: str | None = None,
                temperature=AS_SET, batch: str = "") -> str:
    """Start (or continue) a run in the background; returns its id. A
    temperature other than `AS_SET` is this run's only (temperature variation);
    `batch` joins it to the other repeats of the same model and setting."""
    if store.running_run() or any(not t.done() for t in _TASKS.values()):
        raise Busy
    from services.model_registry import get_by_name

    rm = get_by_name(model_name, user, token)
    if not rm:
        raise ValueError(model_name)
    rm = with_temperature(rm, temperature)
    snap, current, _n = await check_snapshot(user, token)
    if resume:
        run = store.get_run(resume)
        if not run or run["user"] != user or run["invalid"] or not snap or run["epoch"] != snap["epoch"]:
            raise ValueError(resume)
    if snap is None:
        snap = store.new_snapshot(user, current)
    cases = store.cases_for(user, snap["ids"])
    if not cases:
        raise NoCases
    if resume:
        run_id = resume
        done = store.done_case_ids(run_id)
        cases = [c for c in cases if c["case_id"] not in done]
        store.update_run(run_id, status="running", error="", n_cases=len(done) + len(cases))
        rm = _with_settings(rm, store.run_settings(run))
    else:
        run_id = store.create_run(user, snap["epoch"], n_cases=len(cases), settings=await _settings(rm),
                                  batch=batch, **_model_fields(rm))
    _STOP.discard(run_id)
    task = asyncio.create_task(_run(run_id, user, token, rm, cases, frozenset(snap["ids"])))
    _TASKS[run_id] = task
    return run_id


def queue_of(user: str) -> dict | None:
    """The user's models still to run, one after the other (None: no queue)."""
    q = _QUEUES.get(user)
    return dict(q) if q else None


MAX_REPEATS = 10


async def start_many(user: str, token: str, model_names: list[str],
                     temperatures: list[float | None] | None = None, repeats: int = 1) -> None:
    """Run the models one after the other, each a run of its own. The first starts
    now, so Busy / NoCases reach the caller; a run that is stopped ends the queue.

    With `temperatures` every model runs once per temperature (None: the model's
    own), all of one model's runs together — "temperature variation".

    With `repeats` each model and setting runs that often, one after the other;
    the repeats share a batch, and the ranking shows their mean — one run of a
    local model swings by tens of points on a hard test."""
    names = list(dict.fromkeys(n for n in model_names if n))
    if not names:
        raise ValueError("no model")
    if user in _QUEUES:
        raise Busy
    temps = list(dict.fromkeys(temperatures)) if temperatures else [AS_SET]
    k = max(1, min(int(repeats or 1), MAX_REPEATS))
    jobs = []
    for n in names:
        for t in temps:
            b = uuid.uuid4().hex[:12] if k > 1 else ""
            jobs += [(n, t, b, i) for i in range(k)]

    def label(job) -> str:
        t = temperature_label(job[1])
        out = f"{job[0]} ({t})" if t else job[0]
        return f"{out} {job[3] + 1}/{k}" if k > 1 else out

    async def begin(job) -> str:
        kw = {"batch": job[2]} if job[2] else {}
        if job[1] is not AS_SET:
            kw["temperature"] = job[1]
        return await start(user, token, job[0], **kw)

    first = await begin(jobs[0])
    q = {"names": [label(j) for j in jobs], "i": 0}
    _QUEUES[user] = q

    async def go() -> None:
        rid = first
        try:
            for i in range(len(jobs)):
                if i:
                    q["i"] = i
                    try:
                        rid = await begin(jobs[i])
                    except (Busy, NoCases):
                        break
                    except Exception:  # noqa: BLE001 — a model gone from the registry: the next one
                        log.exception("[benchmark] queue: %s could not start", q["names"][i])
                        continue
                task = _TASKS.get(rid)
                if task:
                    try:
                        await asyncio.shield(task)
                    except Exception:  # noqa: BLE001 — the run's own status says what happened
                        pass
                run = store.get_run(rid)
                if not run or run["status"] == "stopped":
                    break  # the user stopped it: the queue stops too; a failed model is passed
        finally:
            _QUEUES.pop(user, None)
            _judge_after(user, token)

    _QUEUE_TASKS[user] = asyncio.create_task(go())


_QUEUE_TASKS: dict[str, asyncio.Task] = {}


def _backend(rm: dict, user: str, token: str):
    from services.credential_store import load_credentials
    from services.skill_wizard import make_backend

    fallback = (load_credentials(user, token).get("llm") or {}).get("anthropic_api_key", "")
    return make_backend(rm, fallback)


async def _run(run_id: str, user: str, token: str, rm: dict, cases: list[dict], ids: frozenset[int]) -> None:
    from config.chat_prompts import build_system_prompt
    from services import chat_service as cs

    from services.user_prefs import bind_user

    ids_token = test_docs.set_run_ids(ids)
    bind_user(user)  # the page that started the run may be gone long before it ends
    cs._current_owner.set(user)
    cs._current_token.set(token)
    cs._current_scope.set(None)
    cs._current_skills.set([])
    status, error = "done", ""
    try:
        backend = _backend(rm, user, token)
        # The chat's groups a run needs — "visual" brings view_document_page and its rule.
        system = build_system_prompt({"documents", "calculate", "visual"}, user, ANSWER_LANGUAGE)
        tools = [t for t in cs.TOOL_DEFINITIONS if t["name"] in cs.BENCHMARK_TOOLS]
        temperature = None  # the model's own settings and the user's overrides (backend)
        if cases and run_id not in _STOP:
            _LIVE[run_id] = {"case": "", "index": -1, "started": time.monotonic(), "step": WARM_UP_STEP}
            measure = not (store.get_run(run_id) or {}).get("load_ms")  # a resumed run keeps its own
            load_ms = (await _cold_load(rm, backend, system, tools, temperature, user, token) if measure
                       else None)
            if not measure:
                await _warm_up(backend, system, tools, temperature)
            if load_ms is not None:
                store.update_run(run_id, load_ms=load_ms)
        for i, case in enumerate(cases):
            if run_id in _STOP:
                status = "stopped"
                break
            _LIVE[run_id] = {"case": case["case_id"], "index": i, "started": time.monotonic(), "step": ""}
            res = await _one(run_id, backend, system, tools, temperature, case)
            store.add_result(run_id, case["case_id"], res)
    except asyncio.CancelledError:
        status = "stopped"
        raise
    except Exception as exc:  # noqa: BLE001 — the run is marked, the page shows it
        log.exception("[benchmark] run %s failed", run_id)
        status, error = "failed", f"{type(exc).__name__}: {exc}"
    finally:
        test_docs.reset_run_ids(ids_token)
        _LIVE.pop(run_id, None)
        _STOP.discard(run_id)
        from datetime import datetime, timezone

        store.update_run(run_id, status=status, error=error[:500],
                         finished_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        # The judge reads the answers after the run — after a queue's last run,
        # never between them: a local judge swapped out the next tested model.
        if user not in _QUEUES:
            _judge_after(user, token)


def _judge_after(user: str, token: str) -> None:
    """Rescore with the user's judge and let it read the unread answers."""
    try:
        from services.benchmark import judge

        j = judge.current(user, token)
        if j:
            rescore(user, j["model_id"])
            judge.start(user, token)
    except Exception:  # noqa: BLE001 — the code's scores stand
        log.exception("[benchmark] judging for %s could not start", user)


async def _warm_up(backend, system: str, tools: list[dict], temperature: float | None) -> float | None:
    """Load the model before the first test is timed. Untimed, unscored, never
    fatal — a model that cannot answer fails the first test with its own error."""
    from services import chat_service as cs
    from services.gpu_yield import chat_touch, touch

    async def turn() -> None:
        async for ev in backend.run_turn([{"role": "user", "content": "Reply with the single word OK."}], system,
                                         temperature, tools=tools, max_iterations=1,
                                         answer_language=ANSWER_LANGUAGE):
            touch()
            chat_touch()
            if isinstance(ev, cs.DoneEvent):
                break

    t0 = time.monotonic()
    try:
        await asyncio.wait_for(turn(), WARM_UP_TIMEOUT_S)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.info("[benchmark] warm-up failed (%s) — the first test will say why", exc)
        return None
    elapsed = time.monotonic() - t0
    log.info("[benchmark] model ready after %.1f s", elapsed)
    return elapsed


def _host_root(base_url: str) -> str:
    """`http://h:11434/v1` → `http://h:11434`: where Ollama's own API lives."""
    root = (base_url or "").rstrip("/")
    return root[:-3] if root.endswith("/v1") else root


def _same_server(a: str, b: str) -> bool:
    return (a or "").rstrip("/") == (b or "").rstrip("/")


async def _other_model(rm: dict, user: str, token: str) -> dict | None:
    """Another model on the run's server to switch to: one of the user's own
    entries there (a chat model, by their choice), else any the server lists
    that is not a speech model."""
    import httpx

    try:
        from services.model_registry import get_models

        for m in get_models(user, token):
            if (m.get("enabled", True) and m.get("backend") != "anthropic"
                    and _same_server(m.get("base_url", ""), rm.get("base_url", ""))
                    and m.get("model") and m.get("model") != rm.get("model")):
                return {"model": m["model"], "api_key": m.get("api_key", "")}
    except Exception:  # noqa: BLE001
        log.debug("[benchmark] registry not readable", exc_info=True)
    base = (rm.get("base_url") or "").rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=15, headers=_auth(rm.get("api_key", ""))) as c:
            r = await c.get(f"{base}/models")
        for d in (r.json() or {}).get("data") or [] if r.status_code == 200 else []:
            if d.get("id") and d["id"] != rm.get("model") and not d.get("task"):
                return {"model": d["id"], "api_key": rm.get("api_key", "")}
    except Exception:  # noqa: BLE001
        pass
    return None


def _auth(api_key: str) -> dict:
    from services import model_host

    return {**model_host.headers(), **({"Authorization": f"Bearer {api_key}"} if api_key else {})}


async def _switch_to(base_url: str, other: dict) -> bool:
    """One token from `other`: the server loads it, and a server that holds
    one model at a time (or a proxy that hands the card over) puts the
    tested model away."""
    import httpx

    from services import inference_activity, model_host

    base = (base_url or "").rstrip("/")
    try:
        async with inference_activity.track(base, other["model"], "benchmark"):
            async with httpx.AsyncClient(timeout=model_host.READ_TIMEOUT_S,
                                         headers=_auth(other.get("api_key", ""))) as c:
                r = await c.post(f"{base}/chat/completions", json={
                    "model": other["model"], "max_tokens": 1, "stream": False,
                    "messages": [{"role": "user", "content": "OK"}]})
        return r.status_code == 200
    except Exception as exc:  # noqa: BLE001
        log.info("[benchmark] switching to %s failed: %s", other.get("model"), exc)
        return False


async def _still_loaded(rm: dict) -> bool | None:
    """Whether the tested model is still in memory: from the server's model
    list where it reports a status (`loaded`, not asleep — llama.cpp's router
    and engines like it), else Ollama's `/api/ps`. None = the server does not say."""
    import httpx

    base, model = (rm.get("base_url") or "").rstrip("/"), rm.get("model")
    try:
        async with httpx.AsyncClient(timeout=15, headers=_auth(rm.get("api_key", ""))) as c:
            r = await c.get(f"{base}/models")
            entry = next((d for d in ((r.json() or {}).get("data") or [] if r.status_code == 200 else [])
                          if d.get("id") == model), None)
            status = (entry or {}).get("status")
            if isinstance(status, dict) and status.get("value"):
                return status["value"] == "loaded" and not entry.get("asleep")
            ps = await c.get(f"{_host_root(base)}/api/ps")
            if ps.status_code == 200:
                return any(model in (m.get("name"), m.get("model")) for m in (ps.json() or {}).get("models") or [])
    except Exception:  # noqa: BLE001
        pass
    return None


async def _unload_ollama(rm: dict) -> None:
    """Ollama keeps several models when they fit: ask it to drop the tested one."""
    import httpx

    try:
        async with httpx.AsyncClient(timeout=60, headers=_auth(rm.get("api_key", ""))) as c:
            await c.post(f"{_host_root(rm.get('base_url', ''))}/api/generate",
                         json={"model": rm.get("model"), "keep_alive": 0})
    except Exception:  # noqa: BLE001
        pass


async def _cold_load(rm: dict, backend, system: str, tools: list[dict], temperature: float | None,
                     user: str = "", token: str = "") -> int | None:
    """The warm-up after switching to another model on the same server, so
    the tested one has to be loaded again: its time is the loading time (ms).
    Standard requests only — another model is asked for one token. Where the
    server says the tested model is still loaded (Ollama keeps several that
    fit), it is asked to drop it (`keep_alive: 0`); still there, or no other
    model, or a cloud model: None, and the warm-up is an ordinary one. A
    sleeping host wakes on the switch, so the boot is not counted."""
    if rm.get("backend") != "anthropic" and rm.get("base_url"):
        other = await _other_model(rm, user, token)
        ok = bool(other) and await _switch_to(rm["base_url"], other)
        loaded = await _still_loaded(rm) if ok else True
        if ok and loaded:
            await _unload_ollama(rm)
            loaded = await _still_loaded(rm)
        if ok and not loaded:
            elapsed = await _warm_up(backend, system, tools, temperature)
            if elapsed is not None:
                log.info("[benchmark] loading time %.1f s (switched from %s)", elapsed, other["model"])
                return round(elapsed * 1000)
            return None
        log.info("[benchmark] no loading time: %s", "no other model on the server" if not other
                 else "the switch failed" if not ok else "the model stayed loaded")
    await _warm_up(backend, system, tools, temperature)
    return None


def rescore(user: str, judge_id: str = "") -> int:
    """Score the user's stored answers again where the scoring or the judge
    (`judge.py`, its model id; "" = code only) changed since. Only where the
    test is unchanged (same version): its expectations are the ones the answer
    was given against. Returns the number of results updated."""
    from services.benchmark import judge

    cases = {c["case_id"]: c for c in store.list_cases()}
    n = 0
    for run in store.runs(user):
        for x in store.results(run["run_id"]):
            d = x["details"] or {}
            case = cases.get(x["case_id"])
            if ((d.get("score_version") == scoring.SCORE_VERSION and d.get("judge_id", "") == judge_id)
                    or x["error"] or not case or case["version"] != x["case_version"]):
                continue
            s, passed, details = judge.scored(x, case, judge_id)
            store.update_score(run["run_id"], x["case_id"], s, passed, details)
            n += 1
    if n:
        log.info("[benchmark] %s: %d stored answer(s) scored again (scoring v%d, judge %s)", user, n,
                 scoring.SCORE_VERSION, judge_id or "none")
    return n


async def _one(run_id: str, backend, system: str, tools: list[dict], temperature: float | None, case: dict) -> dict:
    from services import chat_service as cs
    from services.gpu_yield import chat_touch, touch

    t0 = time.monotonic()
    ttft = 0
    text: list[str] = []
    trace: list[dict] = []
    rounds = in_tok = out_tok = 0
    speed = {"gen_tokens": 0, "gen_ms": 0, "prefill_tokens": 0, "prefill_ms": 0}
    error = ""

    async def turn() -> None:
        nonlocal ttft, rounds, in_tok, out_tok
        async for ev in backend.run_turn([{"role": "user", "content": case["question"]}], system, temperature,
                                         tools=tools, max_iterations=cs.MAX_ITERATIONS,
                                         answer_language=answer_language(case)):
            touch()  # the GPU is busy: the worker starts nothing meanwhile,
            chat_touch()  # nor do Werkbank runs and embedding syncs in this process
            if isinstance(ev, cs.TextTokenEvent):
                if not ttft:  # a backend without round timing
                    ttft = int((time.monotonic() - t0) * 1000)
                text.append(ev.text)
            elif isinstance(ev, cs.ToolCallEvent):
                trace.append({"tool": ev.tool_name, "input": ev.tool_input})
                if run_id in _LIVE:
                    _LIVE[run_id]["step"] = ev.tool_name
            elif isinstance(ev, cs.ToolResultEvent) and trace:
                trace[-1]["output"] = (ev.tool_output or "")[:1200]
                trace[-1]["ms"] = ev.duration_ms
            elif isinstance(ev, cs.ModelCallEvent):
                # "First word": when the last round began to write. The text
                # itself comes as one piece at the end of its round (a backend
                # cannot tell an answer from a tool call before the round ends),
                # so the time of its arrival was the total, every time.
                ttft = max(0, int((time.monotonic() - t0) * 1000) - ev.total_ms + ev.first_token_ms)
                rounds += 1
                in_tok += max(ev.input_tokens + ev.cache_read + ev.cache_write, ev.estimated_prompt)
                out_tok += ev.output_tokens
                # Speeds: writing = output tokens over the time after the
                # round's first token; reading the prompt = the tokens the
                # server evaluated (a prefix from its cache is not read again)
                # over the time to that first token.
                gen = ev.total_ms - ev.first_token_ms
                if ev.output_tokens > 1 and gen > 0:
                    speed["gen_tokens"] += ev.output_tokens
                    speed["gen_ms"] += gen
                evaluated = ev.input_tokens + ev.cache_write
                if evaluated > 0 and ev.first_token_ms > 0:
                    speed["prefill_tokens"] += evaluated
                    speed["prefill_ms"] += ev.first_token_ms
            elif isinstance(ev, cs.DoneEvent):
                break

    try:
        await asyncio.wait_for(turn(), CASE_TIMEOUT_S)
    except asyncio.TimeoutError:
        error = f"timeout after {CASE_TIMEOUT_S} s"
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — a failed case scores 0, the run goes on
        error = f"{type(exc).__name__}: {exc}"[:500]
    answer = "".join(text).strip()
    s, passed, details = scoring.score(case["expect"], answer)
    details["tools"] = trace
    details["judge_id"] = ""  # code only until the judge reads it (after the run)
    return {"case_version": case["version"], "score": s if not error else 0.0, "passed": passed and not error,
            "ttft_ms": ttft, "total_ms": int((time.monotonic() - t0) * 1000), "in_tokens": in_tok,
            "out_tokens": out_tok, "tool_calls": len(trace), "rounds": rounds, "answer": answer,
            "details": details, "error": error, **speed}
