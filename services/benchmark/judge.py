"""A second opinion on failed benchmark answers — never the score.

The score stays code (`score.py`): a model judge would make the result as
unreliable as what it measures. But code checks have bugs of their own — a
correct answer written as LaTeX, a refusal with bold in it — and the user found
those by reading failed answers on a phone. A judge model the user picks reads
only the *failed* answers, with the question and the expected result (never
the documents), and says whether the answer is right after all. Where it says
yes, the result is flagged; the user decides with "Count as passed"
(`store.set_override`), which is the only thing that changes the score.

A judge verdict is stored per result (`details["judge"]`) and survives a
rescore; it is asked once per result.
"""

from __future__ import annotations

import logging

from services.benchmark import score as scoring
from services.benchmark import store

log = logging.getLogger(__name__)

SCHEMA = {
    "type": "object",
    "properties": {
        "correct": {"type": "boolean", "description": "Whether the answer gives the expected result."},
        "reason": {"type": "string", "description": "One short sentence why."},
    },
    "required": ["correct", "reason"],
}

SYSTEM = """You check one answer of a document assistant against the expected result.
You do not have the documents: judge only from the question, the expected result and the answer.

- The answer is correct when it clearly gives the expected result as its answer.
- Number, date and currency formats do not matter (1,250.00 = 1.250,00 = 1250; 2026-02-24 = 24 February 2026),
  nor do Markdown, LaTeX, reference markers like [^12-p3], or extra context.
- Naming another value as context is fine ("the December bill was 139.07") as long as the expected
  value is clearly the answer. Giving a value that must not be the answer *as* the answer is wrong.
- When the documents do not answer the question, a correct answer says so and invents no value.
- Citations are checked elsewhere; ignore whether sources are cited.

Answer with `correct` and one short sentence in English."""


def expected_text(expect: dict) -> str:
    """The expected result in words, for the judge."""
    lines = []
    if expect.get("must_refuse"):
        lines.append("The documents do not contain the answer. A correct answer says so and gives no invented value.")
    for f in expect.get("facts") or []:
        alts = [a.strip() for a in f.split(" | ") if a.strip()]
        lines.append("Must state: " + " or ".join(alts))
    for f in expect.get("forbidden") or []:
        lines.append(f"Must not give as the answer: {f}")
    for k in expect.get("keywords") or []:
        lines.append("Should say: " + " or ".join(a.strip() for a in k.split(" | ") if a.strip()))
    return "\n".join(lines) or "(nothing specified)"


async def judge(question: str, expect: dict, answer: str, *, model: str, user: str, token: str) -> dict:
    """{"correct", "reason", "model"} for one answer."""
    from werkbank.llm_lane import complete_structured

    prompt = (f"Question:\n{question}\n\nExpected result:\n{expected_text(expect)}\n\n"
              f"Answer:\n{scoring._plain(answer).strip() or '(empty)'}")
    out = await complete_structured(SYSTEM, [{"role": "user", "content": prompt}], model=model, user_id=user,
                                    token=token, json_schema=SCHEMA, tool_name="verdict", max_tokens=800)
    return {"correct": bool(out.get("correct")), "reason": " ".join(str(out.get("reason") or "").split())[:300],
            "model": model}


def pending(run_id: str) -> list[dict]:
    """Failed results of a run the judge has not read yet (no error, no decision)."""
    return [x for x in store.results(run_id)
            if not x["passed"] and not x["error"] and (x["answer"] or "").strip()
            and "judge" not in (x["details"] or {}) and not (x["details"] or {}).get("override")]


async def judge_run(run_id: str, *, model: str, user: str, token: str, progress=None, should_stop=None) -> int:
    """Ask the judge about every pending result of the run; returns how many it read."""
    cases = {c["case_id"]: c for c in store.list_cases()}
    todo = pending(run_id)
    n = 0
    for i, x in enumerate(todo):
        if should_stop and should_stop():
            break
        case = cases.get(x["case_id"])
        if not case:
            continue
        if progress:
            progress(i, len(todo))
        try:
            verdict = await judge(case["question"], case["expect"], x["answer"], model=model, user=user, token=token)
        except Exception as exc:  # noqa: BLE001 — no verdict is no flag; the next request asks again
            log.info("[benchmark] judge failed on %s/%s: %s", run_id, x["case_id"], exc)
            continue
        store.update_details(run_id, x["case_id"], {**(x["details"] or {}), "judge": verdict})
        n += 1
    return n
