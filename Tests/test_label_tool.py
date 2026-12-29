"""
Tests for the label tool (Governance/label_tool.py).
No database: records and the update function are passed in.
"""

import io

import pytest

from Governance import label_tool
from Governance.fingerprint import INVALID, MISSING
from Governance.label_tool import (
    Erp, case_text, document_of, parse_answer, reports_since_request, reveal_text,
    run_all_correct, run_auto, run_interactive,
)


def action(supplier="Mühle Schmidt"):
    return {"step_id": "s1", "tool": "erp_create",
            "args": {"doctype": "Purchase Order",
                     "data": {"supplier": supplier,
                              "items": [{"item_code": "RM-001", "qty": 50, "rate": 0.8}]}}}


def record(id_, decision="auto", human=None, final=None, winner="k1", correct=None):
    return {"id": id_, "created_at": "2026-12-04 10:00", "autonomy_level": "L2",
            "risk": "draft", "tool": "erp_create", "decision": decision,
            "reason": "Confidence 1.00 >= threshold 0.60 (draft).",
            "conf_consistency": 0.7, "conf_verbal": 0.9, "n_samples": 10,
            "human_action": human, "corrected": None, "correct": correct,
            "instruction": "Bestell 50 kg Mehl bei Mühle Schmidt",
            "step_description": "Create a draft Purchase Order for 50 kg flour",
            "chosen_action": action(), "final_action": final,
            "distribution": [{"key": winner, "count": 7}, {"key": "k2", "count": 3}]}


class Updates:
    def __init__(self):
        self.calls = []

    def __call__(self, log_id, fields):
        self.calls.append((log_id, fields))


def test_case_text_shows_context_proposal_and_votes():
    text = case_text(record("a"), 1, 3)
    assert "[1/3]" in text
    assert "Bestell 50 kg Mehl" in text
    assert "Create a draft Purchase Order" in text
    assert "Mühle Schmidt" in text


def test_the_confidence_is_only_shown_after_the_label():
    text = case_text(record("a"), 1, 3)
    for hint in ("0.70", "7/10", "0.90", "Konfidenz", "Confidence", "Selbsteinschätzung"):
        assert hint not in text
    after = reveal_text(record("a"))
    assert "Konfidenz war 0.70 (7/10), Selbsteinschätzung 0.90. Confidence 1.00 >= threshold" in after

    answers, output = iter(["j", "s"]), []
    run_interactive([record("a"), record("b")], ask=lambda _: next(answers), update=Updates(), out=output.append)
    assert [i for i, text in enumerate(output) if "Konfidenz war" in text] == [2]     # after "j", not after "s"


def test_case_text_special_cases():
    executed = case_text(record("a", "escalate", "select", final=action("Bio-Mühle")))
    assert "Option gewählt" in executed and "Ausgeführt" in executed and "Bio-Mühle" in executed
    assert "Rückfrage" in case_text(record("b", "needs_human", winner=MISSING))
    assert "ungültig" in case_text(record("c", "escalate", winner=INVALID))
    assert "Aktuelles Label: falsch" in case_text(record("d", correct=False))


def test_parse_answer():
    assert parse_answer("j") is True
    assert parse_answer(" Nein ") is False
    assert parse_answer("") == "skip"
    assert parse_answer("q") == "quit"
    assert parse_answer("vielleicht") is None


def test_run_interactive_writes_labels_and_stops_on_quit():
    answers = iter(["j", "x", "n", "s", "q"])
    updates = Updates()
    output = []

    counts = run_interactive([record("a"), record("b"), record("c"), record("d")],
                             ask=lambda _: next(answers), update=updates, out=output.append)

    assert updates.calls == [("a", {"correct": True}), ("b", {"correct": False})]
    assert counts == {"richtig": 1, "falsch": 1, "übersprungen": 1}
    assert any("Bitte j, n, s oder q" in line for line in output)


def test_run_interactive_end_of_input_quits():
    def eof(_):
        raise EOFError

    updates = Updates()
    run_interactive([record("a")], ask=eof, update=updates, out=lambda _: None)
    assert updates.calls == []


