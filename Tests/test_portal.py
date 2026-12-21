"""
Order portal (services/portal_service.py): supplier invoices without e-mail
and customer orders without e-mail. No ERPNext, no agent: fakes.
"""

import pytest

from Mail import invoice_service
from services import portal_service, process_documents, process_trigger
from services.portal_service import PortalError
from services.trigger_context import TriggerContext


PO = {"doctype": "Purchase Order", "name": "PUR-ORD-2026-00120", "docstatus": 1, "supplier": "Rhineland Mill",
      "items": [{"item_code": "RM-FLOUR", "item_name": "Flour", "qty": 100, "received_qty": 80,
                 "uom": "kg", "rate": 0.5},
                {"item_code": "RM-SALT", "item_name": "Salt", "qty": 10, "received_qty": 0,
                 "uom": "kg", "rate": 1.2}]}

ITEMS = [{"name": "FG-001", "item_name": "Wheat Roll", "stock_uom": "Nos", "standard_rate": 0},
         {"name": "FG-003", "item_name": "Soft Pretzel", "stock_uom": "Nos", "standard_rate": 0}]
PRICES = [{"item_code": "FG-001", "price_list_rate": 0.35}, {"item_code": "FG-003", "price_list_rate": 0.7}]


class FakeERP:
    def get_doc(self, doctype, name):
        return dict(PO) if (doctype, name) == ("Purchase Order", PO["name"]) else None

    def get_list(self, doctype, filters=None, fields=None, limit=0):
        return {"Item": ITEMS, "Item Price": PRICES,
                "Customer": [{"name": "Grugapark Bistro"}], "Supplier": [{"name": "Rhineland Mill"}],
                "Purchase Order": [{k: PO[k] for k in ("name", "supplier")}]}.get(doctype, [])


@pytest.fixture
def erp(monkeypatch):
    fake = FakeERP()
    monkeypatch.setattr(portal_service.client, "get_doc", fake.get_doc)
    monkeypatch.setattr(portal_service.client, "get_list", fake.get_list)
    monkeypatch.setattr(portal_service, "_today", lambda: "2026-12-15")
    return fake


@pytest.fixture
def agent(monkeypatch):
    """Records what the agent gets; 'outcome' decides what deliver answers."""
    calls = {"messages": [], "outcome": "delivered", "created": []}

    def deliver(process_id, message, source=None, *, trigger_context=None, expected_wait_key=None):
        # same signature as process_trigger.deliver; the portal must send a context
        assert source is None and isinstance(trigger_context, TriggerContext)
        calls["messages"].append((process_id, message, trigger_context))
        return calls["outcome"]

    monkeypatch.setattr(process_trigger, "deliver", deliver)

    from services.process_service import ProcessService

    def create(name, description=None, level="L1", *, origin="human"):
        calls["created"].append((name, description, level))
        calls.setdefault("origins", []).append(origin)
        return f"proc-{len(calls['created'])}"
    monkeypatch.setattr(ProcessService, "create_process", staticmethod(create))
    return calls


# ------------------------------------------------------------ supplier

def test_demo_invoice_continues_the_waiting_process(erp, monkeypatch):
    process_documents.register("proc-po", "Purchase Order", PO["name"])
    runs = []
    monkeypatch.setattr(invoice_service, "_waits_for_invoice", lambda pid: True)
    invoice_service.set_runner(lambda pid, value, text: runs.append((pid, value, text)))
    try:
        result = portal_service.demo_invoice(PO["name"], "Rhineland Mill")
    finally:
        invoice_service.set_runner(invoice_service._run_in_background)

    assert result["status"] == "delivered"
    invoice = result["invoice"]
    # received quantity where there is one, else ordered quantity
    assert [(i["item_code"], i["qty"], i["amount"]) for i in invoice["items"]] == [
        ("RM-FLOUR", 80.0, 40.0), ("RM-SALT", 10.0, 12.0)]
    assert invoice["total"] == 52.0 and invoice["purchase_order"] == PO["name"]
    pid, value, text = runs[0]
    assert pid == "proc-po" and value["event_data"] == invoice
    assert "Bestellportal" in text and "Bestellportal" in value["text"]


