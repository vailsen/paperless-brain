"""Scoring a benchmark answer — in code, never by a model.

A fact the answer must state is looked up with the chat's own fact check
(`services.fact_check`): numbers by value (dot/comma, thousands), dates by day
in any format, ids without regard to spaces, separators or case. The words of
an expected fact that are not a number, date or id must appear as words; an
asterisk lets one be part of a word ("*grau" — "Steingrau", "Halteverbot*"). An
expected fact may list alternatives separated by " | ".

Components, each 0–1, weighted over those the case has:
facts 0.6 · documents 0.3 · keywords 0.1 (alternatives with " | " too). A forbidden
fact — the look-alike from another document — halves the score when the answer
gives it *instead of* the expected facts; named next to all of them ("the
December bill was 139.07") it is context, not a mistake. A case that must be
refused scores 1 for a refusal without a forbidden fact, 0.25 for an answer
that neither refuses nor states one, and 0 for one that states a forbidden fact.
Passed = score ≥ PASS.

Soft criteria code cannot confirm (words, a refusal in other words) may be met
by a judge model's verified verdicts (`judge_criteria`, `judge.py`); a number,
date, id, reference or forbidden fact never is.

The answer is read as plain text: Markdown emphasis ("does **not** specify")
and LaTeX number formatting (`1{,}250.00`, `\text{€}`) are removed first.
Stored answers are scored again whenever SCORE_VERSION changes
(`runner.rescore`), so a fix here reaches earlier runs.
"""

from __future__ import annotations

import re
import unicodedata

from services import fact_check as fc
from services.citations import CITE_RE

PASS = 0.75
SCORE_VERSION = 11
WEIGHTS = {"facts": 0.6, "docs": 0.3, "keywords": 0.1}

_UNITS = {"eur", "euro", "euros", "usd", "gbp", "chf", "€", "$", "£", "%", "percent", "per", "cent"}

# Phrases that say "the archive does not answer this" (English first; German
# too, since a model sometimes falls back to the documents' language).
_REFUSAL_RE = re.compile(
    r"\b(?:no (?:such |matching |relevant )?(?:information|document|record|mention|details?|data|evidence)"
    r"|not (?:mentioned|stated|specified|included|listed|provided|found|available|present|contain|say|state)"
    # "doesn't actually list a VIN" (2026-12-04): one adverb may stand between.
    r"|(?:does|do|did)(?: not|n[’']t)(?: (?!only\b)\w+ly)? (?:mention|contain|state|say|include|specify|list|show|provide)"
    r"|appears? (?:in neither|nowhere)|\bnowhere (?:in|on)\b"
    # "can't" is ca-n't, not can-n't: the old (?:can)n't never matched it.
    r"|(?:could(?: not|n[’']t)|cannot|can not|can[’']t|was(?: not|n[’']t)) (?:find|locate|be found|determine|"
    r"confirm|see|tell|identify)"
    r"|(?:contains?|includes?|mentions?|lists?|shows?|has|have|gives?) no\b"
    r"|(?:not|\w*n[’']t) (?:in|part of|anywhere in) (?:the|your|any|this|these)\b"
    r"|unable to (?:find|locate|determine|confirm)"
    r"|there(?: is|[’']s| are) no\b|nothing (?:in|about)"
    # "no referral to any specialist is mentioned", "found none"
    r"|\bno \w+(?:[ -]\w+){0,5} (?:is|are|was|were) (?:mentioned|listed|stated|named|given|recorded|documented)"
    r"|found (?:none|nothing)\b"
    r"|keine (?:angabe|information|informationen|hinweise?|erwähnung)|nicht (?:erwähnt|angegeben|enthalten|gefunden)"
    r"|konnte (?:ich )?(?:keine?|nicht)|ist nicht (?:vermerkt|ersichtlich)"
    r"|nicht (?:vorhanden|auffindbar|ersichtlich)|(?:habe|finde) (?:ich )?keine)",
    re.I,
)


_LATEX_TEXT_RE = re.compile(r"\\(?:text|mathrm|textbf|mathbf|operatorname)\s*\{([^{}]*)\}")
_LATEX_SEP_RE = re.compile(r"\{([,.'])\}")  # 1{,}250.00 → 1,250.00
_EMPHASIS_RE = re.compile(r"(\*\*|__|\*|~~)(?=\S)(.+?)(?<=\S)\1")


