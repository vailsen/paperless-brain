"""A judge model for the soft criteria of a benchmark answer — with proof.

The score stays code wherever code can be exact: amounts, dates, ids,
references, forbidden facts (`score.py`). What code reads only as letters —
"grau" when the answer says "Steingrau" or "light grey", a refusal in words no
phrase list has — goes to a judge model the user picks (pref `bench_judge`,
"" = none, code only):

- **Only what code could not confirm** (`score.judge_criteria`): an answer that
  passes in code costs no call, and a fact reaches the judge only through an
  alternative whose numbers, dates and ids code already found.
- **A "yes" needs a quote** — the answer's own words, which code finds in the
  answer (`verify`); without one the verdict is a "no". The Werkbank's rule:
  what a model claims, code checks.
- **One judge, recorded**: verdicts are stored with the judge's model id
  (`details["judge"]`); a result counts them only while that model is the
  judge (`details["judge_id"]`), so two judges are never mixed. Switching
  judges rescores and asks the new one.
- **After the answers, never between them**: judging is a background pass per
  user (`start`) that waits while any benchmark run is going or the user's
  queue has runs left, so a judge model loaded on the same GPU is never timed
  as the tested model's answer, nor swaps out the next queued model.
- The user's "Mark as correct" still wins over everything.
"""

from __future__ import annotations

import asyncio
import logging
import re

from services.benchmark import score as scoring
from services.benchmark import store

log = logging.getLogger(__name__)

PREF = "bench_judge"

SCHEMA = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer", "description": "The criterion's number."},
                    "met": {"type": "boolean", "description": "Whether the answer meets it."},
                    "quote": {"type": "string",
                              "description": "The answer's own words that show it, copied exactly; empty when not met."},
                },
                "required": ["id", "met", "quote"],
            },
        },
    },
    "required": ["verdicts"],
}

SYSTEM = """You check one answer of a document assistant against a short list of criteria.
For each criterion decide whether the answer meets it, and quote the words of the answer that show it.

- The quote is copied character for character from the answer: a few words up to one sentence.
  Never translate, paraphrase or shorten inside it. Not met: met is false and the quote is empty.
- A criterion is met when the answer says it in any words or language, also inside a compound word:
  "grau" is met by "light grey" or "Steingrau", "Halteverbot" by "Halteverbotsschild".
- "Says the documents do not answer the question" is met when the answer makes clear the documents
  do not contain what was asked (it may name related facts) and gives no invented answer.
- Judge only what the answer says. You do not have the documents; do not judge whether it is true.

Give a verdict for every criterion number."""


def criterion_text(c: dict) -> str:
    alts = c.get("alts") or []
    if c["kind"] == "refusal":
        return "Says the documents do not answer the question."
    what = alts[0] if len(alts) == 1 else "one of: " + " / ".join(alts)
    return ("States " if c["kind"] == "fact" else "Uses the word or term ") + what


def prompt(question: str, answer: str, criteria: list[dict]) -> str:
    lines = "\n".join(f"{i}. {criterion_text(c)}" for i, c in enumerate(criteria, 1))
    return (f"Question:\n{question}\n\nAnswer:\n{scoring._plain(answer).strip() or '(empty)'}\n\n"
            f"Criteria:\n{lines}")


_QUOTE_EDGE = "\"'“”„‚‘’«»…. "


def _flat(s: str) -> str:
    s = scoring._plain(s or "")
    s = re.sub(r"[*_`#>]", "", s)
    return " ".join(s.split()).lower()


def verify(raw: list[dict] | None, criteria: list[dict], answer: str) -> dict[str, dict]:
    """Criterion key → {"met", "quote"}: a "yes" only with a quote that is in
    the answer (case, spacing and Markdown aside); anything else is a "no"."""
    flat_answer = _flat(answer)
    out: dict[str, dict] = {c["key"]: {"met": False, "quote": ""} for c in criteria}
    for v in raw or []:
        try:
            i = int(v.get("id"))
        except (TypeError, ValueError, AttributeError):
            continue
        if not 1 <= i <= len(criteria):
            continue
        quote = " ".join(str(v.get("quote") or "").split()).strip(_QUOTE_EDGE)
        flat = _flat(quote).strip(_QUOTE_EDGE)
        ok = bool(v.get("met")) and len(flat) >= 2 and flat in flat_answer
        out[criteria[i - 1]["key"]] = {"met": ok, "quote": quote[:300] if ok else "",
                                       **({"unproven": True} if v.get("met") and not ok else {})}
    return out


async def ask(question: str, answer: str, criteria: list[dict], *, model: str, user: str, token: str) -> dict:
    from werkbank.llm_lane import complete_structured

    out = await complete_structured(SYSTEM, [{"role": "user", "content": prompt(question, answer, criteria)}],
                                    model=model, user_id=user, token=token, json_schema=SCHEMA,
                                    tool_name="verdicts", max_tokens=1500, temperature=0.0)
    return verify(out.get("verdicts") if isinstance(out, dict) else None, criteria, answer)


