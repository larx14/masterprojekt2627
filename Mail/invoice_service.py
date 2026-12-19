"""
Incoming invoice e-mail -> the process that waits for it.

    process_mail(mail)     one e-mail: sender check, parse, assign, deliver
    deliver_pending()      retry invoices whose process was busy
    take_parked_invoice()  event source for the waiting point (Agent/waiting.py)

Assignment: the Purchase Order number on the invoice ->
services/process_documents.py -> process (= LangGraph thread). Nothing
is guessed: no number, no process -> status "unmatched" (a human looks).

Delivery: only if the process waits for the invoice right now
(AgentService.waits_for). Otherwise the invoice is parked and the
waiting point takes it when the process gets there. The e-mail text
never reaches the agent, only the parsed invoice fields.
"""

import threading
from typing import Any, Callable

from Agent.waiting import register_event_source
from Mail import invoice_inbox
from Mail.invoice_parser import InvoiceFormatError, parse_invoice_pdf
from Mail.mailbox import IncomingMail
from config.load_variables import INVOICE_ALLOWED_SENDERS
from services import process_documents
from services.activity_service import ActivityService
from autonomy import kill_switch


EVENT = "invoice_received"

# Runs the waiting process with the invoice (default: in a background
# thread, like a chat message). Tests replace it.
Runner = Callable[[str, dict[str, Any], str], None]


def _run_in_background(process_id: str, value: dict[str, Any], announcement: str) -> None:
    from services.chat_service import ChatService
    threading.Thread(
        target=ChatService.run_event,
        args=(process_id, EVENT, value, announcement),
        daemon=True,
    ).start()


_runner: Runner = _run_in_background


def set_runner(runner: Runner) -> None:
    global _runner
    _runner = runner


def _waits_for_invoice(process_id: str) -> bool:
    from services.agent_service import AgentService
    return AgentService.waits_for(process_id, EVENT)


CHANNEL_TEXT = {"email": "per E-Mail", "portal": "über das Bestellportal"}


def _channel(invoice: dict[str, Any]) -> str:
    return CHANNEL_TEXT.get(invoice.get("channel") or "email", "per E-Mail")


def event_value(invoice: dict[str, Any]) -> dict[str, Any]:
    """What the waiting point gets (Agent/nodes/event_wait_node.py)."""
    return {
        "source": invoice.get("channel") or "email",
        "text": f"Rechnung {invoice['bill_no']} von {invoice['supplier']} {_channel(invoice)} erhalten",
        "event_data": invoice,
    }


def announcement(invoice: dict[str, Any]) -> str:
    total = f"{invoice['total']:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return (f"Die Rechnung {invoice['bill_no']} von {invoice['supplier']} über {total} € "
            f"ist {_channel(invoice)} eingegangen. Ich buche sie jetzt.")


# ------------------------------------------------------------ one e-mail

def process_mail(mail: IncomingMail, allowed_senders: list[str] | None = None) -> str:
    """Handles one e-mail and returns its status (see Mail/invoice_inbox.py)."""

    inbox = invoice_inbox.get_backend()
    if not mail.message_id or inbox.exists(mail.message_id):
        return "duplicate"

    row: dict[str, Any] = {"message_id": mail.message_id, "sender": mail.sender,
                           "subject": mail.subject}
    allowed = INVOICE_ALLOWED_SENDERS if allowed_senders is None else allowed_senders

    if mail.sender not in allowed:
        inbox.add({**row, "status": "rejected_sender",
                   "error": f"Absender {mail.sender} ist nicht freigegeben."})
        return "rejected_sender"

    invoice, errors, filename = None, [], None
    for filename, pdf in mail.attachments:
        try:
            invoice = parse_invoice_pdf(pdf)
            break
        except InvoiceFormatError as exc:
            errors.append(f"{filename}: {exc}")

    if invoice is None:
        inbox.add({**row, "status": "invalid",
                   "error": "; ".join(errors) or "Keine PDF-Rechnung im Anhang."})
        return "invalid"

    return submit_invoice(invoice, mail.message_id, mail.sender, filename, mail.subject)


def submit_invoice(invoice: dict[str, Any], message_id: str, sender: str,
                   filename: str | None = None, subject: str | None = None) -> str:
    """
    A parsed invoice (from an e-mail PDF or the order portal) -> the process
    of its Purchase Order. Same statuses as process_mail: unmatched | parked |
    matched | delivered | duplicate.
    """
    inbox = invoice_inbox.get_backend()
    if not message_id or inbox.exists(message_id):
        return "duplicate"
    row: dict[str, Any] = {"message_id": message_id, "sender": sender,
                           "subject": subject or f"Rechnung {invoice.get('bill_no')}",
                           "filename": filename, "invoice": invoice}
    process_id = process_documents.find_process("Purchase Order", invoice["purchase_order"])
    if not process_id:
        inbox.add({**row, "status": "unmatched",
                   "error": f"Keine Bestellung {invoice['purchase_order']} eines Prozesses gefunden."})
        return "unmatched"

    row["process_id"] = process_id
    if not _waits_for_invoice(process_id):
        return "parked" if inbox.add({**row, "status": "parked"}) else "duplicate"

    if not inbox.add({**row, "status": "matched"}):
        return "duplicate"                     # another poll round has this e-mail
    return _deliver(row)


def _deliver(row: dict[str, Any]) -> str:
    """Hands a matched invoice to its waiting process (if it is not busy)."""
    if kill_switch.is_stopped():

        return "matched"
    
    process_id = row["process_id"]
    inbox = invoice_inbox.get_backend()

    # Exactly one run per process: if a chat message or another invoice is
    # being processed, try again at the next poll (deliver_pending).
    if not ActivityService.try_start(process_id, "Rechnung eingegangen …"):
        return "matched"

    if not _waits_for_invoice(process_id):
        ActivityService.finish(process_id)
        inbox.claim(row["message_id"], ("matched",), "parked")
        return "parked"

    # Atomic: only the poll round that changes matched -> delivered continues.
    if not inbox.claim(row["message_id"], ("matched",), "delivered"):
        ActivityService.finish(process_id)
        return "duplicate"

    _runner(process_id, event_value(row["invoice"]), announcement(row["invoice"]))
    return "delivered"


def deliver_pending() -> None:
    """Retries invoices whose process was busy at the last poll."""
    for row in invoice_inbox.get_backend().with_status("matched"):
        _deliver(row)


# ------------------------------------------------------------ waiting point

def take_parked_invoice(state: dict[str, Any], stage: dict[str, Any]) -> dict[str, Any] | None:
    """
    Event source of the waiting point: an invoice that arrived before the
    process reached it ("parked") lets the process continue at once.
    """

    process_id = state.get("process_id")
    if not process_id:
        return None

    rows = invoice_inbox.get_backend().with_status("parked", process_id)
    if not rows:
        return None

    row = rows[0]
    if not invoice_inbox.get_backend().claim(row["message_id"], ("parked",), "delivered"):
        return None
    return event_value(row["invoice"])


register_event_source(EVENT, take_parked_invoice)