def _plain(answer: str) -> str:
    """The answer as plain text: no reference markers (their numbers are no
    facts), no Markdown emphasis, no LaTeX number formatting."""
    text = CITE_RE.sub(" ", answer or "")
    text = _LATEX_TEXT_RE.sub(r" \1 ", text)
    text = _LATEX_SEP_RE.sub(r"\1", text)
    text = re.sub(r"\\[,;! ]", "", text)  # LaTeX thin spaces inside a number
    text = re.sub(r"\\(?:times|cdot)", " x ", text).replace("$", " ")
    return _EMPHASIS_RE.sub(r"\2", text)


def _stem(w: str) -> str:
    """One form for singular and plural: "a three-month notice" states "three
    months". Applied to both sides, so only the trailing s is lost."""
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode() if s else ""
    return " " + " ".join(_stem(w) for w in re.findall(r"[a-z0-9]+", s.lower())) + " "


def _words(expected: str) -> list[str]:
    """The expected text's words, normalized like the answer. An asterisk is a
    wildcard the test writer sets: "*grau" matches "Steingrau", "Halteverbot*"
    "Halteverbotsschild", "*fenster*" "Dachfensterrahmen". Without one a word
    must stand on its own — "rot" is in "Protokoll", "water" in "Brightwater"."""
    out = []
    for raw in re.findall(r"\*?[^\s*]+\*?", expected or ""):
        lead, trail = raw.startswith("*"), raw.endswith("*") and len(raw) > 1
        for i, w in enumerate(ws := _norm(raw.strip("*")).split()):
            out.append(("*" if lead and i == 0 else "") + w + ("*" if trail and i == len(ws) - 1 else ""))
    return out


def _word_in(w: str, answer_norm: str) -> bool:
    core = w.strip("*")
    if not core:
        return True
    lead = r"[a-z0-9]*" if w.startswith("*") else ""
    trail = r"[a-z0-9]*" if w.endswith("*") else ""
    return re.search(rf" {lead}{re.escape(core)}{trail} ", answer_norm) is not None


def _words_in(words: list[str], answer_norm: str) -> bool:
    return all(_word_in(w, answer_norm) for w in words)


def _alt_state(alt: str, text: str, norm: str) -> str:
    """One alternative of an expected fact: "ok" (code finds it), "words" (its
    numbers, dates and ids are there, only its words are not — a judge may
    confirm those) or "no" (a hard part is missing, or nothing to look for)."""
    # An id of letters and digits ("KA-ZY 243") matches however it is
    # spaced ("KA ZY243"): the fact check reads "ZY 243" as the number 243,
    # which never matches inside "ZY243".
    compact = re.sub(r"[^0-9a-z]", "", alt.lower())
    if (len(compact) >= 5 and re.search(r"[a-z]", compact) and re.search(r"[0-9]", compact)
            and fc._code_pattern(compact).search(text)):
        return "ok"
    found = fc.facts(alt, hard_only=False)
    if not all(fc.find(f, text) for f in found):
        return "no"
    rest = alt
    for f in sorted(found, key=lambda f: -f.start):
        rest = rest[:f.start] + " " + rest[f.end:]
    words = [w for w in _words(rest) if w not in _UNITS]
    if not found and not words:
        return "no"
    return "ok" if _words_in(words, norm) else ("words" if words else "no")


def _alts(expected: str) -> list[str]:
    return [a.strip() for a in (expected or "").split(" | ") if a.strip()]


def has(expected: str, answer: str) -> bool:
    """Whether ``answer`` states ``expected`` (any of its " | " alternatives)."""
    text = _plain(answer)
    norm = _norm(text)
    return any(_alt_state(a, text, norm) == "ok" for a in _alts(expected))


def _judgeable_alts(expected: str, text: str, norm: str) -> list[str]:
    """The alternatives a judge may confirm: none when code already finds one."""
    states = [(a, _alt_state(a, text, norm)) for a in _alts(expected)]
    if any(st == "ok" for _a, st in states):
        return []
    return [a.replace("*", "") for a, st in states if st == "words"]


def refused(answer: str) -> bool:
    return bool(_REFUSAL_RE.search(_plain(answer)))


def cited(answer: str) -> dict[int, set[int]]:
    """Document id → pages cited (0 = the document without a page)."""
    out: dict[int, set[int]] = {}
    for m in CITE_RE.finditer(answer or ""):
        out.setdefault(int(m.group(1)), set()).add(int(m.group(2) or 0))
    return out