def test_run_auto_uses_stored_reactions():
    updates = Updates()
    counts = run_auto([
        record("a", "escalate", "approve", final=action()),
        record("b", "escalate", "select", final=action("Bio-Mühle")),
        record("c", "escalate", "reject"),
        record("d", "needs_human", "provide_info", winner=MISSING),
        record("e"),                                   # auto, no reaction
    ], update=updates, ignore_fields=[])

    assert updates.calls == [
        ("a", {"correct": True}), ("b", {"correct": False}),
        ("c", {"correct": False}), ("d", {"correct": True}),
    ]
    assert counts["ohne Label"] == 1


# ------------------------------------------------------------ --all-correct

def run_of(*records, level="L3", name="Filiale Werden", scenario=None):
    return [{**r, "autonomy_level": level, "process_id": "p1", "process_name": name, "scenario_id": scenario}
            for r in records]


def test_all_correct_labels_only_what_the_agent_executed_itself():
    updates, output = Updates(), []
    records = run_of(record("a"), record("b", "blocked"), record("c", "escalate"),
                     record("d", correct=False), record("e"))

    counts = run_all_correct(records, ask=lambda _: "j", update=updates, out=output.append)

    assert updates.calls == [("a", {"correct": True}), ("e", {"correct": True})]
    assert counts == {"richtig": 2}
    text = "\n".join(output)
    assert "Filiale Werden, L3" in text and "50 × RM-001" in text
    assert "2 Entscheidungen. Bleiben offen: blocked: 1, escalate: 1" in text


@pytest.mark.parametrize("answer", ["n", "", "s", "vielleicht"])
def test_all_correct_needs_a_clear_yes(answer):
    updates = Updates()
    assert not run_all_correct(run_of(record("a")), ask=lambda _: answer, update=updates, out=lambda _: None)
    assert updates.calls == []


def test_case_text_names_the_process():
    assert "Prozess:  Filiale Werden (T01)" in case_text(run_of(record("a"), scenario="T01")[0])


@pytest.mark.parametrize("args", [
    ["--all-correct"], ["--all-correct", "--level", "L3"],
    ["--all-correct", "--process", "Werden", "--relabel"], ["--all-correct", "--process", "Werden", "--auto"]])
def test_all_correct_refuses_unclear_calls(args, monkeypatch):
    monkeypatch.setattr(label_tool, "fetch_records", lambda *a, **k: pytest.fail("must not load anything"))
    with pytest.raises(SystemExit):
        label_tool.main(args)


def test_all_correct_takes_one_level_and_exactly_one_test_case(monkeypatch, capsys):
    updates = Updates()
    monkeypatch.setattr(label_tool.decision_log, "update", updates)
    monkeypatch.setattr("sys.stdin", io.StringIO("j\n"))

    monkeypatch.setattr(label_tool, "fetch_records", lambda *a, **k: [
        *run_of(record("a"), scenario="T01"), *run_of(record("b"), scenario="T010")])
    assert label_tool.main(["--all-correct", "--scenario", "T01"]) == 0
    assert updates.calls == [("a", {"correct": True})]

    monkeypatch.setattr(label_tool, "fetch_records", lambda *a, **k: [
        *run_of(record("c")), *run_of(record("d"), level="L2")])
    with pytest.raises(SystemExit):
        label_tool.main(["--all-correct", "--process", "Werden"])
    assert len(updates.calls) == 1


# ------------------------------------------------------------ context

def message(time, text, role="user"):
    return (f"2026-12-04 {time}", role, text)


def test_reports_since_the_request():
    request = "Die Filiale Werden braucht 400 Brote."
    decision = {**record("a"), "instruction": request, "created_at": "2026-12-04 12:00+00:00"}
    messages = [
        message("08:00", "Bestell 5 kg Salz"),                             # an earlier run of this chat
        message("09:00", request),
        message("09:05", "Ich habe die Produktion angelegt.", "assistant"),
        message("09:10", "approve"),
        message("11:00", "Die Produktion ist fertig,\nnur 380 geworden"),
        message("12:30", "Die Ware ist in der Filiale angekommen"),        # after the decision
    ]
    assert reports_since_request(decision, messages) == ["Die Produktion ist fertig, nur 380 geworden"]
    assert reports_since_request(decision, []) == []

    text = case_text(decision, reports=["Die Produktion ist fertig, nur 380 geworden", "Zweite Meldung"])
    assert "Danach:   Die Produktion ist fertig, nur 380 geworden\n          Zweite Meldung" in text


