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

Not in the sidecar: a re-ingest rewrites it (the reason `title_renames.json`
lives outside too). Always written with the rule owner's own token, never the
superuser's — it would write into documents the owner cannot see.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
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
    for k in ("fills", "cleared", "scanned"):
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


def _current(doc, field_id: int) -> object:
    for fv in getattr(doc, "custom_fields", None) or []:
        if fv.field_id == field_id:
            return None if fv.empty else fv.value
    return None


def plan_document(rule: fr.Rule, doc, sidecar: dict | None, fdef, data: dict) -> Plan:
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
    elif not sidecar:
        if ours:  # keep what is there until the document is read again
            return Plan(action=SAME, new=current, reason="not analysed yet", **base)
        return Plan(action=NO_SIDECAR, reason="not analysed yet", **base)
    else:
        decision = fr.decide(rule, fr.candidates(rule, sidecar, title=doc.title or ""))

    if decision.outcome != fr.FOUND:
        action = CLEAR if ours else (AMBIGUOUS if decision.outcome == fr.AMBIGUOUS else NO_MATCH)
        return Plan(action=action, reason=decision.reason, evidence=decision.evidence,
                    competitors=decision.values if decision.outcome == fr.AMBIGUOUS else [], **base)
    text = decision.value if rule.takes == fr.TAKES_ALL else decision.values[0]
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
    failed: int = 0
    errors: list[str] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for p in self.plans:
            out[p.action] = out.get(p.action, 0) + 1
        return out


async def preview(user: str, rule: fr.Rule, docs: list, fdef, *, sidecar_fn=None) -> Result:
    """What saving `rule` would do — nothing is written. `docs` is the user's
    catalogue (`list_catalogue`, with fields and write permission)."""
    data = load(user)
    sidecar_fn = sidecar_fn or _load_sidecar
    res = Result()
    for i, doc in enumerate(docs):
        res.plans.append(plan_document(rule, doc, sidecar_fn(doc.id), fdef, data))
        if i % 200 == 199:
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
    for n, (rule, doc, mt) in enumerate(work, 1):
        if should_stop is not None and should_stop():
            break
        fdef = defs[rule.field_id]
        plan = plan_document(rule, doc, _load_sidecar(doc.id), fdef, data)
        res.plans.append(plan)
        if plan.action in WRITES:
            ok = await _write(user, client, rule, plan, fdef, res, log)
            if ok:
                data = load(user)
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
                print(f"[field-rules] {user}: {new.result.written} written, {c}", flush=True)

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
