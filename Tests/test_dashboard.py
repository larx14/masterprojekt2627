"""
Dashboard data (services/dashboard_service.py) with a fake database.

Start: python -m pytest Tests/test_dashboard.py
"""

from datetime import datetime, timedelta, timezone

import pytest

from services import dashboard_service
from services.dashboard_service import DashboardService, calibration_bins


NOW = datetime.now(timezone.utc)
P1, P2 = "11111111-0000-0000-0000-000000000001", "22222222-0000-0000-0000-000000000002"


def _key(bill_no):
    return ('{"args": {"data": {"bill_no": "%s", "items": [{"item_code": "RM-001", "qty": 20}]}, '
            '"doctype": "Purchase Invoice"}, "tool": "erp_create"}' % bill_no)


DISTRIBUTION = [
    {"key": _key("RE-6827"), "count": 5, "models": {"deepseek": 1, "anthropic": 4}},
    {"key": _key("6827"), "count": 4, "models": {"deepseek": 4}},
    {"key": "MISSING", "count": 1, "models": {"anthropic": 1}},
]


def _decision(pid, step, decision, conf, correct=None, risk="draft", level="L2", mode=None, hits=None,
              distribution=None):
    action = {"tool": "erp_create", "args": {"doctype": "Purchase Order", "data": {
        "supplier": "Rhineland Mill GmbH", "items": [{"item_code": "RM-001", "qty": 20}]}}}
    return (f"d-{pid[:2]}-{step}", NOW - timedelta(hours=1), pid, step, "erp_create", risk, level, 5, conf,
            0.6, hits or [], decision, "reason", action, None, None, correct, f"Step {step}", mode, None,
            distribution)


class FakeDb:
    def execute(self, query, params=None):
        q = " ".join(query.split())
        if "to_regclass" in q:
            return [(True,)]
        if "FROM public.process_list WHERE id" in q:
            return [(P1, "Mehl", "Bäckerei", "ACTIVE", NOW, "L2")] if params[0] == P1 else []
        if "FROM public.process_list" in q:
            return [(P1, "Mehl", "Bäckerei", "ACTIVE", NOW, "L2", "goal"),
                    (P2, "Zucker", None, "INACTIVE", NOW - timedelta(days=2), "L3", None)]
        if "FROM public.decision_log WHERE process_id" in q:
            return [_decision(P1, "s1", "auto", 1.0, True),
                    _decision(P1, "s2", "escalate", 0.5, False, distribution=DISTRIBUTION)]
        if "FROM public.decision_log" in q:
            return [_decision(P1, "s1", "auto", 1.0, True), _decision(P1, "s2", "escalate", 0.6, False),
                    _decision(P1, "s0", "auto", 1.0, None, risk="read"),
                    _decision(P2, "s1", "auto", 0.8, True, level="L3", mode="ensemble",
                              hits=["invoice_mismatch"])]
        if "FROM public.process_documents WHERE process_id" in q:
            return [("Purchase Order", "PUR-ORD-1", NOW)]
        if "FROM public.process_documents" in q:
            return [(P1, "Purchase Order", "PUR-ORD-1", NOW)]
        if "FROM public.chat_messages WHERE process_id" in q:
            return [(7,)]
        if "FROM public.chat_messages" in q:
            return [(P1, NOW.replace(tzinfo=None), "assistant", "Ich warte auf die Rechnung.")]
        if "FROM public.mail_messages WHERE process_id" in q:
            return [(3, "in", NOW, "info@mill.de", None, "Teillieferung", "Nur 300 kg.", "delivered"),
                    (4, "out", NOW, "agent", "info@mill.de", "Re: Teillieferung", "Bitte klären.", "draft")]
        if "FROM public.inbound_invoices WHERE process_id" in q:
            return [(NOW, "karl@example.com", "delivered", '{"bill_no": "RE-1"}', None)]
        if "FROM public.inbound_invoices" in q:
            return [("delivered",), ("rejected_sender",)]
        raise AssertionError(q)


@pytest.fixture(autouse=True)
def fake_db(monkeypatch):
    monkeypatch.setattr(dashboard_service, "db", FakeDb())
    monkeypatch.setattr(dashboard_service, "_state",
                        lambda pid: "waiting_email" if pid == P1 else "idle")
    from services.log_service import LogService
    monkeypatch.setattr(LogService, "get_log", staticmethod(lambda pid: {"lines": [{"text": "Neuer Lauf"}]}))


