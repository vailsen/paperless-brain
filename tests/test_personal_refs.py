"""Emails and calendar entries as cited sources (services/personal_refs)."""

import email

from services import personal_refs as pr


def test_a_reference_is_stable_and_case_blind():
    a = pr.mail_ref("<ABC@shop.example>")
    assert a == pr.mail_ref("abc@shop.example") and a.startswith("mail-") and len(a) == 11
    assert pr.mail_ref("<other@x>") != a
    c = pr.cal_ref("uid-1@google.com", "20261201T100000")
    assert c.startswith("cal-") and c != pr.cal_ref("uid-1@google.com", "20261208T100000")
    assert pr.LABEL_RE.match(a) and pr.LABEL_RE.match(c)


def _trace(*refs):
    return [{"name": "search_emails", "output_full": "Email 1 " + " ".join(pr.marker(r) for r in refs)}]


def test_only_a_reference_a_tool_returned_stays():
    ref = pr.mail_ref("<order-1@shop>")
    pr.remember("ann", ref, {"kind": "mail", "subject": "Your order"}, "Your order\nPegasus 41 139.95 EUR")
    fake = pr.mail_ref("<made-up@x>")
    text = f"You ordered the Pegasus 41.[^{ref}] And a jacket.[^{fake}]"
    out, recs = pr.resolve(text, "ann", _trace(ref))
    assert f"[^{ref}]" in out and fake not in out and out.endswith("jacket.")
    assert recs == {ref: {"kind": "mail", "subject": "Your order"}}
    # Another user never gets ann's item, even with the marker in the trace.
    out_bob, recs_bob = pr.resolve(text, "bob", _trace(ref))
    assert ref not in out_bob and recs_bob == {}


def test_an_item_cited_earlier_in_the_conversation_may_be_cited_again():
    ref = pr.cal_ref("dentist@cal", "20261204T090000")
    out, recs = pr.resolve(f"Still on Friday.[^{ref}]", "ann", [], earlier={ref: {"kind": "cal"}})
    assert f"[^{ref}]" in out and recs == {ref: {"kind": "cal"}}


def test_web_links_leave_email_and_calendar_markers_alone():
    from services.web_citations import plain_web_refs

    m, c = pr.mail_ref("<a@b>"), pr.cal_ref("u", "20260101")
    out = plain_web_refs(f"Ordered.[^{m}] Booked.[^241-p3][^{c}] Read [^Runner World].")
    assert f"[^{m}]" in out and f"[^{c}]" in out and "(Runner World)" in out


def test_an_amount_from_a_cited_email_is_checked_and_the_text_never_stored():
    ref = pr.mail_ref("<order-2@shop>")
    answer = f"You paid 139,95 € for the Pegasus 41.[^{ref}] Delivery on 3 December 2026."
    facts = pr.verify_facts(answer, {ref: "Order\nPegasus 41 — total 139.95 EUR"})
    assert [(f["text"], f["ref"]) for f in facts] == [("139,95", ref)]
    stored = pr.stored_facts(answer, facts)
    assert stored[0].doc == ref and answer[stored[0].start:stored[0].end] == "139,95"
    # The answer was edited: a check that no longer sits on its fact is dropped.
    assert pr.stored_facts("Something else entirely here.", facts) == []


def test_the_passage_and_a_fact_are_marked_in_the_plain_text():
    body = "Your order\n\nNike Pegasus 41, size 44 — 139.95 EUR\nDelivery: Tuesday"
    spans = pr.passage_spans(body, "You ordered the Nike Pegasus 41 for 139.95 EUR.")
    assert [body[a:b] for a, b in spans] == ["Nike Pegasus 41, size 44 — 139.95 EUR"]
    assert [body[a:b] for a, b in pr.fact_spans(body, "139,95")] == ["139.95"]
    html = pr.marked_html("<b>x</b> 139.95", [(9, 15)])
    assert html == '&lt;b&gt;x&lt;/b&gt; <mark class="pb-mark">139.95</mark>'


def test_numbers_follow_the_documents_and_the_box_lists_the_email(monkeypatch):
    import app_ui.pages.chat as chat

    monkeypatch.setattr(chat, "get_translator", lambda: (lambda s: s))
    ref = pr.mail_ref("<order-3@shop>")
    text = (f"Invoice total 12.00.[^241-p1] Shoes ordered.[^{ref}] "
            "More at ([Runners](https://runners.example/x))")
    out = chat._inject_doc_links(text, personal={ref: {"kind": "mail", "subject": "Your Pegasus order",
                                                       "from": "shop@example", "date": "01.12.2026"}})
    assert 'data-cite="241-1" data-n="1">1</sup>' in out
    assert f'class="pb-cite pb-pers-cite" data-cite="{ref}" data-n="2">2</sup>' in out
    assert ">3</a>" in out                                  # the web page comes after
    assert "Your Pegasus order" in out and "shop@example · 01.12.2026" in out and ">mail</i>" in out


def test_exports_number_emails_and_calendar_entries():
    from services.citations import plain_citations
    from services.dossier_merge import plain_refs

    m, c = pr.mail_ref("<a@b>"), pr.cal_ref("u", "20260101")
    out = plain_citations(f"Paid.[^241-p2] Ordered.[^{m}] Booked.[^{c}]")
    assert "<sup>1</sup>" in out and "<sup>2</sup>" in out and "<sup>3</sup>" in out
    assert "<sup>2</sup> Email" in out and "<sup>3</sup> Calendar entry" in out and "[^" not in out
    assert plain_refs(f"Ordered.[^{m}]") == "Ordered.[email]"


def test_an_email_is_shown_as_text_never_as_html():
    from services.imap_service import message_view

    raw = (b"From: Shop <shop@example>\r\nTo: ann@example\r\nSubject: Order\r\n"
           b"Message-ID: <o1@shop>\r\nMIME-Version: 1.0\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
           b"<html><head><style>x{}</style></head><body><p>Pegasus 41</p><img src='https://track/x.gif'>"
           b"<p>Total: 139.95 EUR</p><script>alert(1)</script></body></html>")
    v = message_view(email.message_from_bytes(raw))
    assert v["body"] == "Pegasus 41\nTotal: 139.95 EUR"
    assert v["subject"] == "Order" and v["from"] == "Shop <shop@example>"


def test_a_search_hit_knows_where_to_find_it_again():
    from services.imap_service import _parse_one

    raw = b"From: a@b\r\nSubject: Hi\r\nDate: Mon, 1 Dec 2026 10:00:00 +0100\r\nMessage-ID: <x@y>\r\n\r\nBody"
    r = _parse_one(raw)
    assert r["message_id"] == "<x@y>"


def test_a_calendar_entry_keeps_its_uid():
    from services.caldav_service import _parse_ical_text

    ics = ("BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:abc@google.com\nSUMMARY:Dentist\n"
           "DTSTART:20261204T090000\nORGANIZER:mailto:dr@example\nEND:VEVENT\nEND:VCALENDAR\n")
    [ev] = _parse_ical_text(ics)
    assert ev["uid"] == "abc@google.com" and ev["organizer"] == "dr@example"
