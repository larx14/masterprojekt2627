"""
Warehouse UI (services/warehouse_service.py): goods in and out reach the
process of the order as a message with the quantities. No ERPNext, no agent.
"""

import pytest

from services import process_documents, process_trigger, warehouse_service
from services.trigger_context import TriggerContext
from services.warehouse_service import WarehouseError

PO = {"doctype": "Purchase Order", "name": "PUR-ORD-2026-00130", "docstatus": 1, "supplier": "Rhineland Mill",
      "schedule_date": "2026-12-19", "per_received": 0,
      "items": [{"item_code": "RM-FLOUR", "item_name": "Flour", "qty": 100, "received_qty": 0, "uom": "kg"},
                {"item_code": "RM-SALT", "item_name": "Salt", "qty": 10, "received_qty": 0, "uom": "kg"}]}
SO = {"doctype": "Sales Order", "name": "SAL-ORD-2026-00050", "docstatus": 1, "customer": "Grugapark Bistro",
      "delivery_date": "2026-12-19", "per_delivered": 0,
      "items": [{"item_code": "FG-001", "item_name": "Wheat Roll", "qty": 30, "delivered_qty": 10, "uom": "Nos"}]}


@pytest.fixture
def setup(monkeypatch):
    docs = {"Purchase Order": PO, "Sales Order": SO}
    monkeypatch.setattr(warehouse_service.client, "get_doc", lambda dt, n: dict(docs[dt]) if docs[dt]["name"] == n else None)
    monkeypatch.setattr(warehouse_service.client, "get_list",
                        lambda dt, *a, **k: [{k2: docs[dt][k2] for k2 in docs[dt] if k2 != "items"}])
    calls = {"messages": [], "outcome": "delivered"}

    def deliver(pid, message, source=None, *, trigger_context=None, expected_wait_key=None):
        # same signature as process_trigger.deliver; the warehouse must send a context
        assert source is None and isinstance(trigger_context, TriggerContext)
        calls["messages"].append((pid, message, trigger_context))
        return calls["outcome"]
    monkeypatch.setattr(process_trigger, "deliver", deliver)
    # default: the process does not wait at the goods point (no checkpointer in tests)
    from services.agent_service import AgentService
    monkeypatch.setattr(AgentService, "waits_for", staticmethod(lambda pid, event: False))
    process_documents.register("proc-po", "Purchase Order", PO["name"])
    process_documents.register("proc-so", "Sales Order", SO["name"])
    from services.activity_service import ActivityService
    for pid in ("proc-po", "proc-so"):                  # in-memory status of other tests
        ActivityService.finish(pid)
    return calls


def _waiting(monkeypatch, waits):
    """waits: {process_id: event the process waits for}"""
    from services.agent_service import AgentService
    from services.process_service import ProcessService
    monkeypatch.setattr(ProcessService, "get_all_processes",
                        staticmethod(lambda: [(pid,) for pid in ("proc-po", "proc-so", "proc-x")]))
    monkeypatch.setattr(AgentService, "activity", staticmethod(
        lambda pid: {"running": False, "waiting": {"event": waits[pid]} if pid in waits else None}))


def test_lists_only_orders_whose_process_waits(setup, monkeypatch):
    _waiting(monkeypatch, {"proc-po": "goods_received", "proc-so": "goods_delivered"})
    inbound = warehouse_service.inbound()
    assert [o["name"] for o in inbound] == [PO["name"]] and inbound[0]["process_id"] == "proc-po"
    assert inbound[0]["items"][0] == {"item_code": "RM-FLOUR", "item_name": "Flour", "uom": "kg", "qty": 100.0, "done": 0.0}
    outbound = warehouse_service.outbound()
    assert outbound[0]["party"] == "Grugapark Bistro" and outbound[0]["items"][0]["done"] == 10.0


def test_order_not_waiting_is_not_listed(setup, monkeypatch):
    _waiting(monkeypatch, {"proc-po": "invoice_received"})       # goods already booked, waits for the invoice
    assert warehouse_service.inbound() == []
    assert warehouse_service.outbound() == []


def test_goods_in_complete(setup, monkeypatch):
    _waiting(monkeypatch, {"proc-po": "goods_received"})
    result = warehouse_service.report("in", PO["name"], [{"item_code": "RM-FLOUR", "qty": 100},
                                                         {"item_code": "RM-SALT", "qty": 10}])
    assert result["delivery"] == "delivered" and result["complete"] is True
    pid, message, context = setup["messages"][-1]
    assert pid == "proc-po"
    assert (context.source, context.channel, context.actor_role) == ("web", "warehouse_portal", "warehouse_employee")
    assert context.event_type == "goods_received"
    assert context.event_id == f"warehouse-event:{result['event_id']}:{PO['name']}"
    assert "Wareneingang" in message and "vollständig" in message and "100 kg RM-FLOUR" in message
    assert warehouse_service.inbound()[0]["last_report"]["status"] == "delivered"


