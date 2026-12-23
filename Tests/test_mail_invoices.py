"""
Invoices by e-mail (Mail/): parser, assignment to the process, parking,
three-way match and the complete run through the real graph (mocked
LLM, tools, database and mailbox).

Start: python -m pytest Tests/test_mail_invoices.py
"""

import re
from copy import deepcopy
from datetime import date

import pytest
from langgraph.checkpoint.memory import MemorySaver

from Agent.graph import build_planning_graph
from Agent.models import Plan, PlanStep, PreparedAction
from Agent.nodes import action_preparer_node, evaluator_node, planner_node, responder_node
from Governance.config import get_config
from Governance.rules import check_rules, describe_hits
from Mail import invoice_inbox, invoice_service
from Mail.invoice_parser import InvoiceFormatError, parse_invoice_pdf, parse_invoice_text
from Mail.mailbox import IncomingMail, parse_message
from Mail.make_test_invoice import build_pdf
from services import agent_service, process_documents
from services.agent_service import AgentService
from services.chat_service import ChatService

from Tests.test_waiting import TOOLS, _CreateTool, _ResponderLLM


PID = "33333333-3333-3333-3333-333333333333"
SENDER = "karl.privat@example.com"
ITEM = {"item_code": "RM-001", "item_name": "Wheat Flour Type 550", "qty": 20.0, "uom": "kg", "rate": 0.6}


def _pdf(tmp_path, rate=0.6, qty=20.0, order="Purchase Order-0001", bill_no="KF-INV-4300"):
    path = tmp_path / f"{bill_no}.pdf"
    build_pdf(path, "Rhineland Mill GmbH", bill_no, date(2026, 12, 12), order,
              [{**ITEM, "rate": rate, "qty": qty}])
    return path.read_bytes()


def _mail(pdf, message_id="<m1@example.com>", sender=SENDER):
    return IncomingMail(message_id=message_id, sender=sender, subject="Rechnung",
                        attachments=[("Rechnung.pdf", pdf)])


@pytest.fixture(autouse=True)
def _inbox_in_memory():
    from services.activity_service import ActivityService
    old = invoice_inbox.get_backend()
    invoice_inbox.set_backend(invoice_inbox.MemoryBackend())
    yield
    invoice_inbox.set_backend(old)
    ActivityService.finish(PID)            # stub runners never finish the status line


# ------------------------------------------------------------ parser

def test_parser_reads_the_test_invoice(tmp_path):
    invoice = parse_invoice_pdf(_pdf(tmp_path))
    assert invoice == {
        "supplier": "Rhineland Mill GmbH", "bill_no": "KF-INV-4300", "bill_date": "2026-12-12",
        "purchase_order": "Purchase Order-0001", "total": 12.0,
        "items": [{"item_code": "RM-001", "description": "Wheat Flour Type 550", "qty": 20.0,
                   "uom": "kg", "rate": 0.6, "amount": 12.0}],
    }


def test_parser_checks_the_numbers():
    text = ("Lieferant: X\nRechnungsnummer: 1\nRechnungsdatum: 12.12.2026\nBestellnummer: PO-1\n"
            "A-1 | Mehl | 2 | kg | 1.000,50 | 2.001,00\nGesamtbetrag (netto): 2.001,00 EUR")
    assert parse_invoice_text(text)["items"][0]["rate"] == 1000.5
    with pytest.raises(InvoiceFormatError, match="Gesamtbetrag"):
        parse_invoice_text(text.replace("2.001,00 EUR", "2.500,00 EUR"))
    with pytest.raises(InvoiceFormatError, match="Fehlende Angaben: bill_no"):
        parse_invoice_text(text.replace("Rechnungsnummer: 1\n", ""))
    with pytest.raises(InvoiceFormatError):
        parse_invoice_pdf(b"not a pdf")


def test_mail_with_pdf_attachment_is_read():
    from email.message import EmailMessage
    message = EmailMessage()
    message["From"] = "Karl <Karl.Privat@example.com>"
    message["Subject"] = "Rechnung KF-INV-4300"
    message["Message-ID"] = "<abc@example.com>"
    message.set_content("Anbei die Rechnung.")
    message.add_attachment(b"%PDF-1.4 test", maintype="application", subtype="pdf", filename="r.pdf")
    mail = parse_message(message.as_bytes())
    assert (mail.sender, mail.message_id, mail.attachments[0][0]) == ("karl.privat@example.com",
                                                                     "<abc@example.com>", "r.pdf")


# ------------------------------------------------------------ assignment

