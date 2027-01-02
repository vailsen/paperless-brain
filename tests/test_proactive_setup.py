"""The proactive settings of the admin area, seeded from `.env`."""

import asyncio
import json

import pytest

from config import proactive as cfgmod
from config.settings import settings
from werkbank import settings_store as ws


@pytest.fixture
def store(proactive_on, monkeypatch):
    rows: dict[str, str] = {}
    monkeypatch.setattr(ws, "get", lambda k: rows.get(k, ""))
    monkeypatch.setattr(ws, "set_value", rows.__setitem__)
    monkeypatch.setattr(settings, "admin_users", "alice")
    monkeypatch.setattr(settings, "ollama_server", "")
    return rows


def test_env_is_taken_over_once_then_ignored(store, monkeypatch):
    monkeypatch.setenv("PROACTIVE_SWEEP_WINDOWS", "02:00-03:00/5")
    monkeypatch.setenv("PROACTIVE_CLOUD_ALLOWED", "true")
    cfgmod.proactive_settings.cache_clear()
    before = cfgmod.proactive_settings()
    cfgmod.adopt_env()
    for name in ("PROACTIVE_ENABLED", "PROACTIVE_SWEEP_WINDOWS", "PROACTIVE_CLOUD_ALLOWED"):
        monkeypatch.delenv(name)
    cfgmod.proactive_settings.cache_clear()
    after = cfgmod.proactive_settings()
    assert after.proactive_enabled and after.proactive_cloud_allowed
    assert after.sweep_windows == before.sweep_windows
    kept = dict(store)
    cfgmod.adopt_env()
    assert store == kept


def test_nothing_is_stored_without_an_admin_or_without_env(store, monkeypatch):
    monkeypatch.setattr(settings, "admin_users", "")
    cfgmod.adopt_env()
    monkeypatch.setattr(settings, "admin_users", "alice")
    monkeypatch.delenv("PROACTIVE_ENABLED")
    cfgmod.proactive_settings.cache_clear()
    monkeypatch.setattr(cfgmod.ProactiveSettings, "model_config",
                        {**cfgmod.ProactiveSettings.model_config, "env_file": None})
    cfgmod.adopt_env()
    assert store == {} and not cfgmod.is_enabled()


def test_save_checks_and_a_broken_row_falls_back(store):
    with pytest.raises(ValueError):
        cfgmod.save(proactive_sweep_windows="25:00-26:00/3")
    with pytest.raises(ValueError):
        cfgmod.save(smtp_host="x")
    assert store == {}
    store[cfgmod.SETUP] = json.dumps({"proactive_daily_run_time": "nope"})
    assert cfgmod.is_enabled()  # from .env


def test_model_host_is_the_reading_models_server_unless_a_cloud(store, monkeypatch):
    from proactive.gate import InferenceGate

    gate = InferenceGate.from_settings()
    assert gate.server == ""
    store[ws.INGEST_SERVER] = "http://proxy:11434"
    assert gate.server == "http://proxy:11434"
    store[ws.INGEST_SERVER] = "https://cloud.example/api"
    assert gate.server == ""
    monkeypatch.setattr(settings, "ollama_server", "http://host:11434")
    assert gate.server == "http://host:11434"


def test_default_by_name_runs_on_the_users_own_entry(store, monkeypatch):
    from proactive import models, prefs

    monkeypatch.setattr(models, "_registry", lambda u, t: (
        [{"name": "Qwen", "model": "qwen3", "lane": "local"}] if u == "alice" else []))
    cfgmod.save(proactive_default_name="Qwen")
    p = prefs.get("alice")
    found = models.resolve_model("alice", "tok", p)
    assert (found.name, found.source, found.uses_registry) == ("Qwen", "shared", True)
    assert models.resolve_model("bob", "tok", prefs.get("bob")) is None


def test_routes_come_and_go_with_the_switch(store):
    from nicegui import app

    from proactive.app import register

    def paths():
        return [getattr(r, "path", "") for r in app.router.routes]

    assert register() is True
    on = paths()
    register()
    assert paths() == on
    cfgmod.save(proactive_enabled=False)
    assert register() is False
    assert not [p for p in paths() if p.startswith(("/findings", "/api/push", "/api/internal/proactive"))]
    cfgmod.save(proactive_enabled=True)
    assert register() is True and sorted(paths()) == sorted(on)


def test_worker_follows_the_switch_and_the_time(store):
    from proactive.db import connect
    from proactive.worker import Worker

    async def run():
        w = Worker(tick_seconds=0.02)
        t = asyncio.create_task(w.run())
        await asyncio.sleep(0.1)
        cfgmod.save(proactive_daily_run_time="05:30")
        await asyncio.sleep(0.1)
        with connect() as c:
            spec = c.execute("SELECT interval_spec FROM schedules WHERE name = 'daily_run'").fetchone()[0]
        cfgmod.save(proactive_enabled=False)
        await asyncio.wait_for(t, 5)
        return spec, w.switched_off

    assert asyncio.run(run()) == ("daily:05:30", True)


def test_worker_waits_for_the_switch_when_there_is_an_admin(store, monkeypatch, tmp_path):
    from proactive import worker

    cfgmod.save(proactive_enabled=False)
    monkeypatch.setattr(worker, "heartbeat_path", lambda: tmp_path / "beat")
    monkeypatch.setattr(worker.time, "sleep", lambda s: cfgmod.save(proactive_enabled=True))
    assert worker._wait_until_enabled() is True
    assert (tmp_path / "beat").exists()