def test_overview():
    data = DashboardService.overview(days=7)
    k = data["kpis"]
    assert (k["processes"], k["active"], k["waiting_email"]) == (2, 1, 1)
    assert k["decisions"] == 3                                   # read decisions do not count
    assert (k["auto_rate"], k["escalation_rate"], k["accuracy"]) == (0.667, 0.333, 0.667)
    assert k["invoices"] == {"delivered": 1, "rejected_sender": 1}

    p1 = next(p for p in data["processes"] if p["id"] == P1)
    assert (p1["state"], p1["decisions"], p1["auto"], p1["escalated"]) == ("waiting_email", 2, 1, 1)
    assert p1["documents"][0]["docname"] == "PUR-ORD-1"
    assert p1["last_message"]["content"] == "Ich warte auf die Rechnung."

    charts = data["charts"]
    assert len(charts["decisions_per_day"]) == 7
    assert charts["rule_hits"] == {"invoice_mismatch": 1}
    assert charts["by_level"]["L3"] == {"auto": 1}
    assert data["recent_decisions"][0]["summary"] == "erp_create · Purchase Order · RM-001 × 20 · Rhineland Mill GmbH"


def test_overview_only_test_cases(monkeypatch):
    """Processes by the number in the name, decisions by scenario_id; P01 is a simulation."""

    asked = []

    class TestCaseDb(FakeDb):
        def execute(self, query, params=None):
            q = " ".join(query.split())
            if q.endswith("FROM public.process_list ORDER BY created_at DESC"):
                return [(P1, "T01 Einkauf", None, "ACTIVE", NOW, "L2", None),
                        (P2, "Test Zucker", None, "ACTIVE", NOW, "L2", None),
                        (P2, "P01 Simulation", None, "ACTIVE", NOW, "L2", None)]
            if "FROM public.decision_log" in q or "SELECT status FROM public.inbound_invoices" in q:
                asked.append((q, params))
            if "FROM public.decision_log" in q and "scenario_id LIKE %s" in q:
                return [_decision(P1, "s1", "auto", 1.0, True)]
            return super().execute(query, params)

    monkeypatch.setattr(dashboard_service, "db", TestCaseDb())
    data = DashboardService.overview(days=7, tests=True)
    assert [p["name"] for p in data["processes"]] == ["T01 Einkauf"]
    assert (data["kpis"]["decisions"], data["filters"]["tests"]) == (1, True)
    assert asked[0][1][1] == "T%"
    assert "process_id::text = ANY(%s)" in asked[1][0] and asked[1][1][1] == [P1]

    asked.clear()
    data = DashboardService.overview(days=7)
    assert (len(data["processes"]), data["filters"]["tests"]) == (3, False)
    assert all("scenario_id" not in q and "ANY" not in q and len(params) == 1 for q, params in asked)


def test_overview_filtered_by_level():
    data = DashboardService.overview(days=7, level="L3")
    assert [p["name"] for p in data["processes"]] == ["Zucker"]
    assert data["kpis"]["decisions"] == 1


def test_process_detail():
    detail = DashboardService.process_detail(P1)
    assert detail["process"]["name"] == "Mehl" and detail["process"]["state"] == "waiting_email"
    assert detail["kpis"] == {"decisions": 2, "auto": 1, "escalated": 1, "avg_confidence": 0.75,
                              "documents": 1, "messages": 7}
    assert detail["invoices"][0]["invoice"] == {"bill_no": "RE-1"}
    assert detail["log"] == [{"text": "Neuer Lauf"}]
    assert DashboardService.process_detail(P2) is None


def test_calibration_bins():
    bins = calibration_bins([{"conf_consistency": 1.0, "correct": True},
                             {"conf_consistency": 0.9, "correct": False},
                             {"conf_consistency": 0.5, "correct": True},
                             {"conf_consistency": 0.5, "correct": None}])
    assert bins[-1] == {"bin": "0.8–1.0", "n": 2, "confidence": 0.95, "accuracy": 0.5}
    assert bins[2]["n"] == 1


def test_routes(monkeypatch):
    from fastapi.testclient import TestClient
    import main
    client = TestClient(main.app)
    assert client.get("/dashboard?days=7").status_code == 200
    assert client.get("/dashboard/process/kaputt").status_code == 400
    assert client.get(f"/dashboard/process/{P2}").status_code == 404
    assert client.get(f"/dashboard/process/{P1}").json()["kpis"]["messages"] == 7


