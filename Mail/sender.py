"""
Sends an e-mail over SMTP with the same mailbox as the poller
(GMAIL_ADDRESS + GMAIL_APP_PASSWORD from .env).

    send(to, subject, body, in_reply_to="") -> Message-ID of the sent e-mail

SMTP server: SMTP_HOST / SMTP_PORT in .env. Default from IMAP_HOST:
imap.gmail.com -> smtp.gmail.com, imap.gmx.net -> mail.gmx.net, port 587
(STARTTLS). GMX: in the GMX settings "POP3/IMAP Abruf" must be allowed,
the same as for reading.

Only the tool mail_send (Agent/tools/mail_tools.py) calls it, after a
human approved the e-mail (Governance rule outgoing_mail). Tests replace
the function with set_transport().
"""

import os
import smtplib
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Callable

from config.load_variables import GMAIL_ADDRESS, GMAIL_APP_PASSWORD, IMAP_HOST


def smtp_host() -> str:
    if os.getenv("SMTP_HOST"):
        return os.environ["SMTP_HOST"]
    if "gmx" in IMAP_HOST:
        return "mail.gmx.net"
    return IMAP_HOST.replace("imap.", "smtp.", 1)


def build_message(to: str, subject: str, body: str, in_reply_to: str = "") -> EmailMessage:
    message = EmailMessage()
    message["From"] = GMAIL_ADDRESS
    message["To"] = to
    message["Subject"] = subject
    message["Date"] = formatdate(localtime=True)
    domain = GMAIL_ADDRESS.split("@")[-1] if "@" in GMAIL_ADDRESS else None
    message["Message-ID"] = make_msgid(domain=domain)
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
        message["References"] = in_reply_to
    message.set_content(body)
    return message


def _smtp(message: EmailMessage) -> None:
    if not (GMAIL_ADDRESS and GMAIL_APP_PASSWORD):
        raise RuntimeError("Mailbox not configured (GMAIL_ADDRESS / GMAIL_APP_PASSWORD in .env).")
    port = int(os.getenv("SMTP_PORT") or 587)
    if port == 465:
        with smtplib.SMTP_SSL(smtp_host(), port, timeout=20) as smtp:
            smtp.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
            smtp.send_message(message)
    else:
        with smtplib.SMTP(smtp_host(), port, timeout=20) as smtp:
            smtp.starttls()
            smtp.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
            smtp.send_message(message)


_transport: Callable[[EmailMessage], None] = _smtp


def set_transport(transport=None) -> None:
    """Tests: replace the SMTP call."""
    global _transport
    _transport = transport or _smtp


def send(to: str, subject: str, body: str, in_reply_to: str = "") -> str:
    message = build_message(to, subject, body, in_reply_to)
    _transport(message)
    return message["Message-ID"]
