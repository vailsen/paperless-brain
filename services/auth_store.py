"""Who may sign in, and how: one record per user (`data/auth/<user>.json`).

The sign-in methods (docs/passwordless-login-plan.md) all end in the same
place: a *session record* here, pointing at the user's Paperless API token,
which is stored once, sealed, in the user's record. The browser holds only a
session id (in NiceGUI's per-browser storage); `services.session_auth` resolves
it to the token on every request. So:

- a token pasted again (or changed in Paperless) reaches every session at once,
- signing a session out is deleting its record — the browser's copy is then
  worth nothing,
- nothing reusable sits in the browser storage files (`.nicegui/`): the session
  id is stored here only as a hash.

The record holds no secret in clear text but the confirmed email address. The
token is sealed with AES-256-GCM under a key derived from `STORAGE_SECRET`
(own HKDF label), the username bound in, as `background_access` does — it
protects copies and partial leaks of `data/`, not an attacker who also has
`.env`.

**Generations.** `generation` goes up whenever a *different* token is stored
for the user. Passkeys and the email address carry the generation they were set
up under; one below the current one is *pending review* — it signs nobody in
until the user keeps it (`keep_pending`) or it is removed. Sessions of an older
generation simply end. A token is usually replaced because it leaked, and with
it someone could have added their own passkey; see the plan, "Token change".

One writer per file at a time: a per-user thread lock plus an `flock` on the
record's lock file. Reads are cached by the file's mtime and size, since
`get_session_token()` runs on every request.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

try:  # POSIX only; the server and the container are Linux.
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

_INFO = b"pbrain:auth-store:v1"

#: A remembered session ends after this long without use.
REMEMBER_IDLE = timedelta(days=90)
#: A "Not my device" session ends this long after sign-in, used or not.
SHORT_TTL = timedelta(hours=12)
#: Throttle for writing a session's `last_seen`.
_TOUCH_EVERY = timedelta(minutes=5)

_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()
_cache: dict[str, tuple[tuple[int, int], dict]] = {}


# ── Time ─────────────────────────────────────────────────────────────────────


def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(t: datetime | None = None) -> str:
    return (t or now()).isoformat(timespec="seconds")


def parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        t = datetime.fromisoformat(value)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


# ── Files ────────────────────────────────────────────────────────────────────


def _dir() -> Path:
    from config.settings import settings

    return Path(settings.app_path) / "data" / "auth"


def key(username: str) -> str:
    """The file name part for `username`: case-folded (Paperless matches
    usernames without case), anything odd replaced."""
    return re.sub(r"[^a-z0-9._@-]", "_", (username or "").casefold()) or "_"


def _path(username: str) -> Path:
    return _dir() / f"{key(username)}.json"


def _lock_for(username: str) -> threading.RLock:
    k = key(username)
    with _locks_guard:
        lock = _locks.get(k)
        if lock is None:
            lock = _locks[k] = threading.RLock()
        return lock


@contextmanager
def _locked(username: str) -> Iterator[None]:
    lock = _lock_for(username)
    with lock:
        d = _dir()
        d.mkdir(parents=True, exist_ok=True)
        fd = os.open(d / f".{key(username)}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)  # closing releases the flock


def _read_file(username: str) -> dict | None:
    path = _path(username)
    try:
        st = path.stat()
    except OSError:
        _cache.pop(key(username), None)
        return None
    sig = (st.st_mtime_ns, st.st_size)
    hit = _cache.get(key(username))
    if hit and hit[0] == sig:
        return hit[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    _cache[key(username)] = (sig, data)
    return data


def _write_file(username: str, data: dict) -> None:
    path = _path(username)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    _cache.pop(key(username), None)


def load(username: str) -> dict | None:
    """The user's record (a copy is not made: do not change it — use `update`)."""
    if not username:
        return None
    return _read_file(username)


def update(username: str, fn: Callable[[dict], Any]) -> Any:
    """Read the record, let `fn` change it in place, write it back — all under
    the user's lock. `fn` gets {} when the user has no record yet; a record
    left empty is not written. Returns what `fn` returns."""
    with _locked(username):
        data = json.loads(json.dumps(_read_file(username) or {}))
        result = fn(data)
        if data:
            _write_file(username, data)
        return result


