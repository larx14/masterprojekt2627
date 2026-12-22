"""
Tests for completing prepared actions with the ERPNext draft
(no LLM, ERPNext or database needed).

Start: python -m pytest Tests/test_draft_completion.py
"""

from Agent.draft_completion import complete_from_draft


DRAFT = {
    "doctype": "Payment Entry", "name": "new-payment-entry-1", "docstatus": 0,
    "payment_type": "Pay", "party_type": "Supplier", "party": "Kettwig Farm",
    "paid_from": "1810 - Bank 1 - MP", "paid_to": "3310 - Payables - MP",
    "paid_amount": 45, "received_amount": 45,
    "references": [{"reference_doctype": "Purchase Invoice", "reference_name": "ACC-PINV-1",
                    "allocated_amount": 45, "outstanding_amount": 45}],
}


def sample(**data):
    return {"tool": "erp_create", "args": {"doctype": "Payment Entry", "data": data}}


def test_missing_mandatory_field_is_taken_from_the_draft():
    result = complete_from_draft(sample(party="Kettwig Farm", paid_amount=45, reference_no="KF-PAY-1"), DRAFT)
    data = result["args"]["data"]
    assert data["received_amount"] == 45
    assert data["reference_no"] == "KF-PAY-1"            # own value kept
    assert data["references"][0]["allocated_amount"] == 45


def test_own_values_are_never_overwritten():
    result = complete_from_draft(sample(paid_amount=40, paid_to="3311 - Other - MP"), DRAFT)
    assert result["args"]["data"]["paid_amount"] == 40
    assert result["args"]["data"]["paid_to"] == "3311 - Other - MP"


def test_no_protected_or_unapproved_fields_are_copied():
    data = complete_from_draft(sample(party="Kettwig Farm"), DRAFT)["args"]["data"]
    assert "name" not in data and "docstatus" not in data and "doctype" not in data
    assert "outstanding_amount" not in data["references"][0]


def test_without_draft_nothing_changes():
    candidate = sample(party="Kettwig Farm")
    assert complete_from_draft(candidate, None) is candidate


# ------------------------------------------------------------ Stock Entry of a Work Order

TRANSFER = {
    "doctype": "Stock Entry", "name": "new-1", "docstatus": 0, "purpose": "Material Transfer for Manufacture",
    "stock_entry_type": "Material Transfer for Manufacture", "company": "Masterprojekt", "work_order": "MFG-WO-1",
    "fg_completed_qty": 50, "from_warehouse": None, "to_warehouse": "WIP", "posting_date": "2026-12-22",
    "posting_time": "18:26:00.5", "set_posting_time": 0, "additional_costs": [], "total_amount": 1.234,
    "items": [{"item_code": "RM-001", "qty": 3, "uom": "Kg", "s_warehouse": "Store", "t_warehouse": "WIP",
               "basic_amount": 1.23, "actual_qty": 100}],
}


def entry(**data):
    return {"tool": "erp_create", "args": {"doctype": "Stock Entry", "data": data}}


def test_stock_entry_samples_differ_only_in_decisions():
    from Governance.fingerprint import fingerprint
    samples = [
        entry(**TRANSFER),                                                    # everything copied
        entry(work_order="MFG-WO-1", posting_time="18:26:18", set_posting_time=1,
              from_warehouse="Store", items=[{"item_code": "RM-001", "qty": 3}]),
        entry(items=[{"item_code": "RM-001", "qty": 3, "basic_rate": 0.6, "s_warehouse": "Store"}]),
    ]
    done = [complete_from_draft(s, TRANSFER) for s in samples]
    assert len({fingerprint(c, (), TRANSFER) for c in done}) == 1
    data = done[1]["args"]["data"]
    assert data == {"stock_entry_type": "Material Transfer for Manufacture", "company": "Masterprojekt",
                    "purpose": "Material Transfer for Manufacture", "work_order": "MFG-WO-1", "fg_completed_qty": 50,
                    "to_warehouse": "WIP", "items": [{"item_code": "RM-001", "qty": 3, "uom": "Kg",
                                                      "s_warehouse": "Store", "t_warehouse": "WIP"}]}
    # another quantity is a real difference
    other = complete_from_draft(entry(items=[{"item_code": "RM-001", "qty": 4}]), TRANSFER)
    assert fingerprint(other, (), TRANSFER) != fingerprint(done[0], (), TRANSFER)


def test_copied_system_fields_and_booking_time_are_removed():
    draft = {**DRAFT, "posting_date": "2026-12-22", "posting_time": "18:26:00"}
    data = complete_from_draft(sample(**{**draft, "reference_no": "X"}), draft)["args"]["data"]
    assert not {"name", "docstatus", "doctype", "posting_time"} & set(data)
    # a posting date of its own is a decision
    data = complete_from_draft(sample(posting_date="2026-12-20", set_posting_time=1), draft)["args"]["data"]
    assert data["posting_date"] == "2026-12-20" and data["set_posting_time"] == 1


def test_draft_of_the_step_before_is_used():
    """Two Work Orders prepared one after the other: each Stock Entry has its own draft."""
    from Governance.fingerprint import find_reference
    results = {s: {"result": {"mapped": True, "target_doctype": "Stock Entry", "data": {"work_order": w}}}
               for s, w in (("map1", "MFG-WO-1"), ("map2", "MFG-WO-2"))}
    assert find_reference(results, "Stock Entry", ["map1"]) == {"work_order": "MFG-WO-1"}
    assert find_reference(results, "Stock Entry") == {"work_order": "MFG-WO-2"}
