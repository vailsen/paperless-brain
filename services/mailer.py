"""The system mailbox: plain SMTP, send-only.

One account for the whole app (`SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`,
`SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` in `.env`). Proactive notifications
and sign-in codes both send through it. The keys are parsed by
`config.proactive.ProactiveSettings` as before — reading them is not proactive
work, so sign-in codes work with `PROACTIVE_ENABLED=false` too.

`smtplib` in a thread: a handful of messages a day does not justify a new
dependency, and it does STARTTLS, SSL and plain alike.
"""

from __future__ import annotations

import asyncio
import secrets
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, parseaddr


def _cfg():
    from config.proactive import proactive_settings

    return proactive_settings()


def available() -> bool:
    """An SMTP server and a sender address are configured."""
    cfg = _cfg()
    return bool(cfg.smtp_host and cfg.smtp_from)


def from_domain() -> str:
    addr = parseaddr(_cfg().smtp_from)[1]
    return addr.rpartition("@")[2] or "paperlessbrain.local"


def message_id(prefix: str = "msg") -> str:
    return f"<{prefix or 'msg'}.{secrets.token_hex(6)}@{from_domain()}>"


def plain(to: str, subject: str, text: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = _cfg().smtp_from
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = message_id()
    msg["Auto-Submitted"] = "auto-generated"
    msg.set_content(text)
    return msg


def send_sync(msg: EmailMessage) -> None:
    cfg = _cfg()
    if not available():
        raise RuntimeError("email is not configured")
    ctx = ssl.create_default_context()
    if cfg.smtp_security == "ssl":
        server = smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, context=ctx, timeout=30)
    else:
        server = smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=30)
    with server:
        if cfg.smtp_security == "starttls":
            server.starttls(context=ctx)
        if cfg.smtp_user:
            server.login(cfg.smtp_user, cfg.smtp_password)
        server.send_message(msg)


async def send_message(msg: EmailMessage) -> None:
    await asyncio.to_thread(send_sync, msg)