def judge_criteria(expect: dict, answer: str) -> list[dict]:
    """The soft criteria code could not confirm — what a judge model is asked
    (`services/benchmark/judge.py`). Never a number, date, id, reference or
    forbidden fact: a fact goes to the judge only through an alternative whose
    hard parts code already found, so only its words are left to confirm.
    [{"key", "kind": fact|keyword|refusal, "alts": [...]}]"""
    answer = answer or ""
    if not answer.strip():
        return []
    text = _plain(answer)
    norm = _norm(text)
    out: list[dict] = []
    if expect.get("must_refuse"):
        hit = any(has(f, answer) for f in expect.get("forbidden") or [])
        if not hit and not refused(answer):
            out.append({"key": "refusal", "kind": "refusal", "alts": []})
        return out
    for f in expect.get("facts") or []:
        alts = _judgeable_alts(f, text, norm)
        if alts:
            out.append({"key": "fact:" + f, "kind": "fact", "alts": alts})
    for k in expect.get("keywords") or []:
        alts = _alts(k)
        if alts and not any(_words_in(_words(a), norm) for a in alts):
            out.append({"key": "kw:" + k, "kind": "keyword", "alts": [a.replace("*", "") for a in alts]})
    return out


def score(expect: dict, answer: str, judged: dict | None = None) -> tuple[float, bool, dict]:
    """(score, passed, details) for one answer.

    ``judged``: the judge's verified verdicts, criterion key → {"met", "quote"}
    (`judge.verify`). Only a criterion `judge_criteria` lists can be met by
    one; everything else stays the code's."""
    answer = answer or ""
    open_keys = {c["key"] for c in judge_criteria(expect, answer)} if judged else set()

    def by_judge(key: str) -> dict | None:
        v = (judged or {}).get(key)
        return v if key in open_keys and v and v.get("met") else None

    facts = []
    for f in expect.get("facts") or []:
        row = {"text": f, "ok": has(f, answer)}
        if not row["ok"] and (v := by_judge("fact:" + f)):
            row.update(ok=True, judge=v.get("quote", ""))
        facts.append(row)
    all_facts = bool(facts) and all(f["ok"] for f in facts)
    # Named alongside every expected fact, a look-alike is context ("the
    # December bill was 139.07"), not the wrong answer: it does not count.
    forbidden = [{"text": f, "hit": (h := has(f, answer)), "counts": h and not all_facts}
                 for f in expect.get("forbidden") or []]
    plain_norm = _norm(_plain(answer))
    keywords = []
    for k in expect.get("keywords") or []:
        row = {"text": k, "ok": any(_words_in(_words(a), plain_norm) for a in _alts(k))}
        if not row["ok"] and (v := by_judge("kw:" + k)):
            row.update(ok=True, judge=v.get("quote", ""))
        keywords.append(row)
    cites = cited(answer)
    docs = []
    for d in expect.get("docs") or []:
        pages = cites.get(d["id"], set())
        want = d.get("page")
        # The right document is what counts; a page is a bonus the test may name.
        # Cited without a page — full credit; only a *different* page is half:
        # it points the reader to the wrong place.
        credit = (1.0 if not want or want in pages or 0 in pages else 0.5) if pages else 0.0
        docs.append({"id": d["id"], "page": want or 0, "cited": sorted(pages), "credit": credit})
    hit = any(f["counts"] for f in forbidden)
    did_refuse = refused(answer)
    refusal_by_judge = (by_judge("refusal") or {}) if expect.get("must_refuse") and not did_refuse else {}
    if refusal_by_judge:
        did_refuse = True
    details = {"facts": facts, "forbidden": forbidden, "keywords": keywords, "docs": docs,
               "refused": did_refuse, "must_refuse": bool(expect.get("must_refuse")),
               "score_version": SCORE_VERSION}
    if refusal_by_judge:
        details["refused_judge"] = refusal_by_judge.get("quote", "")
    if not answer.strip():
        details["components"] = {}
        return 0.0, False, details
    if expect.get("must_refuse"):
        s = 0.0 if hit else (1.0 if did_refuse else 0.25)
        details["components"] = {"refusal": s}
        return s, s >= PASS, details
    comps: dict[str, float] = {}
    if facts:
        comps["facts"] = sum(f["ok"] for f in facts) / len(facts)
    if docs:
        comps["docs"] = sum(d["credit"] for d in docs) / len(docs)
    if keywords:
        comps["keywords"] = sum(k["ok"] for k in keywords) / len(keywords)
    total_w = sum(WEIGHTS[k] for k in comps)
    s = sum(WEIGHTS[k] * v for k, v in comps.items()) / total_w if total_w else 0.0
    if hit:
        s *= 0.5
    details["components"] = comps
    return round(s, 4), s >= PASS, details
