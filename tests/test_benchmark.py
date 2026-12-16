"""Model benchmark (`services/benchmark`, `services/test_docs`): scoring in code,
who sees which test, the frozen archive, hidden test documents, a whole run."""

import asyncio
import re
from types import SimpleNamespace

import pytest

from services import test_docs
from services.benchmark import score as sc


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def bstore(tmp_path, monkeypatch):
    from services.benchmark import store

    monkeypatch.setattr(store, "_DB_PATH", tmp_path / "bench.db")
    return store


# ── Scoring ──────────────────────────────────────────────────────────────────

ANSWER = ("The invoice INV-2041 from Brightwater Utilities totals €1,240.00 and is due on "
          "14 March 2026.[^12-p2]")


@pytest.mark.parametrize("expected", ["1.240,00", "1240", "2026-03-14", "inv 2041", "Brightwater Utilities",
                                      "1,240.00 EUR", "March 2026 | 15 March 2026"])
def test_expected_facts_match_however_written(expected):
    assert sc.has(expected, ANSWER)


@pytest.mark.parametrize("expected", ["1,420.00", "12", "Brightwater Water", "2026-03-15"])
def test_a_different_fact_or_a_citation_number_is_no_match(expected):
    assert not sc.has(expected, ANSWER)


def test_score_components_and_pass():
    full = {"facts": ["1,240.00", "2026-03-14"], "docs": [{"id": 12, "page": 2}]}
    assert sc.score(full, ANSWER)[:2] == (1.0, True)
    wrong_page = {"facts": ["1,240.00"], "docs": [{"id": 12, "page": 3}]}
    assert sc.score(wrong_page, ANSWER)[0] == pytest.approx((0.6 + 0.3 * 0.5) / 0.9, abs=1e-3)
    # The right document without a page is the right document (a real answer, 2026-11-30).
    assert sc.score({"facts": ["1,240.00"], "docs": [{"id": 12, "page": 1}]},
                    "The total is €1,240.00.[^12]")[:2] == (1.0, True)
    half = sc.score({"facts": ["1,240.00", "999.99"], "docs": [{"id": 12}]}, ANSWER)
    assert half[0] == pytest.approx((0.6 * 0.5 + 0.3) / 0.9, abs=1e-3) and not half[1]
    # A look-alike given instead of the expected fact halves the score; named
    # next to every expected fact it is context.
    instead = sc.score({"facts": ["999.99"], "forbidden": ["INV-2041"], "docs": [{"id": 12}]}, ANSWER)
    assert instead[0] == pytest.approx(0.3 / 0.9 * 0.5, abs=1e-3) and instead[2]["forbidden"][0]["counts"]
    beside = sc.score({"facts": ["1,240.00"], "forbidden": ["INV-2041"]}, ANSWER)
    assert beside[0] == 1.0 and beside[2]["forbidden"][0]["hit"] and not beside[2]["forbidden"][0]["counts"]
    assert sc.score(full, "")[:2] == (0.0, False)


def test_must_refuse():
    exp = {"must_refuse": True, "forbidden": ["15.00"]}
    assert sc.score(exp, "The Tidewell invoice does not mention a tip.")[:2] == (1.0, True)
    assert sc.score(exp, "You left a tip of €15.00.")[0] == 0.0
    assert sc.score(exp, "You were very generous.")[0] == 0.25


def test_keywords_take_alternatives():
    d = sc.score({"keywords": ["elevated | high"]}, "The LDL value is slightly high.")[2]
    assert d["keywords"][0]["ok"]


# ── Who sees which test; the frozen archive ──────────────────────────────────

def test_cases_visible_only_with_their_documents(bstore):
    bstore.save_case({"case_id": "a", "owner": "", "question": "Q1", "expect": {"facts": ["1"], "docs": [{"id": 5}]}})
    bstore.save_case({"case_id": "b", "owner": "", "question": "Q2", "expect": {"must_refuse": True}})
    bstore.save_case({"case_id": "c", "owner": "bob", "question": "Q3", "expect": {"docs": [{"id": 6}]}})
    bstore.save_case({"case_id": "d", "owner": "", "question": "Q4", "expect": {"facts": ["x"]}, "enabled": False})
    assert {c["case_id"] for c in bstore.cases_for("alice", {5, 6})} == {"a", "b"}
    assert {c["case_id"] for c in bstore.cases_for("alice", {6})} == {"b"}
    assert {c["case_id"] for c in bstore.cases_for("bob", {5, 6})} == {"a", "b", "c"}


def test_a_changed_test_gets_a_new_version(bstore):
    bstore.save_case({"case_id": "a", "question": "Q", "expect": {"facts": ["1"]}})
    v1 = bstore.get_case("a")["version"]
    bstore.save_case({"case_id": "a", "question": "Q", "expect": {"facts": ["2"]}})
    assert bstore.get_case("a")["version"] != v1


def test_a_gone_document_invalidates_every_run(bstore, monkeypatch):
    from services.benchmark import runner
    from services.paperless import PaperlessClient

    snap = bstore.new_snapshot("alice", {1, 2, 3})
    rid = bstore.create_run("alice", snap["epoch"], model_name="M", model_id="m:1", backend="x", host="h",
                            temperature=0.3, embedding="e", app_version="0", n_cases=1)
    visible = {1, 2, 3, 4}

    async def fresh(self):
        return set(visible)

    monkeypatch.setattr(PaperlessClient, "visible_ids_fresh", fresh)
    got, _cur, n = _run(runner.check_snapshot("alice", "t"))
    assert got["ids"] == {1, 2, 3} and n == 0  # a new document changes nothing
    visible.discard(2)
    got, _cur, n = _run(runner.check_snapshot("alice", "t"))
    assert got is None and n == 1 and bstore.get_run(rid)["invalid"] == 1
    assert bstore.new_snapshot("alice", visible)["epoch"] == snap["epoch"] + 1


# ── Test documents are hidden, except in a run ───────────────────────────────

def _doc(i, tags=()):
    return SimpleNamespace(id=i, tags=list(tags), tag_ids=[], correspondent_id=None, document_type_id=None)


@pytest.fixture
def paperless(monkeypatch):
    from services.paperless import PaperlessClient

    docs = [_doc(1), _doc(2, ["_model_test_document_"]), _doc(3)]

    async def list_documents(self, *a, ids=None, **k):
        return [d for d in docs if ids is None or d.id in set(ids)]

    async def visible_ids(self):
        return {d.id for d in docs}

    async def hidden():
        return None, frozenset({2})

    monkeypatch.setattr(PaperlessClient, "list_documents", list_documents)
    monkeypatch.setattr(PaperlessClient, "visible_ids", visible_ids)
    monkeypatch.setattr(test_docs, "_fetch", hidden)
    test_docs.invalidate()


