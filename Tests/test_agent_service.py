"""
AgentService with the real graph (mocked LLM, tools and database):
new run, pause, resume via the next chat message, like the frontend does.

Start: python -m pytest Tests/test_agent_service.py
"""

from services import agent_service
from services.agent_service import AgentService, RESET_FIELDS, _new_run_input, _resume_value

from Tests.test_waiting import graph  # noqa: F401  (pytest fixture)
import pytest 

def test_new_run_selects_and_logs_the_playbook():
    state = _new_run_input("Beschaffe 20 kg Mehl", None)
    assert state["playbook_id"] == "purchase_to_pay"
    assert state["process_id"] is None
    assert state["history"][0]["event"] == "run_started"
    assert all(state[k] == v for k, v in RESET_FIELDS.items())
    # process memory is not reset
    assert "facts" not in RESET_FIELDS and "documents" not in RESET_FIELDS


def test_resume_value_depends_on_the_pause():
    assert _resume_value("hab ich erhalten", {"type": "wait"}) == {"text": "hab ich erhalten"}
    assert _resume_value("ja", {"type": "escalate", "options": []})["action"] == "approve"


@pytest.mark.usefixtures("legacy_workflow_config")
def test_chat_flow_with_waiting_points(graph, monkeypatch):
    g, tool, _ = graph
    monkeypatch.setattr(agent_service, "get_graph", lambda: g)
    monkeypatch.setattr(agent_service, "_load_context", lambda pid: {
        "chat_history": [], "process_context": {"name": "Mehl", "description": None},
        "autonomy_level": "L3"})
    monkeypatch.setattr(agent_service.ActivityService, "update", lambda *a: None)

    messages = []
    pid = "11111111-1111-1111-1111-111111111111"

    first = AgentService.process_instruction("Beschaffe 20 kg Mehl", pid, notify=messages.append)
    assert first["status"] == "waiting_for_event"
    assert first["message"] == (
        "Ich habe die Materialanforderung Material Request-0001 und die Bestellung "
        "Purchase Order-0001 angelegt. Ich warte auf die Info vom Lager, ob die Ware eingegangen ist. "
        "Sobald das Lager den Wareneingang freigibt, mache ich automatisch weiter.")
    assert messages == []          # no progress messages in the chat (CHAT_PROGRESS off)
    # buttons for the chat page
    labels = [a["label"] for a in first["waiting"]["actions"]]
    assert labels == ["Abbrechen"]                 # only the warehouse confirms the goods
    assert first["waiting"]["auto"] == "warehouse"

    # typed in the chat: refused, still waiting
    refused = AgentService.process_instruction("Ware ist da", pid, notify=messages.append)
    assert refused["status"] == "waiting_for_event"
    assert refused["message"].startswith("Das kann nur das Lager bestätigen")
    assert AgentService.pending_wait(pid)["stage"] == "goods_receipt"

    # the warehouse page releases the goods receipt
    second = AgentService.resume_with_event(pid, "goods_received", {"text": "Lager meldet Wareneingang: 20 kg Mehl", "source": "warehouse",
                                                                       "event_data": {"items": [{"item_code": "RM-FLOUR", "qty": 20}]}}, notify=messages.append)
    assert second["status"] == "waiting_for_event"
    assert second["message"] == (
        "Ich habe den Wareneingang Purchase Receipt-0001 angelegt. "
        "Ich warte auf die Rechnung. Sobald sie eingegangen ist, mache ich automatisch weiter. "
        "Du kannst sie auch manuell freigeben.")
    assert second["waiting"]["actions"][0] == {"label": "Manuell freigeben",
                                               "message": "Rechnung manuell freigeben", "kind": "confirm"}
    assert second["waiting"]["auto"] == "email"

    third = AgentService.process_instruction("Rechnung erhalten", pid, notify=messages.append)
    assert third["status"] == "process_completed"
    assert third["message"] == "done"
    assert tool.calls[-1] == "Purchase Invoice"

    # the process_id reaches the state (decision log, finalizer)
    state = g.get_state({"configurable": {"thread_id": pid}}).values
    assert state["process_id"] == pid
    assert state["governance"]["process_id"] == pid


