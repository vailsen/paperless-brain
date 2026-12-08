"""GET /api/admin/doc-debug/{doc_id} — the debug bundle of one document (zip).

Admins only, debug mode on, and a document the admin's own Paperless token can
open (`doc_image_service._visible_doc`, the check every document route makes).
Anything else answers 404, as the other document routes do.
"""

from fastapi import Response
from nicegui import app as ng_app

from services import doc_debug, doc_image_service
from services.admin import current_is_admin
from services.session_auth import get_session_token


@ng_app.get("/api/admin/doc-debug/{doc_id}")
async def doc_debug_bundle(doc_id: int):
    if not doc_debug.enabled() or not current_is_admin():
        return Response(status_code=404)
    try:
        token = get_session_token()
    except Exception:  # no session context
        token = ""
    if await doc_image_service._visible_doc(doc_id, token) is None:
        return Response(status_code=404)
    data = await doc_debug.build_bundle(doc_id)
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="paperlessbrain-doc-{int(doc_id)}-debug.zip"',
            "Cache-Control": "private, no-store",
        },
    )
