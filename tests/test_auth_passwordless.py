"""Passwordless sign-in (docs/passwordless-login-plan.md): the user record,
sessions, token changes, email codes, device approval and the sign-in steps.

The passkey ceremonies themselves are exercised end to end with a real
(virtual) authenticator in `tests/e2e_passkeys.py`; here only their guards.
"""

import asyncio
import json
import time
from datetime import timedelta

import pytest

from services import (
    auth_approvals,
    auth_codes,
    auth_flow,
    auth_passkeys,
    auth_store,
    mailer,
    rate_limit,
    session_auth,
)


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(auth_store, "_dir", lambda: tmp_path / "auth")
    auth_store._cache.clear()
    rate_limit.reset()
    auth_approvals.reset()
    yield
    rate_limit.reset()
    auth_approvals.reset()


def run(coro):
    return asyncio.run(coro)


def _passkey(user: str, pid: str = "cred-1", name: str = "Laptop") -> None:
    auth_store.add_passkey(user, {"id": pid, "public_key": "x", "sign_count": 0, "name": name,
                                  "created": auth_store.iso(), "last_used": ""})


# ── The record ───────────────────────────────────────────────────────────────


def test_the_token_is_sealed_and_bound_to_the_user(tmp_path):
    assert auth_store.store_token("alice", "secret-token-123") == "new"
    raw = auth_store._path("alice").read_text()
    assert "secret-token-123" not in raw
    assert oct(auth_store._path("alice").stat().st_mode & 0o777) == "0o600"
    assert auth_store.token_of("alice") == "secret-token-123"
    rec = json.loads(raw)
    assert auth_store.unseal(rec["token"], "mallory") == ""


def test_the_same_token_again_changes_nothing():
    auth_store.store_token("alice", "t1")
    sid = auth_store.new_session("alice", remember=True, method="token")
    assert auth_store.store_token("alice", "t1") == "same"
    assert auth_store.session("alice", sid) is not None
    assert auth_store.load("alice")["generation"] == 1


def test_case_of_the_name_finds_the_same_record():
    auth_store.store_token("Alice", "t1")
    assert auth_store.load("alice")["username"] == "Alice"
    assert auth_store.canonical("ALICE") == "Alice"


def test_session_ids_are_stored_only_as_hashes():
    auth_store.store_token("alice", "t1")
    sid = auth_store.new_session("alice", remember=True, method="token")
    assert sid not in auth_store._path("alice").read_text()
    assert auth_store.session("alice", sid)["method"] == "token"
    assert auth_store.session("alice", sid + "x") is None


# ── Sessions ─────────────────────────────────────────────────────────────────


def test_a_short_session_ends_after_twelve_hours(monkeypatch):
    auth_store.store_token("alice", "t1")
    sid = auth_store.new_session("alice", remember=False, method="email")
    s = auth_store.session("alice", sid)
    assert s and not s["trusted"]
    later = auth_store.now() + auth_store.SHORT_TTL + timedelta(seconds=1)
    monkeypatch.setattr(auth_store, "now", lambda: later)
    assert auth_store.session("alice", sid) is None


def test_a_remembered_session_ends_after_ninety_idle_days(monkeypatch):
    auth_store.store_token("alice", "t1")
    sid = auth_store.new_session("alice", remember=True, method="passkey")
    assert auth_store.session("alice", sid)["trusted"]
    later = auth_store.now() + auth_store.REMEMBER_IDLE + timedelta(seconds=1)
    monkeypatch.setattr(auth_store, "now", lambda: later)
    assert auth_store.session("alice", sid) is None


def test_signing_out_elsewhere():
    auth_store.store_token("alice", "t1")
    a = auth_store.new_session("alice", remember=True, method="token")
    b = auth_store.new_session("alice", remember=True, method="token")
    c = auth_store.new_session("alice", remember=True, method="token")
    auth_store.end_session("alice", auth_store.hash_secret(b))
    assert auth_store.session("alice", b) is None
    assert auth_store.end_other_sessions("alice", a) == 1
    assert auth_store.session("alice", a) and auth_store.session("alice", c) is None


# ── Token change ─────────────────────────────────────────────────────────────


