"""
Mail router (Mail/router.py), hand-over to a process (services/process_trigger.py)
and the way of an e-mail in the poller (Mail/poller.py).
"""

import pytest

from Mail import mail_store, poller, router
from Mail.mailbox import IncomingMail
from services import process_documents, process_trigger
from services.activity_service import ActivityService


ALLOWED = ["info@mill.de"]


@pytest.fixture
def hooks():
    created, delivered = [], []
    outcomes = {}

    def create(mail):
        created.append(mail.subject)
        return f"new-{len(created)}"

    def deliver(process_id, message, source):
        delivered.append((process_id, message, source))
        return outcomes.get(process_id, "delivered")

    router.set_hooks(create=create, deliver=deliver)
    yield created, delivered, outcomes
    router.set_hooks()


def mail(message_id="<m1@mill.de>", subject="Lieferung", body="", sender="info@mill.de", **kw):
    return IncomingMail(message_id=message_id, sender=sender, subject=subject, body=body, **kw)


def test_document_number_finds_the_process(hooks):
    created, delivered, _ = hooks
    process_documents.register("p-1", "Purchase Order", "PUR-ORD-2026-00117")

    status = router.route(mail(subject="Teillieferung", body="Zu Ihrer Bestellung PUR-ORD-2026-00117: nur 300 kg."),
                          ALLOWED)

    assert status == "delivered" and created == []
    process_id, message, source = delivered[0]
    assert process_id == "p-1" and source == "mail"
    assert "Mail-ID 1" in message and "mail_read" in message
    row = mail_store.get_backend().by_message_id("<m1@mill.de>")
    assert (row["status"], row["match_reason"]) == ("delivered", "document PUR-ORD-2026-00117")


def test_reply_and_same_conversation_find_the_process(hooks):
    _, delivered, _ = hooks
    mail_store.get_backend().add({"message_id": "<old@mill.de>", "sender": "info@mill.de",
                                  "subject": "Liefertermin", "status": "delivered", "process_id": "p-2"})

    router.route(mail("<a@mill.de>", subject="Etwas anderes", in_reply_to="<old@mill.de>"), ALLOWED)
    router.route(mail("<b@mill.de>", subject="AW: Re: Liefertermin"), ALLOWED)

    assert [d[0] for d in delivered] == ["p-2", "p-2"]
    assert mail_store.get_backend().by_message_id("<b@mill.de>")["match_reason"].startswith("same conversation")


def test_unknown_mail_starts_a_new_process(hooks):
    created, delivered, _ = hooks
    assert router.route(mail(subject="Preiserhöhung ab Januar"), ALLOWED) == "delivered"
    assert created == ["Preiserhöhung ab Januar"] and delivered[0][0] == "new-1"


def test_sender_not_allowed_is_ignored_without_text(hooks):
    created, delivered, _ = hooks
    status = router.route(mail(sender="spam@evil.com", body="Bitte zahlen Sie an IBAN DE00 ..."), ALLOWED)
    assert status == "ignored" and created == [] and delivered == []
    row = mail_store.get_backend().by_message_id("<m1@mill.de>")
    assert row["status"] == "ignored" and row["body"] is None
    assert router.route(mail(sender="spam@evil.com"), ALLOWED) == "duplicate"


def test_busy_process_gets_the_mail_later(hooks):
    _, delivered, outcomes = hooks
    process_documents.register("p-1", "Purchase Order", "PUR-ORD-2026-00117")
    outcomes["p-1"] = "busy"

    assert router.route(mail(body="PUR-ORD-2026-00117"), ALLOWED) == "matched"
    outcomes["p-1"] = "delivered"
    router.deliver_pending()
    assert mail_store.get_backend().by_message_id("<m1@mill.de>")["status"] == "delivered"
    assert len(delivered) == 2


def test_poller_sends_invoices_and_other_mails_their_way(hooks, monkeypatch):
    calls = []
    monkeypatch.setattr(poller.invoice_service, "process_mail",
                        lambda m: calls.append(m.message_id) or ("invalid" if m.subject == "Lieferschein" else "parked"))
    monkeypatch.setattr(router, "MAIL_ALLOWED_SENDERS", ALLOWED)

    pdf = [("rechnung.pdf", b"%PDF")]
    assert poller.handle(mail("<inv@mill.de>", subject="Rechnung", attachments=pdf)) == "invoice:parked"
    assert poller.handle(mail("<ls@mill.de>", subject="Lieferschein", attachments=pdf)) == "mail:delivered"
    assert poller.handle(mail("<txt@mill.de>", subject="Frage")) == "mail:delivered"

    assert calls == ["<inv@mill.de>", "<ls@mill.de>"]                  # only mails with PDF
    assert mail_store.get_backend().by_message_id("<inv@mill.de>")["status"] == "invoice"
    assert poller.is_known("<txt@mill.de>")