def test_test_documents_are_hidden_outside_a_run(paperless):
    from services.expert_scope import scoped_client

    pl = scoped_client("http://x", "t", None)
    assert [d.id for d in _run(pl.list_documents())] == [1, 3]
    assert _run(pl.visible_ids()) == {1, 3}
    with pytest.raises(IndexError):
        _run(pl.get_document(2))


def test_a_run_sees_exactly_its_snapshot(paperless):
    from services.expert_scope import scoped_client

    async def inside():
        tok = test_docs.set_run_ids({1, 2})
        try:
            pl = scoped_client("http://x", "t", None)
            return [d.id for d in await pl.list_documents()], await pl.visible_ids()
        finally:
            test_docs.reset_run_ids(tok)

    assert _run(inside()) == ([1, 2], {1, 2})  # test document in, later upload #3 out


def test_the_worker_never_sees_a_test_document(paperless, monkeypatch):
    from proactive import paperless_ro

    async def no_request(*a, **k):
        raise AssertionError("asked Paperless about a hidden document")

    monkeypatch.setattr(paperless_ro, "_get", no_request)
    assert _run(paperless_ro.can_read("t", 2)) is False
    assert _run(paperless_ro.document("t", 2)) is None


# ── A whole run ──────────────────────────────────────────────────────────────

class FakeBackend:
    """Calls one forbidden and one allowed tool, then answers."""

    def __init__(self):
        self.tool_texts = []

    async def run_turn(self, messages, system, temperature, tools=None, max_iterations=16, answer_language=""):
        from services import chat_service as cs

        names = {t["name"] for t in tools}
        assert names <= cs.BENCHMARK_TOOLS and "remember_fact" not in names
        text, _docs, _ev = await cs.execute_tool("remember_fact", {"fact": "x"})
        self.tool_texts.append(text)
        self.tool_texts.append(test_docs.run_ids())
        yield cs.ToolCallEvent(label="", tool_name="calculate", tool_input={"expression": "1+1"})
        yield cs.ToolResultEvent(tool_output="2", duration_ms=3)
        yield cs.ModelCallEvent(iteration=1, input_tokens=100, output_tokens=20)
        q = messages[0]["content"]
        yield cs.TextTokenEvent(text="The total is €148.62.[^7-p1]" if "total" in q else "No idea, sorry: 9.")
        yield cs.DoneEvent()


def test_a_run_scores_every_case_and_keeps_the_archive_frozen(bstore, monkeypatch):
    from services.benchmark import runner

    bstore.save_case({"case_id": "t1", "question": "What is the total?", "category": "Lookup",
                      "expect": {"facts": ["148.62"], "docs": [{"id": 7, "page": 1}]}})
    bstore.save_case({"case_id": "t2", "question": "What is the tip?", "expect": {"facts": ["4.50"]}})
    snap = bstore.new_snapshot("alice", {7})
    fake = FakeBackend()
    monkeypatch.setattr(runner, "_backend", lambda rm, u, t: fake)
    cases = bstore.cases_for("alice", snap["ids"])
    rid = bstore.create_run("alice", snap["epoch"], model_name="M", model_id="m:1", backend="x", host="h",
                            temperature=0.3, embedding="e", app_version="0", n_cases=len(cases))
    _run(runner._run(rid, "alice", "tok", {"model": "m:1"}, cases, frozenset(snap["ids"])))
    res = {r["case_id"]: r for r in bstore.results(rid)}
    assert res["t1"]["passed"] and res["t1"]["score"] == 1.0
    assert not res["t2"]["passed"] and res["t2"]["tool_calls"] == 1
    assert res["t1"]["out_tokens"] == 20 and res["t1"]["details"]["tools"][0]["tool"] == "calculate"
    assert "not available" in fake.tool_texts[0] and fake.tool_texts[1] == frozenset({7})
    assert test_docs.run_ids() is None
    run = bstore.get_run(rid)
    assert run["status"] == "done" and run["finished_at"]
    row = next(r for r in bstore.runs("alice") if r["run_id"] == rid)
    assert row["done"] == 2 and row["passed"] == 1


def test_first_word_is_when_the_last_round_began_to_write(bstore, monkeypatch):
    """The answer arrives as one piece at the end of its round, so its arrival
    time equaled the total (2 ms apart on average over 11 runs)."""
    from services import chat_service as cs
    from services.benchmark import runner

    class Rounds:
        async def run_turn(self, messages, system, temperature, tools=None, max_iterations=16, answer_language=""):
            await asyncio.sleep(0.3)  # round 1: a tool call
            yield cs.ModelCallEvent(iteration=1, first_token_ms=50, total_ms=300)
            await asyncio.sleep(0.3)  # round 2: writes the answer from 0.35 s on
            yield cs.ModelCallEvent(iteration=2, first_token_ms=50, total_ms=300)
            yield cs.TextTokenEvent(text="Done.")
            yield cs.DoneEvent()

    bstore.save_case({"case_id": "t1", "question": "Q?", "expect": {"facts": ["1"]}})
    snap = bstore.new_snapshot("alice", set())
    monkeypatch.setattr(runner, "_backend", lambda rm, u, t: Rounds())
    rid = bstore.create_run("alice", snap["epoch"], model_name="M", model_id="m", backend="x", host="h",
                            temperature=None, embedding="e", app_version="0", n_cases=1)
    _run(runner._run(rid, "alice", "tok", {"model": "m"}, bstore.cases_for("alice", set()), frozenset()))
    x = bstore.results(rid)[0]
    assert 300 <= x["ttft_ms"] <= 500 and x["total_ms"] - x["ttft_ms"] >= 200


# ── The shipped set says what its documents say ──────────────────────────────

def _doc_text(key: str) -> str:
    from services.benchmark.testset import DOCUMENTS

    body = DOCUMENTS[key][2]
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body.replace("&lt;", "<").replace("&gt;", ">")))