def test_process_detail_variants():
    detail = DashboardService.process_detail(P1)
    first, second = detail["decisions"]
    assert first["variants"] == []                               # old entries without distribution

    chosen, other, missing = second["variants"]
    assert (chosen["chosen"], chosen["share"], chosen["models"]) == (True, 0.5, {"deepseek": 1, "anthropic": 4})
    assert chosen["fields"]["data.bill_no"] == "RE-6827"
    assert chosen["fields"]["data.items[0].qty"] == 20
    assert (other["chosen"], other["diff"], other["models"]) == (False, ["data.bill_no"], {"deepseek": 4})
    assert (missing["kind"], missing["diff"], missing["fields"]) == ("missing", [], {})


def test_variants_l3_choose_largest_executable():
    variants = dashboard_service._variants(
        [{"key": "MISSING", "count": 6}, {"key": _key("A"), "count": 4}], "L3", 10)
    assert [v["chosen"] for v in variants] == [False, True]
    assert dashboard_service._variants(
        [{"key": "MISSING", "count": 6}, {"key": _key("A"), "count": 4}], "L2", 10)[0]["chosen"]


def test_overview_has_no_variants():
    data = DashboardService.overview(days=7)
    assert all("variants" not in d and "distribution" not in d for d in data["recent_decisions"])


def _w(decision, conf, correct=None, level="L2", reason="", hits=None, human=None, mode="single",
       models=None, doctype="Purchase Order", pid=P1, risk="draft"):
    return {"decision": decision, "conf_consistency": conf, "correct": correct, "autonomy_level": level,
            "reason": reason, "rule_hits": hits or [], "human_action": human, "sampling_mode": mode,
            "sample_models": models, "process_id": pid, "risk": risk, "tool": "erp_create",
            "chosen_action": {"tool": "erp_create", "args": {"doctype": doctype}}}


def test_analysis_research_questions():
    writes = [
        _w("auto", 1.0, True, level="L3", pid=P2, mode="ensemble",
           models={"deepseek": {"samples": 5, "winner": 5}, "anthropic": {"samples": 5, "winner": 4}}),
        _w("auto", 0.5, False, level="L3", pid=P2, mode="ensemble", doctype="Purchase Invoice",
           models={"deepseek": {"samples": 5, "winner": 1}, "anthropic": {"samples": 5, "winner": 4}}),
        _w("escalate", 0.6, False, reason="Confidence 0.60 < threshold 0.80 (submit).", human="reject"),
        _w("escalate", 1.0, True, reason="Hard rules triggered: price_deviation.", hits=["price_deviation"],
           human="approve"),
        _w("escalate", 1.0, None, level="L1", reason="L1: every write action requires approval.",
           pid="p3", doctype="Material Request"),
        _w("needs_human", 0.2, True, reason="Most samples report missing information.", human="provide_info"),
    ]
    a = dashboard_service.analysis(writes)

    assert a["metrics"]["all"]["labelled"] == 5
    assert a["metrics"]["all"]["accuracy"] == 0.6
    assert a["metrics"]["ensemble"]["auroc"] == 1.0              # the right one had the higher confidence
    assert a["confidence_hist"][4] == {"bin": "0.8–1.0", "correct": 2, "wrong": 0, "unlabelled": 1}
    assert a["thresholds"][0] == {"threshold": 0.0, "coverage": 1.0, "error": 0.4}
    assert a["thresholds"][10] == {"threshold": 1.0, "coverage": 0.4, "error": 0.0}

    assert a["agreement"]["agree"]["decisions"] == 1 and a["agreement"]["agree"]["accuracy"] == 1.0
    assert a["agreement"]["disagree"]["decisions"] == 1 and a["agreement"]["disagree"]["accuracy"] == 0.0

    l2, l3 = a["by_level"]["L2"], a["by_level"]["L3"]
    assert (l2["decisions"], l2["escalated"], l2["interventions_per_process"]) == (3, 3, 3.0)
    assert (l3["auto_rate"], l3["auto_wrong"], l3["auto_error_rate"]) == (1.0, 1, 0.5)
    assert a["by_level"]["L1"]["processes_with_intervention"] == 1.0

    assert a["escalation_reasons"] == {"low_confidence": 1, "hard_rule": 1, "level_l1": 1, "missing_info": 1}
    assert a["human_actions"] == {"reject": 1, "approve": 1, "open": 1, "provide_info": 1}
    assert [s["doctype"] for s in a["by_step"]] == ["Material Request", "Purchase Order", "Purchase Invoice"]
    assert a["by_step"][1] == {"doctype": "Purchase Order", "auto": 1, "escalate": 2, "needs_human": 1}