def test_a_new_token_ends_old_sessions_and_holds_passkeys_and_email_for_review():
    auth_store.store_token("alice", "t1")
    sid = auth_store.new_session("alice", remember=True, method="token")
    _passkey("alice", "p1")
    _passkey("alice", "p2", "Attacker?")
    auth_store.set_email("alice", "alice@example.org")

    assert auth_store.store_token("alice", "t2") == "changed"
    assert auth_store.session("alice", sid) is None
    assert auth_store.passkeys("alice") == []
    assert auth_store.email("alice") == ""
    pend = auth_store.pending("alice")
    assert {p["id"] for p in pend["passkeys"]} == {"p1", "p2"}
    assert pend["email"] == "alice@example.org"

    auth_store.keep_pending("alice", passkey_ids=["p1"], keep_email=False)
    assert [p["id"] for p in auth_store.passkeys("alice")] == ["p1"]
    assert auth_store.pending("alice") == {"passkeys": [], "email": ""}
    assert auth_store.email("alice", include_pending=True) == ""


def test_the_session_pasting_the_new_token_keeps_itself_and_its_passkey():
    auth_store.store_token("alice", "t1")
    _passkey("alice", "p1")
    _passkey("alice", "p2")
    sid = auth_store.new_session("alice", remember=True, method="passkey", passkey_id="p1",
                                 needs_token=True)
    other = auth_store.new_session("alice", remember=True, method="token")
    assert auth_store.store_token("alice", "t2", keep_sid=sid) == "changed"
    s = auth_store.session("alice", sid)
    assert s and not s["needs_token"]
    assert auth_store.session("alice", other) is None
    assert [p["id"] for p in auth_store.passkeys("alice")] == ["p1"]
    assert [p["id"] for p in auth_store.pending("alice")["passkeys"]] == ["p2"]


def test_a_rejected_token_signs_every_session_out_of_paperless():
    auth_store.store_token("alice", "t1")
    auth_store.mark_token_checked("alice", False)
    assert auth_store.token_of("alice") == ""
    auth_store.mark_token_checked("alice", True)
    assert auth_store.token_of("alice") == "t1"


# ── The browser side (session_auth) ──────────────────────────────────────────


@pytest.fixture
def browser(monkeypatch):
    store: dict = {}
    monkeypatch.setattr(session_auth, "_browser", lambda: store)
    monkeypatch.setattr(session_auth, "_maybe_recheck", lambda user, token: None)
    return store


def test_get_session_token_resolves_the_session(browser):
    auth_store.store_token("alice", "t1")
    sid = auth_store.new_session("alice", remember=True, method="token")
    session_auth.sign_in("alice", sid)
    assert session_auth.get_session_token() == "t1"
    assert session_auth.state() == "ok"
    session_auth.clear_session()
    assert browser == {}
    assert auth_store.session("alice", sid) is None


def test_an_ended_session_forgets_the_browser(browser):
    auth_store.store_token("alice", "t1")
    sid = auth_store.new_session("alice", remember=True, method="token")
    session_auth.sign_in("alice", sid)
    auth_store.end_session("alice", auth_store.hash_secret(sid))
    assert session_auth.get_session_token() == ""
    assert "pb_session" not in browser and "paperless_user" not in browser


def test_a_rejected_token_asks_for_the_new_one(browser):
    auth_store.store_token("alice", "t1")
    sid = auth_store.new_session("alice", remember=True, method="token")
    session_auth.sign_in("alice", sid)
    auth_store.mark_token_checked("alice", False)
    assert session_auth.get_session_token() == ""
    assert session_auth.state() == "needs_token"


def test_a_password_era_browser_is_converted_not_signed_out(browser):
    browser["paperless_token_enc"] = session_auth.seal("legacy-token")
    browser["paperless_user"] = "bob"
    assert session_auth.get_session_token() == "legacy-token"
    assert "paperless_token_enc" not in browser and browser.get("pb_session")
    assert auth_store.token_of("bob") == "legacy-token"
    assert session_auth.get_session_token() == "legacy-token"


def test_a_password_era_browser_with_a_stale_token_is_signed_out(browser):
    auth_store.store_token("bob", "new-token")
    browser["paperless_token_enc"] = session_auth.seal("old-token")
    browser["paperless_user"] = "bob"
    assert session_auth.get_session_token() == ""
    assert browser == {}
    assert auth_store.token_of("bob") == "new-token"


# ── Sign-in steps (auth_flow) ────────────────────────────────────────────────


@pytest.fixture
def paperless(monkeypatch):
    """Paperless answers `who_is`: token → username."""
    tokens = {"t-alice": "alice", "t-alice-2": "alice", "t-bob": "bob"}

    def fake_who_is(base_url, token, **kw):
        name = tokens.get(token)
        return (name, "") if name else (None, auth_flow.AUTH_INVALID)

    monkeypatch.setattr(auth_flow, "who_is", fake_who_is)
    monkeypatch.setattr(auth_flow, "_grant_refresh", lambda u, t: None)
    return tokens