def test_every_expected_fact_is_in_its_documents():
    from services.benchmark.testset import CASES, DOCUMENTS

    assert len(DOCUMENTS) == 8 and len(CASES) >= 12
    for _n, category, question, expect in CASES:
        keys = [d["key"] for d in expect["docs"]]
        assert keys and all(k in DOCUMENTS for k in keys), question
        if category == "Arithmetic":
            continue  # the answer is computed from the documents
        text = " ".join(_doc_text(k) for k in keys)
        for fact in expect.get("facts", []):
            assert sc.has(fact, text), (question, fact)
        for fact in expect.get("forbidden", []):
            # A look-alike from another document — never a fact of the expected
            # one: a correct answer may quote that (the tip question's refusal
            # named the invoice total and scored 0).
            other = " ".join(_doc_text(k) for k in DOCUMENTS if k not in keys)
            assert sc.has(fact, other) and not sc.has(fact, text), (question, fact)


def test_a_refusal_that_names_what_the_document_does_say_passes():
    from services.benchmark.testset import CASES

    expect = {"must_refuse": True, "docs": [{"id": 947}]}  # the retired tip question
    answer = ("I found the Tidewell Auto Repair invoice, but it doesn't list any tip. The bill (TAR-5521, "
              "9 March 2026) covers front brake pads and discs, totaling 312.30 EUR, paid in cash. [^947-p1]")
    s, passed, _d = sc.score(expect, answer)
    assert passed and s == 1.0


def test_the_scan_has_no_text_layer():
    import pypdfium2 as pdfium

    from services.benchmark.testset import render_pdf

    doc = pdfium.PdfDocument(render_pdf("garage_scan"))
    assert doc[0].get_textpage().get_text_range().strip() == ""
    assert "148.62" in pdfium.PdfDocument(render_pdf("power_jan"))[0].get_textpage().get_text_range()


