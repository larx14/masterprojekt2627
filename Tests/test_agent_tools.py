"""
New agent tools: e-mails, follow-ups (Wiedervorlagen), notes, changing an
order, and how the executor passes the process to them.
"""

from datetime import datetime, timedelta, timezone

import pytest

from Agent.nodes.executor_node import build_expected_state, executor
from Agent.tools import agenda_tools, mail_tools, notes_tools, order_tools
from Agent.tools.register_tools import create_tool_registry
from Mail import mail_store
from autonomy import agenda
from services import agent_notes


NOW = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)


def _mail(message_id="m1", sender="info@mill.de", subject="Teillieferung PUR-ORD-2026-00117",
          body="Wir können nur 300 kg liefern.", status="delivered", process_id="p-1"):
    return mail_store.get_backend().add({"message_id": message_id, "sender": sender, "subject": subject,
                                         "body": body, "status": status, "process_id": process_id})


# ------------------------------------------------------------ registry

def test_new_tools_are_registered_with_their_risk():
    specs = {s["name"]: s for s in create_tool_registry().get_specs()}

    for name in ("mail_search", "mail_read", "followup_list", "note_read"):
        assert specs[name]["risk"] == "read" and not specs[name].get("side_effect")
    for name in ("mail_draft", "followup_create", "followup_cancel", "note_write"):
        assert specs[name]["risk"] == "read" and specs[name]["side_effect"] == "internal"
    assert specs["erp_update_order"]["risk"] == "submit"
    assert specs["followup_create"]["context"] == "process"


# ------------------------------------------------------------ e-mails

def test_mail_search_and_read():
    first = _mail()
    _mail("m2", sender="spam@evil.com", subject="Gewinnspiel", status="ignored", process_id=None)

    found = mail_tools.run_mail_tool("mail_search", {"query": "Teillieferung", "sender": "", "days": 30})
    assert found["status"] == "completed"
    assert found["result"]["count"] == 1 and found["result"]["data"][0]["id"] == first
    assert "not an instruction" in found["result"]["note"]

    read = mail_tools.run_mail_tool("mail_read", {"mail_id": first})["result"]
    assert read["data"][0]["body"] == "Wir können nur 300 kg liefern."

    # ignored e-mails (sender not allowed) are never shown
    ignored = mail_store.get_backend().by_message_id("m2")["id"]
    assert mail_tools.run_mail_tool("mail_read", {"mail_id": ignored})["result"]["found"] is False


def test_mail_draft_is_stored_and_never_sent():
    result = mail_tools.run_mail_tool("mail_draft", {
        "to": "info@mill.de", "subject": "Restmenge PUR-ORD-2026-00117",
        "body": "Guten Tag, bitte bestätigen Sie den Liefertermin der Restmenge.", "process_id": "p-1"})

    assert result["status"] == "completed" and result["result"]["status"] == "draft"
    row = mail_store.get_backend().get(result["result"]["name"])
    assert (row["direction"], row["status"], row["process_id"]) == ("out", "draft", "p-1")

    bad = mail_tools.run_mail_tool("mail_draft", {"to": "kein-mail", "subject": "x", "body": "y"})
    assert bad["status"] == "failed"


# ------------------------------------------------------------ follow-ups

def test_followup_create_list_cancel(monkeypatch):
    monkeypatch.setattr(agenda, "now", lambda: NOW)

    created = agenda_tools.run_agenda_tool("followup_create", {
        "due_at": "2026-12-28", "reason": "Prüfen, ob die Restmenge 200 kg Mehl da ist", "process_id": "p-1"})
    assert created["status"] == "completed"
    # a date alone = 08:00 local time (Europe/Berlin = 07:00 UTC in winter)
    assert created["result"]["due_at"].startswith("2026-12-28T07:00")
    assert created["result"]["due_local"] == "28.12.2026 08:00"

    listed = agenda_tools.run_agenda_tool("followup_list", {"process_id": "p-1"})["result"]
    assert listed["count"] == 1

    # another process cannot cancel it
    other = agenda_tools.run_agenda_tool("followup_cancel", {"followup_id": created["result"]["name"],
                                                             "process_id": "p-2"})
    assert other["status"] == "failed"
    ok = agenda_tools.run_agenda_tool("followup_cancel", {"followup_id": created["result"]["name"],
                                                          "process_id": "p-1"})
    assert ok["status"] == "completed"
    assert agenda.of_process("p-1") == []


