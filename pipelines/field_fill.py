"""Apply a user's field rules to their documents (docs/field-rules-plan.md).

One file per user, `data/field_rules/<user>.json`:

- ``rules``: the rules (`services.field_rules.Rule`).
- ``fills``: ``{doc id: {field id: {value, rule, rev, at}}}`` — every value a
  rule wrote. A value is the rules' only while Paperless still holds exactly
  this; the moment the user edits it, it is theirs for good.
- ``cleared``: ``{doc id: {field id: at}}`` — a value a rule wrote and the user
  removed. Never written again (unless the user resets the rule's removals).
- ``scanned``: ``{rule id: {doc id: [rev, sidecar mtime]}}`` — what the
  catch-up after a sync may skip: a document is looked at again when the rule
  changed or the document was ingested again.
- ``titles``: ``{doc id: {from, to, rule, at}}`` — the title a rule's rename
  set. Like a value, the title is the rule's only while Paperless still holds
  exactly this one; a title edited by hand is never renamed again.

Not in the sidecar: a re-ingest rewrites it (the reason `title_renames.json`
lives outside too). Always written with the rule owner's own token, never the
superuser's — it would write into documents the owner cannot see.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from services import field_rules as fr

# ── Storage ───────────────────────────────────────────────────────────────────

_LOCKS: dict[str, asyncio.Lock] = {}


def _lock(user: str) -> asyncio.Lock:
    return _LOCKS.setdefault(user, asyncio.Lock())


def _dir() -> Path:
    from config.settings import settings

    return Path(settings.app_path) / "data" / "field_rules"


def _path(user: str) -> Path:
    safe = re.sub(r"[^\w.@-]", "_", user or "_")
    return _dir() / f"{safe}.json"


def load(user: str) -> dict:
    try:
        with open(_path(user), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        data = {}
    for k in ("fills", "cleared", "scanned", "titles"):
        data.setdefault(k, {})
    data.setdefault("rules", [])
    return data


def _save(user: str, data: dict) -> None:
    path = _path(user)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def rules(user: str) -> list[fr.Rule]:
    return [fr.Rule.from_dict(r) for r in load(user)["rules"]]


def users_with_rules() -> list[str]:
    """Users with at least one active rule (file names are the user names,
    made safe — read back from the rules' owner field)."""
    out = []
    d = _dir()
    if not d.is_dir():
        return out
    for p in d.glob("*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if data.get("user") and any(r.get("state") == fr.ACTIVE for r in data.get("rules") or []):
            out.append(data["user"])
    return out


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def save_rule(user: str, rule: fr.Rule) -> fr.Rule:
    """Store a rule (new or changed). A changed rule gets the next revision —
    the catch-up then looks at every document again. One rule per field."""
    async with _lock(user):
        data = load(user)
        data["user"] = user
        others = [r for r in data["rules"] if r.get("id") != rule.id]
        if any(int(r.get("field_id") or 0) == rule.field_id for r in others):
            raise ValueError("there is already a rule for this field")
        old = next((r for r in data["rules"] if r.get("id") == rule.id), None)
        if old is not None:
            rule.rev = int(old.get("rev") or 1) + 1
        data["rules"] = others + [rule.to_dict()]
        _save(user, data)
    return rule


async def set_state(user: str, rule_id: str, state: str) -> None:
    async with _lock(user):
        data = load(user)
        for r in data["rules"]:
            if r.get("id") == rule_id:
                r["state"] = state
        _save(user, data)


async def delete_rule(user: str, rule_id: str) -> None:
    """Remove the rule. Its values stay in Paperless as ordinary values: their
    records go, so the next rule for the field sees them as set by hand.
    (`clear_rule_values` first, to take them out.)"""
    async with _lock(user):
        data = load(user)
        rule = next((r for r in data["rules"] if r.get("id") == rule_id), None)
        data["rules"] = [r for r in data["rules"] if r.get("id") != rule_id]
        if rule is not None:
            fid = str(rule.get("field_id"))
            for doc in list(data["fills"]):
                rec = data["fills"][doc]
                if rec.get(fid, {}).get("rule") == rule_id:
                    rec.pop(fid, None)
                if not rec:
                    data["fills"].pop(doc)
            for doc in list(data["cleared"]):
                data["cleared"][doc].pop(fid, None)
                if not data["cleared"][doc]:
                    data["cleared"].pop(doc)
        data["scanned"].pop(rule_id, None)
        _save(user, data)


async def reset_cleared(user: str, rule_id: str) -> int:
    """Forget what the user removed by hand for this rule's field — the next
    scan fills those documents again. Returns how many."""
    async with _lock(user):
        data = load(user)
        rule = next((r for r in data["rules"] if r.get("id") == rule_id), None)
        if rule is None:
            return 0
        fid = str(rule.get("field_id"))
        n = 0
        for doc in list(data["cleared"]):
            if data["cleared"][doc].pop(fid, None) is not None:
                n += 1
            if not data["cleared"][doc]:
                data["cleared"].pop(doc)
        data["scanned"].pop(rule_id, None)
        _save(user, data)
        return n


async def _update(user: str, fn: Callable[[dict], None]) -> None:
    async with _lock(user):
        data = load(user)
        data["user"] = user
        fn(data)
        _save(user, data)


# ── Planning one document ─────────────────────────────────────────────────────

WRITE, CHANGE, CLEAR, SAME = "write", "change", "clear", "same"
MANUAL, REMOVED, AMBIGUOUS, NO_MATCH = "manual", "removed", "ambiguous", "no_match"
UNFIT, READ_ONLY, NO_SIDECAR = "unfit", "read_only", "no_sidecar"
#: Outcomes that change Paperless.
WRITES = (WRITE, CHANGE, CLEAR)
#: What a rule's rename would do to the title.
TITLE_RENAME, TITLE_SAME, TITLE_MANUAL, TITLE_NONE = "rename", "same", "manual", ""
#: Shown in a preview title while the model's description is not cached yet.
DESCRIPTION_LATER = "‹description›"


@dataclass
class Plan:
    doc_id: int
    title: str
    rule_id: str
    field_id: int
    action: str
    current: object = None       # Paperless' value now
    new: object = None           # what would be written (API form)
    new_display: str = ""
    reason: str = ""
    evidence: list = field(default_factory=list)  # [Candidate]
    competitors: list[str] = field(default_factory=list)
    title_action: str = TITLE_NONE
    new_title: str = ""


def _current(doc, field_id: int) -> object:
    for fv in getattr(doc, "custom_fields", None) or []:
        if fv.field_id == field_id:
            return None if fv.empty else fv.value
    return None


def _page_count(doc, sidecar: dict | None) -> int:
    # The inbox's short sidecar holds the first pages only and says how many
    # there are — "the last page" is not its last one.
    if (sidecar or {}).get("total_pages"):
        return int(sidecar["total_pages"])
    return len((sidecar or {}).get("pages") or []) or int(getattr(doc, "page_count", 0) or 0)


def _title_ours(doc, data: dict, titles_done: dict) -> bool:
    """Whether a rule may (re)name the document: its title is still the one
    a rule set, the template rename set, or Paperless gave it from the file
    name. Anything else was typed by someone."""
    title = doc.title or ""
    rec = (data.get("titles") or {}).get(str(doc.id))
    if rec is not None:
        return rec.get("to") == title
    done = titles_done.get(str(doc.id))
    if done is not None:
        return done.get("to") == title
    stem = Path(getattr(doc, "original_file_name", "") or "").stem
    return bool(stem) and title == stem


def needs_description(rule: fr.Rule) -> bool:
    return "{description}" in (rule.rename_template or "")


#: In a rule's {value}: spaces, slashes and every other character a file name
#: or a Paperless storage path would trip on become one "_" ("VS 2026/7" →
#: "VS_2026_7") — Paperless makes a folder of a "/" in the title.
_VALUE_SEP_RE = re.compile(r'[\s/\\:*?"<>|,;]+')


def title_value(value: str) -> str:
    return _VALUE_SEP_RE.sub("_", value or "").strip("_")


def rule_title(rule: fr.Rule, doc, value: str, described: dict | None) -> str:
    """The title the rule's template gives this document ({value} = the
    value written). "" when the template needs the model's description and
    it has none worth using."""
    from pipelines import title_rename as tr

    doc_type, subject = tr.title_parts(doc, described)
    if needs_description(rule) and not subject:
        return ""
    return tr.render_title(rule.rename_template, created=getattr(doc, "created", None),
                           doc_type=doc_type, description=subject,
                           correspondent=getattr(doc, "correspondent", None) or "",
                           extra={"value": title_value(value)})


def _plan_title(plan: Plan, rule: fr.Rule, doc, data: dict, titles_done: dict,
                described: dict) -> None:
    if not (rule.rename and (rule.rename_template or "").strip()):
        return
    if plan.action not in (WRITE, CHANGE, SAME) or not plan.new_display:
        return
    if not _title_ours(doc, data, titles_done):
        plan.title_action = TITLE_MANUAL
        return
    entry = described.get(str(doc.id))
    if needs_description(rule) and entry is None:
        entry = {"subject": DESCRIPTION_LATER, "doc_type": ""}
    title = rule_title(rule, doc, " ".join(plan.new_display.split()), entry)
    if not title:
        return
    plan.new_title = title
    plan.title_action = TITLE_SAME if title == (doc.title or "") else TITLE_RENAME


def plan_document(rule: fr.Rule, doc, sidecar: dict | None, fdef, data: dict, *,
                  words: dict[int, list] | None = None, titles_done: dict | None = None,
                  described: dict | None = None) -> Plan:
    """The value plan (below) and, with the rule's rename on, the title.

    `words`: the PDF text layer of the pages the rule's region looks at
    (`page_words`); `titles_done` / `described`: the template rename's record."""
    plan = _plan_value(rule, doc, sidecar, fdef, data, words)
    _plan_title(plan, rule, doc, data, titles_done or {}, described or {})
    return plan


def _plan_value(rule: fr.Rule, doc, sidecar: dict | None, fdef, data: dict,
                words: dict[int, list] | None) -> Plan:
    """What the rule would do to this document — the write table of the plan:

    | Paperless now | record          | action                          |
    | empty         | none            | write the found value           |
    | empty         | rule wrote X    | the user removed it: never again|
    | equals X      | rule wrote X    | ours: change / clear / same     |
    | anything else | any             | set by hand: untouched          |
    """
    fid = rule.field_id
    doc_key, fkey = str(doc.id), str(fid)
    current = _current(doc, fid)
    rec = (data.get("fills", {}).get(doc_key) or {}).get(fkey)
    base = dict(doc_id=doc.id, title=doc.title or f"#{doc.id}", rule_id=rule.id, field_id=fid,
                current=current)
    if fkey in (data.get("cleared", {}).get(doc_key) or {}):
        return Plan(action=REMOVED, reason="removed by hand", **base)
    ours = rec is not None and current is not None and fr.same_value(rec.get("value"), current, fdef)
    if current is not None and not ours:
        return Plan(action=MANUAL, reason="set by hand", **base)
    if current is None and rec is not None:
        return Plan(action=REMOVED, reason="removed by hand", **base)
    if getattr(doc, "user_can_change", None) is False:
        return Plan(action=READ_ONLY, reason="no write permission", **base)

    if not rule.in_scope(doc):
        decision = fr.Decision(fr.NO_MATCH, reason="out of scope")
    elif rule.by_area:
        # What is printed in the area — the PDF's text layer only, so no
        # analysis is needed.
        cands, why = fr.area_candidates(rule, words or {}, _page_count(doc, sidecar))
        decision = fr.decide(rule, cands)
        if why and decision.outcome == fr.NO_MATCH:
            decision.reason = why
    elif not sidecar:
        if ours:  # keep what is there until the document is read again
            return Plan(action=SAME, new=current, reason="not analysed yet", **base)
        return Plan(action=NO_SIDECAR, reason="not analysed yet", **base)
    else:
        cands = fr.candidates(rule, sidecar, title=doc.title or "")
        why = ""
        if fr.has_region(rule):
            cands, why = fr.region_filter(rule, cands, words or {}, _page_count(doc, sidecar))
        decision = fr.decide(rule, cands)
        if why and decision.outcome == fr.NO_MATCH:
            decision.reason = why

    if decision.outcome != fr.FOUND:
        action = CLEAR if ours else (AMBIGUOUS if decision.outcome == fr.AMBIGUOUS else NO_MATCH)
        return Plan(action=action, reason=decision.reason, evidence=decision.evidence,
                    competitors=decision.values if decision.outcome == fr.AMBIGUOUS else [], **base)
    several = rule.takes == fr.TAKES_ALL or rule.extract == fr.EXTRACT_TERMS
    text = decision.value if several else decision.values[0]
    try:
        api = fr.to_api(text, fdef)
    except fr.Unfit as exc:
        return Plan(action=CLEAR if ours else UNFIT, reason=str(exc), new_display=text,
                    evidence=decision.evidence, **base)
    if ours and fr.same_value(api, current, fdef):
        return Plan(action=SAME, new=api, new_display=text, reason=decision.reason,
                    evidence=decision.evidence, **base)
    return Plan(action=CHANGE if ours else WRITE, new=api, new_display=text, reason=decision.reason,
                evidence=decision.evidence, **base)


# ── Running ───────────────────────────────────────────────────────────────────


def _sidecar_mtime(doc_id: int) -> float:
    from config.settings import settings

    try:
        return os.path.getmtime(Path(settings.extraction_sidecar_path) / f"{doc_id}.json")
    except OSError:
        return 0.0


def _load_sidecar(doc_id: int) -> dict | None:
    from services.clients import sidecar_service

    try:
        return sidecar_service.load_sidecar(doc_id)
    except Exception:  # noqa: BLE001
        return None


@dataclass
class Result:
    plans: list[Plan] = field(default_factory=list)
    written: int = 0
    renamed: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for p in self.plans:
            out[p.action] = out.get(p.action, 0) + 1
        return out


def _token(client) -> str:
    auth = (getattr(client, "headers", None) or {}).get("Authorization", "")
    return auth.split(" ", 1)[1] if " " in auth else ""


async def page_words(rule: fr.Rule, doc, sidecar: dict | None, token: str) -> dict[int, list]:
    """The PDF text layer of the pages where the rule's region could hold a
    value — only when the rule has a region and the sidecar a candidate
    there. Fetched with the user's own token (the page renders' access check
    and cache)."""
    if not (token and fr.has_region(rule) and rule.in_scope(doc)):
        return {}
    page = fr.region_page(rule, _page_count(doc, sidecar))
    if rule.by_area:
        # Every page the area looks at; the PDF says how many there are.
        n = _page_count(doc, sidecar) or AREA_MAX_PAGES  # unknown: pdf_words ends past the last
        pages = [page] if page is not None else list(range(1, min(n, AREA_MAX_PAGES) + 1))
    else:
        if not sidecar:
            return {}
        pages = sorted({c.page for c in fr.candidates(rule, sidecar)
                        if c.page and (page is None or c.page == page)})
    if not pages:
        return {}
    from services import citations, doc_image_service

    seen = await doc_image_service.visible_doc(doc.id, token)
    if seen is None:
        return {}
    stamp = str(getattr(seen, "modified", "") or "")
    out = {p: _WORDS[k] for p in pages if (k := (doc.id, stamp, p)) in _WORDS}
    missing = [p for p in pages if p not in out]
    if not missing:
        return out
    try:
        src = await doc_image_service.fetch_source(doc.id, token)
    except Exception:  # noqa: BLE001
        return {}
    if not src or not src[1]:
        return {}
    pdf = src[1]

    def read() -> dict[int, list]:
        with doc_image_service.pdfium_lock:
            return {p: citations.pdf_words(pdf, p) for p in missing}

    try:
        got = await asyncio.to_thread(read)
    except Exception:  # noqa: BLE001
        return {}
    for p, w in got.items():
        _WORDS[(doc.id, stamp, p)] = w
        _WORDS.move_to_end((doc.id, stamp, p))
    while len(_WORDS) > WORDS_CACHE_PAGES:
        _WORDS.popitem(last=False)
    return {**out, **got}


#: Text layers kept in memory, by (document, modified, page): every change in
#: the rule editor previews again, and parsing hundreds of PDF pages each time
#: was what made an area rule's preview slow. Read only after the access check.
WORDS_CACHE_PAGES = 3000
_WORDS: "OrderedDict[tuple[int, str, int], list]" = OrderedDict()

#: An area on "every page" reads at most this many pages of a document.
AREA_MAX_PAGES = 30
#: Documents whose text layer a preview reads at the same time.
PREVIEW_PARALLEL = 6


def _rename_records() -> tuple[dict, dict]:
    """The template rename's (done, described) — read once per run."""
    from pipelines import title_rename as tr

    try:
        st = tr.load_state(tr.default_state_path())
    except Exception:  # noqa: BLE001
        return {}, {}
    described = {k: v for k, v in st["described"].items() if v.get("v") == tr.DESCRIPTION_VERSION}
    return st["done"], described


async def preview(user: str, rule: fr.Rule, docs: list, fdef, *, sidecar_fn=None,
                  token: str = "") -> Result:
    """What saving `rule` would do — nothing is written. `docs` is the user's
    catalogue (`list_catalogue`, with fields and write permission). With a
    region, `token` reads the PDFs' text layer (cached after the first time)."""
    data = load(user)
    sidecar_fn = sidecar_fn or _load_sidecar
    done, described = _rename_records() if rule.rename else ({}, {})
    res = Result()
    sem = asyncio.Semaphore(PREVIEW_PARALLEL)

    async def words_of(doc, sc):
        async with sem:
            return await page_words(rule, doc, sc, token)

    for start in range(0, len(docs), 200):
        batch = docs[start:start + 200]
        scs = [sidecar_fn(d.id) for d in batch]
        if fr.has_region(rule):
            if token:
                from services import doc_image_service

                await doc_image_service.check_access_many(
                    [d.id for d in batch if rule.in_scope(d)], token)
            words = await asyncio.gather(*(words_of(d, sc) for d, sc in zip(batch, scs)))
        else:
            words = [None] * len(batch)
        for doc, sc, w in zip(batch, scs, words):
            res.plans.append(plan_document(rule, doc, sc, fdef, data, words=w,
                                           titles_done=done, described=described))
        await asyncio.sleep(0)  # a big archive must not freeze the event loop
    return res


async def apply(
    user: str,
    client,
    *,
    rule_ids: list[str] | None = None,
    only_changed: bool = False,
    progress: Callable[[int, int], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    log: Callable[[str], None] | None = None,
) -> Result:
    """Run the user's active rules (or `rule_ids`) over every document the
    user can see, writing with `client` (the user's own).

    `only_changed`: the catch-up after a sync — a document already scanned
    under the rule's revision, whose sidecar did not change since, is skipped."""
    all_rules = [r for r in rules(user) if r.state == fr.ACTIVE]
    if rule_ids is not None:
        all_rules = [r for r in all_rules if r.id in rule_ids]
    res = Result()
    if not all_rules:
        return res
    defs = await client.get_custom_fields()
    docs = await client.list_catalogue()
    data = load(user)
    work: list[tuple[fr.Rule, object, float]] = []
    for rule in all_rules:
        fdef = defs.get(rule.field_id)
        if fdef is None:
            res.errors.append(f"rule {rule.id}: field {rule.field_id} not visible")
            continue
        scanned = data["scanned"].get(rule.id, {})
        for doc in docs:
            mt = _sidecar_mtime(doc.id)
            if only_changed and scanned.get(str(doc.id)) == [rule.rev, mt]:
                continue
            work.append((rule, doc, mt))
    total = len(work)
    done_scans: dict[str, dict[str, list]] = {}
    token = _token(client)
    titles_done, described = _rename_records()
    describer: dict = {}
    for n, (rule, doc, mt) in enumerate(work, 1):
        if should_stop is not None and should_stop():
            break
        fdef = defs[rule.field_id]
        sc = _load_sidecar(doc.id)
        words = await page_words(rule, doc, sc, token) if fr.has_region(rule) else None
        plan = plan_document(rule, doc, sc, fdef, data, words=words,
                             titles_done=titles_done, described=described)
        res.plans.append(plan)
        ok = True
        if plan.action in WRITES:
            ok = await _write(user, client, rule, plan, fdef, res, log)
            if ok:
                data = load(user)
        if ok and plan.title_action == TITLE_RENAME:
            if await _rename(user, client, rule, doc, sc, plan, described, describer, res, log):
                data = load(user)
                titles_done, described = _rename_records()
        elif plan.action == REMOVED and str(rule.field_id) in (data["fills"].get(str(doc.id)) or {}):
            await _tombstone(user, doc.id, rule.field_id)
            data = load(user)
        if plan.action != NO_SIDECAR:
            done_scans.setdefault(rule.id, {})[str(doc.id)] = [rule.rev, mt]
        if progress is not None:
            progress(n, total)
        if n % 100 == 0:
            await _remember_scans(user, done_scans)
            done_scans = {}
            await asyncio.sleep(0)
    await _remember_scans(user, done_scans)
    return res


async def _remember_scans(user: str, scans: dict[str, dict[str, list]]) -> None:
    if not scans:
        return

    def fn(data: dict) -> None:
        for rid, docs in scans.items():
            data["scanned"].setdefault(rid, {}).update(docs)

    await _update(user, fn)


async def _tombstone(user: str, doc_id: int, field_id: int) -> None:
    def fn(data: dict) -> None:
        rec = data["fills"].get(str(doc_id)) or {}
        rec.pop(str(field_id), None)
        if not rec:
            data["fills"].pop(str(doc_id), None)
        data["cleared"].setdefault(str(doc_id), {})[str(field_id)] = _now()

    await _update(user, fn)


async def record_filed(user: str, doc_id: int, fills: list[dict], cleared: list[int]) -> None:
    """What the inbox wrote for the user's rules (docs/inbox-triage-plan.md):
    `fills` — values accepted as the rule found them ({field, value, rule,
    rev}), the rules' own from here on; `cleared` — fields whose found value
    the user took out, never filled again."""
    if not fills and not cleared:
        return

    def fn(data: dict) -> None:
        key = str(doc_id)
        for f in fills:
            data["fills"].setdefault(key, {})[str(f["field"])] = {
                "value": f["value"], "rule": f["rule"], "rev": f["rev"], "at": _now()}
        for fid in cleared:
            data["cleared"].setdefault(key, {})[str(fid)] = _now()

    await _update(user, fn)


async def _write(user: str, client, rule: fr.Rule, plan: Plan, fdef, res: Result, log) -> bool:
    from services.paperless import FieldConflict

    new = ... if plan.action == CLEAR else plan.new
    try:
        await client.update_custom_fields(plan.doc_id, {rule.field_id: new},
                                          expect={rule.field_id: plan.current})
    except FieldConflict:
        res.errors.append(f"#{plan.doc_id}: changed meanwhile — left alone")
        return False
    except Exception as exc:  # noqa: BLE001
        res.failed += 1
        res.errors.append(f"#{plan.doc_id}: {exc}")
        if log:
            log(f"  ✗ #{plan.doc_id}: {exc}")
        return False

    def fn(data: dict) -> None:
        recs = data["fills"].setdefault(str(plan.doc_id), {})
        if plan.action == CLEAR:
            recs.pop(str(rule.field_id), None)
            if not recs:
                data["fills"].pop(str(plan.doc_id), None)
        else:
            recs[str(rule.field_id)] = {"value": plan.new, "rule": rule.id, "rev": rule.rev, "at": _now()}

    await _update(user, fn)
    res.written += 1
    if log:
        log(f"  ✓ #{plan.doc_id}: {plan.action} {plan.new_display}")
    return True


async def _rename(user: str, client, rule: fr.Rule, doc, sidecar, plan: Plan, described: dict,
                  describer: dict, res: Result, log) -> bool:
    """Set the title the rule's template gives. The model is asked for the
    description only now, and only when the template has one and nothing is
    cached (the template rename's cache, shared)."""
    from pipelines import title_rename as tr

    entry = described.get(str(doc.id))
    if needs_description(rule) and entry is None:
        try:
            if "fn" not in describer:
                from services.vision import build_vision_client

                describer["fn"] = build_vision_client(user, _token(client)).describe_for_title
            entry = await tr.describe_document(doc.id, sidecar, describer["fn"])
        except Exception as exc:  # noqa: BLE001
            res.errors.append(f"#{doc.id}: description failed: {exc}")
            return False
        if entry is None:
            return False
    title = rule_title(rule, doc, plan.new_display, entry)
    old = doc.title or ""
    if not title or title == old:
        return False
    try:
        await client.update_document_title(doc.id, title)
    except Exception as exc:  # noqa: BLE001
        res.failed += 1
        res.errors.append(f"#{doc.id}: rename failed: {exc}")
        return False

    def fn(data: dict) -> None:
        data["titles"][str(doc.id)] = {"from": old, "to": title, "rule": rule.id, "at": _now()}

    await _update(user, fn)
    await tr.mark_done(doc.id, old, title)
    try:
        from pipelines.rechunk import after_rename

        await after_rename(doc.id, title)
    except Exception:  # noqa: BLE001 — the chunk header catches up on the next rebuild
        pass
    res.renamed += 1
    if log:
        log(f"  ✓ #{doc.id}: {old} → {title}")
    return True


async def clear_rule_values(user: str, client, rule_id: str) -> int:
    """Take a rule's values off its documents — only those still exactly as
    written (a value the user edited is theirs). Returns how many."""
    rule = next((r for r in rules(user) if r.id == rule_id), None)
    if rule is None:
        return 0
    data = load(user)
    n = 0
    from services.paperless import FieldConflict

    for doc_key, recs in list(data["fills"].items()):
        rec = recs.get(str(rule.field_id))
        if not rec or rec.get("rule") != rule_id:
            continue
        try:
            await client.update_custom_fields(int(doc_key), {rule.field_id: ...},
                                              expect={rule.field_id: rec.get("value")})
            n += 1
        except FieldConflict:
            pass
        except Exception:  # noqa: BLE001
            continue

        def fn(d: dict, k=doc_key) -> None:
            r = d["fills"].get(k) or {}
            r.pop(str(rule.field_id), None)
            if not r:
                d["fills"].pop(k, None)

        await _update(user, fn)
    return n


def user_client(token: str):
    """The client rules write with: the user's own token, the benchmark's test
    documents hidden, no expert scope or source tag — a rule covers every
    document the user can edit."""
    from config.settings import settings
    from services.expert_scope import scoped_client

    if not token:
        raise ValueError("no user token")
    return scoped_client(settings.paperless_url, token, None)


# ── The job: one per user, process-local ─────────────────────────────────────


@dataclass
class Job:
    task: asyncio.Task | None = None
    done: int = 0
    total: int = 0
    running: bool = False
    stop: bool = False
    result: Result | None = None
    error: str = ""
    started: str = ""


_JOBS: dict[str, Job] = {}


def job(user: str) -> Job:
    return _JOBS.setdefault(user, Job())


def start(user: str, client, *, only_changed: bool = False, rule_ids: list[str] | None = None) -> Job:
    """Run the rules in the background. A running job is stopped first — a
    second save means the first one's work is out of date."""
    j = job(user)
    old = j.task
    j.stop = True
    new = Job(started=_now(), running=True)
    _JOBS[user] = new

    async def run() -> None:
        if old is not None and not old.done():
            try:
                await asyncio.wait_for(asyncio.shield(old), timeout=60)
            except Exception:  # noqa: BLE001
                pass

        def prog(d: int, t: int) -> None:
            new.done, new.total = d, t

        try:
            new.result = await apply(user, client, rule_ids=rule_ids, only_changed=only_changed,
                                     progress=prog, should_stop=lambda: new.stop)
        except Exception as exc:  # noqa: BLE001
            new.error = f"{type(exc).__name__}: {exc}"
            print(f"[field-rules] {user}: {new.error}", flush=True)
        finally:
            new.running = False
            if new.result is not None:
                c = new.result.counts()
                print(f"[field-rules] {user}: {new.result.written} written, "
                      f"{new.result.renamed} renamed, {c}", flush=True)

    new.task = asyncio.ensure_future(run())
    return new


async def catch_up_after_sync(current_user: str | None, current_client) -> None:
    """After a sync: every user with active rules gets the documents that are
    new or were read again — the syncing user with their own client, the
    others through their background grant (none → their next sync or rescan)."""
    from services import background_access

    for user in users_with_rules():
        if user == current_user and current_client is not None:
            client = current_client
        else:
            token = background_access.token_for(user)
            if not token:
                continue
            client = user_client(token)
        if job(user).running:
            continue
        start(user, client, only_changed=True)
