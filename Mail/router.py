"""
Mail router: every supplier e-mail goes to the process it belongs to,
or starts a new process. (Invoices with PDF keep their own way through
Mail/invoice_service.py; see Mail/poller.py.)

    route(mail)        one e-mail: sender check, store, assign, hand over
    deliver_pending()  retries e-mails whose process was busy

Assignment, in this order (the first hit wins, match_reason says which):
1. document number in subject or text (PUR-ORD-..., MAT-MR-..., MAT-PRE-...,
   ACC-PINV-..., ACC-PAY-...) of a document a process created
   (services/process_documents.py)
2. answer to an earlier e-mail of a process (In-Reply-To / References)
3. same sender and same subject (without "Re:", "AW:") as an earlier
   e-mail of a process (same conversation)
4. nothing found -> a new process "E-Mail: <subject>" (autonomy level
   MAIL_NEW_PROCESS_LEVEL, default L2)

Only senders in MAIL_ALLOWED_SENDERS (default: INVOICE_ALLOWED_SENDERS)
are processed; others are stored as "ignored" without text, the agent
never sees them.

Hand-over (services/process_trigger.py): the chat of the process gets a
message "Neue E-Mail von ... (Mail-ID n)" and the agent starts a run. The
agent reads the e-mail itself with mail_read. A busy process or an open
approval: the e-mail stays "matched" and is handed over at the next poll.
"""

import re
from typing import Any, Callable

from Mail import mail_store
from Mail.mailbox import IncomingMail
from config.load_variables import MAIL_ALLOWED_SENDERS, MAIL_NEW_PROCESS_LEVEL
from services import process_documents


DOCTYPES = {
    "PUR-ORD": "Purchase Order",
    "MAT-MR": "Material Request",
    "MAT-PRE": "Purchase Receipt",
    "ACC-PINV": "Purchase Invoice",
    "ACC-PAY": "Payment Entry",
    # selling and production: e.g. a payment notice naming the sales invoice
    "SAL-QTN": "Quotation",
    "SAL-ORD": "Sales Order",
    "MAT-DN": "Delivery Note",
    "ACC-SINV": "Sales Invoice",
    "MFG-WO": "Work Order",
    "MAT-STE": "Stock Entry",
}
DOCUMENT_PATTERN = re.compile(
    r"\b(" + "|".join(sorted(DOCTYPES, key=len, reverse=True)) + r")-(\d{4})-(\d{3,6})\b", re.I)
MAX_BODY = 20000


def sender_role(sender: str) -> str:
    """'Kunde <name>' / 'Lieferant <name>' when the address belongs to a customer or
    supplier in ERPNext (email_id), else ''. Fail-soft: no ERPNext -> ''."""
    try:
        from Agent.tools import erpnext_client as client
        for doctype, label in (("Customer", "Kunde"), ("Supplier", "Lieferant")):
            rows = client.get_list(doctype, [["email_id", "=", sender]], ["name"], 1)
            if rows:
                return f"{label} {rows[0]['name']}"
    except Exception as exc:                      # mail must not get lost because of ERPNext
        print(f"mail router: sender lookup failed: {type(exc).__name__}: {exc}")
    return ""


def process_description(mail: IncomingMail, role: str = "") -> str:
    """Description of a process started by an e-mail: sender, role, start of the text.
    The playbook selection (keywords) reads it, e.g. 'Kunde' / 'Bistro' -> Verkauf."""
    text = " ".join((mail.body or "").split())[:300]
    who = f"{role} ({mail.sender})" if role else mail.sender
    return f"Von {who}: {text}" if text else f"Von {who}"


def _create_process(mail: IncomingMail) -> str:
    from services.process_service import ProcessService
    subject = (mail.subject or "(ohne Betreff)").strip()
    return ProcessService.create_process(f"E-Mail: {subject}"[:80],
                                         process_description(mail, sender_role(mail.sender)),
                                         MAIL_NEW_PROCESS_LEVEL,  origin="mail",)


def _deliver_default(process_id: str, message: str, source: str) -> str:
    from services.process_trigger import deliver
    return deliver(process_id, message, source)


_create: Callable[[IncomingMail], str] = _create_process
_deliver_to: Callable[[str, str, str], str] = _deliver_default


def set_hooks(create=None, deliver=None) -> None:
    """Tests: replace process creation and hand-over."""
    global _create, _deliver_to
    _create = create or _create_process
    _deliver_to = deliver or _deliver_default


# ------------------------------------------------------------ assignment

