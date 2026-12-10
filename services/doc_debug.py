"""Debug mode: everything PaperlessBrain keeps about one document, as a zip.

An admin switch (`enabled`, global, in the admin area) adds a button to the
document dialog; `/api/admin/doc-debug/{id}` (`app_ui/doc_debug_routes.py`)
answers with `build_bundle`. Admins only, and only for a document the admin's
own Paperless token can open — sidecars have no access control of their own.

What is in it (the PDF is not — Paperless has it):

- ``sidecar.json``      the extraction (`{EXTRACTION_SIDECAR_PATH}/{id}.json`)
- ``chunks.json``       the active index's chunks of the document, text and
                        metadata exactly as embedded (no vectors: large, unreadable)
- ``thumbnail.jpg``     `{THUMB_PATH}/{id}.jpg`
- ``ingest_hint.json``  its entry in `data/ingest_hints.json`, if any
- ``title_rename.json`` its entries in `data/title_renames.json`, if any
- ``action_review.json`` the deadline curator's verdicts on its actions, if any
- ``field_rules.json``  per user: field values a rule wrote, removals, scans
- ``cross_refs.json``   what the cross-reference index links it to
- ``manifest.json``     versions and counts, so the first questions are answered
                        before anything is opened

The page render cache (`data/image_cache/{id}`) stays out: it is derived and
rebuilt on demand.
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path

SETTING_KEY = "debug_mode"


def enabled() -> bool:
    from werkbank.settings_store import get

    return get(SETTING_KEY) == "1"


def set_enabled(on: bool) -> None:
    from werkbank.settings_store import set_value

    set_value(SETTING_KEY, "1" if on else "")


def _json(data) -> bytes:
    return json.dumps(data, indent=2, ensure_ascii=False, default=str).encode("utf-8")


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _title_rename_entries(doc_id: int) -> dict:
    from pipelines import title_rename

    path = title_rename.default_state_path()
    if not path.exists():
        return {}
    state = title_rename.load_state(path)
    return {section: entries[str(doc_id)]
            for section, entries in state.items()
            if isinstance(entries, dict) and str(doc_id) in entries}


def _field_rule_entries(doc_id: int) -> dict:
    """Per user: what field rules wrote to this document (values and title),
    what the user removed, and under which rule revisions it was scanned."""
    from pipelines import field_fill

    out: dict = {}
    d = field_fill._dir()
    if not d.is_dir():
        return out
    key = str(doc_id)
    for path in sorted(d.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        entry = {k: data.get(k, {}).get(key) for k in ("fills", "cleared", "titles")
                 if key in data.get(k, {})}
        scans = {rid: docs[key] for rid, docs in (data.get("scanned") or {}).items() if key in docs}
        if scans:
            entry["scanned"] = scans
        if entry:
            out[data.get("user") or path.stem] = entry
    return out


def _action_verdicts(extr_path: str, doc_id: int) -> dict:
    from services import action_review

    prefix = f"{doc_id}:"
    return {k: v for k, v in action_review.load_verdicts(extr_path).items() if k.startswith(prefix)}


async def _chunks(doc_id: int) -> list[dict]:
    from services.clients import chroma

    items = await chroma.get(where={"paperless_id": {"$eq": int(doc_id)}})
    out = [{"id": it["id"], "metadata": it.get("metadata"), "text": it.get("document")} for it in items]

    def _order(c: dict):
        m = c.get("metadata") or {}
        return (m.get("chunk_index", 0) if isinstance(m.get("chunk_index"), int) else 0, c["id"])

    return sorted(out, key=_order)


async def build_bundle(doc_id: int) -> bytes:
    """The zip for ``doc_id``. The caller has checked admin and access."""
    from config.extraction_rules.base import PROMPT_VERSION
    from config.version import __version__
    from services import embedding_registry, ingest_hints
    from services.clients import cross_ref_index, sidecar_service, thumbnail_service
    from services.sidecar_service import is_outdated

    doc_id = int(doc_id)
    extr_path = str(sidecar_service.extr_path)   # APP_PATH / EXTRACTION_SIDECAR_PATH
    sidecar = _read_json(Path(extr_path) / f"{doc_id}.json")
    thumb = Path(thumbnail_service.thumb_path) / f"{doc_id}.jpg"
    hint = (ingest_hints._load(ingest_hints.default_path()).get(str(doc_id)) or None)
    renames = _title_rename_entries(doc_id)
    verdicts = _action_verdicts(extr_path, doc_id)
    field_rules = _field_rule_entries(doc_id)
    try:
        related = cross_ref_index.get_related(doc_id)
    except Exception:  # noqa: BLE001 — an index not built yet: nothing related
        related = []
    try:
        chunks = await _chunks(doc_id)
        chunk_error = ""
    except Exception as exc:  # noqa: BLE001 — the rest of the bundle is still worth having
        chunks, chunk_error = [], str(exc)
    try:
        model = embedding_registry.active_model()
        model_info = {"id": model.get("id"), "name": model.get("name")}
    except Exception:  # noqa: BLE001
        model_info = {}

    headers = sorted({(c.get("metadata") or {}).get("header") for c in chunks} - {None}, key=str)
    manifest = {
        "document_id": doc_id,
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "app_version": __version__,
        "prompt_version_current": PROMPT_VERSION,
        "prompt_version_sidecar": (sidecar or {}).get("prompt_version") if isinstance(sidecar, dict) else None,
        "sidecar_outdated": is_outdated(sidecar, PROMPT_VERSION) if isinstance(sidecar, dict) else None,
        "embedding_model": model_info,
        "chunks": len(chunks),
        "chunk_header_versions": headers,
        "files": [],
    }
    if chunk_error:
        manifest["chunks_error"] = chunk_error

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        def put(name: str, data: bytes) -> None:
            zf.writestr(name, data)
            manifest["files"].append(name)

        if sidecar is not None:
            put("sidecar.json", _json(sidecar))
        put("chunks.json", _json(chunks))
        if thumb.is_file():
            put("thumbnail.jpg", thumb.read_bytes())
        if hint:
            put("ingest_hint.json", _json(hint))
        if renames:
            put("title_rename.json", _json(renames))
        if verdicts:
            put("action_review.json", _json(verdicts))
        if field_rules:
            put("field_rules.json", _json(field_rules))
        if related:
            put("cross_refs.json", _json(related))
        zf.writestr("manifest.json", _json(manifest))
    return buf.getvalue()