def test_signing_up_with_the_token(paperless):
    res = run(auth_flow.with_token("t-alice", remember=True))
    assert res.ok and res.username == "alice" and res.stored == "new"
    assert auth_store.session("alice", res.sid)["method"] == "token"


def test_a_wrong_token_is_refused(paperless):
    res = run(auth_flow.with_token("nope", remember=True))
    assert not res.ok and res.reason == auth_flow.AUTH_INVALID


def test_a_token_swapped_after_the_confirmation_is_refused(paperless):
    res = run(auth_flow.with_token("t-bob", remember=True, expect_user="alice"))
    assert not res.ok and res.reason == auth_flow.WRONG_USER


def test_token_attempts_are_rate_limited(paperless):
    for _ in range(20):
        run(auth_flow.check_token("nope", ip="1.2.3.4"))
    name, reason = run(auth_flow.check_token("t-alice", ip="1.2.3.4"))
    assert name is None and reason == auth_flow.RATE_LIMITED


def test_finish_with_a_rejected_stored_token_makes_a_paste_only_session(paperless):
    auth_store.store_token("alice", "t-old")
    res = run(auth_flow.finish("alice", method="passkey", remember=True, passkey_id="p1"))
    assert res.ok and res.needs_token
    assert auth_store.session("alice", res.sid)["needs_token"]
    assert not run(auth_flow.replace_token("alice", res.sid, "t-bob")).ok   # another user's
    ok = run(auth_flow.replace_token("alice", res.sid, "t-alice-2"))
    assert ok.ok and ok.stored == "changed"
    assert auth_store.token_of("alice") == "t-alice-2"
    assert not auth_store.session("alice", res.sid)["needs_token"]


def test_the_password_is_refused_unless_an_admin_allows_it(paperless, monkeypatch):
    from services import auth_settings

    monkeypatch.setattr(auth_settings, "password_enabled", lambda: False)
    res = run(auth_flow.with_password("alice", "pw", remember=True))
    assert not res.ok and res.reason == auth_flow.DISABLED


# ── Email codes ──────────────────────────────────────────────────────────────


@pytest.fixture
def mail(monkeypatch):
    sent: list = []
    monkeypatch.setattr(mailer, "available", lambda: True)

    async def fake_send(msg):
        sent.append(msg)

    monkeypatch.setattr(mailer, "send_message", fake_send)
    monkeypatch.setattr(mailer, "plain", lambda to, subject, text: {"to": to, "subject": subject, "text": text})
    return sent


def _code_from(msg) -> str:
    import re

    return re.search(r"\b(\d{6})\b", msg["text"]).group(1)


def test_confirming_an_address(mail):
    auth_store.store_token("alice", "t1")
    assert run(auth_codes.start_confirm("alice", "alice@example.org"))
    code = _code_from(mail[-1])
    assert mail[-1]["to"] == "alice@example.org"
    assert auth_store.email("alice") == ""
    assert auth_codes.finish_confirm("alice", code) == "alice@example.org"
    assert auth_store.email("alice") == "alice@example.org"


def test_a_sign_in_code_works_once(mail):
    auth_store.store_token("alice", "t1")
    auth_store.set_email("alice", "alice@example.org")
    assert run(auth_codes.request_code("ALICE")) == "alice"
    code = _code_from(mail[-1])
    assert auth_codes.verify_code("alice", "000000" if code != "000000" else "111111") == ""
    assert auth_codes.verify_code("alice", code) == "alice"
    assert auth_codes.verify_code("alice", code) == ""


def test_a_code_dies_after_five_wrong_tries(mail):
    auth_store.store_token("alice", "t1")
    auth_store.set_email("alice", "alice@example.org")
    run(auth_codes.request_code("alice"))
    code = _code_from(mail[-1])
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(auth_codes.MAX_ATTEMPTS):
        assert auth_codes.verify_code("alice", wrong) == ""
    assert auth_codes.verify_code("alice", code) == ""


def test_a_code_expires(mail, monkeypatch):
    auth_store.store_token("alice", "t1")
    auth_store.set_email("alice", "alice@example.org")
    run(auth_codes.request_code("alice"))
    code = _code_from(mail[-1])
    real = time.time
    monkeypatch.setattr(auth_codes.time, "time", lambda: real() + auth_codes.CODE_TTL + 1)
    assert auth_codes.verify_code("alice", code) == ""


def test_nothing_is_sent_for_unknown_users_or_without_an_address(mail):
    assert run(auth_codes.request_code("nobody")) == ""
    auth_store.store_token("alice", "t1")
    assert run(auth_codes.request_code("alice")) == ""
    assert mail == []


