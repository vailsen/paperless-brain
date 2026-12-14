"""Completion time (all answers added up) and loading time (a cold start, never in the total)."""
import asyncio

import httpx

from app_ui.pages import benchmark as page
from services.benchmark import runner


def _run(**kw):
    base = {"run_id": "r", "model_name": "m", "model_id": "m", "score": 1.0, "done": 2, "passed": 2,
            "median_ms": 5000, "median_ttft_ms": 1000, "tool_calls": 2, "out_tokens": 100,
            "started_at": "2026-12-14T10:00", "times_ms": [4000, 6000], "ttfts_ms": [1000]}
    return {**base, **kw}


def test_a_batch_takes_the_mean_completion_and_loading_time():
    row = page.batch_row([_run(run_id="a", total_ms=60_000, load_ms=20_000),
                          _run(run_id="b", total_ms=80_000, load_ms=None),
                          _run(run_id="c", total_ms=100_000, load_ms=30_000)])
    assert row["total_ms"] == 80_000
    assert row["load_ms"] == 25_000  # a run without a measurement does not count as 0


def test_the_ranking_shows_total_and_load_and_sorts_by_them():
    cells = page._cells(_run(total_ms=125_000, load_ms=None))
    assert cells["total"] == "2.1 min" and cells["load"] == "–"
    fast, slow, none = _run(load_ms=5000), _run(load_ms=90_000), _run(load_ms=None)
    assert sorted([none, slow, fast], key=page._SORT_KEYS["load"]) == [fast, slow, none]
    quick, long_ = _run(total_ms=60_000), _run(total_ms=600_000)
    assert sorted([long_, quick], key=page._SORT_KEYS["total"]) == [quick, long_]


def test_the_chart_places_marks_by_the_chosen_time():
    rows = [_run(run_id="a", model_id="a", median_ms=2000, total_ms=900_000),
            _run(run_id="b", model_id="b", median_ms=9000, total_ms=100_000)]
    series = page.series_of(rows)

    def x_of(svg, rid):
        part = svg.split(f'data-bm-open="{rid}"')[1]
        return float(part.split('cx="')[1].split("%")[0])

    med = page.scatter_svg(rows, "s", "score", series)
    tot = page.scatter_svg(rows, "s", "score", series, metric="total")
    assert x_of(med, "a") < x_of(med, "b")  # a answers faster per test …
    assert x_of(tot, "a") > x_of(tot, "b")  # … but takes longer over all tests
    assert "15.0 min" in page.legend_html(rows, series, "total")


def _server(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


RM = {"backend": "openai_compatible", "base_url": "http://h:11434/v1", "model": "tested", "api_key": ""}


def _measure(monkeypatch, handler, other={"model": "other", "api_key": ""}):
    async def other_model(*_a, **_k):
        return other

    async def warm(*_a, **_k):
        return 12.5

    _server(monkeypatch, handler)
    monkeypatch.setattr(runner, "_other_model", other_model)
    monkeypatch.setattr(runner, "_warm_up", warm)
    return asyncio.run(runner._cold_load(RM, None, "", [], None))


def test_switching_away_makes_the_tested_model_load_again(monkeypatch):
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        if req.url.path == "/v1/models":  # an engine that reports status: put to sleep by the switch
            return httpx.Response(200, json={"data": [{"id": "tested", "status": {"value": "loaded"},
                                                       "asleep": True}]})
        return httpx.Response(200, json={})

    assert _measure(monkeypatch, handler) == 12_500
    assert calls[0] == "/v1/chat/completions" and "/api/generate" not in calls


def test_ollama_keeping_both_is_asked_to_drop_the_tested_one(monkeypatch):
    loaded = {"tested", "other"}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "tested"}, {"id": "other"}]})
        if req.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": m} for m in loaded]})
        if req.url.path == "/api/generate":
            assert b'"keep_alive":0' in req.content.replace(b" ", b"")
            loaded.discard("tested")
        return httpx.Response(200, json={})

    assert _measure(monkeypatch, handler) == 12_500 and loaded == {"other"}


def test_a_model_that_stays_loaded_has_no_loading_time(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "tested", "status": {"value": "loaded"}}]})
        return httpx.Response(200, json={})

    assert _measure(monkeypatch, handler) is None


def test_no_other_model_no_loading_time(monkeypatch):
    assert _measure(monkeypatch, lambda r: httpx.Response(200, json={}), other=None) is None


def test_a_cloud_model_has_no_loading_time(monkeypatch):
    async def never(*_a, **_k):
        raise AssertionError("a cloud model is never switched")

    async def warm(*_a, **_k):
        return 1.5

    monkeypatch.setattr(runner, "_other_model", never)
    monkeypatch.setattr(runner, "_warm_up", warm)
    assert asyncio.run(runner._cold_load({"backend": "anthropic"}, None, "", [], None)) is None