def test_activity_reports_the_buttons():
    from services.activity_service import ActivityService
    ActivityService.start("p-x")
    assert ActivityService.get("p-x")["waiting"] is None
    ActivityService.finish("p-x", {"stage": "invoice", "actions": []})
    assert ActivityService.get("p-x") == {"running": False, "text": "",
                                          "waiting": {"stage": "invoice", "actions": []}}
    ActivityService.start("p-x")          # next message hides the buttons
    assert ActivityService.get("p-x")["waiting"] is None


def test_status_line_uses_the_speech_of_the_step():
    from services.agent_service import _label
    state = {"plan": [{"id": "s1", "speech": "Ich lege die Bestellung an.", "description": "Create PO"},
                      {"id": "s2", "description": "Submit PO"}], "current_step": 0}
    assert _label("executor", state) == "Ich lege die Bestellung an (1/2)"
    assert _label("planner", state) == "Ich plane die Aufgabe …"
    assert _label("__start__", state) is None


def test_process_list_states(monkeypatch):
    from fastapi.testclient import TestClient

    import main
    from services.activity_service import ActivityService
    from services.process_service import ProcessService

    ids = ["a1", "b2", "c3", "d4"]
    monkeypatch.setattr(ProcessService, "get_all_processes", staticmethod(lambda: [(i,) for i in ids]))
    ActivityService.start("a1")
    ActivityService.finish("b2", {"kind": "event", "auto": "email", "actions": [{}]})
    ActivityService.finish("c3", {"kind": "approval", "actions": []})
    ActivityService.finish("d4")

    states = TestClient(main.app).get("/processes/activity").json()
    assert {pid: s["state"] for pid, s in states.items()} == {
        "a1": "running", "b2": "waiting_email", "c3": "waiting_user", "d4": "idle"}
    ActivityService.finish("a1")


def test_delete_process_endpoint(monkeypatch):
    from fastapi.testclient import TestClient

    import main
    from services.activity_service import ActivityService
    from services.process_service import ProcessService

    deleted = []
    monkeypatch.setattr(ProcessService, "get_process", staticmethod(lambda pid: (pid,) if pid != "nope" else None))
    monkeypatch.setattr(ProcessService, "delete_process",
                        staticmethod(lambda pid: deleted.append(pid) or {"public.chat_messages": 3}))
    client = TestClient(main.app)

    assert client.delete("/processes/nope").status_code == 404

    ActivityService.start("busy")
    assert client.delete("/processes/busy").status_code == 409     # agent works: not deleted
    ActivityService.finish("busy")

    response = client.delete("/processes/p-del")
    assert response.status_code == 200 and response.json()["rows"] == {"public.chat_messages": 3}
    assert deleted == ["p-del"] and not ActivityService.is_known("p-del")


def test_delete_process_data_deletes_every_table_in_one_transaction(monkeypatch):
    from services import process_service

    statements = []

    class Cursor:
        rowcount = 2
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def execute(self, sql, params): statements.append((" ".join(sql.split()), params))
        def fetchone(self): return {"exists": "inbound" not in statements[-1][1][0]}

    class Conn:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def transaction(self): return self
        def cursor(self): return Cursor()

    class Pool:
        def connection(self): return Conn()

    import config.db_connection as dbc
    monkeypatch.setattr(dbc, "get_pool", lambda: Pool())

    result = process_service.delete_process_data("p-1")
    deletes = [sql for sql, _ in statements if sql.startswith("DELETE")]
    assert deletes == [
        "DELETE FROM public.chat_messages WHERE process_id = %s",
        "DELETE FROM public.decision_log WHERE process_id = %s",
        "DELETE FROM public.process_documents WHERE process_id = %s",
        "DELETE FROM public.mail_messages WHERE process_id = %s",
        "DELETE FROM public.agenda WHERE process_id = %s",
        "DELETE FROM public.process_list WHERE id = %s",          # inbound_invoices missing: skipped
    ]
    # notes stay (the agent's memory), only unlinked from the process
    assert ("UPDATE public.agent_notes SET process_id = NULL WHERE process_id = %s", ("p-1",)) in statements
    assert result["public.process_list"] == 2
    # waiting portal / warehouse messages of the process are discarded, not delivered later
    updates = [sql for sql, _ in statements if sql.startswith("UPDATE public.")]
    assert any(u.startswith("UPDATE public.portal_orders SET pending = '[]'") for u in updates)
    assert any("portal_reports SET status = 'discarded'" in u for u in updates)
    assert any("warehouse_events SET status = 'discarded'" in u for u in updates)
