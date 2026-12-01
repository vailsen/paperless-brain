"""`/api/tasks/?task_id=` in both Paperless shapes.

Paperless 3.x answers paginated with lowercase statuses and `related_document_ids`;
reading only the 2.x list made every upload look pending forever (the test set
install waited its full hour on documents consumed in a minute).
"""

from services.paperless import parse_task


def test_paperless_2_list():
    assert parse_task([{"status": "SUCCESS", "related_document": "948"}]) == ("SUCCESS", 948, "")
    assert parse_task([{"status": "FAILURE", "related_document": None,
                        "result": "x.pdf: It is a duplicate of y (#901)."}]) == (
        "FAILURE", None, "x.pdf: It is a duplicate of y (#901).")


def test_paperless_3_paginated():  # shapes as Paperless 3.5.1 returns them
    ok = {"count": 1, "next": None, "previous": None, "results": [
        {"task_type": "consume_file", "status": "success", "related_document_ids": [948],
         "result_data": {"document_id": 948}}]}
    assert parse_task(ok) == ("SUCCESS", 948, "")
    only_data = {"results": [{"status": "success", "related_document_ids": [],
                              "result_data": {"document_id": 12}}]}
    assert parse_task(only_data)[1] == 12
    failed = {"results": [{"status": "failure", "related_document_ids": [],
                           "result_data": {"error_type": "ConsumerError", "traceback": "…",
                                           "error_message": "x.pdf: It is a duplicate of y (#901)."}}]}
    assert parse_task(failed) == ("FAILURE", None, "x.pdf: It is a duplicate of y (#901).")


def test_nothing_yet_is_pending():
    assert parse_task({"count": 0, "results": []}) == ("PENDING", None, "")
    assert parse_task([]) == ("PENDING", None, "")
    assert parse_task({"results": [{"status": "started"}]}) == ("STARTED", None, "")
