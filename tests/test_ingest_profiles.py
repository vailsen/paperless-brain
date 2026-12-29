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


def test_vision_only_reads_without_a_stored_choice_and_takes_no_close_look():
    p = ip.active()
    assert p.id == "vision" and p.mode == "vision"
    assert p.picture_context and p.page_long_side == ip.DEFAULT_LONG_SIDE
    assert not ip.wants_close_look(CHART, p)
    assert not ip.wants_close_look(PHOTO, p)


def test_hybrid_is_shipped_with_close_looks():
    h = ip.get_profile("hybrid")
    assert h.mode == "hybrid" and h.builtin and h.number_check and h.figure_vision
    assert ip.wants_close_look(CHART, h)
    # A picture the hybrid path already looked at from its crop gets no second look.
    assert not ip.wants_close_look({**CHART, "close_look": True}, h)


def test_old_default_migrates_to_vision_only():
    ws.set_value(ip.ACTIVE_KEY, "default")
    assert ip.active().id == "vision"
    assert ws.get(ip.ACTIVE_KEY) == "vision"


def test_old_thorough_becomes_an_admin_copy_with_both_close_looks():
    from services import picture_context as pc

    ws.set_value(ip.ACTIVE_KEY, "thorough")
    t = ip.active()
    assert t.id == "thorough" and not t.builtin and t.mode == "vision"
    for img in (CHART, PHOTO, SMALL_PHOTO):
        assert ip.wants_close_look(img, t) == pc.wants_close_look(img)
    assert t.page_long_side == PDFExtractor.TARGET_LONG_SIDE_PX
    assert [p.id for p in ip.all_profiles()] == ["hybrid", "vision", "thorough"]


def test_a_profile_stored_before_modes_reads_vision_only():
    import json

    ws.set_value(ip.PROFILES_KEY, json.dumps([{"id": "mine", "name": "Mine", "close_look_charts": True}]))
    p = ip.get_profile("mine")
    assert p.mode == "vision" and p.min_scan_score == ip.DEFAULT_MIN_SCAN_SCORE


def test_shipped_profiles_cannot_be_changed_or_deleted():
    with pytest.raises(ValueError):
        ip.save(ip.Profile("hybrid", "Mine"))
    with pytest.raises(ValueError):
        ip.delete("vision")


def test_a_custom_profile_is_saved_activated_and_deleted():
    p = ip.save(ip.Profile("", "Charts only", close_look_charts=True, photo_min_pct=1,
                           page_long_side=99999, mode="hybrid", min_ocr=7, check_max_rate=-1))
    assert p.id == "charts-only" and p.page_long_side == ip.MAX_LONG_SIDE
    assert p.mode == "hybrid" and p.min_ocr == 1.0 and p.check_max_rate == 0.0
    ip.set_active(p.id)
    assert ip.active().name == "Charts only"
    assert ip.wants_close_look(CHART, ip.active())
    assert not ip.wants_close_look(PHOTO, ip.active())
    # A second one with the same name gets its own id.
    assert ip.save(ip.Profile("", "Charts only")).id == "charts-only-2"
    ip.delete(p.id)
    assert ip.active().id == "vision"


def test_photo_threshold_follows_the_profile():
    p = ip.Profile("x", "x", close_look_photos=True, photo_min_pct=2)
    assert ip.wants_close_look(SMALL_PHOTO, p)
    p.photo_min_pct = 4
    assert not ip.wants_close_look(SMALL_PHOTO, p)


def test_broken_store_falls_back_to_vision_only():
    ws.set_value(ip.PROFILES_KEY, "{not json")
    ws.set_value(ip.ACTIVE_KEY, "gone")
    assert ip.active().id == "vision"
    assert [p.id for p in ip.all_profiles()] == ["hybrid", "vision"]


def test_extractor_renders_at_the_profiles_long_side():
    class _Page:
        def get_size(self):
            return (842.0, 595.0)

    assert PDFExtractor()._scale(_Page()) * 842 == pytest.approx(2600, rel=0.01)
    assert PDFExtractor(long_side=1800)._scale(_Page()) * 842 == pytest.approx(1800, rel=0.01)


def test_a_new_install_starts_with_hybrid_and_is_not_asked():
    ip.settle_default(has_documents=False)
    assert ip.active_id() == "hybrid" and not ip.switch_notice()
    # Going back to Vision only later is the admin's choice, never asked about.
    ip.set_active("vision")
    ip.settle_default(has_documents=True)
    assert ip.active_id() == "vision" and not ip.switch_notice()


@pytest.mark.parametrize("stored", [None, "vision", "default", "thorough"])
def test_an_existing_archive_keeps_its_profile_and_asks_once(stored):
    if stored:
        ws.set_value(ip.ACTIVE_KEY, stored)
    ip.settle_default(has_documents=True)
    assert ip.active().mode == "vision" and ip.switch_notice()
    ip.answer_switch(False)
    ip.settle_default(has_documents=True)
    assert ip.active().mode == "vision" and not ip.switch_notice()


def test_the_switch_and_an_install_already_on_hybrid():
    ip.settle_default(has_documents=True)
    ip.answer_switch(True)
    assert ip.active_id() == "hybrid" and not ip.switch_notice()

    ws.set_value(ip.SETTLED_KEY, "")
    ip.settle_default(has_documents=True)
    assert ip.active_id() == "hybrid" and not ip.switch_notice()


def test_switching_in_the_admin_area_ends_the_notice():
    ip.settle_default(has_documents=True)
    ip.set_active("hybrid")
    assert not ip.switch_notice()


def test_any_read_ignores_the_index(tmp_path):
    from services.sidecar_service import SidecarService

    s = SidecarService(str(tmp_path / "x"))
    assert not s.any_read()
    (tmp_path / "x").mkdir(exist_ok=True)
    (tmp_path / "x" / "index.json").write_text("{}")
    assert not s.any_read()
    (tmp_path / "x" / "7.json").write_text("{}")
    assert s.any_read()