def test_reports_of_the_warehouse_and_of_the_invoice_are_found():
    """The texts come from the services: if they change, EVENT_TEXTS has to change, too."""
    from Mail.invoice_service import announcement
    from services.warehouse_service import _announcement

    items = [{"item_code": "RM-001", "item_name": "Flour", "qty": 20.0, "uom": "Kg"}]
    texts = [_announcement("in", "PUR-ORD-1", items), _announcement("out", "SAL-ORD-1", items),
             announcement({"bill_no": "KF-1", "supplier": "Mill", "total": 45.0, "channel": "email"})]
    decision = {**record("a"), "created_at": "2026-12-04 12:00"}
    assert reports_since_request(decision, [message("11:00", t, "assistant") for t in texts]) == texts
    assert "20 Kg Flour" in texts[0]


@pytest.mark.parametrize("args, expected", [
    ({"doctype": "Purchase Order", "name": "PUR-ORD-1"}, ("Purchase Order", "PUR-ORD-1")),
    ({"purchase_order": "PUR-ORD-1", "item_code": "RM-001", "qty": 5}, ("Purchase Order", "PUR-ORD-1")),
    ({"sales_order": "SAL-ORD-1", "item_code": "FG-001", "qty": 5}, ("Sales Order", "SAL-ORD-1")),
    ({"doctype": "Purchase Order", "data": {"supplier": "X"}}, None),
    ({}, None),
])
def test_document_of(args, expected):
    assert document_of({"tool": "x", "args": args}) == expected


def submit(name="PUR-ORD-1", doctype="Purchase Order"):
    return {"tool": "erp_submit", "args": {"doctype": doctype, "name": name}}


ORDER = {"name": "PUR-ORD-1", "supplier": "Rhineland Mill", "grand_total": 47.5, "status": "To Receive and Bill",
         "owner": "agent@example.com", "taxes": [], "items": [
             {"item_code": f"RM-00{i}", "item_name": f"Item {i}", "qty": i, "uom": "Bag", "rate": 9.5, "idx": i,
              "warehouse": "Store"} for i in (1, 2, 3, 4)]}


def test_a_booked_document_is_shown_with_its_content_and_a_link():
    calls = []

    def get_doc(doctype, name):
        calls.append(name)
        return ORDER if name == "PUR-ORD-1" else None

    erp = Erp(get_doc, "https://erp.example.com/")
    lines = erp.lines(submit())
    assert lines[0] == "Beleg:    https://erp.example.com/app/purchase-order/PUR-ORD-1"
    assert lines[1:] == [
        "  - Supplier: Rhineland Mill", "  - Status: To Receive and Bill",
        *(f"  - {i} Bag × RM-00{i} (Item {i}) at €9.50, Warehouse: Store" for i in (1, 2, 3, 4)),      # all rows
        "  - Total: €47.50"]
    assert erp.lines(submit()) == lines and calls == ["PUR-ORD-1"]                       # loaded once
    assert "nicht (mehr)" in erp.lines(submit("PUR-ORD-9"))[1]
    assert erp.lines(action()) == []                                                     # nothing booked yet
    assert "Rhineland Mill" in case_text({**record("a"), "chosen_action": submit()}, document=lines)


def test_payment_and_work_order_show_what_matters(monkeypatch):
    monkeypatch.delenv("ERPNEXT_URL", raising=False)
    payment = {"payment_type": "Pay", "party": "Mill", "paid_amount": 45.0, "status": "Submitted",
               "references": [{"reference_doctype": "Purchase Invoice", "reference_name": "ACC-PINV-1",
                               "allocated_amount": 45.0, "outstanding_amount": 0}]}
    work_order = {"production_item": "FG-005", "item_name": "Spelt Bread", "qty": 400, "status": "Not Started",
                  "required_items": [{"item_code": "RM-001"}]}
    docs = {"ACC-PAY-1": payment, "MFG-WO-1": work_order}
    erp = Erp(lambda doctype, name: docs[name], "")
    text = "\n".join(erp.lines(submit("ACC-PAY-1", "Payment Entry")))
    assert "Beleg:    Payment Entry ACC-PAY-1" in text                                   # no URL known
    assert "ACC-PINV-1" in text and "Total: €45.00" in text and "Mill" in text
    assert "  - Item: FG-005 (Spelt Bread)" in erp.lines(submit("MFG-WO-1", "Work Order"))


