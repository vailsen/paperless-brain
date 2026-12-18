"""Proactive Phase 4: findings ledger, state machine, reactions, findings page rules."""

import asyncio
from pathlib import Path

import pytest

from proactive.states import reactions_for, transition


@pytest.fixture
def vaults(proactive_on, tmp_path, monkeypatch):
    from config.settings import settings
    from proactive import findings

    root = tmp_path / "vaults"
    (root / "alice").mkdir(parents=True)
    (root / "bob").mkdir(parents=True)
    monkeypatch.setattr(settings, "vault_root", root)
    findings._index.clear()
    return root


@pytest.fixture
def push_on(vaults, monkeypatch):
    from proactive import prefs
    from tests.conftest import fake_push

    sent = []
    fake_push(monkeypatch, {"alice": "11", "bob": "22"}, sent)
    for user in ("alice", "bob"):
        p = prefs.get(user)
        p.optin, p.channels, p.language = True, "push", "en"
        prefs.save(p)
    from proactive import users

    monkeypatch.setattr(users, "eligible", lambda: [("alice", "t-a"), ("bob", "t-b")])
    return sent


def _run_worker(times=2):
    from proactive.worker import Worker
    import proactive.tasks  # noqa: F401

    from proactive import jobs

    jobs.enqueue("ledger_scan")
    w = Worker()
    for _ in range(times):
        asyncio.run(w.tick_once())


MANUAL = """---
finding_id: abcdefg
kind: insight
title: Kfz-Versicherung Wechselfrist
status: new
topic: kfz-versicherung
urgency: high
doc_ids: [1234]
---
## Summary

Your car insurance can be cancelled until 30 November.
"""


def _manual(vaults, user="alice", text=MANUAL, name="manual.md") -> Path:
    from proactive.paths import findings_root

    d = findings_root(user) / "Notices"
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text(text)
    return p


# ── State machine ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "status,event,expected",
    [
        ("new", "push", "surfaced"),
        ("new", "hold", "held"),
        ("held", "digest", "surfaced"),
        ("surfaced", "interested", "interested"),
        ("interested", "researched", "researched"),
        ("researched", "done", "done"),
        ("surfaced", "later", "snoozed"),
        ("snoozed", "wake", "surfaced"),
        ("surfaced", "never", "dismissed"),
        ("dismissed", "reopen", "new"),
        ("surfaced", "wrong", "dismissed"),
        # not applicable → None
        ("interested", "interested", None),
        ("interested", "later", None),
        ("dismissed", "interested", None),
        ("done", "push", None),
        # a finding is listed in the app before the ledger scan decided on it
        ("new", "interested", "interested"),
        ("new", "dismiss", "dismissed"),
        ("done", "dismiss", None),
    ],
)
def test_transitions(status, event, expected):
    assert transition(status, event) == expected


def test_unknown_event_is_an_error():
    with pytest.raises(ValueError):
        transition("new", "explode")


def test_buttons_follow_kind_and_status():
    assert reactions_for("surfaced", "deadline") == ["relevant", "done", "dismiss", "wrong"]
    assert reactions_for("surfaced", "insight") == ["relevant", "interested", "dismiss", "never", "done"]
    assert reactions_for("new", "insight") == ["relevant", "interested", "dismiss", "never", "done"]
    assert reactions_for("relevant", "deadline") == ["done", "dismiss", "wrong"]
    assert reactions_for("relevant", "insight") == ["interested", "dismiss", "never", "done"]
    assert reactions_for("dismissed", "insight") == ["restore"]
    assert reactions_for("done", "deadline") == ["restore"]


# ── Paths ────────────────────────────────────────────────────────────────────


