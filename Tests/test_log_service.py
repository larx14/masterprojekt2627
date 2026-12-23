"""
Technical log (GET /processes/{id}/log) from the agent history and the
decision log, after a real graph run with mocks.

Start: python -m pytest Tests/test_log_service.py
"""

import pytest

import Agent.graph as graph_module
from Governance import decision_log
from services import agent_service, log_service
from services.agent_service import AgentService
from services.log_service import LogService, format_event

from Tests.test_waiting import graph  # noqa: F401  (pytest fixture)


PID = "22222222-2222-2222-2222-222222222222"

@pytest.mark.usefixtures("legacy_workflow_config")
def test_log_of_a_chat_with_waiting_point(graph, monkeypatch):
    g, _, _ = graph
    monkeypatch.setattr(agent_service, "get_graph", lambda: g)
    monkeypatch.setattr(graph_module, "get_graph", lambda: g)
    monkeypatch.setattr(agent_service, "_load_context", lambda pid: {
        "chat_history": [], "process_context": {}, "autonomy_level": "L3"})
    monkeypatch.setattr(agent_service.ActivityService, "update", lambda *a: None)

    # decision_log rows from the in-memory backend (conftest) instead of Supabase
    def rows(pid):
        return [{"id": log_id, **record} for log_id, record in decision_log.get_backend().records.items()]
    monkeypatch.setattr(log_service, "load_decisions", rows)

    AgentService.process_instruction("Beschaffe 20 kg Mehl", PID)
    AgentService.resume_with_event(PID, "goods_received", {"text": "hab ich erhalten", "source": "warehouse"})

    log = LogService.get_log(PID)
    kinds = [line["kind"] for line in log["lines"]]
    texts = "\n".join(line["text"] for line in log["lines"])

    assert log["waiting"] is True                     # waits for the invoice
    assert kinds[0] == "run" and "Playbook purchase_to_pay" in texts
    assert "Plan: 4 Schritte" in texts
    assert "Gate [draft] → auto" in texts and "Konfidenz 1.00 (5 Samples)" in texts
    assert "Gewartet auf goods_received – Antwort: „hab ich erhalten“" in texts
    assert texts.splitlines()[-1].startswith("Wartet gerade in: event_wait")
    assert all(line["time"] for line in log["lines"][:-1])
    assert len(log["decisions"]) >= 3


def test_invalid_process_id():
    with pytest.raises(ValueError):
        LogService.get_log("not-a-uuid")


def test_gate_line_shows_the_human_reaction():
    event = {"event": "governance_decision", "step_id": "s2", "risk": "submit", "decision": "escalate",
             "conf_consistency": 0.6, "n_samples": 10, "threshold": 0.8, "rule_hits": ["amount_limit"],
             "reason": "Hard rules triggered: amount_limit.", "log_id": "abc"}
    kind, text = format_event(event, {"s2": {"speech": "Ich reiche die Bestellung ein."}},
                              {"abc": {"human_action": "approve", "correct": True}})
    assert kind == "gate"
    assert text.startswith("s2 (Ich reiche die Bestellung ein.): Gate [submit] → escalate")
    assert "Schwelle 0.80" in text and "Regeln: amount_limit" in text
    assert text.endswith("· Mensch: approve · Label: richtig")
