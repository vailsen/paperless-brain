"""Benchmark cases, per-user snapshots, runs and results (SQLite, papersage.db).

- A **case** is a question with structured expectations (`expect`): facts the
  answer must state, facts it must not state, documents (and pages) it must
  cite, words it should use, or that it must say the archive has no answer.
  `owner = ''` is an admin case (synthetic or on a real document); a user's own
  case has their name. A case is shown to a user only if they can open every
  document it expects (`cases_for`).
- A **snapshot** freezes, per user, the document ids their first run saw.
  Every later run sees exactly those (`services.test_docs.run_ids`), so a new
  upload does not change the next result. When one of them is gone, every run
  of that user is invalid and the next run starts a new snapshot (`epoch`).
- **Runs** are keyed by the model id the backend is asked for
  (`model_id`, e.g. `qwen3:27b`), not the display name, which a user may rename.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from config.settings import settings

_DB_PATH = Path(settings.app_path) / "data" / "papersage.db"
_ready: set[str] = set()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _migrate(conn: sqlite3.Connection) -> None:
    if str(_DB_PATH) in _ready:
        return
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS bench_cases (
        case_id TEXT PRIMARY KEY, owner TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'real',
        set_key TEXT NOT NULL DEFAULT '', category TEXT NOT NULL DEFAULT '', question TEXT NOT NULL,
        expect TEXT NOT NULL DEFAULT '{}', enabled INTEGER NOT NULL DEFAULT 1,
        created_at TEXT, updated_at TEXT);
    CREATE TABLE IF NOT EXISTS bench_docs (
        doc_key TEXT PRIMARY KEY, doc_id INTEGER NOT NULL, title TEXT, installed_at TEXT);
    CREATE TABLE IF NOT EXISTS bench_snapshots (
        user TEXT PRIMARY KEY, ids TEXT NOT NULL, epoch INTEGER NOT NULL, created_at TEXT);
    CREATE TABLE IF NOT EXISTS bench_runs (
        run_id TEXT PRIMARY KEY, user TEXT NOT NULL, epoch INTEGER NOT NULL,
        model_name TEXT, model_id TEXT NOT NULL, backend TEXT, host TEXT, temperature REAL,
        embedding TEXT, app_version TEXT, status TEXT NOT NULL, invalid INTEGER NOT NULL DEFAULT 0,
        n_cases INTEGER NOT NULL DEFAULT 0, error TEXT,
        started_at TEXT, finished_at TEXT);
    CREATE INDEX IF NOT EXISTS bench_runs_user ON bench_runs(user, started_at);
    CREATE TABLE IF NOT EXISTS bench_results (
        run_id TEXT NOT NULL, case_id TEXT NOT NULL, case_version TEXT, score REAL NOT NULL,
        passed INTEGER NOT NULL, ttft_ms INTEGER, total_ms INTEGER, in_tokens INTEGER,
        out_tokens INTEGER, tool_calls INTEGER, rounds INTEGER, answer TEXT, details TEXT,
        error TEXT, created_at TEXT, PRIMARY KEY (run_id, case_id));
    """)
    # What a run sent and what the model brought (`runner._settings`); older runs
    # have only `temperature`.
    if "settings" not in {r[1] for r in conn.execute("PRAGMA table_info(bench_runs)")}:
        conn.execute("ALTER TABLE bench_runs ADD COLUMN settings TEXT")
    # Repeats of one model and setting share a batch; the ranking shows the mean
    # of the latest batch (a run without one is a batch of its own).
    if "batch" not in {r[1] for r in conn.execute("PRAGMA table_info(bench_runs)")}:
        conn.execute("ALTER TABLE bench_runs ADD COLUMN batch TEXT")
    # Loading time: the first request after every model was unloaded (runner
    # `_cold_load`); NULL where nothing could be unloaded (a cloud model).
    if "load_ms" not in {r[1] for r in conn.execute("PRAGMA table_info(bench_runs)")}:
        conn.execute("ALTER TABLE bench_runs ADD COLUMN load_ms INTEGER")
    # Speeds (runner `_one`): output tokens and the time spent writing them
    # (after each round's first token), prompt tokens the server evaluated and
    # the time to each round's first token. NULL on older results: no speed.
    have = {r[1] for r in conn.execute("PRAGMA table_info(bench_results)")}
    for col in ("gen_tokens", "gen_ms", "prefill_tokens", "prefill_ms"):
        if col not in have:
            conn.execute(f"ALTER TABLE bench_results ADD COLUMN {col} INTEGER")
    _ready.add(str(_DB_PATH))


