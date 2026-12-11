"""Ingestion profiles (services/ingest_profiles.py)."""

import sqlite3

import pytest

from services import ingest_profiles as ip
from services.pdf_extractor import PDFExtractor
from werkbank import settings_store as ws


@pytest.fixture(autouse=True)
def store_db(tmp_path, monkeypatch):
    db = tmp_path / "papersage.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE werkbank_settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    monkeypatch.setattr(ws, "_DB_PATH", db)
    yield db


CHART = {"bbox": [0.1, 0.1, 0.5, 0.4], "kind": "chart"}
PHOTO = {"bbox": [0.1, 0.1, 0.3, 0.3], "kind": "photo"}  # 9 % of the page
SMALL_PHOTO = {"bbox": [0.1, 0.1, 0.15, 0.15], "kind": "photo"}  # 2.25 %


def test_default_is_active_and_takes_no_close_look():
    p = ip.active()
    assert p.id == "default"
    assert p.picture_context and p.page_long_side == ip.DEFAULT_LONG_SIDE
    assert not ip.wants_close_look(CHART, p)
    assert not ip.wants_close_look(PHOTO, p)


def test_thorough_is_the_behaviour_before_profiles():
    from services import picture_context as pc

    t = ip.get_profile("thorough")
    for img in (CHART, PHOTO, SMALL_PHOTO):
        assert ip.wants_close_look(img, t) == pc.wants_close_look(img)
    assert t.page_long_side == PDFExtractor.TARGET_LONG_SIDE_PX


def test_shipped_profiles_cannot_be_changed_or_deleted():
    with pytest.raises(ValueError):
        ip.save(ip.Profile("thorough", "Mine"))
    with pytest.raises(ValueError):
        ip.delete("default")


def test_a_custom_profile_is_saved_activated_and_deleted():
    p = ip.save(ip.Profile("", "Charts only", close_look_charts=True, photo_min_pct=1,
                           page_long_side=99999))
    assert p.id == "charts-only" and p.page_long_side == ip.MAX_LONG_SIDE
    ip.set_active(p.id)
    assert ip.active().name == "Charts only"
    assert ip.wants_close_look(CHART, ip.active())
    assert not ip.wants_close_look(PHOTO, ip.active())
    # A second one with the same name gets its own id.
    assert ip.save(ip.Profile("", "Charts only")).id == "charts-only-2"
    ip.delete(p.id)
    assert ip.active().id == "default"


def test_photo_threshold_follows_the_profile():
    p = ip.Profile("x", "x", close_look_photos=True, photo_min_pct=2)
    assert ip.wants_close_look(SMALL_PHOTO, p)
    p.photo_min_pct = 4
    assert not ip.wants_close_look(SMALL_PHOTO, p)


def test_broken_store_falls_back_to_default():
    ws.set_value(ip.PROFILES_KEY, "{not json")
    ws.set_value(ip.ACTIVE_KEY, "gone")
    assert ip.active().id == "default"
    assert [p.id for p in ip.all_profiles()] == ["default", "thorough"]


def test_extractor_renders_at_the_profiles_long_side():
    class _Page:
        def get_size(self):
            return (842.0, 595.0)

    assert PDFExtractor()._scale(_Page()) * 842 == pytest.approx(2600, rel=0.01)
    assert PDFExtractor(long_side=1800)._scale(_Page()) * 842 == pytest.approx(1800, rel=0.01)
