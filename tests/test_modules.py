"""The module registry (`app_ui/modules.py`): hiding, the start page, the
old "Use experts" switch."""

import pytest

from app_ui import modules


@pytest.fixture
def prefs(monkeypatch):
    store: dict = {}
    import services.user_prefs as up

    monkeypatch.setattr(up, "get_pref", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(up, "set_pref", lambda k, v: store.__setitem__(k, v))
    return store


def test_module_for_path():
    assert modules.module_for_path("/").key == "dashboard"
    assert modules.module_for_path("/findings/abc").key == "findings"
    assert modules.module_for_path("/brain").key == "vault"
    assert modules.module_for_path("/werkbank").key == "research"
    assert modules.module_for_path("/settings") is None
    assert modules.module_for_path("/chatty") is None


def test_chat_and_dashboard_cannot_be_hidden(prefs):
    modules.set_hidden({"chat", "dashboard", "browser", "nonsense"})
    assert modules.hidden() == {"browser"}
    assert prefs["hidden_modules"] == ["browser"]


def test_old_experts_switch_means_experts_hidden(prefs):
    prefs["experts_enabled"] = False
    assert modules.hidden() == {"experts", "benchmark"}  # benchmark: hidden until shown
    modules.set_hidden(set())
    assert modules.hidden() == set() and prefs["experts_enabled"] is True


def test_hidden_experts_module_keeps_the_default_expert(prefs, monkeypatch):
    """Hiding the Experts page is module hiding only: the default expert
    still applies to new chats."""
    from services import experts

    class _E:
        expert_id = "tax"

    monkeypatch.setattr(experts, "list_experts", lambda user: [_E()])
    prefs["default_expert_id"] = "tax"
    modules.set_hidden({"experts"})
    assert experts.default_id("u") == "tax"


def test_visible_modules_drop_hidden_ones(prefs, monkeypatch):
    import config.proactive

    from werkbank import settings_store

    monkeypatch.setattr(config.proactive, "is_enabled", lambda: True)
    monkeypatch.setattr(settings_store, "get_no_ingest_tag", lambda: "To-Do")
    modules.set_hidden({"vault", "experts"})
    keys = [m.key for m in modules.visible_modules()]
    # An explicit list (Settings > Modules) shows benchmark unless it is in it.
    assert keys == ["dashboard", "chat", "inbox", "findings", "research", "browser", "benchmark"]
    monkeypatch.setattr(config.proactive, "is_enabled", lambda: False)
    assert "findings" not in [m.key for m in modules.visible_modules()]


def test_start_target(prefs):
    assert modules.start_target("chat", "") == "/chat"
    assert modules.start_target(modules.LAST, "vault") == "/brain"
    assert modules.start_target(modules.LAST, "") == "/"
    modules.set_hidden({"vault"})
    assert modules.start_target("vault", "") == "/"  # hidden → the dashboard
    assert modules.start_target("bogus", "") == "/"


def test_benchmark_is_hidden_until_shown(prefs):
    assert "benchmark" in modules.hidden()
    modules.set_hidden({"browser"})
    assert modules.hidden() == {"browser"} and prefs["shown_modules"] == ["benchmark"]
    modules.set_hidden({"benchmark"})
    assert "benchmark" in modules.hidden() and prefs["shown_modules"] == []


def test_no_inbox_without_a_no_ingest_tag(prefs, monkeypatch):
    from werkbank import settings_store

    monkeypatch.setattr(settings_store, "get_no_ingest_tag", lambda: "")
    assert "inbox" not in [m.key for m in modules.visible_modules()]


def test_the_header_holds_the_daily_modules(prefs, monkeypatch):
    from app_ui.layout import nav_items

    monkeypatch.setattr(modules, "available", lambda _m: True)
    modules.set_hidden(set())
    assert [p for _i, _l, p in nav_items()] == ["/", "/chat", "/findings", "/brain", "/werkbank", "/browser"]
    assert [p for _i, _l, p in nav_items("user")] == ["/experts", "/benchmark"]
    assert [p for _i, _l, p in nav_items("dashboard")] == ["/inbox"]