@contextmanager
def _conn() -> Iterator[sqlite3.Connection]:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(_DB_PATH, check_same_thread=False, timeout=15)
    conn.row_factory = sqlite3.Row
    _migrate(conn)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# ── Cases ────────────────────────────────────────────────────────────────────

EXPECT_KEYS = ("facts", "forbidden", "docs", "keywords", "must_refuse")


def clean_expect(raw: dict | None) -> dict:
    raw = raw or {}

    def strs(key: str) -> list[str]:
        return [s for s in (" ".join(str(x).split()) for x in raw.get(key) or []) if s]

    docs = []
    for d in raw.get("docs") or []:
        try:
            doc = {"id": int(d["id"] if isinstance(d, dict) else d)}
        except (TypeError, ValueError, KeyError):
            continue
        page = d.get("page") if isinstance(d, dict) else None
        if page:
            try:
                doc["page"] = int(page)
            except (TypeError, ValueError):
                pass
        if doc["id"] not in {x["id"] for x in docs}:
            docs.append(doc)
    return {"facts": strs("facts"), "forbidden": strs("forbidden"), "docs": docs,
            "keywords": strs("keywords"), "must_refuse": bool(raw.get("must_refuse"))}


def version(case: dict) -> str:
    blob = json.dumps([case.get("question", ""), clean_expect(case.get("expect"))], sort_keys=True)
    return hashlib.sha1(blob.encode()).hexdigest()[:10]


def _case(row: sqlite3.Row) -> dict:
    c = dict(row)
    c["expect"] = clean_expect(json.loads(c.get("expect") or "{}"))
    c["enabled"] = bool(c["enabled"])
    c["version"] = version(c)
    return c


def list_cases(owner: str | None = None) -> list[dict]:
    """All cases, or one owner's ('' = the admin's)."""
    with _conn() as c:
        if owner is None:
            rows = c.execute("SELECT * FROM bench_cases ORDER BY set_key DESC, category, created_at").fetchall()
        else:
            rows = c.execute("SELECT * FROM bench_cases WHERE owner = ? ORDER BY set_key DESC, category, created_at",
                             (owner,)).fetchall()
    return [_case(r) for r in rows]


def get_case(case_id: str) -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM bench_cases WHERE case_id = ?", (case_id,)).fetchone()
    return _case(row) if row else None


def doc_ids(cases: list[dict]) -> set[int]:
    return {d["id"] for case in cases for d in case["expect"]["docs"]}


def cases_for(user: str, readable: set[int], *, enabled_only: bool = True) -> list[dict]:
    """The admin's cases plus the user's own, each only if the user can open
    every document it expects (`readable`)."""
    out = []
    for case in list_cases():
        if case["owner"] not in ("", user):
            continue
        if enabled_only and not case["enabled"]:
            continue
        if all(d["id"] in readable for d in case["expect"]["docs"]):
            out.append(case)
    return out


