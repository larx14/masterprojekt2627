"""
Reads new e-mails from the mailbox (IMAP: Gmail, GMX, ...): sender,
subject, text, PDF attachments and the reference to earlier e-mails
(In-Reply-To). Invoices go to Mail/invoice_service.py, all other
supplier e-mails to Mail/router.py.

Gmail: IMAP with an app password (Google account -> Security ->
2-step verification -> App passwords). Address and password in .env:
GMAIL_ADDRESS, GMAIL_APP_PASSWORD.

fetch_new() returns the e-mails of the last days that were not processed
yet (public.inbound_invoices), read or unread, and changes nothing in the
mailbox.
"""

import email
import html
import imaplib
import re
from datetime import date, timedelta
from dataclasses import dataclass, field
from email.header import decode_header, make_header
from email.utils import parseaddr

from config.load_variables import GMAIL_ADDRESS, GMAIL_APP_PASSWORD, IMAP_FOLDER, IMAP_HOST


@dataclass
class IncomingMail:
    message_id: str
    sender: str                      # e-mail address, lower case
    subject: str
    attachments: list[tuple[str, bytes]] = field(default_factory=list)   # (filename, pdf bytes)
    body: str = ""                   # plain text (HTML is turned into text)
    in_reply_to: str = ""            # Message-ID this e-mail answers
    references: list[str] = field(default_factory=list)
    attachment_names: list[str] = field(default_factory=list)   # all attachments, not only PDFs


def configured() -> bool:
    return bool(GMAIL_ADDRESS and GMAIL_APP_PASSWORD)


def _text(value) -> str:
    try:
        return str(make_header(decode_header(value or "")))
    except Exception:
        return value or ""


def _decoded(part) -> str:
    payload = part.get_payload(decode=True) or b""
    return payload.decode(part.get_content_charset() or "utf-8", errors="replace")


def html_to_text(value: str) -> str:
    value = re.sub(r"(?is)<(script|style).*?</\1>", " ", value)
    value = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>", "\n", value)
    value = html.unescape(re.sub(r"<[^>]+>", " ", value))
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", value)).strip()


def parse_message(raw: bytes, fallback_id: str = "") -> IncomingMail:
    message = email.message_from_bytes(raw)
    attachments, names, plain, rich = [], [], [], []
    for part in message.walk():
        if part.is_multipart():
            continue
        filename = _text(part.get_filename() or "")
        disposition = (part.get("Content-Disposition") or "").lower()
        is_pdf = part.get_content_type() == "application/pdf" or filename.lower().endswith(".pdf")
        if filename or "attachment" in disposition:
            names.append(filename or part.get_content_type())
            if is_pdf and part.get_payload(decode=True):
                attachments.append((filename or "rechnung.pdf", part.get_payload(decode=True)))
        elif part.get_content_type() == "text/plain":
            plain.append(_decoded(part))
        elif part.get_content_type() == "text/html":
            rich.append(html_to_text(_decoded(part)))

    references = (message.get("References") or "").split()
    return IncomingMail(
        message_id=(message.get("Message-ID") or fallback_id).strip(),
        sender=parseaddr(message.get("From") or "")[1].lower(),
        subject=_text(message.get("Subject")),
        attachments=attachments,
        body="\n".join(plain).strip() or "\n".join(rich).strip(),
        in_reply_to=(message.get("In-Reply-To") or "").strip(),
        references=references,
        attachment_names=names,
    )


def fetch_new(is_known, days: int = 3, limit: int = 50) -> list[IncomingMail]:
    """
    E-mails of the last days that were not processed yet (is_known(message_id)
    is False). Read or unread does not matter: an invoice that someone opened
    in the web mailer is still processed. Nothing is changed in the mailbox
    (BODY.PEEK). The inbox table prevents double processing.
    """

    if not configured():
        return []

    since = (date.today() - timedelta(days=days)).strftime("%d-%b-%Y")
    mails = []
    with imaplib.IMAP4_SSL(IMAP_HOST) as imap:
        imap.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
        imap.select(IMAP_FOLDER, readonly=True)
        status, data = imap.search(None, "SINCE", since)
        if status != "OK":
            return []

        for number in data[0].split()[-limit:]:
            status, parts = imap.fetch(number, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
            if status != "OK" or not parts or not isinstance(parts[0], tuple):
                continue
            header = email.message_from_bytes(parts[0][1])
            message_id = (header.get("Message-ID") or f"imap-{number.decode()}").strip()
            if is_known(message_id):
                continue

            status, parts = imap.fetch(number, "(BODY.PEEK[])")
            if status == "OK" and parts and isinstance(parts[0], tuple):
                mails.append(parse_message(parts[0][1], fallback_id=message_id))
    return mails