def test_goods_in_partial(setup):
    result = warehouse_service.report("in", PO["name"], [{"item_code": "RM-FLOUR", "qty": 60},
                                                         {"item_code": "RM-SALT", "qty": 0}])
    assert result["complete"] is False
    message = setup["messages"][-1][1]
    assert "TEILLIEFERUNG" in message and "offen waren 100" in message and "RM-SALT" not in message


def test_goods_out_respects_what_is_already_delivered(setup):
    with pytest.raises(WarehouseError, match="höchstens 20"):
        warehouse_service.report("out", SO["name"], [{"item_code": "FG-001", "qty": 30}])
    result = warehouse_service.report("out", SO["name"], [{"item_code": "FG-001", "qty": 20}], "Fahrer: Tom")
    assert result["complete"] is True
    message = setup["messages"][-1][1]
    assert "Warenausgang" in message and "Delivery Note" in message and "Fahrer: Tom" in message


def test_input_is_checked(setup):
    with pytest.raises(WarehouseError):
        warehouse_service.report("sideways", PO["name"], [])
    with pytest.raises(WarehouseError, match="Menge > 0"):
        warehouse_service.report("in", PO["name"], [{"item_code": "RM-FLOUR", "qty": 0}])
    with pytest.raises(WarehouseError, match="nicht in"):
        warehouse_service.report("in", PO["name"], [{"item_code": "XX", "qty": 1}])
    with pytest.raises(WarehouseError, match="nicht gebucht"):
        warehouse_service.report("in", "PUR-ORD-2026-99999", [{"item_code": "RM-FLOUR", "qty": 1}])


def test_order_without_process_is_refused(setup, monkeypatch):
    monkeypatch.setattr(process_documents, "find_process", lambda dt, n: None)
    with pytest.raises(WarehouseError, match="keinen Agenten-Prozess"):
        warehouse_service.report("in", PO["name"], [{"item_code": "RM-FLOUR", "qty": 1}])


def test_busy_process_gets_it_later_in_order(setup):
    setup["outcome"] = "busy"
    warehouse_service.report("in", PO["name"], [{"item_code": "RM-FLOUR", "qty": 60}])
    warehouse_service.report("in", PO["name"], [{"item_code": "RM-SALT", "qty": 10}])
    assert len(setup["messages"]) == 1                  # second did not overtake the first
    setup["outcome"] = "delivered"
    assert warehouse_service.deliver_pending() == 1
    assert "RM-FLOUR" in setup["messages"][-1][1]
    assert warehouse_service.deliver_pending() == 1
    assert "RM-SALT" in setup["messages"][-1][1]
    assert warehouse_service.get_backend().pending() == []


def test_routes_are_registered():
    from api.warehouse_routes import router
    assert {r.path for r in router.routes} >= {"/warehouse/inbound", "/warehouse/outbound", "/warehouse/report"}


def test_report_continues_the_waiting_run(setup, monkeypatch):
    """Process waits at goods_received: the report resumes that wait (like the invoice e-mail)."""
    from services.activity_service import ActivityService
    from services.agent_service import AgentService
    monkeypatch.setattr(AgentService, "waits_for", staticmethod(lambda pid, event: event == "goods_received"))
    runs = []
    warehouse_service.set_runner(lambda pid, event, value, text: runs.append((pid, event, value, text)))
    try:
        result = warehouse_service.report("in", PO["name"], [{"item_code": "RM-FLOUR", "qty": 60}])
    finally:
        warehouse_service.set_runner(warehouse_service._run_in_background)
        ActivityService.finish("proc-po")
    assert result["delivery"] == "delivered"
    pid, event, value, text = runs[0]
    assert (pid, event, value["source"]) == ("proc-po", "goods_received", "warehouse")
    assert value["event_data"]["items"][0]["qty"] == 60 and "TEILLIEFERUNG" in value["text"]
    assert text.startswith("📥 Das Lager hat den Wareneingang zu PUR-ORD-2026-00130 freigegeben: 60 kg Flour")
    assert value["trigger_context"]["channel"] == "warehouse_portal"
    assert value["trigger_context"]["event_type"] == "goods_received"
    assert setup["messages"] == []                        # no new run, the waiting run continues


class ForeignKeyViolation(Exception):
    """Like psycopg's error when chat_messages has no process for the id."""


def test_message_of_a_deleted_process_is_discarded(setup, monkeypatch):
    setup["outcome"] = "busy"
    warehouse_service.report("in", PO["name"], [{"item_code": "RM-FLOUR", "qty": 60}])
    assert len(warehouse_service.get_backend().pending()) == 1

    def gone(*args, **kwargs):
        raise ForeignKeyViolation('violates foreign key constraint "chat_messages_process_id_fkey"')
    monkeypatch.setattr(warehouse_service.process_trigger, "deliver", gone)
    assert warehouse_service.deliver_pending() == 0
    assert warehouse_service.get_backend().pending() == []