def save_case(case: dict) -> str:
    """Insert or update; returns the case id. The caller checks who may."""
    cid = case.get("case_id") or uuid.uuid4().hex[:12]
    question = " ".join(str(case.get("question") or "").split())
    if not question:
        raise ValueError("question")
    expect = json.dumps(clean_expect(case.get("expect")), ensure_ascii=False)
    now = _now()
    with _conn() as c:
        c.execute(
            "INSERT INTO bench_cases (case_id, owner, kind, set_key, category, question, expect, enabled,"
            " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(case_id) DO UPDATE SET"
            " kind=excluded.kind, set_key=excluded.set_key, category=excluded.category,"
            " question=excluded.question, expect=excluded.expect, enabled=excluded.enabled,"
            " updated_at=excluded.updated_at",
            (cid, case.get("owner", ""), case.get("kind", "real"), case.get("set_key", ""),
             " ".join(str(case.get("category") or "").split())[:60], question, expect,
             1 if case.get("enabled", True) else 0, now, now))
    return cid


def delete_case(case_id: str) -> None:
    with _conn() as c:
        c.execute("DELETE FROM bench_cases WHERE case_id = ?", (case_id,))


# ── Installed test documents (the shipped set) ───────────────────────────────

def installed_docs() -> dict[str, int]:
    with _conn() as c:
        return {r["doc_key"]: r["doc_id"] for r in c.execute("SELECT doc_key, doc_id FROM bench_docs")}


def set_installed_doc(key: str, doc_id: int, title: str) -> None:
    with _conn() as c:
        c.execute("INSERT INTO bench_docs (doc_key, doc_id, title, installed_at) VALUES (?,?,?,?)"
                  " ON CONFLICT(doc_key) DO UPDATE SET doc_id=excluded.doc_id, title=excluded.title,"
                  " installed_at=excluded.installed_at", (key, int(doc_id), title, _now()))


# ── Snapshots ────────────────────────────────────────────────────────────────

def snapshot(user: str) -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM bench_snapshots WHERE user = ?", (user,)).fetchone()
    if not row:
        return None
    return {"ids": set(json.loads(row["ids"])), "epoch": row["epoch"], "created_at": row["created_at"]}


def _epoch(c: sqlite3.Connection, user: str) -> int:
    row = c.execute("SELECT MAX(epoch) FROM (SELECT epoch FROM bench_snapshots WHERE user = ?"
                    " UNION ALL SELECT epoch FROM bench_runs WHERE user = ?)", (user, user)).fetchone()
    return int(row[0] or 0)


def new_snapshot(user: str, ids: set[int]) -> dict:
    with _conn() as c:
        epoch = _epoch(c, user) + 1
        c.execute("INSERT INTO bench_snapshots (user, ids, epoch, created_at) VALUES (?,?,?,?)"
                  " ON CONFLICT(user) DO UPDATE SET ids=excluded.ids, epoch=excluded.epoch,"
                  " created_at=excluded.created_at", (user, json.dumps(sorted(ids)), epoch, _now()))
    return snapshot(user)  # type: ignore[return-value]


def invalidate(user: str) -> int:
    """A snapshot document is gone: every run of this user is invalid, the
    snapshot is dropped. Returns the number of runs marked."""
    with _conn() as c:
        n = c.execute("UPDATE bench_runs SET invalid = 1 WHERE user = ? AND invalid = 0", (user,)).rowcount
        c.execute("DELETE FROM bench_snapshots WHERE user = ?", (user,))
    return n


# ── Runs and results ─────────────────────────────────────────────────────────

def create_run(user: str, epoch: int, *, model_name: str, model_id: str, backend: str, host: str,
               temperature: float | None, embedding: str, app_version: str, n_cases: int,
               settings: dict | None = None, batch: str = "") -> str:
    rid = uuid.uuid4().hex[:12]
    with _conn() as c:
        c.execute("INSERT INTO bench_runs (run_id, user, epoch, model_name, model_id, backend, host, temperature,"
                  " embedding, app_version, status, n_cases, started_at, settings, batch)"
                  " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (rid, user, epoch, model_name, model_id, backend, host, temperature, embedding,
                   app_version, "running", n_cases, _now(), json.dumps(settings) if settings else None,
                   batch or None))
    return rid