def delete_user(username: str) -> None:
    with _locked(username):
        try:
            _path(username).unlink()
        except FileNotFoundError:
            pass
        _cache.pop(key(username), None)


def all_usernames() -> list[str]:
    out = []
    try:
        files = sorted(_dir().glob("*.json"))
    except OSError:
        return out
    for f in files:
        try:
            name = json.loads(f.read_text(encoding="utf-8")).get("username")
        except (OSError, ValueError):
            continue
        if name:
            out.append(name)
    return out


# ── Sealing the token ────────────────────────────────────────────────────────


def _key() -> bytes:
    from config.settings import settings

    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_INFO).derive(
        settings.storage_secret.encode()
    )


def _aad(username: str) -> bytes:
    return _INFO + b"|" + key(username).encode()


def seal(token: str, username: str) -> str:
    nonce = os.urandom(12)
    ct = AESGCM(_key()).encrypt(nonce, token.encode(), _aad(username))
    return base64.urlsafe_b64encode(nonce + ct).decode("ascii")


def unseal(sealed: str, username: str) -> str:
    """The token, or "" (tampered, copied to another name, STORAGE_SECRET changed)."""
    try:
        raw = base64.urlsafe_b64decode(sealed.encode("ascii"))
        return AESGCM(_key()).decrypt(raw[:12], raw[12:], _aad(username)).decode()
    except (InvalidTag, ValueError, TypeError):
        return ""


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def from_b64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


# ── Users and tokens ─────────────────────────────────────────────────────────


def canonical(username: str) -> str:
    """The spelling `username` already has in this app, else as given.

    Paperless matches usernames without case, but this app keys a user's
    preferences, vault, history and credentials by the exact string the old
    login page was typed with. A token names the user as Paperless spells it;
    an existing record or stored preferences win, so nobody's data is orphaned
    by a capital letter."""
    if not username:
        return ""
    rec = load(username)
    if rec and rec.get("username"):
        return rec["username"]
    try:
        from nicegui import app as ng_app

        for name in (ng_app.storage.general.get("user_prefs") or {}):
            if isinstance(name, str) and name.casefold() == username.casefold():
                return name
    except Exception:  # noqa: BLE001 — outside the app (tests, a script)
        pass
    return username


def store_token(username: str, token: str, *, keep_sid: str = "") -> str:
    """Store `token` for `username`. Returns "new" (first record), "same" (the
    stored token), or "changed" (a different one — the generation goes up and
    everything set up under the old one is pending review).

    `keep_sid`: the session that is pasting the new token. It carries on under
    the new token (its `needs_token` cleared), and so does the passkey it
    signed in with — that passkey cannot be an attacker's: only someone with
    the new token gets this far."""
    keep_hash = hash_secret(keep_sid) if keep_sid else ""

    def _fn(d: dict) -> str:
        if not d:
            d.update(
                v=1,
                username=username,
                user_handle=b64url(secrets.token_bytes(16)),
                created=iso(),
                generation=1,
                passkeys=[],
                sessions=[],
                email=None,
            )
            d["token"] = seal(token, username)
            d["token_checked"] = iso()
            d["token_invalid"] = None
            return "new"
        old = unseal(d.get("token", ""), d.get("username") or username)
        d["token_checked"] = iso()
        d["token_invalid"] = None
        if old == token:
            for s in d.get("sessions") or []:
                if keep_hash and s.get("id_hash") == keep_hash:
                    s["needs_token"] = False
            return "same"
        d["token"] = seal(token, d.get("username") or username)
        d["generation"] = int(d.get("generation") or 1) + 1
        gen = d["generation"]
        # Sessions of the old token end; passkeys and the email address wait
        # for the user's review (`pending`).
        kept = []
        for s in d.get("sessions") or []:
            if keep_hash and s.get("id_hash") == keep_hash:
                s["generation"] = gen
                s["needs_token"] = False
                for p in d.get("passkeys") or []:
                    if s.get("passkey_id") and p.get("id") == s["passkey_id"]:
                        p["generation"] = gen
                kept.append(s)
        d["sessions"] = kept
        d.pop("email_code", None)
        return "changed"

    return update(username, _fn)