def document_numbers(text: str) -> list[tuple[str, str]]:
    """[(doctype, name)] of all ERPNext document numbers in a text, in order."""
    found = []
    for match in DOCUMENT_PATTERN.finditer(text or ""):
        prefix = match.group(1).upper()
        name = f"{prefix}-{match.group(2)}-{match.group(3)}"
        if (DOCTYPES[prefix], name) not in found:
            found.append((DOCTYPES[prefix], name))
    return found


def find_process(mail: IncomingMail) -> tuple[str | None, str]:
    """(process_id, match_reason); process_id None if nothing fits."""

    for doctype, name in document_numbers(f"{mail.subject}\n{mail.body}"):
        process_id = process_documents.find_process(doctype, name)
        if process_id:
            return process_id, f"document {name}"

    store = mail_store.get_backend()
    for reference in [mail.in_reply_to, *reversed(mail.references)]:
        if reference:
            earlier = store.by_message_id(reference)
            if earlier and earlier.get("process_id"):
                return earlier["process_id"], f"reply to {reference}"

    earlier = store.latest_in_thread(mail.sender, mail.subject)
    if earlier:
        return earlier["process_id"], "same conversation (sender and subject)"

    return None, ""


# ------------------------------------------------------------ one e-mail

def agent_message(row: dict[str, Any]) -> str:
    """Chat message that hands the e-mail to the agent (the text is read with mail_read)."""
    return (f"📩 Neue E-Mail von {row['sender']} (Mail-ID {row['id']}): „{row.get('subject') or ''}“\n"
            "Lies sie mit mail_read, prüfe, was das für diesen Vorgang bedeutet, und handle.")


def route(mail: IncomingMail, allowed_senders: list[str] | None = None) -> str:
    """Handles one (non-invoice) e-mail and returns its status."""

    store = mail_store.get_backend()
    if not mail.message_id or store.exists(mail.message_id):
        return "duplicate"

    allowed = MAIL_ALLOWED_SENDERS if allowed_senders is None else allowed_senders
    if "*" not in allowed and mail.sender not in allowed:     # "*" = every sender (demo)
        store.add({"message_id": mail.message_id, "sender": mail.sender, "subject": mail.subject,
                   "status": "ignored", "error": f"Absender {mail.sender} ist nicht freigegeben."})
        return "ignored"

    process_id, reason = find_process(mail)
    if not process_id:
        process_id, reason = _create(mail), "new process"

    row = {
        "message_id": mail.message_id, "sender": mail.sender, "subject": mail.subject,
        "body": (mail.body or "")[:MAX_BODY], "in_reply_to": mail.in_reply_to or None,
        "attachments": mail.attachment_names or [name for name, _ in mail.attachments],
        "process_id": process_id, "status": "matched", "match_reason": reason,
    }
    row["id"] = store.add(row)
    if not row["id"]:
        return "duplicate"                         # another poll round has this e-mail
    return _deliver(row)


def store_invoice_mail(mail: IncomingMail, status: str) -> None:
    """Invoice e-mails are handled by the invoice flow; kept here for mail_search."""
    if status in ("duplicate", "rejected_sender") or mail_store.get_backend().exists(mail.message_id):
        return
    mail_store.get_backend().add({
        "message_id": mail.message_id, "sender": mail.sender, "subject": mail.subject,
        "body": (mail.body or "")[:MAX_BODY], "in_reply_to": mail.in_reply_to or None,
        "attachments": mail.attachment_names or [name for name, _ in mail.attachments],
        "status": "invoice", "match_reason": f"invoice flow: {status}",
    })


def _deliver(row: dict[str, Any]) -> str:
    """Hands a matched e-mail to its process. Returns the new status."""

    store = mail_store.get_backend()
    if not store.claim(row["message_id"], ("matched",), "delivering"):
        return "duplicate"

    try:
        outcome = _deliver_to(row["process_id"], agent_message(row), "mail")
    except Exception as exc:
        print(f"Mail router: {row['message_id']} not handed over ({type(exc).__name__}: {exc})")
        outcome = "error"

    if outcome == "delivered":
        store.claim(row["message_id"], ("delivering",), "delivered")
        return "delivered"
    store.claim(row["message_id"], ("delivering",), "matched")      # next poll tries again
    return "matched"


def deliver_pending() -> None:
    """Retries e-mails whose process was busy or waited for an approval."""
    for row in mail_store.get_backend().with_status("matched"):
        _deliver(row)