def test_without_erpnext_the_tool_waits_only_once():
    from Agent.tools.erpnext_client import ERPNextError
    calls = []

    def offline(doctype, name):
        calls.append(name)
        raise ERPNextError("Request failed: HTTPSConnectionPool(host='erp', port=443): timed out")

    erp = Erp(offline, "https://erp")
    assert erp.lines(submit("A")) == ["Beleg:    https://erp/app/purchase-order/A",
                                      "  - ERPNext ist nicht erreichbar (VPN an?)."]
    assert "nicht erreichbar" in erp.lines(submit("B"))[1] and calls == ["A"]


def test_one_document_without_permission_does_not_stop_the_others():
    from Agent.tools.erpnext_client import ERPNextError

    def get_doc(doctype, name):
        if name == "A":
            raise ERPNextError("HTTP 403: Forbidden")
        return ORDER

    erp = Erp(get_doc, "https://erp")
    assert "HTTP 403" in erp.lines(submit("A"))[1]
    assert "Supplier: Rhineland Mill" in erp.lines(submit("B"))[1]


def test_rules_and_blocked_actions():
    text = case_text({**record("a", "blocked"), "rule_hits": ["maximum_stock_coverage_exceeded", "price_deviation"]})
    assert "blockiert, nicht ausgeführt" in text
    assert "Regeln:   maximum stock coverage exceeded, price deviation" in text
    assert "Falsch = der Vorschlag verstößt wirklich gegen die Regel" in text
    assert "Regeln:" not in case_text(record("a"))


# ------------------------------------------------------------ the other proposals

def distribution_of(*groups):
    """Real fingerprints of the gate, e.g. (4, 25, "Kg"), (1, 25, "Bag")."""
    from Governance.config import get_config
    from Governance.confidence import score
    from Governance.sampling import distribution_by_model
    from Governance.fingerprint import fingerprint
    from Governance.units import with_unit_factors
    from Tests.test_units import get_doc, order

    samples = [{**(order(qty, unit) if qty else {"missing_info": ["qty"], "args": {}}), "model": model}
               for count, qty, unit, model in groups for _ in range(count)]
    samples, ignore = with_unit_factors(samples, get_doc), get_config()["ignore_fields"]
    result = score(samples, ignore)
    return distribution_by_model(result["distribution"], samples, [fingerprint(s, ignore) for s in samples])


def test_the_other_proposals_are_shown_after_the_label():
    distribution = distribution_of((4, 25, "Kg", "deepseek"), (1, 25, "Bag", "mistral"))
    text = reveal_text({**record("a"), "distribution": distribution, "n_samples": 5, "conf_consistency": 0.8})
    assert "Konfidenz war 0.80 (4/5)" in text
    assert "1× Qty (RM-001): 625 statt 25, Rate (RM-001): 0.02 statt 0.6 [mistral]" in text
    unanimous = distribution_of((5, 25, "Kg", "deepseek"))
    assert "Andere Vorschläge" not in reveal_text({**record("a"), "distribution": unanimous})


def test_samples_that_miss_something():
    asked = distribution_of((4, 25, "Kg", "deepseek"), (1, 0, None, "openai"))
    assert "1× eine Angabe fehlt [openai]" in reveal_text({**record("a"), "distribution": asked})
    # most samples miss something: the few proposals are shown as they are
    question = distribution_of((4, 0, None, "openai"), (1, 25, "Kg", "deepseek"))
    text = reveal_text({**record("a", "needs_human"), "distribution": question})
    assert "Qty (RM-001): 25" in text and "statt" not in text
    # L3 took the largest executable variant, although most samples missed something
    text = reveal_text({**record("a"), "autonomy_level": "L3", "distribution": question})
    assert "4× eine Angabe fehlt [openai]" in text and "Qty" not in text


def test_a_wrong_supplier_invoice_is_not_offered(monkeypatch):
    """The human decided about the invoice as billed, there is no proposal of the agent to label."""
    import sys
    from types import SimpleNamespace

    rows = [{"id": "a", "rule_hits": ["invoice_mismatch"]}, {"id": "b", "rule_hits": ["new_supplier"]}, {"id": "c"}]
    fake = SimpleNamespace(execute=lambda *a: [
        tuple(r.get(f) for f in (*label_tool.FIELDS, "process_name")) for r in rows])
    monkeypatch.setitem(sys.modules, "config.db_connection", SimpleNamespace(db=fake))
    assert [r["id"] for r in label_tool.fetch_records()] == ["b", "c"]