def token_of(username: str) -> str:
    rec = load(username)
    if not rec or rec.get("token_invalid"):
        return ""
    return unseal(rec.get("token", ""), rec.get("username") or username)


def mark_token_checked(username: str, ok: bool) -> None:
    """Paperless answered for the stored token: accepted, or rejected (401/403)."""

    def _fn(d: dict) -> None:
        if not d:
            return
        d["token_checked"] = iso()
        if ok:
            d["token_invalid"] = None
        elif not d.get("token_invalid"):
            d["token_invalid"] = iso()

    update(username, _fn)


def user_by_handle(handle: str) -> str:
    """The username whose WebAuthn user handle this is, or ""."""
    if not handle:
        return ""
    for name in all_usernames():
        rec = load(name)
        if rec and secrets.compare_digest(str(rec.get("user_handle", "")), handle):
            return name
    return ""


# ── Sessions ─────────────────────────────────────────────────────────────────


def _session_expired(s: dict, at: datetime) -> bool:
    if s.get("kind") == "short":
        exp = parse(s.get("expires"))
        return exp is None or at >= exp
    seen = parse(s.get("last_seen")) or parse(s.get("created"))
    return seen is None or at - seen >= REMEMBER_IDLE


def new_session(
    username: str,
    *,
    remember: bool,
    method: str,
    user_agent: str = "",
    ip: str = "",
    passkey_id: str = "",
    needs_token: bool = False,
) -> str:
    """Create a session; returns its id (only the hash is stored).

    `needs_token`: the user proved who they are, but Paperless rejected the
    stored token — this session can do nothing but paste the new one."""
    sid = secrets.token_urlsafe(32)
    t = now()

    def _fn(d: dict) -> None:
        if not d:
            raise KeyError(username)
        d.setdefault("sessions", [])
        d["sessions"] = [s for s in d["sessions"] if not _session_expired(s, t)]
        d["sessions"].append({
            "id_hash": hash_secret(sid),
            "kind": "remember" if remember else "short",
            "method": method,
            # Only a remembered session approves another device's sign-in.
            "trusted": bool(remember),
            "created": iso(t),
            "last_seen": iso(t),
            "expires": iso(t + SHORT_TTL) if not remember else None,
            "user_agent": (user_agent or "")[:300],
            "ip": (ip or "")[:64],
            "generation": int(d.get("generation") or 1),
            "passkey_id": passkey_id or "",
            "needs_token": bool(needs_token),
        })

    update(username, _fn)
    return sid


def session(username: str, sid: str) -> dict | None:
    """The live session record for `sid`, or None (unknown, expired, of an
    older token)."""
    rec = load(username)
    if not rec or not sid:
        return None
    h = hash_secret(sid)
    gen = int(rec.get("generation") or 1)
    t = now()
    for s in rec.get("sessions") or []:
        if secrets.compare_digest(s.get("id_hash", ""), h):
            if _session_expired(s, t) or int(s.get("generation") or 0) < gen:
                return None
            return s
    return None


def touch(username: str, sid: str) -> None:
    """Note the session's use — at most every few minutes."""
    s = session(username, sid)
    if not s:
        return
    seen = parse(s.get("last_seen"))
    if seen and now() - seen < _TOUCH_EVERY:
        return
    h = hash_secret(sid)

    def _fn(d: dict) -> None:
        for x in d.get("sessions") or []:
            if x.get("id_hash") == h:
                x["last_seen"] = iso()

    update(username, _fn)


def end_session(username: str, id_hash: str) -> None:
    def _fn(d: dict) -> None:
        if d:
            d["sessions"] = [s for s in d.get("sessions") or [] if s.get("id_hash") != id_hash]

    update(username, _fn)


def end_other_sessions(username: str, keep_sid: str) -> int:
    keep = hash_secret(keep_sid) if keep_sid else ""

    def _fn(d: dict) -> int:
        before = len(d.get("sessions") or [])
        d["sessions"] = [s for s in d.get("sessions") or [] if s.get("id_hash") == keep]
        return before - len(d["sessions"])

    return update(username, _fn) if load(username) else 0


