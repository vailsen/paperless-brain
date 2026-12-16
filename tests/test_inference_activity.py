"""The dashboard's compute line: which requests run on the model host, what is
in memory, how fast the last generation was (`services/inference_activity.py`,
`app_ui/inference_status.py`)."""

import asyncio
import json
import time

import pytest

from config.settings import settings

HOST = "http://10.0.0.5:11434/v1"


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "app_path", tmp_path, raising=False)
    return tmp_path


def test_a_request_is_listed_while_it_runs_and_leaves_its_speed(data):
    from services import inference_activity as ia

    host = ia.host_of(HOST)
    assert host == "10.0.0.5:11434"

    async def go():
        async with ia.track(HOST, "qwen3", "chat") as r:
            (running,) = ia.snapshot(host)["running"]
            assert running["model"] == "qwen3" and running["purpose"] == "chat"
            for _ in range(40):
                r.token()
            await asyncio.sleep(0.6)

    asyncio.run(go())
    snap = ia.snapshot(host)
    assert snap["running"] == [] and snap["last"]["kind"] == "stream" and 40 <= snap["last"]["tokens"]
    assert snap["last"]["tps"] > 0
    assert ia.snapshot("other:80") == {"running": [], "last": None}  # per host


def test_ollamas_own_timings_are_exact_and_a_whole_answer_is_an_estimate(data):
    from services import inference_activity as ia

    async def go(body):
        async with ia.track(HOST, "qwen3") as r:
            r.usage(body)

    asyncio.run(go({"eval_count": 200, "eval_duration": 4_000_000_000}))
    last = ia.snapshot(ia.host_of(HOST))["last"]
    assert last == {**last, "tps": 50.0, "kind": "exact", "purpose": "background"}
    asyncio.run(go({"usage": {"completion_tokens": 30}}))
    assert ia.snapshot(ia.host_of(HOST))["last"]["kind"] == "estimate"


def test_a_failing_request_is_not_left_running(data):
    from services import inference_activity as ia

    async def go():
        async with ia.track(HOST, "qwen3"):
            raise RuntimeError("500 from the server")

    with pytest.raises(RuntimeError):
        asyncio.run(go())
    assert ia.snapshot(ia.host_of(HOST))["running"] == []


def test_a_dead_process_leaves_no_ghost_request(data):
    import json

    from services import inference_activity as ia

    p = data / "data" / "inference_activity.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"inflight": {"a": {"host": "10.0.0.5:11434", "model": "q", "purpose": "chat",
                                                "since": time.time(), "pid": 999999999}}, "last": {}}))
    assert ia.snapshot("10.0.0.5:11434")["running"] == []


def test_the_compute_lines():
    from app_ui.inference_status import lines

    def _(s):
        return s

    now = 1_800_000_000.0
    models = [{"name": "qwen3.8:30b", "size_vram": 18_200_000_000, "expires_at": "2027-01-15T08:03:20.123456789Z"}]
    snap = {"running": [{"purpose": "werkbank", "model": "qwen3.8:30b", "since": now - 42}],
            "last": {"tps": 41.4, "kind": "stream", "purpose": "chat", "at": now - 130}}
    out = lines(_, models, snap, now)
    assert out[0] == ("bolt", "Generating — Deep research · qwen3.8:30b · 0:42")
    assert out[1] == ("memory", "In memory: qwen3.8:30b · 18.2 GB")
    assert out[2] == ("speed", "Last: 41 tokens/s · Chat · 2 min ago")
    idle = lines(_, models, {"running": [], "last": {**snap["last"], "kind": "estimate"}}, now)
    assert idle[0] == ("hourglass_empty", "Idle")
    # Ollama's keep_alive countdown is not shown: it restarts on every request
    # and read as the app's own shutdown timer.
    assert idle[1][1] == "In memory: qwen3.8:30b · 18.2 GB" and idle[2][1].startswith("Last: ≈ 41")
    assert lines(_, [], {"running": [], "last": None}, now) == [
        ("hourglass_empty", "Idle"), ("memory", "No model in memory")]