# ------------------------------------------------------------ hand-over

@pytest.fixture
def trigger():
    runs, saved = [], []
    pending = {}
    process_trigger.set_runner(runner=lambda pid, msg: runs.append((pid, msg)),
                               saver=lambda pid, msg: saved.append((pid, msg)),
                               pending=lambda pid: pending.get(pid))
    yield runs, saved, pending
    process_trigger.set_runner()
    for pid in ("p-1", "p-2", "p-3"):
        ActivityService.forget(pid)


def test_trigger_runs_idle_and_waiting_processes(trigger):
    runs, saved, pending = trigger
    pending["p-2"] = {"type": "wait", "event": "goods_received"}      # waits for goods: new run

    assert process_trigger.deliver("p-1", "📩 Neue E-Mail", "mail") == "delivered"
    assert process_trigger.deliver("p-2", "⏰ Wiedervorlage", "followup") == "delivered"
    assert [r[0] for r in runs] == ["p-1", "p-2"] and saved == runs


def test_trigger_does_not_interrupt_a_running_process_or_an_open_approval(trigger):
    runs, _, pending = trigger
    ActivityService.start("p-1")
    pending["p-3"] = {"type": "review", "decision": "escalate"}

    assert process_trigger.deliver("p-1", "x", "mail") == "busy"
    assert process_trigger.deliver("p-3", "x", "mail") == "waiting_review"
    assert runs == [] and not ActivityService.is_running("p-3")


def test_new_process_description_helps_the_playbook_selection(monkeypatch):
    from Agent.playbooks import select_playbook
    from Agent.tools import erpnext_client
    from Mail.mailbox import IncomingMail
    from Mail.router import process_description, sender_role

    mail = IncomingMail(message_id="<x>", sender="karl@example.de", subject="Bestellung",
                        body="Hallo, ich bin das Grugapark Bistro und hätte gerne bis Freitag 30 Brezeln.")
    monkeypatch.setattr(erpnext_client, "get_list",
                        lambda doctype, filters, fields, limit=0: [{"name": "Grugapark Bistro"}] if doctype == "Customer" else [])
    role = sender_role("karl@example.de")
    assert role == "Kunde Grugapark Bistro"
    description = process_description(mail, role)
    assert description.startswith("Von Kunde Grugapark Bistro (karl@example.de): Hallo")
    playbook, _ = select_playbook("E-Mail: Bestellung", description)
    assert playbook["id"] == "order_to_cash"

    # unknown sender, no ERPNext: still selling because of the text
    monkeypatch.setattr(erpnext_client, "get_list", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    assert sender_role("x@y.de") == ""
    assert select_playbook("E-Mail: Bestellung", process_description(mail))[0]["id"] == "order_to_cash"


def test_star_accepts_every_sender(hooks):
    from Mail.mailbox import IncomingMail
    from Mail import router
    mail = IncomingMail(message_id="<star-1>", sender="rudolf@example.de", subject="Bestellung",
                        body="Wir möchten 30 Brötchen.")
    assert router.route(mail, allowed_senders=["*"]) != "ignored"
    assert router.route(IncomingMail(message_id="<star-2>", sender="x@y.de", subject="s"),
                        allowed_senders=["info@mill.de"]) == "ignored"


def test_payment_notice_finds_the_selling_process():
    from Mail.router import document_numbers
    assert document_numbers("Rechnung ACC-SINV-2026-00041 ist bezahlt, Ref. SAL-ORD-2026-00036") == [
        ("Sales Invoice", "ACC-SINV-2026-00041"), ("Sales Order", "SAL-ORD-2026-00036")]
    assert document_numbers("PUR-ORD-2026-00117") == [("Purchase Order", "PUR-ORD-2026-00117")]


def test_a_process_keeps_its_playbook_by_its_documents(monkeypatch):
    """A payment e-mail ('Zahlung') in a selling process must not switch to purchase_to_pay."""
    from Agent.playbooks import select_for_run
    from services import process_documents
    monkeypatch.setattr(process_documents, "documents_of",
                        lambda pid: {"Sales Order": "SAL-ORD-1", "Sales Invoice": "ACC-SINV-1", "Work Order": "W"})
    playbook_id, how = select_for_run({"process_id": "p1", "instruction": "Zahlung zur Rechnung, bezahlt",
                                       "process_context": {"name": "E-Mail: Bestellung"}})
    assert playbook_id == "order_to_cash" and how.startswith("documents")

    monkeypatch.setattr(process_documents, "documents_of", lambda pid: {"Purchase Order": "PUR-ORD-1"})
    assert select_for_run({"process_id": "p2", "instruction": "x"})[0] == "purchase_to_pay"

    monkeypatch.setattr(process_documents, "documents_of", lambda pid: {})
    assert select_for_run({"process_id": "p3", "instruction": "Wir müssen 200 Croissants backen"})[0] == "production"
