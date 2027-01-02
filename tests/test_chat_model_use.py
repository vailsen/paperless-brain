"""Two users, one GPU: the second chat starts with the model in use, and
loading another one asks first (`services/chat_model_use.py`)."""

import asyncio

import pytest

from services import chat_model_use as mu


def _m(model, **kw):
    return {"backend": "openai_compatible", "lane": "local", "base_url": "http://host:11434/v1",
            "model": model, "name": f"My {model}", **kw}


X, Y = _m("x"), _m("y")


@pytest.fixture(autouse=True)
def host(monkeypatch):
    state = {"loaded": [{"name": "x"}], "now": 1000.0}

    async def loaded(_url, _api_key=""):
        return state["loaded"]

    monkeypatch.setattr(mu, "_uses", {})
    monkeypatch.setattr(mu.inference_activity, "loaded_models", loaded)
    monkeypatch.setattr(mu.time, "monotonic", lambda: state["now"])
    return state


def _conflict(user, model):
    return asyncio.run(mu.conflict(user, model))


def test_another_users_model_is_a_conflict_only_for_another_model():
    mu.touch("a", X)
    assert _conflict("b", Y) == "x"
    assert _conflict("b", X) == ""
    assert _conflict("a", Y) == ""  # their own chat


def test_no_conflict_once_both_models_are_in_memory(host):
    mu.touch("a", X)
    host["loaded"] = [{"name": "x"}, {"name": "y:latest"}]
    assert _conflict("b", Y) == ""
    host["loaded"] = None  # the server does not say
    assert _conflict("b", Y) == "x"


def test_other_hosts_and_cloud_models_do_not_count():
    mu.touch("a", X)
    assert _conflict("b", _m("y", base_url="http://other:11434/v1")) == ""
    assert _conflict("b", _m("y", lane="api")) == ""
    assert _conflict("b", None) == ""
    mu.touch("c", _m("z", lane="api"))
    assert mu.other_model("b", X) == ""


def test_use_ends_after_a_while_but_never_during_a_turn(host):
    mu.begin("a", X)
    host["now"] += mu.IN_USE_S * 3
    assert _conflict("b", Y) == "x"
    mu.end("a", X)
    assert _conflict("b", Y) == "x"  # reading the answer
    host["now"] += mu.IN_USE_S + 1
    assert _conflict("b", Y) == ""


def test_a_user_who_switched_leaves_the_old_model():
    mu.touch("a", X)
    mu.touch("a", Y)
    assert _conflict("b", Y) == "" and mu.other_model("b", X) == "y"


def test_the_model_is_found_in_the_users_own_registry():
    mine = [_m("x", lane="api"), _m("x", enabled=False), _m("x:latest", name="Fast one"), Y]
    assert mu.entry_for(mine, Y, "x")["name"] == "Fast one"
    assert mu.entry_for([Y], Y, "x") is None