@pytest.fixture
def stubs(monkeypatch):
    calls = {"waiting": False, "runs": []}
    monkeypatch.setattr(invoice_service, "_waits_for_invoice", lambda pid: calls["waiting"])
    invoice_service.set_runner(lambda pid, value, text: calls["runs"].append((pid, value, text)))
    yield calls
    invoice_service.set_runner(invoice_service._run_in_background)


def test_status_of_incoming_mails(tmp_path, stubs):
    pdf = _pdf(tmp_path)
    allowed = [SENDER]

    assert invoice_service.process_mail(_mail(pdf, "<a>", "fremd@example.com"), allowed) == "rejected_sender"
    assert invoice_service.process_mail(_mail(b"kein pdf", "<b>"), allowed) == "invalid"
    assert invoice_service.process_mail(_mail(pdf, "<c>"), allowed) == "unmatched"

    process_documents.register(PID, "Purchase Order", "Purchase Order-0001")
    assert invoice_service.process_mail(_mail(pdf, "<d>"), allowed) == "parked"
    assert invoice_service.process_mail(_mail(pdf, "<d>"), allowed) == "duplicate"

    stubs["waiting"] = True
    assert invoice_service.process_mail(_mail(pdf, "<e>"), allowed) == "delivered"
    pid, value, text = stubs["runs"][0]
    assert pid == PID and value["source"] == "email" and value["event_data"]["bill_no"] == "KF-INV-4300"
    assert text == "Die Rechnung KF-INV-4300 von Rhineland Mill GmbH über 12,00 € ist per E-Mail eingegangen. Ich buche sie jetzt."

    statuses = {r["message_id"]: r["status"] for r in invoice_inbox.get_backend().latest()}
    assert statuses == {"<a>": "rejected_sender", "<b>": "invalid", "<c>": "unmatched",
                        "<d>": "parked", "<e>": "delivered"}


def test_busy_process_gets_the_invoice_at_the_next_poll(tmp_path, stubs):
    from services.activity_service import ActivityService
    process_documents.register(PID, "Purchase Order", "Purchase Order-0001")
    stubs["waiting"] = True
    ActivityService.start(PID)
    assert invoice_service.process_mail(_mail(_pdf(tmp_path), "<f>"), [SENDER]) == "matched"
    assert stubs["runs"] == []
    ActivityService.finish(PID)
    invoice_service.deliver_pending()
    assert len(stubs["runs"]) == 1


def test_same_mail_in_two_parallel_poll_rounds_is_delivered_once(tmp_path, stubs):
    # Bug from the first live test: background poll and POST /mail/poll at
    # the same time -> the invoice was booked twice.
    import threading
    process_documents.register(PID, "Purchase Order", "Purchase Order-0001")
    stubs["waiting"] = True
    mail = _mail(_pdf(tmp_path), "<same>")
    results, start = [], threading.Barrier(4)

    def poll():
        start.wait()
        results.append(invoice_service.process_mail(mail, [SENDER]))

    threads = [threading.Thread(target=poll) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]

    assert results.count("delivered") == 1
    assert len(stubs["runs"]) == 1


def test_chat_and_invoice_cannot_run_at_the_same_time():
    from services.activity_service import ActivityService
    assert ActivityService.try_start(PID) is True
    assert ActivityService.try_start(PID) is False      # second run refused (409 / next poll)
    ActivityService.finish(PID)
    assert ActivityService.try_start(PID) is True


# ------------------------------------------------------------ three-way match

def _pi_action(qty=20, rate=0.6):
    return {"tool": "erp_create", "args": {"doctype": "Purchase Invoice", "data": {
        "supplier": "Rhineland Mill GmbH", "items": [{"item_code": "RM-001", "qty": qty, "rate": rate}]}}}


def _invoice(qty=20.0, rate=0.6):
    return {"bill_no": "X", "total": round(qty * rate, 2),
            "items": [{"item_code": "RM-001", "qty": qty, "rate": rate, "amount": round(qty * rate, 2)}]}


RULES_CFG = get_config()["rules"]


def test_three_way_match():
    assert check_rules(_pi_action(), "draft", {"invoice": _invoice()}, RULES_CFG) == []
    assert check_rules(_pi_action(), "draft", {"invoice": _invoice(rate=0.605)}, RULES_CFG) == []  # < 2 %

    hits = check_rules(_pi_action(), "draft", {"invoice": _invoice(rate=0.72)}, RULES_CFG)
    assert hits == ["invoice_mismatch"]
    text = describe_hits(hits, _pi_action(), {"invoice": _invoice(rate=0.72)}, RULES_CFG)[0]
    assert "RM-001: invoiced price €0.72 instead of €0.60 ordered (+20%)" in text

    assert check_rules(_pi_action(), "draft", {"invoice": _invoice(qty=18)}, RULES_CFG) == ["invoice_mismatch"]
    # no invoice or another document: the rule does not apply
    assert check_rules(_pi_action(), "draft", {}, RULES_CFG) == []


