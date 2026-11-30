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