def test_findings_root_must_be_inside_the_vault(vaults, monkeypatch):
    from config import proactive as cfgmod
    from proactive.paths import findings_rel, is_findings_path

    assert findings_rel() == "PaperlessBrain Findings"
    assert is_findings_path("PaperlessBrain Findings/Notices/x.md")
    assert not is_findings_path("PaperlessBrain Memos/x.md")
    monkeypatch.setenv("PROACTIVE_FINDINGS_ROOT", str(vaults / "{user}" / "Brain" / "Findings"))
    cfgmod.proactive_settings.cache_clear()
    assert findings_rel() == "Brain/Findings"
    monkeypatch.setenv("PROACTIVE_FINDINGS_ROOT", "/srv/elsewhere/{user}")
    cfgmod.proactive_settings.cache_clear()
    with pytest.raises(ValueError):
        findings_rel()


def test_vault_sync_never_embeds_findings(vaults):
    from vault.sync import _is_findings

    assert _is_findings(Path("PaperlessBrain Findings/_interests.md"))
    assert _is_findings(Path("PaperlessBrain Findings/Notices/2026-10-26 X.md"))
    assert not _is_findings(Path("To-Dos/Bremsen.md"))


def test_vault_sync_skips_findings_before_writing_anything(vaults):
    """_embed_file must not add pbrain_id / dont_ingest to a finding or embed it."""
    from vault import sync

    p = _manual(vaults)
    before = p.read_text()
    deleted = []

    class FakeChroma:
        async def delete(self, where):
            deleted.append(where)

        async def upsert(self, **kw):  # pragma: no cover — must not be reached
            raise AssertionError("embedded a finding")

    rel = p.relative_to(vaults / "alice")
    ok = asyncio.run(sync._embed_file("alice", vaults / "alice", rel, FakeChroma(), FakeChroma()))
    assert ok and p.read_text() == before
    assert deleted == [{"path": {"$eq": str(rel)}}]


# ── Files ────────────────────────────────────────────────────────────────────


def test_create_parse_and_access_is_per_user(vaults):
    from proactive import findings

    f = findings.Finding(
        finding_id="", kind="insight", title="Riester: Kosten prüfen", topic="riester",
        doc_ids=[5, 3], evidence_hash="h1", finding_key="riester:5",
        body=findings.render_body("en", summary="High fees.", evidence=[{"doc_id": 5, "quote": "Kosten  2,5 %"}],
                                  sources=[{"url": "https://example.org/x", "retrieved": "2026-10-26"}],
                                  recommendation="Compare offers."),
        advice=True,
    )
    made = asyncio.run(findings.create("alice", f))
    assert findings.valid_finding_id(made.finding_id) and made.pbrain_id
    assert made.rel.startswith("PaperlessBrain Findings/Notices/")
    assert made.rel.endswith(" Riester Kosten prüfen.md")
    text = (vaults / "alice" / made.rel).read_text()
    assert "> Kosten 2,5 %" in text and "Not financial or investment advice" in text
    assert findings.get("alice", made.finding_id).title == "Riester: Kosten prüfen"
    assert findings.get("bob", made.finding_id) is None  # not in bob's ledger
    assert findings.locate(made.finding_id).user == "alice"


def test_dismissed_finding_is_not_resurfaced_on_same_evidence(vaults):
    from proactive import findings

    def mk(h):
        return findings.Finding(finding_id="", kind="insight", title="Tarif", topic="strom",
                                doc_ids=[7], evidence_hash=h, finding_key="strom:7", body="x\n")

    f, outcome = asyncio.run(findings.upsert("alice", mk("h1")))
    assert outcome == "created"
    asyncio.run(findings.update("alice", f.finding_id, lambda x: {"status": "dismissed"}))
    again, outcome = asyncio.run(findings.upsert("alice", mk("h1")))
    assert outcome == "unchanged" and again.status == "dismissed"
    new, outcome = asyncio.run(findings.upsert("alice", mk("h2")))  # a new document
    assert outcome == "reopened" and new.status == "new" and new.finding_id == f.finding_id


# ── End to end: manual finding → message → button → files ───────────────────