def live_sessions(username: str) -> list[dict]:
    rec = load(username)
    if not rec:
        return []
    gen = int(rec.get("generation") or 1)
    t = now()
    return [
        s for s in rec.get("sessions") or []
        if not _session_expired(s, t) and int(s.get("generation") or 0) >= gen
    ]


# ── Passkeys ─────────────────────────────────────────────────────────────────


def passkeys(username: str, *, include_pending: bool = False) -> list[dict]:
    rec = load(username)
    if not rec:
        return []
    gen = int(rec.get("generation") or 1)
    return [
        p for p in rec.get("passkeys") or []
        if include_pending or int(p.get("generation") or 0) >= gen
    ]


def find_passkey(username: str, credential_id: str) -> dict | None:
    for p in passkeys(username, include_pending=True):
        if secrets.compare_digest(p.get("id", ""), credential_id):
            return p
    return None


def add_passkey(username: str, entry: dict) -> None:
    def _fn(d: dict) -> None:
        if not d:
            raise KeyError(username)
        entry["generation"] = int(d.get("generation") or 1)
        d.setdefault("passkeys", [])
        d["passkeys"] = [p for p in d["passkeys"] if p.get("id") != entry["id"]] + [entry]

    update(username, _fn)


def passkey_used(username: str, credential_id: str, sign_count: int) -> None:
    def _fn(d: dict) -> None:
        for p in d.get("passkeys") or []:
            if p.get("id") == credential_id:
                p["sign_count"] = int(sign_count)
                p["last_used"] = iso()

    update(username, _fn)


def rename_passkey(username: str, credential_id: str, name: str) -> None:
    def _fn(d: dict) -> None:
        for p in d.get("passkeys") or []:
            if p.get("id") == credential_id:
                p["name"] = (name or "").strip()[:60] or p.get("name", "")

    update(username, _fn)


def remove_passkey(username: str, credential_id: str) -> None:
    def _fn(d: dict) -> None:
        d["passkeys"] = [p for p in d.get("passkeys") or [] if p.get("id") != credential_id]

    update(username, _fn)


# ── Email address ────────────────────────────────────────────────────────────


def email(username: str, *, include_pending: bool = False) -> str:
    """The confirmed address codes go to, or "" (none, or pending review)."""
    rec = load(username)
    e = (rec or {}).get("email") or {}
    if not e.get("address"):
        return ""
    if not include_pending and int(e.get("generation") or 0) < int(rec.get("generation") or 1):
        return ""
    return e["address"]


def set_email(username: str, address: str) -> None:
    def _fn(d: dict) -> None:
        d["email"] = {"address": address, "confirmed": iso(), "generation": int(d.get("generation") or 1)}
        d.pop("email_pending", None)

    update(username, _fn)


def remove_email(username: str) -> None:
    def _fn(d: dict) -> None:
        d["email"] = None
        d.pop("email_pending", None)
        d.pop("email_code", None)

    update(username, _fn)


# ── Review after a token change ──────────────────────────────────────────────


def pending(username: str) -> dict:
    """What was set up under an older token and waits for the user's review:
    {"passkeys": [...], "email": "addr" | ""}."""
    rec = load(username)
    if not rec:
        return {"passkeys": [], "email": ""}
    gen = int(rec.get("generation") or 1)
    pks = [p for p in rec.get("passkeys") or [] if int(p.get("generation") or 0) < gen]
    e = rec.get("email") or {}
    old_email = e.get("address", "") if e.get("address") and int(e.get("generation") or 0) < gen else ""
    return {"passkeys": pks, "email": old_email}


def keep_pending(username: str, *, passkey_ids: list[str], keep_email: bool) -> None:
    """The review's answer: keep what is named, remove the rest of what was pending."""
    keep = set(passkey_ids)

    def _fn(d: dict) -> None:
        gen = int(d.get("generation") or 1)
        out = []
        for p in d.get("passkeys") or []:
            if int(p.get("generation") or 0) >= gen:
                out.append(p)
            elif p.get("id") in keep:
                p["generation"] = gen
                out.append(p)
        d["passkeys"] = out
        e = d.get("email") or {}
        if e.get("address") and int(e.get("generation") or 0) < gen:
            if keep_email:
                e["generation"] = gen
            else:
                d["email"] = None

    update(username, _fn)