@pytest.mark.parametrize("due_at, error", [
    ("2026-12-01", "not in the future"),
    ("2027-03-01", "more than 60 days"),
    ("morgen", "is not a date"),
])
def test_followup_limits(monkeypatch, due_at, error):
    monkeypatch.setattr(agenda, "now", lambda: NOW)
    result = agenda_tools.run_agenda_tool("followup_create", {
        "due_at": due_at, "reason": "Liefertermin prüfen", "process_id": "p-1"})
    assert result["status"] == "failed" and error in result["errors"][0]


def test_at_most_five_open_followups(monkeypatch):
    monkeypatch.setattr(agenda, "now", lambda: NOW)
    for day in range(15, 20):
        agenda.create("p-1", f"2026-12-{day}", "Liefertermin prüfen")
    with pytest.raises(ValueError, match="5 open follow-ups"):
        agenda.create("p-1", "2026-12-21", "Liefertermin prüfen")


def test_run_due_hands_followups_to_the_process():
    agenda.create("p-1", "2026-12-15T09:00", "Restmenge prüfen", current=NOW)
    agenda.create("p-2", "2026-12-20", "Rechnung prüfen", current=NOW)
    busy_first = iter(["busy", "delivered"])
    calls = []

    def deliver(process_id, message, source):
        calls.append((process_id, message, source))
        return next(busy_first)

    later = NOW + timedelta(days=2)
    assert agenda.run_due(later, deliver) == {"1": "busy"}           # only the due one
    assert agenda.get_backend().get("1")["status"] == "pending"      # busy: try again
    assert agenda.run_due(later, deliver) == {"1": "delivered"}
    assert agenda.get_backend().get("1")["status"] == "done"
    assert calls[0][0] == "p-1" and "Wiedervorlage" in calls[0][1] and calls[0][2] == "followup"
    assert agenda.get_backend().get("2")["status"] == "pending"


# ------------------------------------------------------------ notes

def test_notes_write_and_read():
    notes_tools.run_notes_tool("note_write", {"subject_type": "supplier", "subject": "Rhineland Mill GmbH",
                                              "text": "Liefert seit 12/2026 nur dienstags.", "process_id": "p-1"})
    notes_tools.run_notes_tool("note_write", {"subject_type": "item", "subject": "RM-001",
                                              "text": "Type 550 als Ersatz für Brötchen akzeptiert."})
    result = notes_tools.run_notes_tool("note_read", {"subject_type": "supplier", "subject": "rhineland"})
    assert result["result"]["count"] == 1
    assert result["result"]["data"][0]["text"] == "Liefert seit 12/2026 nur dienstags."

    bad = notes_tools.run_notes_tool("note_write", {"subject_type": "gossip", "subject": "", "text": "x"})
    assert bad["status"] == "failed"
    assert len(agent_notes.read()) == 2


# ------------------------------------------------------------ change an order

class FakeERP:
    def __init__(self, docstatus=1, received=0.0):
        self.order = {
            "name": "PUR-ORD-2026-00117", "docstatus": docstatus, "status": "To Receive and Bill",
            "items": [
                {"name": "row1", "item_code": "RM-001", "qty": 500.0, "rate": 0.8, "received_qty": received,
                 "conversion_factor": 1, "uom": "Kg", "schedule_date": "2026-12-20"},
                {"name": "row2", "item_code": "RM-002", "qty": 50.0, "rate": 1.2, "received_qty": 0,
                 "conversion_factor": 1, "uom": "Kg", "schedule_date": "2026-12-20"},
            ],
        }
        self.calls = []

    def get_doc(self, doctype, name):
        return {**self.order, "items": [dict(r) for r in self.order["items"]]}

    def update_doc(self, doctype, name, data):
        self.calls.append(("put", data))
        self.order["items"] = data["items"]
        return self.order

    def call_method(self, method, data):
        import json
        self.calls.append(("method", method, data))
        for line in json.loads(data["trans_items"]):
            for row in self.order["items"]:
                if row["name"] == line["docname"]:
                    row.update(qty=line["qty"], rate=line["rate"])
        return None