def test_demo_invoice_is_parked_if_the_goods_are_not_there_yet(erp, monkeypatch):
    process_documents.register("proc-po", "Purchase Order", PO["name"])
    monkeypatch.setattr(invoice_service, "_waits_for_invoice", lambda pid: False)
    assert portal_service.demo_invoice(PO["name"])["status"] == "parked"
    orders = portal_service.supplier_orders("Rhineland Mill")
    assert orders[0]["invoice"]["status"] == "parked" and orders[0]["process_id"] == "proc-po"


def test_invoice_checks_order_and_supplier(erp):
    with pytest.raises(PortalError):
        portal_service.demo_invoice("PUR-ORD-2026-99999")
    with pytest.raises(PortalError):
        portal_service.demo_invoice(PO["name"], "Other Supplier")


def test_uploaded_pdf_must_name_the_order(erp, monkeypatch):
    monkeypatch.setattr(portal_service, "parse_invoice_pdf",
                        lambda pdf: {"supplier": "Rhineland Mill", "bill_no": "R-1", "bill_date": "2026-12-15",
                                     "purchase_order": "PUR-ORD-2026-00001", "items": [], "total": 1})
    with pytest.raises(PortalError, match="PUR-ORD-2026-00001"):
        portal_service.upload_invoice(PO["name"], b"%PDF-1.4", "r.pdf")


# ------------------------------------------------------------ customer

def test_order_starts_a_process_with_a_clear_message(erp, agent):
    result = portal_service.place_order("Grugapark Bistro", [{"item_code": "FG-001", "qty": 30}],
                                        "2026-12-18", "Bitte an den Hintereingang")
    assert result["delivery"] == "delivered"
    name, description, _ = agent["created"][0]
    assert name == "Portal-Bestellung: Grugapark Bistro" and "Bestellportal" in description
    assert agent["origins"] == ["web"]                     # docs/autonomy_integration.md
    pid, message, context = agent["messages"][0]
    assert pid == "proc-1"
    assert (context.source, context.trigger_type, context.channel) == ("web", "event", "customer_portal")
    assert (context.event_type, context.actor_role, context.actor_id) == (
        "customer_order_received", "customer", "Grugapark Bistro")
    assert context.event_id == f"portal-order:{result['order']['id']}:received"
    assert "30 × FG-001 Wheat Roll" in message and "0.35 €" in message and "2026-12-18" in message
    assert "Sonderwünsche des Kunden" in message and "nie übernehmen" in message
    # the whole order-to-cash process, not only the sales order (else the run ends before the delivery)
    assert "Lieferung, Rechnung und Zahlungseingang" in message
    assert result["order"]["total"] == 10.5


def test_order_input_is_checked(erp, agent):
    with pytest.raises(PortalError):
        portal_service.place_order("Unknown", [{"item_code": "FG-001", "qty": 1}], "2026-12-18")
    with pytest.raises(PortalError):
        portal_service.place_order("Grugapark Bistro", [{"item_code": "XX", "qty": 1}], "2026-12-18")
    with pytest.raises(PortalError):
        portal_service.place_order("Grugapark Bistro", [{"item_code": "FG-001", "qty": 0}], "2026-12-18")
    with pytest.raises(PortalError):
        portal_service.place_order("Grugapark Bistro", [{"item_code": "FG-001", "qty": 5}], "2026-12-01")
    assert agent["created"] == []