def test_manual_finding_push_and_reaction_in_the_app_update_files(push_on, vaults):
    from proactive import findings, interests, jobs, reactions

    p = _manual(vaults)
    _run_worker()
    sends = [pl for m, pl in push_on if m == "sendMessage"]
    assert len(sends) == 1 and sends[0]["chat_id"] == "11"
    assert "Kfz-Versicherung Wechselfrist" in sends[0]["text"]
    assert sends[0]["url"].endswith("/findings/abcdefg")  # a tap opens the finding
    assert "status: surfaced" in p.read_text()

    asyncio.run(reactions.react("alice", "abcdefg", "interested", channel="app"))
    f = findings.get("alice", "abcdefg")
    assert f.status == "interested"
    i = interests.load("alice")
    assert (i.rows["kfz-versicherung"].surfaced, i.rows["kfz-versicherung"].interested) == (1, 1)
    assert jobs.pending_count(kind="deep_dive") == 1
    # the user's own text survived: only status keys changed
    assert "Your car insurance can be cancelled until 30 November." in p.read_text()


def test_second_channel_reaction_is_ignored(push_on, vaults):
    from proactive import findings, reactions

    _manual(vaults, text=MANUAL.replace("status: new", "status: surfaced"))
    asyncio.run(reactions.react("alice", "abcdefg", "interested", channel="app"))
    msg = asyncio.run(reactions.react("alice", "abcdefg", "later", channel="email"))
    assert msg == "Already handled."
    assert findings.get("alice", "abcdefg").status == "interested"


def test_never_mutes_the_topic(push_on, vaults):
    from proactive import interests, reactions

    _manual(vaults, text=MANUAL.replace("status: new", "status: surfaced"))
    asyncio.run(reactions.react("alice", "abcdefg", "never", channel="app"))
    i = interests.load("alice")
    assert "kfz-versicherung" in i.muted
    assert (i.rows["kfz-versicherung"].never, i.rows["kfz-versicherung"].dismissed) == (1, 1)


def test_restore_reopens_without_a_push_and_unmutes(push_on, vaults):
    from proactive import findings, interests, reactions

    _manual(vaults, text=MANUAL.replace("status: new", "status: surfaced"))
    asyncio.run(reactions.react("alice", "abcdefg", "never", channel="app"))
    sent_before = len(push_on)
    msg = asyncio.run(reactions.react("alice", "abcdefg", "restore", channel="app"))
    assert msg == "Restored — open again."
    assert findings.get("alice", "abcdefg").status == "surfaced"
    assert "kfz-versicherung" not in interests.load("alice").muted
    _run_worker()
    assert len(push_on) == sent_before


def test_sources_are_deduplicated_and_capped():
    from proactive.findings import MAX_SOURCES, dedupe_sources

    urls = [
        "https://www.vodafone.de/kabel.html?msockid=aaa",
        "http://vodafone.de/kabel.html/",
        "https://www.vodafone.de/kabel.html?msockid=bbb&utm_source=x",
        "https://x.de/a?id=3",
        "https://x.de/a?id=4",
    ]
    kept = [s["url"] for s in dedupe_sources([{"url": u} for u in urls])]
    assert kept == [urls[0], urls[3], urls[4]]
    many = [{"url": f"https://x.de/{i}", "retrieved": "2026-10-28"} for i in range(30)]
    assert len(dedupe_sources(many)) == MAX_SOURCES


def test_status_edited_in_obsidian_is_respected(push_on, vaults):
    from proactive import findings

    p = _manual(vaults)
    p.write_text(p.read_text().replace("status: new", "status: dismissed"))
    _run_worker()
    assert not [pl for m, pl in push_on if m == "sendMessage"]
    assert findings.get("alice", "abcdefg").status == "dismissed"


def test_snoozed_finding_wakes_up(push_on, vaults):
    _manual(vaults, text=MANUAL.replace("status: new", "status: snoozed\nsnoozed_until: 2000-01-01"))
    _run_worker()
    assert len([pl for m, pl in push_on if m == "sendMessage"]) == 1


# ── Concurrent edits ─────────────────────────────────────────────────────────


