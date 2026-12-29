"""What one inbox card holds, without UI: the user's choices over an analysis,
and the `Choice` they become (`pipelines/inbox.py`).

Values are keys: "" nothing, "id:5" an existing object, "new:Name" a new one.
A field the user touched keeps their value when the rest of the analysis
arrives; every other field follows the analysis.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pipelines import inbox as pipe
from services import inbox_triage as tri

SINGLE = tri.SINGLE
NO_ACCESS = {"view": {"users": [], "groups": []}, "change": {"users": [], "groups": []}}


def key_of(oid: int | None) -> str:
    return "" if oid is None else f"id:{oid}"


def option_key(o: dict) -> str:
    """The card's key of an analysis option (its own key holds the normalised name)."""
    return key_of(o["id"]) if o["id"] is not None else f"new:{o['name']}"


def value_of(key: str) -> int | str | None:
    if key.startswith("id:"):
        return int(key[3:])
    return key[4:] if key.startswith("new:") else None


def is_new(key: str) -> bool:
    return key.startswith("new:")


def clean_permissions(perms: dict | None) -> dict:
    perms = perms or {}
    return {k: {w: sorted(int(i) for i in (perms.get(k) or {}).get(w) or []) for w in ("users", "groups")}
            for k in ("view", "change")}


def remembered_access(pref, me: int | None) -> dict | None:
    """A stored "Remember these settings"; the user's own ownership is kept as
    "me", never as an id."""
    if not isinstance(pref, dict) or "owner" not in pref:
        return None
    owner = pref["owner"]
    return {"owner": me if owner == "me" else owner, "permissions": clean_permissions(pref.get("permissions"))}


def access_pref(access: dict, me: int | None) -> dict:
    owner = access.get("owner")
    return {"owner": "me" if owner is not None and owner == me else owner,
            "permissions": clean_permissions(access.get("permissions"))}