def test_overview_contains_analysis():
    data = DashboardService.overview(days=7)
    assert set(data["analysis"]) >= {"metrics", "confidence_hist", "thresholds", "by_level", "by_step"}


def test_process_detail_shows_the_mails():
    mails = DashboardService.process_detail(P1)["mails"]
    assert [(m["direction"], m["status"]) for m in mails] == [("in", "delivered"), ("out", "draft")]
    assert mails[1]["recipient"] == "info@mill.de" and mails[1]["body"] == "Bitte klären."


def test_overview_shows_who_started_the_process():
    """Autonomous (goal) vs. human; old rows without origin are 'unknown'."""
    procs = {p["id"]: p for p in DashboardService.overview()["processes"]}
    assert (procs[P1]["origin"], procs[P1]["started_by"]) == ("goal", "agent")
    assert (procs[P2]["origin"], procs[P2]["started_by"]) == ("unknown", "unknown")
    detail = DashboardService.process_detail(P1)
    assert detail["process"]["started_by"] == "unknown"            # 6-column row of the fake


def test_calibration_views():
    writes = [_w("auto", 1.0, True), _w("auto", 1.0, False), _w("auto", 0.8, True),
              _w("escalate", 0.8, True, risk="submit"), _w("auto", 1.0, None, risk="payment")]
    writes[0]["conf_verbal"] = 0.93
    views = dashboard_service.calibration_views(writes)

    consistency, verbal = views["all"]
    # exact values: 0.8 and 1.0 are two points, not one bin
    assert [(p["confidence"], p["accuracy"], p["n"]) for p in consistency["points"]] == [(0.8, 1.0, 2), (1.0, 0.5, 2)]
    assert consistency["points"][1]["low"] < 0.5 < consistency["points"][1]["high"]
    assert verbal["n"] == 1

    draft, submit, payment = views["risk"]
    assert (draft["n"], submit["n"], payment["n"], payment["points"]) == (3, 1, 0, [])
    assert (draft["threshold"], submit["threshold"], payment["threshold"]) == (0.6, 0.8, None)
    assert [c["key"] for c in views["mode"]] == ["single", "ensemble"]


def test_overview_contains_calibration_views():
    assert set(DashboardService.overview(days=7)["charts"]["calibration_views"]) == {"all", "risk", "mode"}


def test_correction_view_has_the_numbers_of_the_report():
    def order(qty):
        return {"tool": "erp_create", "args": {"doctype": "Purchase Order", "data": {
            "supplier": "X", "items": [{"item_code": "RM-001", "qty": qty}]}}}

    base = {"process_id": "p", "risk": "draft", "tool": "erp_create", "autonomy_level": "L1", "rule_hits": []}
    writes = [                                                                          # oldest first
        {**base, "step_id": "s1", "decision": "escalate", "human_action": "revise", "corrected": True,
         "chosen_action": order(25), "final_action": None},
        {**base, "step_id": "s1", "decision": "escalate", "human_action": "approve", "corrected": False,
         "rule_hits": ["employee_change"], "chosen_action": order(50), "final_action": order(50)},
        {**base, "step_id": "s2", "decision": "escalate", "human_action": "approve", "corrected": False},
        {**base, "step_id": "s3", "decision": "auto", "autonomy_level": "L3", "correct": False},
    ]
    view = dashboard_service.correction_view(writes[::-1])                              # the dashboard: newest first
    assert (view["by_level"]["L1"]["n_reviews"], view["by_level"]["L1"]["correction_rate"]) == (2, 0.5)
    assert view["by_level"]["L2"]["correction_rate"] is None
    assert view["by_level"]["L3"]["correction_need"] == 1.0
    assert view["fields"] == {"Menge": 1}


def test_overview_contains_the_correction_rate():
    assert set(DashboardService.overview(days=7)["charts"]["corrections"]) == {"all", "by_level", "fields"}