def test_a_model_partly_in_system_ram_says_so():
    """`/api/ps` reports `size` and `size_vram`; the difference runs on the
    CPU — the usual reason a normally fast model crawls."""
    from app_ui.inference_status import lines
    from services import inference_activity as ia

    assert ia.cpu_share({"size": 20_000_000_000, "size_vram": 20_000_000_000}) == 0
    assert ia.cpu_share({"size": 20_000_000_000, "size_vram": 15_000_000_000}) == 25
    assert ia.cpu_share({"size": 0, "size_vram": 0}) == 0
    assert ia.cpu_share({"size": "x"}) == 0  # whatever a server sends: no crash

    now = 1_800_000_000.0
    models = [{"name": "qwen3.8:30b", "size": 20_000_000_000, "size_vram": 15_000_000_000}]
    row = lines(lambda s: s, models, {"running": [], "last": None}, now)[1]
    assert row == ("memory", "In memory: qwen3.8:30b · 15.0 GB · CPU share: 25 %")
    full = [{"name": "qwen3.8:30b", "size": 20_000_000_000, "size_vram": 20_000_000_000}]
    assert "CPU" not in lines(lambda s: s, full, {"running": [], "last": None}, now)[1][1]


def test_every_request_leaves_a_history_line(data):
    from services import inference_activity as ia

    async def go(model, fail=False):
        token = ia.user.set("alice")
        try:
            async with ia.track(HOST, model, "chat") as r:
                r.usage({"usage": {"completion_tokens": 12}})
                if fail:
                    raise RuntimeError("boom")
        finally:
            ia.user.reset(token)

    asyncio.run(go("qwen3"))
    with pytest.raises(RuntimeError):
        asyncio.run(go("basalt-x", fail=True))
    h = ia.history()
    assert [(e["model"], e["user"], e["purpose"], e["ok"], e["tok"]) for e in h] == [
        ("qwen3", "alice", "chat", True, 12), ("basalt-x", "alice", "chat", False, 12)]
    assert ia.history(now=time.time() + 15 * 86400) == []  # outside the window


def test_old_history_is_pruned(data):
    from services import inference_activity as ia

    old = time.time() - 20 * 86400
    ia._history_path().parent.mkdir(parents=True, exist_ok=True)
    ia._history_path().write_text(json.dumps({"t": old, "d": 1, "model": "m"}) + "\n")
    ia._last_prune[0] = 0.0

    async def go():
        async with ia.track(HOST, "qwen3"):
            pass

    asyncio.run(go())
    lines = ia._history_path().read_text().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["model"] == "qwen3"


def test_timeline_groups_bursts_per_model_and_day():
    from datetime import datetime

    from app_ui.inference_timeline import summarize

    noon = datetime(2026, 12, 16, 12, 0).timestamp()
    entries = [
        {"t": noon, "d": 10, "model": "a", "purpose": "chat", "user": "u", "tok": 5, "tps": 20, "ok": True},
        {"t": noon + 60, "d": 10, "model": "a", "purpose": "ingest", "tok": 5, "tps": 30, "ok": True},
        {"t": noon + 30, "d": 5, "model": "b", "purpose": "chat", "tok": 1, "ok": False},
        {"t": noon + 3600, "d": 10, "model": "a", "purpose": "chat", "tok": 1, "ok": True},
        {"t": noon - 86400 * 20, "d": 10, "model": "old"},
    ]
    out = summarize(entries, now=noon + 7200)
    today = out["days"][0]
    assert len(out["days"]) == 14 and today["n"] == 4
    bars = sorted((b["model"], b["n"]) for b in today["bars"])
    assert bars == [("a", 1), ("a", 2), ("b", 1)]  # 1 h apart = two bursts
    first = next(b for b in today["bars"] if b["n"] == 2)
    assert first["purposes"] == ["chat", "ingest"] and first["users"] == ["u"]
    assert 0.49 < first["start"] < 0.51
    assert out["models"] == ["a", "b"] and out["slot"] == {"a": 1, "b": 2}
    by_model = {g["key"]: g for g in out["by_model"]}
    assert by_model["a"]["n"] == 3 and by_model["a"]["tps"] == 25.0 and by_model["b"]["failed"] == 1
    assert "old" not in by_model