def test_change_tells_the_agent_what_changed(erp, agent):
    order = portal_service.place_order("Grugapark Bistro", [{"item_code": "FG-001", "qty": 30}],
                                       "2026-12-18")["order"]
    portal_service.change_order(order["id"], [{"item_code": "FG-001", "qty": 20},
                                              {"item_code": "FG-003", "qty": 10}], "2026-12-19",
                                customer="Grugapark Bistro")
    _, message, _ = agent["messages"][-1]
    assert "FG-001 Wheat Roll: 30 → 20" in message and "FG-003 Soft Pretzel: 0 → 10" in message
    assert "2026-12-18 → 2026-12-19" in message
    assert portal_service.get_backend().get(order["id"])["status"] == "changed"
    with pytest.raises(PortalError, match="nichts geändert"):
        portal_service.change_order(order["id"], [{"item_code": "FG-001", "qty": 20},
                                                  {"item_code": "FG-003", "qty": 10}], "2026-12-19")
    with pytest.raises(PortalError):
        portal_service.change_order(order["id"], [{"item_code": "FG-001", "qty": 5}], "2026-12-19",
                                    customer="Other Café")


def test_busy_process_gets_the_message_later(erp, agent):
    agent["outcome"] = "waiting_review"
    result = portal_service.place_order("Grugapark Bistro", [{"item_code": "FG-001", "qty": 30}], "2026-12-18")
    order_id = result["order"]["id"]
    assert result["delivery"] == "waiting_review"
    portal_service.cancel_order(order_id)                  # queued behind the first message
    assert len(portal_service.get_backend().get(order_id)["pending"]) == 2
    assert len(agent["messages"]) == 1                     # the cancel was not sent before the order

    agent["outcome"] = "delivered"
    assert portal_service.deliver_pending() == 1           # one message per round
    assert portal_service.deliver_pending() == 1
    assert portal_service.get_backend().get(order_id)["pending"] == []
    assert "Neue Bestellung" in agent["messages"][1][1] and "storniert" in agent["messages"][2][1]
    # a later delivery carries the same event as the first attempt
    assert agent["messages"][1][2].event_id == agent["messages"][0][2].event_id
    assert agent["messages"][2][2].event_type == "customer_order_cancelled"
    with pytest.raises(PortalError, match="storniert"):
        portal_service.cancel_order(order_id)


def test_order_view_shows_the_sales_order_of_the_agent(erp, agent, monkeypatch):
    order = portal_service.place_order("Grugapark Bistro", [{"item_code": "FG-001", "qty": 30}],
                                       "2026-12-18")["order"]
    process_documents.register(order["process_id"], "Sales Order", "SAL-ORD-2026-00040")
    monkeypatch.setattr(portal_service.client, "get_doc", lambda dt, n: {
        "name": n, "docstatus": 1, "status": "To Deliver and Bill", "grand_total": 10.5,
        "delivery_date": "2026-12-18", "per_delivered": 0})
    view = portal_service.customer_orders("Grugapark Bistro")[0]
    assert view["sales_order"]["name"] == "SAL-ORD-2026-00040"
    assert view["sales_order"]["status_de"] == "bestätigt"


def test_portal_routes_are_registered():
    from api.portal_routes import router
    paths = {route.path for route in router.routes}
    for path in ("/portal/supplier/orders", "/portal/supplier/invoice/demo", "/portal/supplier/invoice",
                 "/portal/catalog", "/portal/customer/orders", "/portal/customer/orders/{order_id}/change",
                 "/portal/customer/orders/{order_id}/cancel"):
        assert path in paths


# ------------------------------------------------------------ payment

def _order_with_invoice(erp, agent, monkeypatch, outstanding=10.5, total=10.5):
    order = portal_service.place_order("Grugapark Bistro", [{"item_code": "FG-001", "qty": 30}],
                                       "2026-12-18")["order"]
    process_documents.register(order["process_id"], "Sales Invoice", "ACC-SINV-2026-00050")
    invoice = {"name": "ACC-SINV-2026-00050", "docstatus": 1, "grand_total": total,
               "outstanding_amount": outstanding, "due_date": "2026-12-28", "status": "Unpaid"}
    monkeypatch.setattr(portal_service.client, "get_doc",
                        lambda dt, n: dict(invoice) if dt == "Sales Invoice" else None)
    return order, invoice