def _edit_after_first_read(monkeypatch, edit):
    """Simulate Obsidian saving between the worker's read and its write."""
    from vault import notes

    real = notes.read_note
    state = {"done": False}

    async def read_then_user_edits(user, rel):
        snap = await real(user, rel)
        if not state["done"]:
            state["done"] = True
            path = notes.resolve(user, rel)
            path.write_text(edit(path.read_text()))
        return snap

    monkeypatch.setattr(notes, "read_note", read_then_user_edits)


def test_user_edit_to_another_key_is_merged(push_on, vaults, monkeypatch):
    from proactive import reactions

    p = _manual(vaults, text=MANUAL.replace("status: new", "status: surfaced"))
    _edit_after_first_read(monkeypatch, lambda t: t.replace("urgency: high", "urgency: low"))
    asyncio.run(reactions.react("alice", "abcdefg", "interested", channel="app"))
    text = p.read_text()
    assert "status: interested" in text and "urgency: low" in text


def test_user_edit_to_status_wins_and_reaction_is_re_decided(push_on, vaults, monkeypatch):
    from proactive import reactions

    p = _manual(vaults, text=MANUAL.replace("status: new", "status: surfaced"))
    _edit_after_first_read(monkeypatch, lambda t: t.replace("status: surfaced", "status: dismissed"))
    msg = asyncio.run(reactions.react("alice", "abcdefg", "interested", channel="app"))
    assert "status: dismissed" in p.read_text()
    assert msg == "Already handled."


def test_user_body_edit_is_kept_when_worker_changes_frontmatter(push_on, vaults, monkeypatch):
    from proactive import reactions

    p = _manual(vaults, text=MANUAL.replace("status: new", "status: surfaced"))
    _edit_after_first_read(monkeypatch, lambda t: t + "\nMy own note: call the broker.\n")
    asyncio.run(reactions.react("alice", "abcdefg", "later", channel="app"))
    text = p.read_text()
    assert "My own note: call the broker." in text and "status: snoozed" in text


# ── Interests file ───────────────────────────────────────────────────────────


def test_interests_weight_and_manual_merge():
    from proactive.interests import parse

    i = parse(
        "---\nmuted: [Handyvertrag]\n---\n"
        "| topic | surfaced | interested | dismissed | never | last_reaction |\n|---|---|---|---|---|---|\n"
        "| kfz-versicherung | 3 | 2 | 0 | 0 | 2026-10-20 |\n"
        "| KFZ Versicherung | 1 | 1 | 1 | 0 | 2026-10-21 |\n"
    )
    assert i.muted == {"handyvertrag"}
    r = i.rows["kfz-versicherung"]
    assert (r.surfaced, r.interested, r.dismissed, r.last_reaction) == (4, 3, 1, "2026-10-21")
    assert i.weight("kfz-versicherung") == pytest.approx(2 * 4 / 6)
    assert i.weight("unknown") == 1.0


def test_findings_page_links_bare_source_urls():
    """The writer lists sources as bare URLs; markdown2 would leave them as text."""
    from app_ui.pages.findings import _in_app_links

    body = (
        "- https://example.org/geg-2026 (2026-10-27)\n"
        "- https://example.org/norm.html.\n"
        "- [Text](https://keep.example/x) and <https://already.example>\n"
    )
    out = _in_app_links(body)
    assert "- <https://example.org/geg-2026> (2026-10-27)" in out
    assert "- <https://example.org/norm.html>." in out
    assert "[Text](https://keep.example/x) and <https://already.example>" in out


