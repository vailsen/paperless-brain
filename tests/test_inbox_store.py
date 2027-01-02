"""The inbox store (services/inbox_store.py): roundtrips, copy semantics, and
the read cache.
"""

import json
import os
from pathlib import Path

import pytest

from services import inbox_store as store


@pytest.fixture(autouse=True)
def clear_cache():
    store._cache.clear()
    yield
    store._cache.clear()


def test_record_roundtrip_and_misses():
    store.save_record("u", 1, {"modified": "m1", "stage": "done"})
    assert store.record("u", 1, "m1")["stage"] == "done"
    assert store.record("u", 1, "m2") is None      # outdated
    assert store.record("u", 99, "m1") is None     # unknown document


def test_load_and_record_hand_out_copies():
    """Cards and drafts mutate what they get; that must never reach the store."""
    store.save_record("u", 1, {"modified": "m1", "stage": "done",
                               "fields": {"a": {"pick": "x", "options": [{"key": "x"}]}}})
    rec = store.record("u", 1, "m1")
    rec["stage"] = "HACKED"
    rec["fields"]["a"]["pick"] = "HACKED"
    again = store.record("u", 1, "m1")
    assert again["stage"] == "done"
    assert again["fields"]["a"]["pick"] == "x"

    data = store.load("u")
    data["docs"]["1"]["stage"] = "HACKED"
    assert store.load("u")["docs"]["1"]["stage"] == "done"


def test_reject_roundtrip_and_fresh_sets():
    store.reject("u", 1, "correspondent", "k1")
    store.reject("u", 1, "correspondent", "k1")   # no duplicate
    store.reject("u", 1, "tags", "k2")
    assert store.rejected("u", 1) == {"correspondent": {"k1"}, "tags": {"k2"}}
    rejected = store.rejected("u", 1)
    rejected["correspondent"].add("MUTATED")
    assert store.rejected("u", 1)["correspondent"] == {"k1"}


def test_text_roundtrip_and_forget_invalidates():
    store.save_text(5, {"modified": "t1", "pages": [1, 2]})
    assert store.load_text(5, "t1") == {"modified": "t1", "pages": [1, 2]}
    assert store.load_text(5, "t2") is None
    text = store.load_text(5, "t1")
    text["pages"].append(99)
    assert store.load_text(5, "t1")["pages"] == [1, 2]
    store.forget_text(5)
    assert store.load_text(5, "t1") is None


def test_external_edit_is_picked_up():
    """A file changed outside the app is re-read (the cache keys on mtime)."""
    store.save_record("u", 1, {"modified": "m1", "stage": "done"})
    path = store._user_path("u")
    raw = json.loads(path.read_text())
    raw["docs"]["1"]["stage"] = "external"
    path.write_text(json.dumps(raw))
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert store.record("u", 1, "m1")["stage"] == "external"


def test_forget_and_keep_only():
    store.save_record("u", 2, {"modified": "m1", "stage": "done"})
    store.save_record("u", 3, {"modified": "m1", "stage": "done"})
    store.forget("u", 2)
    assert store.record("u", 2, "m1") is None
    store.keep_only("u", {3})
    assert store.record("u", 3, "m1") is not None


def test_repeated_lookups_read_the_file_once(monkeypatch):
    """Repeated lookups read the file once, not per lookup."""
    store.save_record("u", 1, {"modified": "m1", "stage": "done"})
    reads = 0
    original = Path.read_text

    def counting(self, *args, **kwargs):
        nonlocal reads
        reads += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting)
    for _ in range(50):
        assert store.record("u", 1, "m1")["stage"] == "done"
    assert reads == 1