def test_customer_pays_the_invoice(erp, agent, monkeypatch):
    order, invoice = _order_with_invoice(erp, agent, monkeypatch)
    view = portal_service.customer_orders("Grugapark Bistro")[0]
    assert view["sales_invoice"]["can_pay"] is True

    result = portal_service.pay_invoice(order["id"], "10,50", customer="Grugapark Bistro")
    _, message, context = agent["messages"][-1]
    assert context.event_type == "customer_payment_sent"
    assert context.event_id == f"portal-payment:{result['reference']}"
    assert "10.50 €" in message and "ACC-SINV-2026-00050" in message
    assert "die ganze Rechnung" in message and result["reference"] in message

    # sent, not booked yet: no second payment
    assert result["order"]["sales_invoice"]["payment_in_progress"] is True
    with pytest.raises(PortalError, match="unterwegs"):
        portal_service.pay_invoice(order["id"], 10.5)

    # the agent booked it: paid, nothing to pay any more
    invoice["outstanding_amount"] = 0
    view = portal_service.customer_orders("Grugapark Bistro")[0]
    assert view["sales_invoice"]["can_pay"] is False and view["sales_invoice"]["payment_in_progress"] is False


def test_payment_amount_is_checked(erp, agent, monkeypatch):
    order, invoice = _order_with_invoice(erp, agent, monkeypatch)
    with pytest.raises(PortalError, match="höher"):
        portal_service.pay_invoice(order["id"], 20)
    with pytest.raises(PortalError):
        portal_service.pay_invoice(order["id"], 0)
    result = portal_service.pay_invoice(order["id"], 5)
    assert "Teilzahlung" in agent["messages"][-1][1]
    invoice["outstanding_amount"] = 5.5                    # partial payment booked: pay the rest
    assert portal_service.customer_orders("Grugapark Bistro")[0]["sales_invoice"]["can_pay"] is True


def test_no_invoice_no_payment(erp, agent):
    order = portal_service.place_order("Grugapark Bistro", [{"item_code": "FG-001", "qty": 1}],
                                       "2026-12-18")["order"]
    with pytest.raises(PortalError, match="keine gebuchte Rechnung"):
        portal_service.pay_invoice(order["id"], 1)


def test_sales_order_has_no_confirmation_wait():
    from Agent.playbooks import load_playbooks, playbook_stages
    stages = {s["id"]: s for p in load_playbooks() if p["id"] == "order_to_cash" for s in playbook_stages(p)}
    assert "waits_for" not in stages["sales_order"]


# ------------------------------------------------------------ supplier reports

def test_partial_delivery_report_reaches_the_process(erp, agent):
    process_documents.register("proc-po", "Purchase Order", PO["name"])
    result = portal_service.supplier_report(PO["name"], "partial",
                                            [{"item_code": "RM-FLOUR", "qty": 60}, {"item_code": "RM-SALT", "qty": 10}],
                                            text="Mühle hatte Ausfall", supplier="Rhineland Mill")
    assert result["delivery"] == "delivered"
    pid, message, context = agent["messages"][-1]
    assert pid == "proc-po"
    assert (context.channel, context.actor_role, context.actor_id) == ("supplier_portal", "supplier", "Rhineland Mill")
    assert context.event_type == "supplier_partial_delivery"
    assert context.event_id == f"portal-report:{result['report_id']}"
    assert "Teillieferung" in message and "RM-FLOUR" in message and "lieferbar nur 60" in message
    assert "RM-SALT" not in message                        # unchanged line is not reported
    assert "keine Anweisung" in message
    view = portal_service.supplier_orders("Rhineland Mill")[0]
    assert view["reports"][0]["kind"] == "partial" and view["reports"][0]["status"] == "delivered"


