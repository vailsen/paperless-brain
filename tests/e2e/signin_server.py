"""A minimal PaperlessBrain for the sign-in end-to-end check
(`tests/e2e/signin_e2e.mjs`): the real login page, passkey routes, Settings and
admin switch, plus a fake Paperless under /fake-paperless that knows two
tokens and one password. No models, no Chroma.

    python tests/e2e/signin_server.py <data dir> <port>

Not collected by pytest (no `test_` prefix): it needs a browser.
"""

import os
import sys
from pathlib import Path

DATA = Path(sys.argv[1]).resolve()
PORT = int(sys.argv[2])
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.chdir(DATA)
os.environ.update({
    "APP_PATH": f"{DATA}/",
    "PAPERLESS_URL": f"http://127.0.0.1:{PORT}/fake-paperless",
    "PAPERLESS_SUPERUSER_TOKEN": "superuser",
    "EMBEDDING_MODEL": "x",
    "CHROMA_PATH": "data/c/",
    "CHROMA_COLLECTION": "c",
    "EXTRACTION_SIDECAR_PATH": "data/e/",
    "THUMB_PATH": "data/t/",
    "STORAGE_SECRET": "e2e-secret",
    "VAULT_ROOT": str(DATA / "vaults"),
    "ADMIN_USERS": "alice",
})

from fastapi import Request  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from nicegui import app, ui  # noqa: E402

import app_ui.auth_routes  # noqa: E402,F401
import app_ui.pages.login  # noqa: E402,F401
import app_ui.pages.settings  # noqa: E402,F401
from app_ui.layout import require_auth  # noqa: E402
from services.session_auth import current, get_session_token  # noqa: E402

TOKENS = {"tok-alice-1": "alice", "tok-bob-1": "bob"}
PASSWORDS = {("alice", "pw-alice"): "tok-alice-1"}


@app.get("/fake-paperless/api/ui_settings/")
async def _ui_settings(request: Request):
    tok = request.headers.get("authorization", "").removeprefix("Token ").strip()
    name = TOKENS.get(tok)
    if not name:
        return JSONResponse({"detail": "Invalid token."}, status_code=401)
    return {"user": {"id": 1, "username": name}, "settings": {}}


@app.post("/fake-paperless/api/token/")
async def _token(request: Request):
    data = await request.json()
    tok = PASSWORDS.get((data.get("username"), data.get("password")))
    if not tok:
        return JSONResponse({"non_field_errors": ["Unable to log in."]}, status_code=400)
    return {"token": tok}


@app.post("/fake-paperless/rotate")
async def _rotate(request: Request):
    """Regenerate a token, as Paperless' "My profile" does."""
    data = await request.json()
    for t, n in list(TOKENS.items()):
        if n == data["user"]:
            TOKENS.pop(t)
    TOKENS[data["token"]] = data["user"]
    return {"ok": True}


MAILS: list[dict] = []


def _fake_mailer() -> None:
    """Mail goes into MAILS instead of an SMTP server."""
    from services import mailer

    mailer.available = lambda: True
    mailer.plain = lambda to, subject, text: {"to": to, "subject": subject, "text": text}

    async def _send(msg):
        MAILS.append(msg)

    mailer.send_message = _send


_fake_mailer()


@app.get("/e2e/last-mail")
async def _last_mail():
    return {**MAILS[-1], "count": len(MAILS)} if MAILS else {"count": 0}


@ui.page("/start")
def _start():
    if not require_auth():
        return
    user, _sid, rec = current()
    ui.label(f"signed-in:{user}").classes("signed-in")
    ui.label(f"method:{(rec or {}).get('method')}")
    ui.label(f"token:{get_session_token()}")
    from app_ui.signin_requests import watch

    watch(user)


ui.run(host="127.0.0.1", port=PORT, storage_secret="e2e-secret", reload=False, show=False,
       title="e2e", session_middleware_kwargs={"max_age": 3600})