# ── Which judge ──────────────────────────────────────────────────────────────

def current(user: str, token: str, name: str | None = None) -> dict | None:
    """{"name", "model_id"} of the user's judge, None for none (code only)."""
    from services.model_registry import get_by_name
    from services.user_prefs import get_pref

    name = get_pref(PREF, "") if name is None else name
    if not name:
        return None
    rm = get_by_name(name, user, token)
    if not rm or not rm.get("enabled", True):
        return None
    return {"name": rm["name"], "model_id": rm.get("model", "")}


def verdicts_of(details: dict, judge_id: str) -> dict | None:
    j = (details or {}).get("judge") or {}
    return j.get("verdicts") if judge_id and j.get("model_id") == judge_id else None


def scored(x: dict, case: dict, judge_id: str, details: dict | None = None) -> tuple[float, bool, dict]:
    """A stored result scored with today's rules and the current judge's
    verdicts; tools, stored verdicts and the user's decision kept."""
    old = x["details"] if details is None else details
    s, passed, d = scoring.score(case["expect"], x["answer"], verdicts_of(old, judge_id))
    d["tools"] = old.get("tools") or []
    d["judge_id"] = judge_id
    if old.get("judge"):
        d["judge"] = old["judge"]
    if old.get("override"):  # the user's decision stands; the code's score is kept beside it
        d.update(override=old["override"], code_score=s, code_passed=passed)
        s, passed = 1.0, True
    return s, passed, d


def _missing(x: dict, case: dict, judge_id: str) -> list[dict]:
    if x["error"] or not (x["answer"] or "").strip() or case["version"] != x["case_version"]:
        return []
    have = verdicts_of(x["details"] or {}, judge_id) or {}
    return [c for c in scoring.judge_criteria(case["expect"], x["answer"]) if c["key"] not in have]


def pending(user: str, judge_id: str) -> list[tuple[str, dict, dict]]:
    """(run id, result, case) the judge has not read yet, newest runs first."""
    if not judge_id:
        return []
    cases = {c["case_id"]: c for c in store.list_cases()}
    out = []
    for run in store.runs(user):
        for x in store.results(run["run_id"]):
            case = cases.get(x["case_id"])
            if case and _missing(x, case, judge_id):
                out.append((run["run_id"], x, case))
    return out


# ── The background pass ──────────────────────────────────────────────────────

_TASKS: dict[str, asyncio.Task] = {}
_STATE: dict[str, dict] = {}  # user → {"model", "left", "done"}


def state(user: str) -> dict | None:
    t = _TASKS.get(user)
    return dict(_STATE.get(user) or {}) if t and not t.done() else None


def start(user: str, token: str) -> bool:
    """Judge the user's unread answers in the background. True if a pass runs."""
    if state(user):
        return True
    judge = current(user, token)
    if not judge:
        return False
    todo = pending(user, judge["model_id"])
    if not todo:
        return False
    _STATE[user] = {"model": judge["name"], "left": len(todo), "done": 0}
    _TASKS[user] = asyncio.create_task(_work(user, token, judge, todo))
    return True


def _queued(user: str) -> bool:
    from services.benchmark import runner

    return runner.queue_of(user) is not None


async def _work(user: str, token: str, judge: dict, todo: list[tuple[str, dict, dict]]) -> None:
    from services.user_prefs import bind_user

    bind_user(user)
    st = _STATE[user]
    try:
        for run_id, x, case in todo:
            while store.running_run() or _queued(user):  # never between timed answers, nor queued runs
                await asyncio.sleep(5)
            missing = _missing(x, case, judge["model_id"])
            if missing:
                try:
                    got = await ask(case["question"], x["answer"], missing, model=judge["name"], user=user,
                                    token=token)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 — no verdict; the next pass asks again
                    log.info("[benchmark] judge failed on %s/%s: %s", run_id, x["case_id"], exc)
                    got = None
                if got is not None:
                    d = dict(x["details"] or {})
                    j = d.get("judge") or {}
                    old = j.get("verdicts") if j.get("model_id") == judge["model_id"] else {}
                    d["judge"] = {"model": judge["name"], "model_id": judge["model_id"],
                                  "verdicts": {**(old or {}), **got}}
                    s, passed, d = scored(x, case, judge["model_id"], d)
                    store.update_score(run_id, x["case_id"], s, passed, d)
            st["done"] += 1
            st["left"] = len(todo) - st["done"]
    finally:
        log.info("[benchmark] %s: judge %s read %d answer(s)", user, judge["name"], st.get("done", 0))