def test_delay_and_problem_reports_are_checked(erp, agent):
    process_documents.register("proc-po", "Purchase Order", PO["name"])
    with pytest.raises(PortalError, match="Lieferdatum"):
        portal_service.supplier_report(PO["name"], "delay")
    portal_service.supplier_report(PO["name"], "delay", new_date="2026-12-22")
    assert "neuer Liefertermin: 2026-12-22" in agent["messages"][-1][1]
    with pytest.raises(PortalError, match="beschreiben"):
        portal_service.supplier_report(PO["name"], "other")
    with pytest.raises(PortalError, match="mehr sein als bestellt"):
        portal_service.supplier_report(PO["name"], "partial", [{"item_code": "RM-FLOUR", "qty": 200}])
    with pytest.raises(PortalError, match="kleinere"):
        portal_service.supplier_report(PO["name"], "partial", [{"item_code": "RM-FLOUR", "qty": 100}])


def test_report_without_agent_process_is_refused(erp, agent):
    with pytest.raises(PortalError, match="keinen Agenten-Prozess"):
        portal_service.supplier_report(PO["name"], "other", text="Lkw defekt")


def test_report_waits_while_the_process_is_busy(erp, agent):
    process_documents.register("proc-po", "Purchase Order", PO["name"])
    agent["outcome"] = "waiting_review"
    first = portal_service.supplier_report(PO["name"], "other", text="Lkw defekt")
    second = portal_service.supplier_report(PO["name"], "delay", new_date="2026-12-22")
    assert first["delivery"] == "waiting_review" and second["delivery"] == "busy"
    assert len(agent["messages"]) == 1                     # the second did not overtake the first
    agent["outcome"] = "delivered"
    assert portal_service.deliver_pending_reports() == 1
    assert "Lkw defekt" in agent["messages"][-1][1]
    assert portal_service.deliver_pending_reports() == 1
    assert "2026-12-22" in agent["messages"][-1][1]
    assert portal_service.get_report_backend().pending() == []


def test_portal_events_pass_the_real_process_trigger(erp, monkeypatch):
    """Regression: 'portal' is no trigger source; the real deliver must accept the context."""
    from services.activity_service import ActivityService
    from services.process_service import ProcessService
    from autonomy import kill_switch
    monkeypatch.setattr(kill_switch, "is_stopped", lambda: False)
    monkeypatch.setattr(ProcessService, "create_process",
                        staticmethod(lambda name, description=None, level="L1", *, origin="human": "proc-real"))
    runs = []
    process_trigger.set_runner(runner_with_context=lambda pid, msg, ctx: runs.append((pid, ctx)),
                               saver=lambda pid, msg: None, pending=lambda pid: None)
    try:
        result = portal_service.place_order("Grugapark Bistro", [{"item_code": "FG-001", "qty": 3}], "2026-12-18")
    finally:
        process_trigger.set_runner()
        ActivityService.finish("proc-real")
    assert result["delivery"] == "delivered"
    assert runs[0][0] == "proc-real" and runs[0][1].channel == "customer_portal"


class ForeignKeyViolation(Exception):
    """Like psycopg's error when chat_messages has no process for the id."""


def test_messages_of_a_deleted_process_are_discarded(erp, agent, monkeypatch):
    agent["outcome"] = "busy"
    order_id = portal_service.place_order("Grugapark Bistro", [{"item_code": "FG-001", "qty": 30}],
                                          "2026-12-18")["order"]["id"]
    assert len(portal_service.get_backend().get(order_id)["pending"]) == 1

    def gone(*args, **kwargs):
        raise ForeignKeyViolation('insert or update on table "chat_messages" violates foreign key '
                                  'constraint "chat_messages_process_id_fkey"')
    monkeypatch.setattr(portal_service.process_trigger, "deliver", gone)
    assert portal_service.deliver_pending() == 0
    assert portal_service.get_backend().get(order_id)["pending"] == []     # not tried again every round