# ------------------------------------------------------------ complete run

DOCTYPES = {"s1": "Material Request", "s2": "Purchase Order", "s3": "Purchase Receipt",
            "s4": "Purchase Invoice"}


class _PlannerLLM:
    def with_structured_output(self, *a, **k):
        return self

    def invoke(self, prompt):
        stages = {"s1": "demand", "s2": "order", "s3": "goods_receipt", "s4": "invoice"}
        plan = Plan(goal="Buy 20 kg flour", steps=[
            PlanStep(id=sid, tool="erp_create", description=f"Create the {doctype}",
                     depends_on=[], reason="P2P", stage=stages[sid])
            for sid, doctype in DOCTYPES.items()])
        return {"parsed": plan, "raw": None, "parsing_error": None}


class _PreparerLLM:
    """Purchase documents with 20 kg RM-001 at 0.60 (the order price); bill_no from facts.invoice."""

    def __init__(self, prompts):
        self.prompts = prompts

    def with_structured_output(self, *a, **k):
        return self

    def batch(self, prompts, return_exceptions=False):
        self.prompts.extend(prompts)
        block = prompts[0].split("CURRENT PLAN STEP:")[1].split("TOOL SPECIFICATION:")[0]
        step_id = re.search(r'"id": "(s\d)"', block).group(1)
        data = {"company": "Masterprojekt", "items": [{"item_code": "RM-001", "qty": 20, "rate": 0.6}]}
        if step_id == "s4":
            bill_no = re.search(r'"bill_no": "([^"]+)"', prompts[0])
            data["bill_no"] = bill_no.group(1) if bill_no else "MISSING"
        action = PreparedAction(tool="erp_create", args={"doctype": DOCTYPES[step_id], "data": data},
                                reason="test", confidence=0.9)
        return [{"parsed": action, "raw": None, "parsing_error": None} for _ in prompts]


@pytest.fixture
def flow(monkeypatch, tmp_path):
    prompts, tool = [], _CreateTool()
    monkeypatch.setattr(planner_node, "llm", _PlannerLLM())
    monkeypatch.setattr(responder_node, "llm", _ResponderLLM())
    monkeypatch.setattr(action_preparer_node, "get_deepseek", lambda temperature=0: _PreparerLLM(prompts))
    monkeypatch.setattr(evaluator_node, "fetch_actual_state", lambda expected: {
        "status": "completed", "result": {"data": [{"name": expected["identity"]["name"], "docstatus": 0}]}})
    graph = build_planning_graph(checkpointer=MemorySaver(), registry={"erp_create": tool})

    monkeypatch.setattr(agent_service, "get_graph", lambda: graph)
    monkeypatch.setattr(agent_service, "_load_context", lambda pid: {
        "chat_history": [], "process_context": {"name": "Mehl"}, "autonomy_level": "L3"})
    monkeypatch.setattr(agent_service.ActivityService, "update", lambda *a: None)
    chat = []
    monkeypatch.setattr(ChatService, "save_message", staticmethod(lambda pid, role, text: chat.append(text)))
    # synchronous instead of a background thread
    invoice_service.set_runner(lambda pid, value, text: ChatService.run_event(pid, "invoice_received", value, text))
    yield graph, tool, prompts, chat
    invoice_service.set_runner(invoice_service._run_in_background)


def _state(graph):
    return graph.get_state({"configurable": {"thread_id": PID}}).values