def batch_of(run: dict) -> str:
    """The repeats a run belongs to (`create_run(batch=…)`); itself when none."""
    return run.get("batch") or run["run_id"]


def run_settings(run: dict) -> dict:
    """{"sent", "think", "max_output_tokens", "model_defaults"} of a run. A run
    from before the snapshot sent the temperature it recorded (0.3 by default)."""
    try:
        st = json.loads(run.get("settings") or "null")
    except (TypeError, ValueError):
        st = None
    if isinstance(st, dict):
        return st
    t = run.get("temperature")
    return {"sent": {"temperature": t} if t is not None else {}, "legacy": True}


def series_key(run: dict) -> str:
    """One row of the ranking: the model *with* the settings it ran with, so two
    temperatures of one model are two entries, never one blurred row."""
    st = run_settings(run)
    sent = st.get("sent") or {}
    fp = json.dumps([sorted(sent.items()), st.get("think")], default=str)
    return f"{run.get('model_id', '')}|{fp}"


def update_run(run_id: str, **fields) -> None:
    allowed = {"status", "error", "finished_at", "n_cases", "invalid", "load_ms"}
    fields = {k: v for k, v in fields.items() if k in allowed}
    if not fields:
        return
    with _conn() as c:
        c.execute(f"UPDATE bench_runs SET {', '.join(f'{k} = ?' for k in fields)} WHERE run_id = ?",
                  (*fields.values(), run_id))


def get_run(run_id: str) -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM bench_runs WHERE run_id = ?", (run_id,)).fetchone()
    return dict(row) if row else None


def delete_run(run_id: str) -> None:
    with _conn() as c:
        c.execute("DELETE FROM bench_results WHERE run_id = ?", (run_id,))
        c.execute("DELETE FROM bench_runs WHERE run_id = ?", (run_id,))


# A test that no longer exists (retired, deleted) counts in no aggregate: old
# runs and new ones are compared over the same tests, times included.
_LIVE_CASE = "x.case_id IN (SELECT case_id FROM bench_cases)"