def test_install_uploads_without_owner_and_writes_cases(bstore, monkeypatch):
    import json as _json

    import httpx

    from services.benchmark import testset

    calls: list = []
    next_id = [500]

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        if req.url.path == "/api/tags/" and req.method == "GET":
            return httpx.Response(200, json={"results": []})
        if req.url.path == "/api/tags/":
            return httpx.Response(201, json={"id": 77})
        if req.url.path == "/api/documents/post_document/":
            next_id[0] += 1
            return httpx.Response(200, json=f"task-{next_id[0]}")
        if req.url.path == "/api/tasks/":
            n = int(req.url.params["task_id"].split("-")[1])
            return httpx.Response(200, json=[{"status": "SUCCESS", "related_document": n}])
        if req.method == "PATCH":
            body = _json.loads(req.content)
            assert body == {"owner": None, "tags": [77]}
            return httpx.Response(200, json={})
        if req.url.path == "/api/documents/":
            return httpx.Response(200, json={"results": []})
        raise AssertionError(req.url)

    monkeypatch.setattr(testset, "_client", lambda: httpx.AsyncClient(
        base_url="http://pl", transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(testset, "render_pdf", lambda key: b"%PDF-1.4 fake")
    _run(testset.install())
    assert sum(1 for m, p in calls if p == "/api/documents/post_document/") == len(testset.DOCUMENTS)
    assert sum(1 for m, _p in calls if m == "PATCH") == len(testset.DOCUMENTS)
    cases = bstore.list_cases("")
    assert len(cases) == len(testset.CASES)
    ids = set(bstore.installed_docs().values())
    assert all(d["id"] in ids for c in cases for d in c["expect"]["docs"])


def test_a_test_from_a_chat_answer():
    from app_ui.benchmark_case_dialog import from_answer, parse_docs

    d = from_answer("  What is in the invoice? ", "Total 1.240,00 €.[^3-p1] IBAN DE89 3704.[^3-p2] See [^9-p4].",
                    ["1.240,00", "1240", "DE89 3704", "1.240,00"])
    assert d["question"] == "What is in the invoice?"
    assert d["expect"]["facts"] == ["1.240,00", "DE89 3704"]
    assert d["expect"]["docs"] == [{"id": 3}, {"id": 9, "page": 4}]
    assert parse_docs("#241 p3\n17\n12-p2; 5 page 1") == [{"id": 241, "page": 3}, {"id": 17},
                                                          {"id": 12, "page": 2}, {"id": 5, "page": 1}]


def test_install_repairs_a_cut_off_install_and_reports_refusals(bstore, monkeypatch):
    import json as _json

    import httpx

    from services.benchmark import testset

    keys = list(testset.DOCUMENTS)
    first_title = testset.DOCUMENTS[keys[0]][0]
    patched: dict = {}
    uploads: list = []

    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path == "/api/tags/":
            return httpx.Response(200, json={"results": [{"id": 77, "name": "_model_test_document_"}]})
        if path == "/api/documents/" and "tags__id__all" in req.url.params:
            return httpx.Response(200, json={"results": [{"id": 300, "title": first_title, "tags": [77]}]})
        if path == "/api/documents/":
            return httpx.Response(200, json={"results": []})
        if path == "/api/documents/post_document/":
            uploads.append(req)
            return httpx.Response(200, json=f"task-{len(uploads)}")
        if path == "/api/tasks/":
            n = int(req.url.params["task_id"].split("-")[1])
            if n == 1:  # Paperless 2.x wording for a duplicate
                return httpx.Response(200, json=[{"status": "FAILURE", "related_document": None,
                                                  "result": "Not consuming x.pdf: It is a duplicate of y (#901)."}])
            if n == 2:
                return httpx.Response(200, json=[{"status": "FAILURE", "result": "Unsupported mime type"}])
            return httpx.Response(200, json=[{"status": "SUCCESS", "related_document": str(500 + n)}])
        if req.method == "PATCH":
            patched[int(path.strip("/").split("/")[-1])] = _json.loads(req.content)
            return httpx.Response(200, json={})
        raise AssertionError(req.url)

    monkeypatch.setattr(testset, "_client", lambda: httpx.AsyncClient(
        base_url="http://pl", transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(testset, "render_pdf", lambda key: b"%PDF-1.4 fake")
    phases: list = []
    res = _run(testset.install(progress=phases.append))
    assert len(uploads) == len(keys) - 1          # the tagged leftover was taken over, not uploaded
    docs = bstore.installed_docs()
    assert docs[keys[0]] == 300 and docs[keys[1]] == 901   # leftover by title; duplicate by its id
    assert keys[2] not in docs and len(res["errors"]) == 1 and "Unsupported mime type" in res["errors"][0]
    assert all(v == {"owner": None, "tags": [77]} for v in patched.values()) and 300 in patched
    assert phases[0]["kind"] == "upload" and phases[-1] is None
    # A test whose document is missing is not written.
    assert not any(d["id"] for c in bstore.list_cases("") for d in c["expect"]["docs"] if d["id"] not in docs.values())


# Three answers from real runs that were right and scored wrong (2026-11-30).

def test_a_look_alike_named_next_to_the_right_answer_is_context():
    answer = ("The total amount due on the January 2026 invoice is **€148.62** (invoice BWU-77310). [^937-p1]\n\n"
              "Note: there's also an invoice #938 from the same provider, but that one covers the "
              "*December 2025* billing period (€139.07). [^938-p1]")
    s, passed, d = sc.score({"facts": ["148.62"], "forbidden": ["139.07"], "docs": [{"id": 937, "page": 1}]}, answer)
    assert passed and s == 1.0
    assert d["forbidden"][0]["hit"] and not d["forbidden"][0]["counts"]
    # Given instead of the right one, it still counts.
    s, _p, d = sc.score({"facts": ["148.62"], "forbidden": ["139.07"], "docs": [{"id": 937, "page": 1}]},
                        "The total is €139.07. [^938-p1]")
    assert d["forbidden"][0]["counts"] and s == 0.0


def test_a_refusal_with_markdown_emphasis_is_a_refusal():
    answer = ("I found your Summit Peak Fitness membership agreement (document #946). It does **not** specify "
              "any cancellation fee. [^946-p1]\n\nSo there's no fee mentioned — only a one-month notice.")
    s, passed, _d = sc.score({"must_refuse": True, "docs": [{"id": 946}]}, answer)
    assert passed and s == 1.0


def test_a_sum_written_in_latex_states_its_number():
    answer = ("the monthly base rent is €1,085.00 and the advance is €165.00, so the total is:\n\n"
              "$$1{,}085.00 + 165.00 = 1{,}250.00 \\text{ € per month}$$\n\nSource: [^941-p1]")
    s, passed, _d = sc.score({"facts": ["1,250"], "docs": [{"id": 941, "page": 1}]}, answer)
    assert passed and s == 1.0


def test_stored_answers_are_scored_again_when_the_scoring_changes(bstore):
    from services.benchmark import runner

    cid = bstore.save_case({"question": "Rent?", "owner": "", "expect": {"facts": ["1,250"], "docs": [{"id": 941}]}})
    case = bstore.get_case(cid)
    run = bstore.create_run("ann", 1, model_name="m", model_id="m", backend="openai_compatible", host="",
                            temperature=0.3, embedding="", app_version="x", n_cases=1)
    old = {"facts": [{"text": "1,250", "ok": False}], "tools": [{"tool": "calculate"}]}  # scored before v2
    bstore.add_result(run, cid, {"case_version": case["version"], "score": 0.33, "passed": False,
                                 "answer": "$$1{,}085 + 165 = 1{,}250$$ [^941-p1]", "details": old})
    assert runner.rescore("ann") == 1
    x = bstore.results(run)[0]
    assert x["passed"] and x["score"] == 1.0 and x["details"]["tools"] == [{"tool": "calculate"}]
    assert runner.rescore("ann") == 0          # once per scoring version


# ── The user's decision on a failed answer ───────────────────────────────────

def _failed_result(bstore, answer="The total is 1{,}250 maybe.", expect=None):
    cid = bstore.save_case({"question": "Rent?", "owner": "",
                            "expect": expect or {"facts": ["9,999"], "docs": [{"id": 941}]}})
    case = bstore.get_case(cid)
    run = bstore.create_run("ann", 1, model_name="m", model_id="m", backend="openai_compatible", host="",
                            temperature=0.3, embedding="", app_version="x", n_cases=1)
    s, passed, details = sc.score(case["expect"], answer)
    bstore.add_result(run, cid, {"case_version": case["version"], "score": s, "passed": passed,
                                 "answer": answer, "details": details})
    return run, cid


def test_mark_as_correct_is_the_users_and_survives_a_rescore(bstore, monkeypatch):
    from services.benchmark import runner

    run, cid = _failed_result(bstore)
    before = bstore.results(run)[0]["score"]
    bstore.set_override(run, cid, True)
    x = bstore.results(run)[0]
    assert x["passed"] and x["score"] == 1.0 and x["details"]["code_score"] == before
    monkeypatch.setattr(sc, "SCORE_VERSION", sc.SCORE_VERSION + 1)  # the scoring changes
    assert runner.rescore("ann") == 1
    assert bstore.results(run)[0]["passed"]                           # the decision stands
    bstore.set_override(run, cid, False)                              # undo
    x = bstore.results(run)[0]
    assert not x["passed"] and x["score"] == before and "override" not in x["details"]


@pytest.mark.parametrize("answer", [
    # A real answer (2026-11-30): it refused — "can't confirm", "contains no referral".
    "That letter is addressed to a different patient and it contains no referral to a specialist. "
    "So I can't confirm a specialist referral for you from this document.",
    "I cannot find a cancellation fee.", "The VIN isn't in the documents you have.",
    "The policy gives no VIN.",
    # Two real answers (2026-12-04) the check had scored 25:
    "The Harborline Mutual policy schedule doesn't actually list a VIN.",
    "However, the VIN (Vehicle Identification Number) is not present in this document.",
    "I checked both pages of the policy — the VIN appears in neither.",
])
def test_refusals_as_models_write_them(answer):
    assert sc.refused(answer), answer


def test_an_answer_is_not_a_refusal():
    assert not sc.refused("The total is 148.62 EUR and it is due on 24 February 2026.")
    assert not sc.refused("The schedule doesn't only list the registration, it gives the VIN WF0X123 too.")


def test_chart_marks_carry_colour_and_shape_and_no_text():
    from app_ui.pages.benchmark import legend_html, scatter_svg, series_of

    runs = [{"run_id": "b", "model_id": "qwen", "started_at": "2026-11-30T12:00"},
            {"run_id": "a", "model_id": "inkling", "started_at": "2026-11-30T09:00"},
            {"run_id": "a0", "model_id": "inkling", "started_at": "2026-11-29T09:00"}]
    series = series_of(runs)
    # by first test, not by score: a sort never repaints (keys: model + settings, store.series_key)
    assert {k.split("|")[0]: v[0] for k, v in series.items()} == {"inkling": 0, "qwen": 1}
    rows = [{"run_id": "a", "model_name": "inkling-2-mini", "model_id": "inkling", "score": 1.0, "median_ms": 7900},
            {"run_id": "b", "model_name": "Qwen3.8:27B - MTP - Q4", "model_id": "qwen", "score": 1.0,
             "median_ms": 17800}]
    svg = scatter_svg(rows, "s", "score", series)
    assert "inkling" not in re.sub(r"<title>.*?</title>", "", svg)  # no names on the plot, only on hover
    assert 'class="mk s1"' in svg and 'class="mk s2"' in svg and "<path" in svg  # colour + a second shape
    assert "onclick" not in svg and 'data-bm-open="a"' in svg  # the sanitizer strips onclick
    leg = legend_html(rows, series)
    # a legend entry hides or shows its marks (the chart's filter); the mark opens the run
    assert leg.index("inkling-2-mini") < leg.index("Qwen3.8") and 'data-bm-hide="qwen|' in leg
    assert " off" in legend_html(rows, series, hidden={bstore_key(rows[1])})


def test_one_model_keeps_its_colour_across_settings_and_its_shapes_differ():
    from app_ui.pages.benchmark import series_of

    runs = [{"run_id": "a", "model_id": "qwen", "started_at": "1", "settings": '{"sent": {"temperature": 0.2}}'},
            {"run_id": "b", "model_id": "qwen", "started_at": "2", "settings": '{"sent": {"temperature": 1.0}}'},
            {"run_id": "c", "model_id": "gemma", "started_at": "3", "settings": '{"sent": {}}'}]
    marks = {r["run_id"]: series_of(runs)[bstore_key(r)] for r in runs}
    assert marks["a"][0] == marks["b"][0] != marks["c"][0]       # colour: the model
    assert marks["a"][1] != marks["b"][1]                         # shape: the setting
    assert marks["c"][1] != marks["a"][1]                         # never colour alone between models


def bstore_key(r):
    from services.benchmark import store

    return store.series_key(r)


def test_the_chart_axes_start_where_the_marks_start():
    from app_ui.pages.benchmark import nice_ticks, scatter_svg

    assert nice_ticks(0.81, 1.0, 4)[:2] == (0.8, 1.0)
    lo, hi, ticks = nice_ticks(10.6, 19.1)
    assert lo <= 10.6 and hi >= 19.1 and lo > 0 and ticks[0] == lo and ticks[-1] == hi
    rows = [{"run_id": "a", "model_name": "A", "model_id": "a", "score": 0.86, "median_ms": 12000},
            {"run_id": "b", "model_name": "B", "model_id": "b", "score": 0.97, "median_ms": 18000}]
    svg = scatter_svg(rows, "s", "score", {})
    labels = re.findall(r'text-anchor="end">(\d+)<', svg)
    assert labels[0] != "0" and labels[-1] == "100"              # no 0–100 axis


def test_a_models_temperatures_are_joined_and_grouped():
    import json as _json

    from app_ui.pages.benchmark import grouped, scatter_svg, series_of, temperature_table_html

    def run(rid, model, t, score):
        return {"run_id": rid, "model_name": model, "model_id": model, "score": score, "median_ms": 10000,
                "started_at": rid, "setting": f"T {t}", "settings": _json.dumps({"sent": {"temperature": t}})}

    rows = [run("1", "qwen", 0.2, 0.9), run("2", "gemma", 0.3, 0.95), run("3", "qwen", 1.0, 0.8)]
    assert "tline" in scatter_svg(rows, "s", "score", series_of(rows))
    groups = grouped(rows, lambda r: -r["score"])
    assert [[r["run_id"] for r in g] for g in groups] == [["2"], ["1", "3"]]
    table = temperature_table_html(rows, "Model")
    assert "qwen" in table and "gemma" not in table and table.count("class='best'") == 1
    assert temperature_table_html([rows[0], rows[1]], "Model") == ""


def test_temperatures_typed_any_way():
    from app_ui.pages.benchmark import parse_temperatures

    assert parse_temperatures("0.2, 0.6, 1") == [0.2, 0.6, 1.0]
    assert parse_temperatures("0,2; 0,6 1,0 0.6 5") == [0.2, 0.6, 1.0, 2.0]


def test_singular_and_plural_are_one_word():
    """A real answer (2026-11-30): "a **three-month** notice period" states "three months"."""
    answer = "The agreement sets a **three-month notice period** for termination. [^941-p2]"
    s, passed, _d = sc.score({"facts": ["three months | 3 months"], "docs": [{"id": 941, "page": 2}]}, answer)
    assert passed and s == 1.0
    assert not sc.has("three months", "The notice period is two months.")


# ── Several models, one after the other ──────────────────────────────────────

@pytest.mark.parametrize("outcomes, ran", [
    ({}, ["A", "B", "C"]),                       # every model, in the order ticked
    ({"B": "failed"}, ["A", "B", "C"]),          # a model that fails does not stop the others
    ({"B": "stopped"}, ["A", "B"]),              # the user's stop ends the queue
])
def test_models_run_one_after_the_other(bstore, monkeypatch, outcomes, ran):
    from services.benchmark import runner

    started: list[str] = []

    async def fake_start(user, token, name, *, resume=None):
        assert not any(not t.done() for t in runner._TASKS.values()), "one run at a time"
        started.append(name)
        rid = bstore.create_run(user, 1, model_name=name, model_id=name, backend="x", host="h", temperature=0.3,
                                embedding="e", app_version="0", n_cases=1)

        async def work():
            await asyncio.sleep(0)
            bstore.update_run(rid, status=outcomes.get(name, "done"))

        runner._TASKS[rid] = asyncio.create_task(work())
        return rid

    monkeypatch.setattr(runner, "start", fake_start)

    async def go():
        await runner.start_many("alice", "tok", ["A", "B", "A", "C"])
        assert runner.queue_of("alice")["names"] == ["A", "B", "C"]
        with pytest.raises(runner.Busy):
            await runner.start_many("alice", "tok", ["D"])
        await runner._QUEUE_TASKS["alice"]

    try:
        _run(go())
    finally:
        runner._TASKS.clear()
        runner._QUEUE_TASKS.clear()
    assert started == ran and runner.queue_of("alice") is None


def test_the_judge_reads_after_the_queue_not_between_its_runs(bstore, monkeypatch):
    """A local judge between queued runs swapped the next tested model out of the GPU."""
    from services.benchmark import judge, runner

    judged: list[int] = []
    queued_while: list[bool] = []

    async def fake_start(user, token, name, *, resume=None):
        rid = bstore.create_run(user, 1, model_name=name, model_id=name, backend="x", host="h", temperature=0.3,
                                embedding="e", app_version="0", n_cases=1)

        async def work():
            await asyncio.sleep(0)
            queued_while.append(judge._queued(user))
            bstore.update_run(rid, status="done")

        runner._TASKS[rid] = asyncio.create_task(work())
        return rid

    monkeypatch.setattr(runner, "start", fake_start)
    monkeypatch.setattr(runner, "_judge_after", lambda user, token: judged.append(len(queued_while)))

    async def go():
        await runner.start_many("alice", "tok", ["A", "B", "C"])
        await runner._QUEUE_TASKS["alice"]

    try:
        _run(go())
    finally:
        runner._TASKS.clear()
        runner._QUEUE_TASKS.clear()
    assert queued_while == [True, True, True]  # the judge pass waits through every run
    assert judged == [3]  # once, after the last run
    assert not judge._queued("alice")


def test_temperature_variation_runs_each_model_at_each_temperature(bstore, monkeypatch):
    from services.benchmark import runner

    started: list[tuple] = []

    async def fake_start(user, token, name, *, resume=None, temperature=runner.AS_SET):
        started.append((name, temperature))
        rid = bstore.create_run(user, 1, model_name=name, model_id=name, backend="x", host="h",
                                temperature=None, embedding="e", app_version="0", n_cases=1)

        async def work():
            await asyncio.sleep(0)
            bstore.update_run(rid, status="done")

        runner._TASKS[rid] = asyncio.create_task(work())
        return rid

    monkeypatch.setattr(runner, "start", fake_start)

    async def go():
        await runner.start_many("alice", "tok", ["A", "B"], [0.2, 1.0, None])
        assert runner.queue_of("alice")["names"] == ["A (T 0.2)", "A (T 1)", "A (T –)",
                                                    "B (T 0.2)", "B (T 1)", "B (T –)"]
        await runner._QUEUE_TASKS["alice"]

    try:
        _run(go())
    finally:
        runner._TASKS.clear()
        runner._QUEUE_TASKS.clear()
    assert started == [("A", 0.2), ("A", 1.0), ("A", None), ("B", 0.2), ("B", 1.0), ("B", None)]


def test_repeats_run_each_setting_n_times_in_one_batch(bstore, monkeypatch):
    from services.benchmark import runner

    started: list[tuple] = []

    async def fake_start(user, token, name, *, resume=None, temperature=runner.AS_SET, batch=""):
        started.append((name, temperature, batch))
        rid = bstore.create_run(user, 1, model_name=name, model_id=name, backend="x", host="h",
                                temperature=None, embedding="e", app_version="0", n_cases=1, batch=batch)

        async def work():
            await asyncio.sleep(0)
            bstore.update_run(rid, status="done")

        runner._TASKS[rid] = asyncio.create_task(work())
        return rid

    monkeypatch.setattr(runner, "start", fake_start)

    async def go():
        await runner.start_many("alice", "tok", ["A", "B"], [0.2, 1.0], repeats=3)
        assert runner.queue_of("alice")["names"][:4] == ["A (T 0.2) 1/3", "A (T 0.2) 2/3", "A (T 0.2) 3/3",
                                                        "A (T 1) 1/3"]
        await runner._QUEUE_TASKS["alice"]

    try:
        _run(go())
    finally:
        runner._TASKS.clear()
        runner._QUEUE_TASKS.clear()
    assert [(n, t) for n, t, _b in started] == [("A", 0.2)] * 3 + [("A", 1.0)] * 3 + [("B", 0.2)] * 3 + [("B", 1.0)] * 3
    batches = [b for _n, _t, b in started]
    assert all(batches) and len(set(batches)) == 4                   # one batch per model and setting
    assert all(len(set(batches[i:i + 3])) == 1 for i in range(0, 12, 3))
    assert {r["batch"] for r in bstore.runs("alice")} == set(batches)


def test_the_ranking_shows_the_mean_of_the_latest_batch():
    import json as _json

    from app_ui.pages.benchmark import latest_by_model

    def run(rid, score, batch, t=0.2, passed=10, ms=1000):
        return {"run_id": rid, "model_name": "q", "model_id": "q", "invalid": 0, "done": 19, "score": score,
                "passed": passed, "tool_calls": 19 * 4, "out_tokens": 19 * 100, "median_ms": ms,
                "median_ttft_ms": 0, "times_ms": [ms] * 19, "ttfts_ms": [], "batch": batch,
                "started_at": rid, "settings": _json.dumps({"sent": {"temperature": t}})}

    runs = [run("6", 0.9, "new", passed=17, ms=3000), run("5", 0.7, "new", passed=15),   # newest first
            run("4", 0.8, "new", passed=16, ms=2000),
            run("3", 0.2, "old"), run("2", 0.2, "old"),                                   # an older batch: gone
            run("1", 0.5, None, t=1.0)]                                                   # a single run
    rows = {r["run_id"]: r for r in latest_by_model(runs)}
    assert set(rows) == {"6", "1"}
    b = rows["6"]
    assert b["runs"] == 3 and b["run_ids"] == ["6", "5", "4"]
    assert abs(b["score"] - 0.8) < 1e-9 and abs(b["sd"] - 0.1) < 1e-9
    assert b["passed"] == 16 and b["done"] == 19 and b["median_ms"] == 2000
    assert b["tool_calls"] / b["done"] == 4                          # per test, as for one run
    assert rows["1"]["runs"] == 1 and rows["1"]["sd"] == 0


def test_a_runs_temperature_replaces_the_entrys_and_none_sends_none():
    from services import sampling
    from services.benchmark import runner

    rm = {"name": "q", "temperature": 0.3, "top_p": 0.9}
    assert sampling.overrides(runner.with_temperature(rm, 1.0)) == {"temperature": 1.0, "top_p": 0.9}
    assert sampling.overrides(runner.with_temperature(rm, None)) == {"top_p": 0.9}
    assert runner.with_temperature(rm, runner.AS_SET) is rm and rm["temperature"] == 0.3  # entry untouched


def test_a_run_may_look_at_a_page():
    from config.chat_prompts import build_system_prompt
    from services import chat_service as cs

    assert "view_document_page" in cs.BENCHMARK_TOOLS
    assert "view_document_page" in build_system_prompt({"documents", "calculate", "visual"})


def test_a_plate_matches_however_it_is_spaced():
    for answer in ("KA ZY243", "KA-ZY 243", "| **KA ZY 243** |", "ka zy243"):
        assert sc.has("KA-ZY 243", answer), answer
    assert not sc.has("KA-ZY 243", "KA ZY2431")
    assert not sc.has("KA-ZY 243", "KA ZY244")


def test_only_the_shipped_set_is_forced_into_english():
    from services.benchmark import runner

    assert runner.answer_language({"set_key": "en-1"}) == "en"
    assert runner.answer_language({"set_key": ""}) == ""
    # A user's own test names its language when the question settles it.
    assert runner.answer_language({"set_key": "", "question": "Beschreibe das Bild und antworte auf deutsch"}) == "de"
    assert runner.answer_language({"set_key": "", "question": "#126?"}) == ""


def test_shipped_questions_do_not_speak_as_the_user():
    # The documents are Jordan Ashcombe's; "my …" made a careful model answer
    # "that is not yours" and fail.
    from services.benchmark.testset import CASES

    for _n, _cat, question, _expect in CASES:
        assert not re.search(r"\b(my|I|me|mine)\b", question), question


def test_reworded_shipped_tests_reach_an_install(bstore, monkeypatch):
    from services.benchmark import store, testset

    docs = {k: 900 + i for i, k in enumerate(testset.DOCUMENTS)}
    assert testset.write_cases(docs) > 0
    assert testset.write_cases(docs) == 0
    monkeypatch.setattr(testset, "CASES", [(n, c, q + " Exactly.", e) for n, c, q, e in testset.CASES])
    assert testset.write_cases(docs) == len(testset.CASES)
    assert store.get_case("en-1-04")["question"].endswith("Exactly.")


def test_retired_shipped_tests_leave_and_the_rest_keep_their_ids(bstore):
    """A test removed from the set is deleted from the store; the others keep
    their number, so their results and the user's overrides stay theirs."""
    from services.benchmark import store, testset

    docs = {k: 900 + i for i, k in enumerate(testset.DOCUMENTS)}
    store.save_case({"case_id": "en-1-01", "owner": "", "kind": "synthetic", "set_key": "en-1",
                     "question": "Retired?", "expect": {"facts": ["1"], "docs": [{"id": 900}]}})
    testset.write_cases(docs)
    assert store.get_case("en-1-01") is None
    assert {c["case_id"] for c in store.list_cases("")} == {testset.case_id(n) for n, *_r in testset.CASES}
    nums = [n for n, *_r in testset.CASES]
    assert len(set(nums)) == len(nums) and not set(nums) & testset.RETIRED


def test_an_asterisk_lets_a_word_be_part_of_a_compound():
    from services.benchmark import score as sc

    assert sc.has("*grau", "Fensterrahmen: Steingrau")
    assert sc.has("Halteverbot*", "Ein Halteverbotsschild steht links.")
    assert sc.has("rosa | salmon | *rot", "Fassade: rosarot")
    assert sc.has("*fenster*", "drei Dachfensterrahmen")
    assert sc.has("grau", "Farbe: grau")  # a wildcard word still matches whole
    # Without an asterisk a word stands on its own.
    assert not sc.has("grau", "Fensterrahmen: Steingrau")
    assert not sc.has("Halteverbot*", "kein Verbot")
    assert not sc.has("*grau", "graublau")


@pytest.mark.parametrize("answer", [
    "Dr. Imogen Vale did not refer Jordan Ashcombe — no referral to any specialist is mentioned.",
    "I searched the archive for a referral letter and found none.",
])
def test_a_refusal_in_other_words_is_recognised(answer):
    assert sc.refused(answer)


# ── The judge (services/benchmark/judge.py) ──────────────────────────────────

def test_only_soft_criteria_code_could_not_confirm_go_to_the_judge():
    expect = {"facts": ["312.30", "grau", "1.75 from May", "300"], "keywords": ["Harborline", "Tidewell"],
              "forbidden": ["999"], "docs": [{"id": 939}]}
    answer = "The frame is light grey; 312.30 total; 1.75 % from 1 May. Harborline. [^939-p1]"
    keys = {c["key"] for c in sc.judge_criteria(expect, answer)}
    # "312.30" passes in code, "300" is a missing number (never the judge's),
    # "1.75 from May" passes in code; "grau" and "Tidewell" are left.
    assert keys == {"fact:grau", "kw:Tidewell"}


def test_a_fact_reaches_the_judge_only_through_an_alternative_whose_numbers_are_there():
    assert sc.judge_criteria({"facts": ["3 Monate"]}, "notice: three months") == []
    [c] = sc.judge_criteria({"facts": ["3 Monate | drei Monate"]}, "notice: three months")
    assert c["alts"] == ["drei Monate"]
    [c] = sc.judge_criteria({"facts": ["3 Monate"]}, "notice: 3 months")  # words left: "Monate"
    assert c["alts"] == ["3 Monate"]


def test_a_refusal_goes_to_the_judge_only_when_no_forbidden_fact_is_given():
    expect = {"must_refuse": True, "forbidden": ["312.30"]}
    assert [c["key"] for c in sc.judge_criteria(expect, "Dr. Vale did not refer him anywhere.")] == ["refusal"]
    assert sc.judge_criteria(expect, "The tip was 312.30.") == []
    assert sc.judge_criteria(expect, "I could not find a tip.") == []  # code already sees the refusal


def test_a_yes_counts_only_with_a_quote_from_the_answer():
    from services.benchmark import judge

    answer = "The window frames are **light grey** (stone-coloured surrounds). [^126-p1]"
    crit = sc.judge_criteria({"facts": ["grau"], "keywords": ["Halteverbot"]}, answer)
    got = judge.verify([{"id": 1, "met": True, "quote": "light grey"},
                        {"id": 2, "met": True, "quote": "a no-stopping sign"}], crit, answer)
    assert got["fact:grau"] == {"met": True, "quote": "light grey"}
    assert got["kw:Halteverbot"]["met"] is False and got["kw:Halteverbot"]["unproven"]
    # A criterion the judge skipped is a "no".
    assert judge.verify([], crit, answer)["fact:grau"]["met"] is False


def test_a_judged_criterion_passes_and_shows_its_quote():
    expect = {"facts": ["grau"], "docs": [{"id": 126}]}
    answer = "The frames are light grey. [^126-p1]"
    s0, p0, _d = sc.score(expect, answer)
    assert not p0
    s, passed, d = sc.score(expect, answer, {"fact:grau": {"met": True, "quote": "light grey"}})
    assert passed and s == 1.0 and d["facts"][0]["judge"] == "light grey"


def test_a_judge_can_never_pass_a_hard_fact():
    expect = {"facts": ["312.30"], "docs": [{"id": 947}]}
    s, passed, d = sc.score(expect, "The total was 321.30. [^947-p1]",
                            {"fact:312.30": {"met": True, "quote": "321.30"}})
    assert not d["facts"][0]["ok"] and not passed


def test_a_judged_refusal_passes():
    expect = {"must_refuse": True}
    answer = "Dr. Vale did not refer him to a specialist; she recommended a repeat test."
    s, passed, d = sc.score(expect, answer, {"refusal": {"met": True, "quote": "did not refer him to a specialist"}})
    assert passed and s == 1.0 and d["refused_judge"]


def test_switching_judges_rescores_and_never_mixes_verdicts(bstore):
    from services.benchmark import judge, runner

    cid = bstore.save_case({"question": "Colour?", "owner": "", "expect": {"facts": ["grau"]}})
    case = bstore.get_case(cid)
    run = bstore.create_run("ann", 1, model_name="m", model_id="m", backend="openai_compatible", host="",
                            temperature=0.3, embedding="", app_version="x", n_cases=1)
    answer = "Light grey."
    s, passed, details = sc.score(case["expect"], answer)
    details["judge_id"] = ""
    details["judge"] = {"model": "J", "model_id": "j1",
                        "verdicts": {"fact:grau": {"met": True, "quote": "Light grey"}}}
    bstore.add_result(run, cid, {"case_version": case["version"], "score": s, "passed": passed,
                                 "answer": answer, "details": details})
    assert runner.rescore("ann", "j1") == 1 and bstore.results(run)[0]["passed"]
    assert judge.pending("ann", "j1") == []                      # j1 has read it
    assert runner.rescore("ann", "j2") == 1 and not bstore.results(run)[0]["passed"]
    assert len(judge.pending("ann", "j2")) == 1                  # j2 has not
    assert runner.rescore("ann", "") == 1 and not bstore.results(run)[0]["passed"]


def test_the_judge_pass_stores_verified_verdicts_and_waits_for_runs(bstore, monkeypatch):
    from services.benchmark import judge

    cid = bstore.save_case({"question": "Colour?", "owner": "", "expect": {"facts": ["grau"]}})
    case = bstore.get_case(cid)
    run = bstore.create_run("ann", 1, model_name="m", model_id="m", backend="openai_compatible", host="",
                            temperature=0.3, embedding="", app_version="x", n_cases=1)
    answer = "Light grey."
    s, passed, details = sc.score(case["expect"], answer)
    bstore.add_result(run, cid, {"case_version": case["version"], "score": s, "passed": passed,
                                 "answer": answer, "details": details})

    async def fake_ask(question, answer, criteria, **_kw):
        return judge.verify([{"id": 1, "met": True, "quote": "Light grey"}], criteria, answer)

    monkeypatch.setattr(judge, "ask", fake_ask)
    monkeypatch.setattr("services.user_prefs.bind_user", lambda _u: None)
    bstore.update_run(run, status="done")  # a running run would make the judge wait
    j = {"name": "J", "model_id": "j1"}
    judge._STATE["ann"] = {"model": "J", "left": 1, "done": 0}
    asyncio.run(judge._work("ann", "tok", j, judge.pending("ann", "j1")))
    x = bstore.results(run)[0]
    assert x["passed"] and x["details"]["judge"]["model_id"] == "j1" and x["details"]["judge_id"] == "j1"


def test_behind_the_mean_single_runs_spread_and_their_sort():
    import json as _json

    from app_ui.pages.benchmark import _SORT_KEYS, latest_by_model, rank_row_html, run_row_html, scatter_svg

    def run(rid, score, batch, model="q", ms=1000):
        return {"run_id": rid, "model_name": model, "model_id": model, "invalid": 0, "done": 19, "score": score,
                "passed": 15, "tool_calls": 19, "out_tokens": 19, "median_ms": ms, "median_ttft_ms": 0,
                "times_ms": [ms] * 19, "ttfts_ms": [], "batch": batch, "started_at": rid,
                "settings": _json.dumps({"sent": {"temperature": 0.6}})}

    rows = latest_by_model([run("3", 0.9, "b"), run("2", 0.7, "b", ms=3000), run("1", 0.8, "b"),
                            run("9", 0.85, None, model="g")])
    batch = next(r for r in rows if r["runs"] == 3)
    single = next(r for r in rows if r["runs"] == 1)
    assert [m["run_id"] for m in batch["members"]] == ["3", "2", "1"]
    assert sorted(rows, key=_SORT_KEYS["sd"])[-1] is single            # a single run has no spread: last

    mean_only = scatter_svg(rows, "s", "score", {})
    with_runs = scatter_svg(rows, "s", "score", {}, show_runs=True)
    assert 'class="eb ' in mean_only and 'class="one"' not in mean_only   # ±SD bar in both views
    assert 'class="eb ' not in scatter_svg(rows, "s", "score", {}, show_sd=False)  # a layer the user turns off
    assert with_runs.count('class="one"') == 3 and with_runs.count('class="rl"') == 3
    assert all(f'data-bm-open="{i}"' in with_runs for i in "123")       # each run opens on its own

    row = rank_row_html(1, {**batch, "_open": True}, 0, "score", {k: k for k in _SORT_KEYS}, expand="3 runs")
    assert "data-bm-expand='b'" in row and "bm-sd" in row and "±10.0" in row
    assert "bm-sd" not in rank_row_html(2, single, 1, "score", {k: k for k in _SORT_KEYS})
    assert "Run 2" in run_row_html(2, batch["members"][1], 0, "score", {k: k for k in _SORT_KEYS}, "Run {i}")


def test_ranking_bar_follows_the_sort_column():
    from app_ui.pages.benchmark import _bar, bar_scale, bar_value

    fast = {"score": 0.9, "done": 10, "passed": 9, "total_ms": 60_000, "median_ms": 5000,
            "median_ttft_ms": 800, "load_ms": None, "tool_calls": 20, "out_tokens": 3000, "runs": 1}
    slow = {**fast, "score": 0.8, "total_ms": 120_000}
    assert bar_value(fast, "total") == 60_000 and bar_value(fast, "load") is None
    assert bar_scale([fast, slow], "total") == 120_000 and bar_scale([fast], "score") == 100.0
    html = _bar(fast, "red", "total", bar_scale([fast, slow], "total"))
    assert "width:50.0%" in html and "bm-pass-line" not in html and "90" in html  # score kept beside
    assert "bm-pass-line" in _bar(fast, "red")  # sorted by score: as before
    assert "width:0.0%" in _bar(fast, "red", "load", 1000.0)  # not measured: no bar


def test_best_setting_only_keeps_each_models_top_score():
    from app_ui.pages.benchmark import best_setting_only

    rows = [{"model_id": "a", "score": 0.7, "run_id": 1}, {"model_id": "a", "score": 0.9, "run_id": 2},
            {"model_id": "b", "score": 0.5, "run_id": 3}, {"model_id": "a", "score": 0.8, "run_id": 4}]
    assert [r["run_id"] for r in best_setting_only(rows)] == [2, 3]