def test_topics_keep_their_spelling_for_display():
    from proactive.findings import Finding, parse, topic_display, topic_label_for

    assert topic_label_for("Kfz-Versicherung", "kfz-versicherung") == "Kfz-Versicherung"
    assert topic_label_for("Orthopädie", "orthopaedie") == "Orthopädie"
    assert topic_label_for("Strom", "gas") == ""  # not the label the key came from
    # older findings: only the key
    assert topic_display("kfz-versicherung", "", "de") == "Kfz-Versicherung"
    assert topic_display("car-insurance", "", "en") == "Car insurance"
    f = Finding(finding_id="abcdefg", kind="insight", title="t", topic="orthopaedie",
                topic_label="Orthopädie", lang="de")
    assert f.meta()["topic_label"] == "Orthopädie"
    text = "---\n" + "".join(f"{k}: {v!r}\n" for k, v in f.meta().items() if v is not None) + "---\nbody\n"
    assert parse(text).topic_display == "Orthopädie"


def test_links_to_a_deleted_research_say_so_instead_of_leading_nowhere(tmp_path, monkeypatch):
    from app_ui.pages import findings as page
    from config.settings import settings
    from werkbank.v2 import store

    monkeypatch.setattr(settings, "vault_root", tmp_path)
    (tmp_path / "alice" / "PaperlessBrain Research").mkdir(parents=True)
    (tmp_path / "alice" / "PaperlessBrain Research" / "26-10-29 Da.md").write_text("# Da\n")
    monkeypatch.setattr(store, "run_status", lambda run, user: "done" if run == "alive" else None)
    monkeypatch.setattr(page, "get_translator", lambda: (lambda s: s))  # no session here
    body = ("[Report](/werkbank?run=alive) [Old report](https://brain.lan/werkbank?run=gone)\n\n"
            "[[PaperlessBrain Research/26-10-29 Da|Full report]] "
            "[[PaperlessBrain Research/26-10-29 Weg|Full report]]")
    out = page._in_app_links(body, "alice")
    assert "[Report](/werkbank?run=alive)" in out and "Old report (deleted)" in out
    assert "[Full report](/api/research/pdf?path=PaperlessBrain%20Research%2F26-10-29%20Da.md)" in out
    assert out.count("Full report (deleted)") == 1


def test_timeline_split_join_and_notes(vaults):
    from proactive import findings

    original = "## Summary\n\nFirst seen.\n\n## Evidence\n\n> q\n> — [#1](x)\n"
    assert findings.split_timeline(original, "de") == ([], original)
    f, _o = asyncio.run(findings.upsert("alice", findings.Finding(
        finding_id="", kind="insight", title="t", topic="x", doc_ids=[1], lang="de",
        finding_key="x:1", body=original)))
    asyncio.run(findings.add_note("alice", f.finding_id, "OP im April.\n---\nnoch Reha"))
    asyncio.run(findings.add_note("alice", f.finding_id, "Zweite Notiz"))
    f = findings.get("alice", f.finding_id)
    entries, rest = findings.split_timeline(f.body, "de")
    assert len(entries) == 2 and entries[0].startswith("## Notiz (") and "Zweite Notiz" in entries[0]
    assert "***" in entries[1]  # a "---" line in a note would have ended it
    assert rest.strip() == original.strip()
    assert findings.notes_text(f.body, "de") == ["OP im April.\n***\nnoch Reha", "Zweite Notiz"]
    md = findings.timeline_markdown(f)
    assert md.index("Zweite Notiz") < md.index("## Ursprüngliche Erkenntnis") < md.index("### Summary")


def test_a_note_can_be_edited_and_deleted(vaults):
    from proactive import findings

    f, _o = asyncio.run(findings.upsert("alice", findings.Finding(
        finding_id="", kind="insight", title="t", topic="x", doc_ids=[1], lang="en",
        finding_key="x:1", body="Original.\n")))
    asyncio.run(findings.add_note("alice", f.finding_id, "first"))
    asyncio.run(findings.add_note("alice", f.finding_id, "second"))
    entries, _rest = findings.split_timeline(findings.get("alice", f.finding_id).body, "en")
    first = entries[1]
    assert findings.is_note_entry(first, "en")

    out = asyncio.run(findings.change_note("alice", f.finding_id, first, "first, corrected\n---\nmore"))
    assert out is not None
    assert findings.notes_text(out.body, "en") == ["first, corrected\n***\nmore", "second"]
    assert findings.split_timeline(out.body, "en")[0][1].split("\n", 1)[0] == first.split("\n", 1)[0]  # date kept
    # The old wording is gone: changing it again by the stale text does nothing.
    assert asyncio.run(findings.change_note("alice", f.finding_id, first, "x")) is None

    second = findings.split_timeline(out.body, "en")[0][0]
    out = asyncio.run(findings.change_note("alice", f.finding_id, second, None))
    assert findings.notes_text(out.body, "en") == ["first, corrected\n***\nmore"]
    assert findings.split_timeline(out.body, "en")[1].strip() == "Original."