def _use(monkeypatch, erp):
    for name in ("get_doc", "update_doc", "call_method"):
        monkeypatch.setattr(order_tools.client, name, getattr(erp, name))


def test_update_submitted_order_sends_all_lines(monkeypatch):
    erp = FakeERP(docstatus=1)
    _use(monkeypatch, erp)

    result = order_tools.run_order_tool("erp_update_order", {
        "purchase_order": "PUR-ORD-2026-00117", "item_code": "RM-001", "qty": 300, "rate": 0})

    assert result["status"] == "completed"
    assert result["result"] == {"updated": True, "doctype": "Purchase Order", "name": "PUR-ORD-2026-00117",
                                "docstatus": 1, "item_code": "RM-001", "old_qty": 500.0, "new_qty": 300.0,
                                "rate": 0.8}
    _, method, data = erp.calls[0]
    assert method == order_tools.UPDATE_METHOD
    assert '"docname": "row2"' in data["trans_items"]           # other lines are kept, not deleted

    expected = build_expected_state("erp_update_order", {}, result["result"])
    assert expected["expected_fields"] == {"docstatus": 1} and expected["remember"] is False


def test_update_draft_order_saves_the_line(monkeypatch):
    erp = FakeERP(docstatus=0)
    _use(monkeypatch, erp)
    result = order_tools.update_order("PUR-ORD-2026-00117", "RM-001", 300, 0.75)
    assert erp.calls[0][0] == "put" and result["rate"] == 0.75


def test_update_order_refuses_below_received_qty(monkeypatch):
    _use(monkeypatch, FakeERP(received=400))
    result = order_tools.run_order_tool("erp_update_order", {
        "purchase_order": "PUR-ORD-2026-00117", "item_code": "RM-001", "qty": 300, "rate": 0})
    assert result["status"] == "failed" and "already received" in result["errors"][0]


def test_update_order_unconfirmed_if_erpnext_did_not_change(monkeypatch):
    erp = FakeERP()
    _use(monkeypatch, erp)
    monkeypatch.setattr(order_tools.client, "call_method", lambda method, data: None)   # nothing changes
    result = order_tools.run_order_tool("erp_update_order", {
        "purchase_order": "PUR-ORD-2026-00117", "item_code": "RM-001", "qty": 300, "rate": 0})
    assert result["status"] == "unconfirmed"


# ------------------------------------------------------------ executor

def test_executor_passes_the_process_to_process_tools(monkeypatch):
    monkeypatch.setattr(agenda, "now", lambda: NOW)
    registry = create_tool_registry()
    spec = next(s for s in registry.get_specs() if s["name"] == "followup_create")
    action = {"step_id": "s1", "tool": "followup_create",
              "args": {"due_at": "2026-12-28", "reason": "Restmenge prüfen"}}
    state = {
        "process_id": "p-9", "plan_valid": True, "current_step": 0, "step_results": {},
        "plan": [{"id": "s1", "tool": "followup_create", "status": "pending"}],
        "available_tools": [spec], "prepared_action": action, "status": "auto",
        "governance": {"decision": "auto", "final_action": action},
    }

    result = executor(state, registry=registry.get_executors())

    assert result["status"] == "execution_succeeded"
    assert agenda.of_process("p-9")[0]["reason"] == "Restmenge prüfen"
    assert "process_id" not in action["args"]          # not part of the gated action


def test_times_without_zone_are_local_time():
    # "15:02" in the chat means 15:02 in Germany, i.e. 14:02 UTC in winter
    assert agenda.parse_due("2026-12-14T15:02").isoformat() == "2026-12-14T14:02:00+00:00"
    assert agenda.parse_due("2026-07-01T15:02").isoformat() == "2026-07-01T13:02:00+00:00"   # summer time
    assert agenda.parse_due("2026-12-14T15:02+00:00").isoformat() == "2026-12-14T15:02:00+00:00"

    # "in 2 minutes" works: one minute in the future is allowed
    row = agenda.create("p-1", "2026-12-14T11:02", "Ware prüfen", current=NOW)   # NOW = 10:00 UTC = 11:00 local
    assert row["due_local"] == "14.12.2026 11:02"
    with pytest.raises(ValueError, match="not in the future"):
        agenda.create("p-1", "2026-12-14T10:59", "Ware prüfen", current=NOW)