@dataclass
class Draft:
    doc: object
    skip_tags: set[int]                       # the no-ingest tag: never shown, always removed
    rec: dict | None = None
    values: dict[str, str] = field(default_factory=dict)
    date: str = ""
    tags: list[str] = field(default_factory=list)
    #: {field id: {"text": as typed, "value": API value of the found one or None}}
    rules: dict[int, str] = field(default_factory=dict)
    touched: set[str] = field(default_factory=set)
    #: What the document has now, and what the user made of it (None: not loaded).
    access_now: dict | None = None
    access: dict | None = None
    new_access: dict = field(default_factory=lambda: {"owner": None, "permissions": clean_permissions(None)})

    def __post_init__(self) -> None:
        self.current = {"correspondent": key_of(self.doc.correspondent_id),
                        "document_type": key_of(self.doc.document_type_id),
                        "storage_path": key_of(self.doc.storage_path_id)}
        self.current_date = self.doc.created.date().isoformat()
        self.current_tags = [key_of(i) for i in self.doc.tag_ids if i not in self.skip_tags]
        self.fill(self.rec)

    def options(self, fld: str) -> list[dict]:
        return ((self.rec or {}).get("fields") or {}).get(fld, {}).get("options") or []

    def similar(self, fld: str) -> list[int]:
        return ((self.rec or {}).get("fields") or {}).get(fld, {}).get("similar") or []

    def _pick(self, fld: str) -> dict | None:
        pick = ((self.rec or {}).get("fields") or {}).get(fld, {}).get("pick")
        return next((o for o in self.options(fld) if o["key"] == pick), None) if pick else None

    def fill(self, rec: dict | None) -> None:
        """Take an analysis over, but for what the user already touched."""
        self.rec = rec
        for fld in SINGLE:
            if fld not in self.touched:
                o = self._pick(fld)
                self.values[fld] = option_key(o) if o else self.current[fld]
        if "date" not in self.touched:
            o = self._pick("date")
            self.date = o["name"] if o else self.current_date
        if "tags" not in self.touched:
            picks = set((((rec or {}).get("fields") or {}).get("tags") or {}).get("picks") or [])
            self.tags = self.current_tags + [option_key(o) for o in self.options("tags") if o["key"] in picks]
        for row in self.rows():
            if f"rule:{row['field']}" not in self.touched:
                self.rules[row["field"]] = row["display"] if row["status"] == pipe.FOUND else ""

    def drop_option(self, fld: str, key: str) -> None:
        """The user turned a suggestion down."""
        f = self.rec["fields"][fld]
        gone = next((o for o in f["options"] if o["key"] == key), None)
        if gone is None:
            return
        f["options"] = [o for o in f["options"] if o["key"] != key]
        k = option_key(gone) if fld != "date" else gone["name"]
        if fld == "tags":
            f["picks"] = [p for p in f["picks"] if p != key]
            self.tags = [t for t in self.tags if t != k]
        else:
            if f["pick"] == key:
                f["pick"] = ""
            if fld == "date" and self.date == k:
                self.date = self.current_date
            elif fld != "date" and self.values[fld] == k:
                self.values[fld] = self.current[fld]
        self.touched.add(fld)

    # ── field rules ───────────────────────────────────────────────────────────

    def rows(self) -> list[dict]:
        """Every rule's finding, whatever the rule's scope."""
        return (self.rec or {}).get("rules") or []

    def active_rows(self) -> list[dict]:
        """The findings of rules whose scope fits what the card holds."""
        def oid(fld: str) -> int | None:
            v = value_of(self.values.get(fld, ""))
            return v if isinstance(v, int) else None

        tags = {v for t in self.tags if isinstance(v := value_of(t), int)}
        return [r for r in self.rows()
                if pipe.rule_applies(r, self.doc, oid("correspondent"), oid("document_type"), tags)]

    def split_rows(self, rows: list[dict]) -> tuple[list[dict], list[dict]]:
        """(what has a value or needs a decision, the rest the card folds away)."""
        shown = [r for r in rows if r["status"] not in (pipe.NONE, pipe.LATER) or self.rules.get(r["field"])]
        return shown, [r for r in rows if r not in shown]

    # ── the result ────────────────────────────────────────────────────────────

    def new_names(self) -> list[str]:
        return [k[4:] for k in [*(self.values[f] for f in SINGLE), *self.tags] if is_new(k)]

    def access_changed(self) -> bool:
        return self.access is not None and self.access_now is not None and self.access != self.access_now

    def agreed(self) -> bool:
        """May go with "Accept all that agree"."""
        return (not self.touched and self.rec is not None and tri.all_agree(self.rec)
                and all(r["status"] not in (pipe.AMBIGUOUS, pipe.UNFIT) for r in self.active_rows())
                and not self.new_names() and not self.access_changed())

    def choice(self, defs: dict) -> pipe.Choice:
        """Raises `field_rules.Unfit` (with the field's name) for a typed value
        the field cannot hold."""
        from services import field_rules as fr

        tags = [value_of(t) for t in self.tags]
        c = pipe.Choice(
            correspondent=value_of(self.values["correspondent"]),
            document_type=value_of(self.values["document_type"]),
            storage_path=value_of(self.values["storage_path"]),
            created=self.date if self.date != self.current_date else "",
            tags=tags, tags_removed={value_of(t) for t in self.current_tags} - set(tags),
            access=self.access if self.access_changed() else None, new_access=self.new_access)
        for row in self.active_rows():
            fid, fdef = row["field"], defs.get(row["field"])
            if fdef is None or row["status"] in (pipe.SET, pipe.LATER):
                continue
            text = (self.rules.get(fid) or "").strip()
            if row["status"] == pipe.FOUND and text == row["display"]:
                c.fields[fid] = row["value"]
                c.fills.append({"field": fid, "value": row["value"], "rule": row["rule"], "rev": row["rev"]})
            elif not text:
                if row["status"] == pipe.FOUND:
                    c.cleared.append(fid)   # found and taken out: the rule stays away
                continue
            else:
                hit = next((v for v in row["values"] if v["display"] == text), None)
                try:
                    c.fields[fid] = hit["value"] if hit else fr.to_api(text, fdef)
                except fr.Unfit as exc:
                    raise fr.Unfit(f"{row['name']}: {exc}") from exc
            c.fields_seen[fid] = None
        return c
