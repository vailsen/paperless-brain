"""The "First steps" card (`app_ui/first_steps.py`): when it shows, what it lists."""

from dataclasses import replace

from app_ui.first_steps import State, finished, needed, steps, visible

READY = State(has_model=True, chat_chosen=True, reading_model=True, is_admin=True, any_admin=True, indexed=5)
FRESH = State(has_model=False, chat_chosen=False, reading_model=False, is_admin=True, any_admin=True, indexed=0)


def test_an_installation_already_set_up_never_sees_it():
    assert not visible("", READY)
    # Several models and no saved choice: the first one is used, nothing is missing.
    assert not visible("", replace(READY, chat_chosen=False))


def test_a_fresh_admin_sees_every_step():
    assert visible("", FRESH)
    assert [k for k, _done in steps(FRESH)] == ["model", "chat", "reading_model", "read"]
    assert not any(done for _k, done in steps(FRESH))


def test_an_index_not_counted_yet_opens_nothing():
    assert not needed(replace(READY, indexed=None))
    assert needed(replace(READY, indexed=0))


def test_a_user_who_is_no_admin_is_not_held_up_by_the_admins_step():
    s = replace(READY, is_admin=False, reading_model=False, indexed=0)
    assert not needed(s)
    assert steps(s)[-1] == ("wait_admin", False)
    assert finished(s)
    assert visible("", replace(s, has_model=False))


def test_it_stays_open_until_closed_and_stays_closed():
    assert visible("open", READY)
    assert finished(READY)
    assert not visible("hidden", FRESH)