def test_code_requests_are_rate_limited(mail):
    auth_store.store_token("alice", "t1")
    auth_store.set_email("alice", "alice@example.org")
    results = [run(auth_codes.request_code("alice")) for _ in range(5)]
    assert results.count("alice") == 3


def test_an_address_kept_from_an_old_token_gets_no_codes(mail):
    auth_store.store_token("alice", "t1")
    auth_store.set_email("alice", "alice@example.org")
    auth_store.store_token("alice", "t2")
    assert run(auth_codes.request_code("alice")) == ""


# ── Approve on another device ────────────────────────────────────────────────


def _trusted(user: str) -> str:
    auth_store.store_token(user, "t1")
    return auth_store.new_session(user, remember=True, method="passkey")


def test_the_right_number_approves_once():
    sid = _trusted("alice")
    req = auth_approvals.create("alice", user_agent="Chrome/1 Android")
    assert req.username == "alice" and req.number in req.choices and len(set(req.choices)) == 3
    assert [r.id for r in auth_approvals.pending_for("alice")] == [req.id]
    assert auth_approvals.answer(req.id, "alice", sid, req.number) == "approved"
    assert auth_approvals.take_approved(req.id).username == "alice"
    assert auth_approvals.take_approved(req.id) is None


def test_a_wrong_number_declines():
    sid = _trusted("alice")
    req = auth_approvals.create("alice")
    wrong = next(n for n in req.choices if n != req.number)
    assert auth_approvals.answer(req.id, "alice", sid, wrong) == "denied"
    assert auth_approvals.take_approved(req.id) is None


def test_a_short_session_cannot_approve():
    _trusted("alice")
    short = auth_store.new_session("alice", remember=False, method="email")
    req = auth_approvals.create("alice")
    assert auth_approvals.answer(req.id, "alice", short, req.number) == "gone"
    assert auth_approvals.get(req.id).status == "pending"


def test_a_request_for_nobody_looks_the_same_and_never_shows_up():
    req = auth_approvals.create("nobody")
    assert req is not None and req.username == ""
    auth_store.store_token("alice", "t1")
    auth_store.new_session("alice", remember=False, method="email")   # no trusted session
    req2 = auth_approvals.create("alice")
    assert req2.username == "" and auth_approvals.pending_for("alice") == []


def test_requests_expire(monkeypatch):
    sid = _trusted("alice")
    req = auth_approvals.create("alice")
    real = time.time
    monkeypatch.setattr(auth_approvals.time, "time", lambda: real() + auth_approvals.TTL + 1)
    assert auth_approvals.answer(req.id, "alice", sid, req.number) == "expired"
    assert auth_approvals.pending_for("alice") == []


# ── Passkey guards ───────────────────────────────────────────────────────────


def test_the_relying_party_follows_the_address():
    rp, origins = auth_passkeys.relying_party("https", "brain.example.org")
    assert rp == "brain.example.org" and origins == ["https://brain.example.org"]
    rp, origins = auth_passkeys.relying_party("http", "localhost:8080")
    assert rp == "localhost" and origins == ["http://localhost:8080"]


def test_a_challenge_is_single_use_and_expires(monkeypatch):
    store: dict = {}
    auth_passkeys.authentication_options(store, "localhost")
    auth_passkeys._take_challenge(store, "login")
    with pytest.raises(auth_passkeys.PasskeyError):
        auth_passkeys._take_challenge(store, "login")
    auth_passkeys.authentication_options(store, "localhost")
    real = time.time
    monkeypatch.setattr(auth_passkeys.time, "time", lambda: real() + auth_passkeys.CHALLENGE_TTL + 1)
    with pytest.raises(auth_passkeys.PasskeyError) as exc:
        auth_passkeys._take_challenge(store, "login")
    assert exc.value.code == "expired"


def test_a_registration_challenge_does_not_sign_in():
    auth_store.store_token("alice", "t1")
    store: dict = {}
    auth_passkeys.registration_options(store, "alice", "localhost")
    with pytest.raises(auth_passkeys.PasskeyError):
        auth_passkeys._take_challenge(store, "login")


def test_registration_options_name_the_user_by_a_random_handle():
    auth_store.store_token("alice", "t1")
    store: dict = {}
    opts = json.loads(auth_passkeys.registration_options(store, "alice", "localhost"))
    assert opts["user"]["id"] == auth_store.load("alice")["user_handle"]
    assert opts["user"]["id"] != auth_store.b64url(b"alice")
    assert opts["authenticatorSelection"]["residentKey"] == "required"
    assert opts["rp"]["id"] == "localhost"
