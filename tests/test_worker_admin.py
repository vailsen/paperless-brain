"""The admin's view of the worker queue (proactive/jobs.overview, app_ui/worker_admin.py)."""

from datetime import timedelta

from proactive import clock, jobs


def test_overview_lists_open_and_failed_jobs_without_payload(proactive_on):
    a = jobs.enqueue("dossier_mark", "alice", {"finding_id": "secret-topic"})
    b = jobs.enqueue("deep_dive", "bob", {"finding_id": "x"}, needs_llm=True, delay=timedelta(hours=2))
    c = jobs.enqueue("ledger_scan", "", {})
    with jobs.connect() as conn:
        conn.execute("UPDATE jobs SET status='failed', last_error='boom', finished_at=? WHERE id=?",
                     (clock.now_iso(), c))
    data = jobs.overview()
    assert {r["id"] for r in data["open"]} == {a, b}
    assert [r["id"] for r in data["failed"]] == [c] and data["failed"][0]["last_error"] == "boom"
    assert all("payload_json" not in r for r in data["open"] + data["failed"])   # the user's matter stays out
    assert ("dossier_mark", "queued", 0, 1) in data["counts"]


def test_retry_and_due_now(proactive_on):
    j = jobs.enqueue("deep_dive", "bob", {}, needs_llm=True, delay=timedelta(hours=2))
    assert jobs.due_now(j)
    row = next(r for r in jobs.overview()["open"] if r["id"] == j)
    assert clock.parse(row["run_after"]) <= clock.utcnow()
    assert not jobs.retry(j)                        # not failed: nothing to retry
    with jobs.connect() as conn:
        conn.execute("UPDATE jobs SET status='failed', attempts=3, finished_at=? WHERE id=?", (clock.now_iso(), j))
    assert jobs.retry(j)
    row = next(r for r in jobs.overview()["open"] if r["id"] == j)
    assert row["status"] == "queued" and row["attempts"] == 0
    assert not jobs.due_now(999999)


def test_every_registered_kind_has_a_label():
    import proactive.tasks  # noqa: F401 — registers every handler
    from app_ui.worker_admin import KIND_LABELS

    # Only the shipped handlers: other tests register throwaway kinds.
    missing = sorted(k for k, reg in jobs._HANDLERS.items()
                     if reg.fn.__module__.startswith("proactive.tasks") and k not in KIND_LABELS)
    assert missing == [], missing
