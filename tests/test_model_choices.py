"""Background models are preferences, not credentials (services/model_choices.py)."""

from types import SimpleNamespace

import pytest

from config.settings import settings
from services import model_choices, user_prefs
from services.credential_store import load_credentials, save_credentials


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "app_path", tmp_path, raising=False)
    store = SimpleNamespace(storage=SimpleNamespace(general={}, user={}))
    monkeypatch.setattr(user_prefs, "app", store)
    return store


def test_an_old_credential_value_moves_over_once(server):
    save_credentials("alice", "tok", {"dream_model": "Qwen", "imap": {"host": "h"}})
    assert model_choices.get("alice", "dream_model") == ""          # no token: nothing to migrate
    assert model_choices.get("alice", "dream_model", "tok") == "Qwen"
    creds = load_credentials("alice", "tok")
    assert "dream_model" not in creds and creds["imap"] == {"host": "h"}
    # A regenerated token can no longer open the credential file; the choice stays.
    assert model_choices.get("alice", "dream_model", "new-token") == "Qwen"


def test_set_and_unknown_keys(server):
    model_choices.set("bob", "memo_model", "Small")
    assert model_choices.get("bob", "memo_model") == "Small"
    model_choices.set("bob", "api_key", "x")
    assert model_choices.get("bob", "api_key") == ""