def runs(user: str) -> list[dict]:
    """The user's runs, newest first, each with its aggregate over the tests
    that still exist."""
    with _conn() as c:
        rows = c.execute(
            "SELECT r.*, COUNT(x.case_id) AS done, AVG(x.score) AS score, SUM(x.passed) AS passed,"
            " SUM(x.total_ms) AS sum_ms, SUM(x.out_tokens) AS out_tokens, SUM(x.in_tokens) AS in_tokens,"
            " SUM(x.tool_calls) AS tool_calls,"
            " SUM(x.gen_tokens) AS gen_tokens, SUM(x.gen_ms) AS gen_ms,"
            " SUM(x.prefill_tokens) AS prefill_tokens, SUM(x.prefill_ms) AS prefill_ms,"
            " SUM(CASE WHEN x.error IS NOT NULL AND x.error != '' THEN 1 ELSE 0 END) AS errors"
            f" FROM bench_runs r LEFT JOIN bench_results x ON x.run_id = r.run_id AND {_LIVE_CASE}"
            " WHERE r.user = ? GROUP BY r.run_id ORDER BY r.started_at DESC", (user,)).fetchall()
        times = {}
        for r in c.execute("SELECT x.run_id, x.total_ms, x.ttft_ms FROM bench_results x JOIN bench_runs r"
                           f" ON r.run_id = x.run_id WHERE r.user = ? AND {_LIVE_CASE}", (user,)):
            times.setdefault(r["run_id"], []).append((r["total_ms"] or 0, r["ttft_ms"] or 0))
    out = []
    for row in rows:
        d = dict(row)
        t = sorted(x[0] for x in times.get(d["run_id"], []))
        f = sorted(x[1] for x in times.get(d["run_id"], []) if x[1])
        d["median_ms"] = t[len(t) // 2] if t else 0
        # Completion time: every test's answer added up — the warm-up and the
        # judge's pass after the run are not in it.
        d["total_ms"] = sum(t)
        d["median_ttft_ms"] = f[len(f) // 2] if f else 0
        d["times_ms"], d["ttfts_ms"] = t, f  # pooled over a batch's repeats
        d["series"] = series_key(d)
        out.append(d)
    return out


def running_run() -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM bench_runs WHERE status = 'running' ORDER BY started_at DESC").fetchone()
    return dict(row) if row else None


def reset_stale_runs() -> int:
    """At start: a run that was running when the process ended is stopped —
    continuing it is the user's decision (each case costs model calls)."""
    with _conn() as c:
        return c.execute("UPDATE bench_runs SET status = 'stopped' WHERE status = 'running'").rowcount


def add_result(run_id: str, case_id: str, r: dict) -> None:
    with _conn() as c:
        c.execute(
            "INSERT OR REPLACE INTO bench_results (run_id, case_id, case_version, score, passed, ttft_ms, total_ms,"
            " in_tokens, out_tokens, tool_calls, rounds, answer, details, error, created_at,"
            " gen_tokens, gen_ms, prefill_tokens, prefill_ms)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, case_id, r.get("case_version", ""), float(r.get("score") or 0.0), 1 if r.get("passed") else 0,
             int(r.get("ttft_ms") or 0), int(r.get("total_ms") or 0), int(r.get("in_tokens") or 0),
             int(r.get("out_tokens") or 0), int(r.get("tool_calls") or 0), int(r.get("rounds") or 0),
             r.get("answer", ""), json.dumps(r.get("details") or {}, ensure_ascii=False), r.get("error") or "",
             _now(), int(r.get("gen_tokens") or 0), int(r.get("gen_ms") or 0), int(r.get("prefill_tokens") or 0),
             int(r.get("prefill_ms") or 0)))


def update_score(run_id: str, case_id: str, score: float, passed: bool, details: dict) -> None:
    """A stored answer scored again (`runner.rescore`); nothing else changes."""
    with _conn() as c:
        c.execute("UPDATE bench_results SET score = ?, passed = ?, details = ? WHERE run_id = ? AND case_id = ?",
                  (float(score), 1 if passed else 0, json.dumps(details, ensure_ascii=False), run_id, case_id))


def set_override(run_id: str, case_id: str, passed: bool) -> None:
    """The user's decision on an answer scored below 100: "Mark as correct" (score 1, passed)
    or undo it (the code's score again). Kept in `details` so a rescore keeps it."""
    with _conn() as c:
        row = c.execute("SELECT score, passed, details FROM bench_results WHERE run_id = ? AND case_id = ?",
                        (run_id, case_id)).fetchone()
        if not row:
            return
        d = json.loads(row["details"] or "{}")
        if passed and not d.get("override"):
            d["override"] = "pass"
            d["code_score"], d["code_passed"] = row["score"], bool(row["passed"])
            score, ok = 1.0, True
        elif not passed and d.get("override"):
            d.pop("override")
            score, ok = float(d.pop("code_score", row["score"])), bool(d.pop("code_passed", False))
        else:
            return
        c.execute("UPDATE bench_results SET score = ?, passed = ?, details = ? WHERE run_id = ? AND case_id = ?",
                  (score, 1 if ok else 0, json.dumps(d, ensure_ascii=False), run_id, case_id))


def results(run_id: str) -> list[dict]:
    with _conn() as c:
        rows = c.execute(f"SELECT * FROM bench_results x WHERE run_id = ? AND {_LIVE_CASE} ORDER BY created_at",
                         (run_id,)).fetchall()
    out = []
    for row in rows:
        d = dict(row)
        d["details"] = json.loads(d.get("details") or "{}")
        d["passed"] = bool(d["passed"])
        out.append(d)
    return out


def done_case_ids(run_id: str) -> set[str]:
    with _conn() as c:
        return {r[0] for r in c.execute("SELECT case_id FROM bench_results WHERE run_id = ?", (run_id,))}