def test_series_merge_keeps_the_timeline(vaults):
    from proactive import findings

    def mk(doc):
        body = findings.render_body("en", summary=f"Seen in #{doc}.",
                                    evidence=[{"doc_id": doc, "quote": f"quote {doc}"}])
        return findings.Finding(finding_id="", kind="insight", title="Price up", topic="strom", doc_ids=[doc],
                                correspondent=5, finding_key=findings.series_key("strom", 5, doc), body=body)

    f, _o = asyncio.run(findings.upsert_series("alice", mk(1)))
    asyncio.run(findings.add_note("alice", f.finding_id, "Called them."))
    merged, outcome = asyncio.run(findings.upsert_series("alice", mk(2)))
    assert outcome == "merged" and merged.doc_ids == [1, 2]
    entries, original = findings.split_timeline(merged.body, "en")
    assert len(entries) == 1 and "Called them." in entries[0]
    assert "quote 2" in original and "Called them." not in original


def test_research_again_from_researched():
    from proactive.states import reactions_for, transition

    assert transition("researched", "interested") == "interested"
    assert "interested" in reactions_for("researched", "insight")


def test_a_sync_clients_safe_backup_is_folded_back(vaults):
    """OneDrive renamed `_interests.md` to a safeBackup during an upload; the
    app started a new file from zero. The backup's counts come back on the
    next write, and the backup is gone after it."""
    from proactive import interests
    from proactive.paths import findings_root

    root = findings_root("alice")
    root.mkdir(parents=True, exist_ok=True)
    (root / "_interests-openmediavault-safeBackup-0001.md").write_text(
        "---\npbrain_id: old\nmuted: [riester]\n---\n"
        + interests.HEADER + "| einkommensteuer | 4 | 9 | 0 | 0 | 2026-11-06 |\n"
        + "| telekommunikation | 11 | 0 | 1 | 0 | 2026-10-28 |\n")
    (root / "_interests.md").write_text(
        "---\npbrain_id: new\nmuted: []\n---\n"
        + interests.HEADER + "| einkommensteuer | 0 | 4 | 0 | 0 | 2026-11-25 |\n")

    i = interests.load("alice")                    # reading already counts both
    assert i.rows["einkommensteuer"].interested == 13 and "riester" in i.muted

    asyncio.run(interests.record("alice", "einkommensteuer", "interested"))
    assert not list(root.glob("*safeBackup*"))
    i = interests.load("alice")
    assert i.rows["einkommensteuer"].interested == 14
    assert i.rows["einkommensteuer"].last_reaction >= "2026-11-25"
    assert i.rows["telekommunikation"].dismissed == 1 and "riester" in i.muted
    assert "pbrain_id: new" in (root / "_interests.md").read_text()


def test_a_backup_copy_of_the_same_record_does_not_double(vaults):
    from proactive import interests
    from proactive.paths import findings_root

    root = findings_root("alice")
    root.mkdir(parents=True, exist_ok=True)
    body = "---\npbrain_id: same\nmuted: []\n---\n" + interests.HEADER + "| steuer | 1 | 3 | 0 | 0 | 2026-11-01 |\n"
    (root / "_interests-host-safeBackup-0001.md").write_text(body)
    (root / "_interests.md").write_text(body.replace("| 1 | 3 |", "| 1 | 4 |"))
    assert interests.load("alice").rows["steuer"].interested == 4