@pytest.mark.usefixtures("legacy_workflow_config")
def test_invoice_mail_continues_the_waiting_process(flow, tmp_path):
    graph, tool, prompts, chat = flow

    AgentService.process_instruction("Beschaffe 20 kg Mehl", PID)
    second = AgentService.resume_with_event(PID, "goods_received", {"text": "Ware ist da", "source": "warehouse"})

    # waits for the invoice, the page shows the info card
    assert second["waiting"]["auto"] == "email"
    assert second["waiting"]["info"].startswith("Ich warte auf die Rechnung. Sobald sie eingegangen ist")
    assert [a["label"] for a in second["waiting"]["actions"]] == ["Manuell freigeben", "Abbrechen"]
    assert AgentService.waits_for(PID, "invoice_received")
    # the evaluator registered the order of this process
    assert process_documents.find_process("Purchase Order", "Purchase Order-0001") == PID

    status = invoice_service.process_mail(_mail(_pdf(tmp_path)), [SENDER])
    assert status == "delivered"

    state = _state(graph)
    assert tool.calls[-1] == "Purchase Invoice"
    assert state["facts"]["invoice"]["bill_no"] == "KF-INV-4300"
    assert '"bill_no": "KF-INV-4300"' in prompts[-1]           # the preparer saw the invoice
    assert state["final_result"]["outcome"] == "completed"
    assert chat[0].startswith("Die Rechnung KF-INV-4300 von Rhineland Mill GmbH")
    wait_events = [h for h in state["history"] if h["event"] == "wait_confirmed"]
    assert [h["source"] for h in wait_events] == ["warehouse", "email"]

@pytest.mark.usefixtures("legacy_workflow_config")
def test_invoice_before_the_goods_is_parked_and_taken_later(flow, tmp_path):
    graph, tool, _, _ = flow

    AgentService.process_instruction("Beschaffe 20 kg Mehl", PID)          # waits for the goods
    assert invoice_service.process_mail(_mail(_pdf(tmp_path)), [SENDER]) == "parked"

    result = AgentService.resume_with_event(PID, "goods_received", {"text": "Ware ist da", "source": "warehouse"})
    # no second pause: the parked invoice confirms the invoice waiting point
    assert result["status"] == "process_completed"
    assert tool.calls[-1] == "Purchase Invoice"
    assert invoice_inbox.get_backend().latest()[0]["status"] == "delivered"


def _escalate_wrong_invoice(flow, tmp_path):
    graph, tool, _, chat = flow
    AgentService.process_instruction("Beschaffe 20 kg Mehl", PID)
    AgentService.resume_with_event(PID, "goods_received", {"text": "Ware ist da", "source": "warehouse"})
    invoice_service.process_mail(_mail(_pdf(tmp_path, rate=0.72), "<wrong>"), [SENDER])
    return graph, tool, chat

@pytest.mark.usefixtures("legacy_workflow_config")
def test_wrong_invoice_price_escalates_even_on_l3(flow, tmp_path):
    graph, tool, chat = _escalate_wrong_invoice(flow, tmp_path)

    assert tool.calls[-1] == "Purchase Receipt"                # no invoice booked
    gate = [h for h in _state(graph)["history"] if h["event"] == "governance_decision"][-1]
    assert gate["decision"] == "escalate" and "invoice_mismatch" in gate["rule_hits"]
    # the proposal is the invoice AS BILLED (0.72), never another amount
    item = gate["chosen_action"]["args"]["data"]["items"][0]
    assert (item["qty"], item["rate"]) == (20.0, 0.72)
    assert "invoiced price" in chat[-1] and "Approve books the invoice as billed (€14.40)" in chat[-1]

@pytest.mark.usefixtures("legacy_workflow_config")
def test_rejected_invoice_waits_for_a_corrected_one(flow, tmp_path):
    graph, tool, chat = _escalate_wrong_invoice(flow, tmp_path)

    result = AgentService.process_instruction("cancel", PID)          # = dispute it
    assert result["status"] == "waiting_for_event"
    assert result["message"].startswith("Ich habe die Rechnung KF-INV-4300 nicht gebucht")
    assert "Ich warte auf die Rechnung" in result["message"]
    assert "invoice" not in _state(graph)["facts"] and tool.calls[-1] == "Purchase Receipt"

    # the corrected invoice arrives -> booked without question
    status = invoice_service.process_mail(_mail(_pdf(tmp_path, rate=0.6, bill_no="KF-INV-4300-K"), "<fixed>"),
                                          [SENDER])
    assert status == "delivered"
    state = _state(graph)
    assert tool.calls[-1] == "Purchase Invoice"
    assert state["facts"]["invoice"]["bill_no"] == "KF-INV-4300-K"
    assert state["final_result"]["outcome"] == "completed"

@pytest.mark.usefixtures("legacy_workflow_config")
def test_approved_wrong_invoice_is_booked_as_billed(flow, tmp_path):
    graph, tool, chat = _escalate_wrong_invoice(flow, tmp_path)
    booked = []
    original = tool.invoke
    tool.invoke = lambda args: booked.append(args) or original(args)

    AgentService.process_instruction("approve", PID)
    assert booked[-1]["doctype"] == "Purchase Invoice"
    assert booked[-1]["data"]["items"][0]["rate"] == 0.72
