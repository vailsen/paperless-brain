"""Email notifications through the one system mailbox (architecture §7.2).

Sending is `services/mailer.py` (plain SMTP in a thread), shared with the
sign-in codes; this module builds the notification messages.

Send-only, like push: title, urgency and one link to the finding, where the
answers are. Nothing reads the mailbox — replies were parsed once (IMAP) and
that moved the user's own mail; removed 2026-10-27.
"""

from __future__ import annotations

import html
import logging
from email.message import EmailMessage
from email.utils import formatdate

from proactive.notify import Notification

log = logging.getLogger("proactive.email")



def from_domain() -> str:
    from services import mailer

    return mailer.from_domain()


def message_id(finding_id: str = "") -> str:
    from services import mailer

    return mailer.message_id(finding_id)


def build(to: str, n: Notification, *, full_text: bool) -> EmailMessage:
    from config.proactive import proactive_settings

    body = n.body_full if full_text and n.body_full else n.body_short
    msg = EmailMessage()
    msg["From"] = proactive_settings().smtp_from
    msg["To"] = to
    msg["Subject"] = n.title
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = message_id(n.finding_id)
    msg["Auto-Submitted"] = "auto-generated"

    # The body already holds the link (`notify.compose`); in HTML it is clickable.
    msg.set_content(body)
    lines = []
    for line in body.splitlines():
        esc = html.escape(line)
        if n.link and line == n.link:
            esc = f'<a href="{esc}">{esc}</a>'
        lines.append(esc)
    msg.add_alternative(f"<html><body><p>{'<br>'.join(lines)}</p></body></html>", subtype="html")
    return msg


def plain(to: str, subject: str, text: str) -> EmailMessage:
    from services import mailer

    return mailer.plain(to, subject, text)


def _send_sync(msg: EmailMessage) -> None:
    from services import mailer

    mailer.send_sync(msg)


async def send_message(msg: EmailMessage) -> None:
    from services import mailer

    await mailer.send_message(msg)


async def send(to: str, n: Notification, *, full_text: bool) -> str:
    """Send; returns the Message-ID used."""
    msg = build(to, n, full_text=full_text)
    await send_message(msg)
    return msg["Message-ID"]
