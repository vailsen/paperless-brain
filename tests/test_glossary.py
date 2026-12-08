"""The glossary (services/glossary.py): one file, exact lookup, suggestions
from the user's own documents, sharing off by default."""

import asyncio
from pathlib import Path

import pytest

from services import glossary as g


@pytest.fixture
def vaults(tmp_path, monkeypatch):
    from config.settings import settings

    root = tmp_path / "vaults"
    for u in ("alice", "bob"):
        (root / u).mkdir(parents=True)
    monkeypatch.setattr(settings, "vault_root", root)
    monkeypatch.setattr(settings, "app_path", tmp_path)
    g._cache.clear()
    return root


def _text(user="alice"):
    return g.file_path(user).read_text(encoding="utf-8")


def test_set_term_creates_the_file_and_changes_one_line_only(vaults):
    asyncio.run(g.set_term("alice", "DWP", "Druckwechselprüfung", [956]))
    asyncio.run(g.set_term("alice", "MLH", "Maximum-Likelihood"))
    assert "- **DWP**: Druckwechselprüfung (#956)" in _text()
    # The user's own words in the file stay.
    g.file_path("alice").write_text(_text() + "\nMy note about the terms.\n", encoding="utf-8")
    asyncio.run(g.set_term("alice", "dwp", "Druckwechselprüfung (Kopfteil)", None))
    text = _text()
    assert "- **dwp**: Druckwechselprüfung (Kopfteil) (#956)" in text  # sources kept
    assert "My note about the terms." in text and text.count("DWP") + text.count("dwp") == 1
    assert [t.term for t in g.read("alice")[0]] == ["dwp", "MLH"]


def test_remove_and_share(vaults):
    asyncio.run(g.set_term("alice", "DWP", "Druckwechselprüfung"))
    assert g.read("alice") == ([g.Term("DWP", "Druckwechselprüfung")], False)  # private by default
    asyncio.run(g.set_shared("alice", True))
    assert g.read("alice")[1] is True
    asyncio.run(g.remove_term("alice", "DWP"))
    assert g.read("alice")[0] == []


def test_parse_reads_only_term_lines():
    text = "# Glossary\n\nSome prose.\n- **LW**: Lastwechsel\n* **KR 094**: Kriterium (#1, #2)\n- not a term\n"
    assert g.parse(text) == [g.Term("LW", "Lastwechsel"), g.Term("KR 094", "Kriterium", [1, 2])]


def test_shared_terms_reach_others_and_own_terms_win(vaults):
    asyncio.run(g.set_term("bob", "DWP", "Dauerwechselprüfung", [7]))
    asyncio.run(g.set_term("bob", "LW", "Lastwechsel"))
    assert g.terms_for("alice") == []  # bob shares nothing yet
    asyncio.run(g.set_shared("bob", True))
    asyncio.run(g.set_term("alice", "DWP", "Druckwechselprüfung"))
    got = {t.term: (t.meaning, t.owner, t.sources) for t in g.terms_for("alice")}
    assert got == {"DWP": ("Druckwechselprüfung", "", []), "LW": ("Lastwechsel", "bob", [])}
    # Ingestion of a document without an owner gets the shared ones only.
    assert {t.term for t in g.terms_for(None)} == {"DWP", "LW"}


def test_annotate_explains_terms_found_in_a_tool_result(vaults):
    asyncio.run(g.set_term("alice", "DWP", "Druckwechselprüfung"))
    asyncio.run(g.set_term("alice", "Topfgewinde", "thread of the filter bowl"))
    out = g.annotate("Kennzeichnung: DRUCKFILT DWP. Riss am TOPFGEWINDE.", "alice")
    assert "- DWP = Druckwechselprüfung" in out and "- Topfgewinde = thread of the filter bowl" in out
    assert "not the document's words" in out
    # An abbreviation matches as written, never inside a word.
    assert g.annotate("die dwp-Werte, DWPX", "alice") == "die dwp-Werte, DWPX"


REPORT = (
    "Druckimpulsprüfung mit Sinus-Pulsform. Durchläufer: Maximum-Likelihood (MLH). "
    "Die Druckwechselprüfung (DWP) ergab 2x10^6 LW. Freigabe durch QWIKI. KW49. "
    "BERICHT Bericht ARGO HYTOS. Seite II."
)


def test_definitions_follow_schwartz_hearst():
    assert ("MLH", "Maximum-Likelihood") in g.definitions(REPORT)
    assert ("DWP", "Druckwechselprüfung") in g.definitions(REPORT)
    assert g.definitions("Die Methode MLH (Maximum-Likelihood) wurde genutzt.") == [("MLH", "Maximum-Likelihood")]
    assert g.definitions("Preis (EUR 12)") == []


def test_suggestions_define_first_then_recurring_unknowns():
    s = g.suggest({1: REPORT, 2: REPORT.replace("QWIKI", "")}, known={"dwp"}, rejected={"argo"})
    terms = [(x.term, x.meaning) for x in s]
    assert ("MLH", "Maximum-Likelihood") == terms[0]
    assert ("LW", "") in terms and ("HYTOS", "") in terms
    names = {t for t, _ in terms}
    assert "DWP" not in names  # already in the glossary
    assert "ARGO" not in names  # rejected
    assert "QWIKI" not in names  # in one document only
    assert "BERICHT" not in names  # a heading in capitals: the word exists in ordinary case
    assert not {"KW", "II"} & names


def test_scan_keeps_suggestions_until_added_or_rejected(vaults):
    import json

    from config.settings import settings

    d = settings.app_path / settings.extraction_sidecar_path
    d.mkdir(parents=True, exist_ok=True)
    for i in (1, 2, 3):
        (d / f"{i}.json").write_text(json.dumps({"paperless_id": i, "full_text": REPORT}), encoding="utf-8")
    assert g.scan("alice", {1, 2}) > 0
    terms = {s.term for s in g.pending("alice")}
    assert {"MLH", "DWP", "LW"} <= terms
    asyncio.run(g.set_term("alice", "MLH", "Maximum-Likelihood", [1]))
    g.reject("alice", "LW")
    left = {s.term for s in g.pending("alice")}
    assert "MLH" not in left and "LW" not in left and "DWP" in left
    # Unchanged sidecars: the next scan is skipped, the decisions stay.
    assert g.scan("alice", {1, 2}) == len(g.pending("alice"))


def test_the_glossary_file_is_never_indexed():
    from config.settings import settings

    assert g.is_glossary_path(Path(settings.brain_subfolder) / "Glossary.md")
    assert not g.is_glossary_path(Path(settings.brain_subfolder) / "Sub" / "Glossary.md")
    assert not g.is_glossary_path(Path("Notes") / "Glossary.md")


def test_chat_tool_results_get_the_glossary_but_benchmarks_do_not(vaults, monkeypatch):
    from services import chat_service as cs

    asyncio.run(g.set_term("alice", "DWP", "Druckwechselprüfung"))
    token = cs._current_owner.set("alice")
    try:
        assert "DWP = Druckwechselprüfung" in cs._with_glossary("get_document_details", "Prüfung DWP")
        assert cs._with_glossary("web_search", "Prüfung DWP") == "Prüfung DWP"
        monkeypatch.setattr(cs, "_benchmark_run", lambda: True)
        assert cs._with_glossary("get_document_details", "Prüfung DWP") == "Prüfung DWP"
    finally:
        cs._current_owner.reset(token)