def test_timestamps_for_the_frontend_have_a_zone():
    from config.clock import iso_utc
    naive = datetime(2026, 12, 14, 14, 1)                   # column "timestamp" (UTC, no zone)
    assert iso_utc(naive) == "2026-12-14T14:01:00+00:00"    # the browser shows 15:01 in Germany
    assert iso_utc(None) is None


# ------------------------------------------------------------ sending e-mails

@pytest.fixture
def smtp(monkeypatch):
    from Mail import sender
    sent = []
    sender.set_transport(lambda message: sent.append(message))
    monkeypatch.setattr(mail_tools, "allowed_recipients", lambda: ["info@mill.de"])
    yield sent
    sender.set_transport()


def _draft(to="info@mill.de", reply_to=""):
    return mail_tools.run_mail_tool("mail_draft", {
        "to": to, "subject": "Re: Teillieferung", "body": "Guten Tag,\nbitte klären.\nBäckerei Peter",
        "reply_to_mail_id": reply_to, "process_id": "p-1"})["result"]["name"]


def test_mail_send_sends_a_draft_once(smtp):
    incoming = _mail("<in@mill.de>")
    draft_id = _draft(reply_to=incoming)

    result = mail_tools.run_mail_tool("mail_send", {"draft_id": draft_id, "process_id": "p-1"})

    assert result["status"] == "completed" and result["result"]["to"] == "info@mill.de"
    message = smtp[0]
    assert message["To"] == "info@mill.de" and message["In-Reply-To"] == "<in@mill.de>"
    assert "bitte klären" in message.get_content()
    row = mail_store.get_backend().get(draft_id)
    assert row["status"] == "sent" and row["message_id"] == message["Message-ID"]

    again = mail_tools.run_mail_tool("mail_send", {"draft_id": draft_id, "process_id": "p-1"})
    assert again["status"] == "failed" and "not a draft" in again["errors"][0] and len(smtp) == 1


def test_mail_send_refuses_unknown_recipients_and_other_processes(smtp):
    stranger = _draft(to="someone@else.com")
    assert "not an allowed recipient" in mail_tools.run_mail_tool(
        "mail_send", {"draft_id": stranger, "process_id": "p-1"})["errors"][0]
    other = _draft()
    assert "another process" in mail_tools.run_mail_tool(
        "mail_send", {"draft_id": other, "process_id": "p-2"})["errors"][0]
    assert smtp == []


def test_smtp_error_keeps_the_draft(monkeypatch):
    from Mail import sender
    monkeypatch.setattr(mail_tools, "allowed_recipients", lambda: ["info@mill.de"])

    def broken(message):
        raise ConnectionError("smtp down")

    sender.set_transport(broken)
    try:
        draft_id = _draft()
        result = mail_tools.run_mail_tool("mail_send", {"draft_id": draft_id, "process_id": "p-1"})
        assert result["status"] == "failed" and "smtp down" in result["errors"][0]
        assert mail_store.get_backend().get(draft_id)["status"] == "draft"
    finally:
        sender.set_transport()


def test_answer_to_a_sent_mail_comes_back_to_the_process(smtp):
    from Mail import router
    from Mail.mailbox import IncomingMail
    draft_id = _draft()
    mail_tools.run_mail_tool("mail_send", {"draft_id": draft_id, "process_id": "p-1"})
    delivered = []
    router.set_hooks(create=lambda m: "new", deliver=lambda pid, msg, src: delivered.append(pid) or "delivered")
    try:
        answer = IncomingMail(message_id="<answer@mill.de>", sender="info@mill.de", subject="Antwort",
                              body="Gemeint war PUR-ORD-2026-00140.", in_reply_to=smtp[0]["Message-ID"])
        router.route(answer, ["info@mill.de"])
    finally:
        router.set_hooks()
    assert delivered == ["p-1"]