def test_timeline_colours_only_the_five_busiest_models():
    from datetime import datetime

    from app_ui.inference_timeline import summarize

    noon = datetime(2026, 12, 16, 12, 0).timestamp()
    entries = [{"t": noon + i, "d": 10 + i, "model": f"m{i}"} for i in range(7)]
    out = summarize(entries, now=noon + 100)
    assert len(out["models"]) == 5 and out["slot"]["m0"] == 0 and out["slot"]["m1"] == 0
    assert sorted(out["models"]) == out["models"]  # slots by name, not by rank


def test_a_server_that_marks_nothing_still_shows_the_speed():
    from app_ui.inference_status import lines

    now = time.time()
    last = {"tps": 40, "kind": "stream", "purpose": "chat", "at": now}
    rows = lines(lambda s: s, None, {"running": [], "last": last}, now)
    assert len(rows) == 1 and rows[0][0] == "speed"


def _serve(monkeypatch, routes):
    import httpx

    def handler(request):
        body = routes.get(request.url.path)
        return httpx.Response(200, json=body) if body is not None else httpx.Response(404)

    real = httpx.AsyncClient

    class Client(real):
        def __init__(self, *a, **kw):
            kw["transport"] = httpx.MockTransport(handler)
            super().__init__(*a, **kw)

    monkeypatch.setattr(httpx, "AsyncClient", Client)


def test_loaded_models_come_from_the_standard_model_list(monkeypatch):
    from services import inference_activity as ia

    _serve(monkeypatch, {"/v1/models": {"data": [
        {"id": "basalt-qwen4", "status": {"value": "loaded"}, "asleep": True},
        {"id": "qwen3.8:27b", "status": {"value": "unloaded"}}]},
        "/api/ps": {"models": [{"name": "never-asked"}]}})
    assert asyncio.run(ia.loaded_models(HOST)) == [{"name": "basalt-qwen4", "asleep": True}]


def test_a_list_without_status_falls_back_to_api_ps(monkeypatch):
    from services import inference_activity as ia

    _serve(monkeypatch, {"/v1/models": {"data": [{"id": "qwen3.8:27b"}]},
                         "/api/ps": {"models": [{"name": "qwen3.8:27b", "size_vram": 1}]}})
    assert asyncio.run(ia.loaded_models(HOST)) == [{"name": "qwen3.8:27b", "size_vram": 1}]


def test_a_server_that_says_nothing_gives_none(monkeypatch):
    from services import inference_activity as ia

    _serve(monkeypatch, {})
    assert asyncio.run(ia.loaded_models(HOST)) is None


def test_an_asleep_model_reads_so():
    from app_ui.inference_status import lines

    rows = lines(lambda s: s, [{"name": "basalt-x", "asleep": True}], {"running": [], "last": None}, time.time())
    assert ("memory", "In memory: basalt-x · asleep, in RAM") in rows


def test_only_an_admin_sees_who_sent_a_request():
    from datetime import datetime

    from app_ui.inference_timeline import for_viewer, summarize, timeline_html

    noon = datetime(2026, 12, 16, 12, 0).timestamp()
    entries = [{"t": noon, "d": 5, "model": "a", "purpose": "chat", "user": "alice"}]
    user_view = summarize(for_viewer(entries, admin=False), now=noon + 60)
    assert [g["key"] for g in user_view["by_user"]] == [""]
    page = timeline_html(lambda s: s, user_view, lambda d: "Wed")
    assert "alice" not in page
    admin_view = summarize(for_viewer(entries, admin=True), now=noon + 60)
    assert "alice" in timeline_html(lambda s: s, admin_view, lambda d: "Wed")
    assert entries[0]["user"] == "alice"  # the history itself is untouched



def test_dashboard_trusts_the_proxy_and_waits_for_a_slow_list(monkeypatch):
    """Regression: the row read "Offline" behind a proxy whose model list took
    longer than the probe's 3 s."""
    from app_ui.pages import dashboard as d
    from services import model_host

    monkeypatch.setattr(d, "_resolve_ollama_server", lambda u="", t="": "http://10.0.0.5:11434")

    async def up(url, timeout=3.0):
        return {"host": "up"}

    async def never(srv):
        raise AssertionError("no second probe behind a proxy that says up")

    monkeypatch.setattr(model_host, "proxy_status", up)
    monkeypatch.setattr(d, "_probe_endpoint", never)
    assert asyncio.run(d._inference_status("u", "t")) == (True, "up", "")
    assert d.PROBE_TIMEOUT_S >= 10