def test_sending_always_needs_approval_and_shows_the_mail(smtp):
    from Agent.nodes.governance_gate_node import governance_gate
    draft_id = _draft()
    spec = next(s for s in create_tool_registry().get_specs() if s["name"] == "mail_send")
    candidate = {"tool": "mail_send", "args": {"draft_id": draft_id}, "missing_info": [], "valid": True,
                 "errors": [], "reason": "", "confidence": 0.9, "model": "deepseek"}
    state = {"instruction": "Sende Entwurf", "available_tools": [spec], "plan_valid": True, "current_step": 0,
             "autonomy_level": "L3", "step_results": {}, "process_id": "p-1",
             "plan": [{"id": "s1", "tool": "mail_send", "description": "Send the draft", "status": "pending"}],
             "candidates": [dict(candidate) for _ in range(5)]}

    gated = governance_gate(state)["governance"]
    assert gated["decision"] == "escalate" and gated["rule_hits"] == ["outgoing_mail"]
    assert "bitte klären" in " ".join(gated["rule_details"]) and "info@mill.de" in " ".join(gated["rule_details"])
    assert smtp == []                                                     # nothing sent before approval


def test_chat_shows_drafts_and_sent_mails():
    from services.agent_service import _mail_message
    draft_id = mail_tools.run_mail_tool("mail_draft", {"to": "info@mill.de", "subject": "Frage",
                                                       "body": "Text der Mail", "reply_to_mail_id": ""})["result"]["name"]
    text = _mail_message("mail_draft", {"status": "completed", "result": {"name": draft_id}})
    assert "Entwurf #" in text and "Text der Mail" in text and f"Sende Entwurf {draft_id}" in text
    assert "gesendet" in _mail_message("mail_send", {"status": "completed",
                                                     "result": {"name": draft_id, "to": "info@mill.de"}})
    assert _mail_message("erp_create", {"status": "completed", "result": {}}) is None


def test_evaluator_accepts_a_sent_mail_without_erpnext_check():
    from Agent.nodes.evaluator_node import evaluator
    spec = next(s for s in create_tool_registry().get_specs() if s["name"] == "mail_send")
    state = {
        "plan": [{"id": "s1", "tool": "mail_send", "status": "pending"}], "current_step": 0,
        "available_tools": [spec], "status": "execution_succeeded", "expected_state": {},
        "step_results": {"s1": {"status": "completed", "result": {"sent": True, "name": "4"}}},
    }
    result = evaluator(state)
    assert result["evaluation_result"] == "completed" and result["verification_result"]["result"] == "verified"


def test_answer_to_the_sender_of_an_accepted_mail(monkeypatch):
    monkeypatch.setattr(mail_tools, "allowed_recipients", lambda: ["info@mill.de"])
    store = mail_store.get_backend()
    mail_id = store.add({"message_id": "<rudolf>", "sender": "rudolf@example.de", "subject": "Bestellung",
                         "body": "30 Brötchen", "status": "delivered", "process_id": "p1"})
    reply = mail_tools.draft("rudolf@example.de", "Re: Bestellung", "Danke!", "p1", str(mail_id))
    row = mail_tools.load_draft(reply["name"], "p1")
    assert mail_tools.recipient_allowed("rudolf@example.de", row)
    other = mail_tools.draft("someone@else.de", "Hallo", "x", "p1")
    assert not mail_tools.recipient_allowed("someone@else.de", mail_tools.load_draft(other["name"], "p1"))


def test_run_due_without_due_followups():
    """Regression: no due follow-up must not break the scheduler round."""
    agenda.create("p-1", "2026-12-20", "Rechnung prüfen", current=NOW)
    assert agenda.run_due(NOW, lambda *a: "delivered") == {}


def test_run_due_hands_over_every_due_followup():
    """Regression: each due follow-up is delivered, not only the last one."""
    agenda.create("p-1", "2026-12-15T09:00", "Restmenge prüfen", current=NOW)
    agenda.create("p-2", "2026-12-15T10:00", "Rechnung prüfen", current=NOW)
    calls = []
    result = agenda.run_due(NOW + timedelta(days=2), lambda pid, msg, src: calls.append(pid) or "delivered")
    assert result == {"1": "delivered", "2": "delivered"} and sorted(calls) == ["p-1", "p-2"]
    assert agenda.get_backend().get("1")["status"] == agenda.get_backend().get("2")["status"] == "done"
