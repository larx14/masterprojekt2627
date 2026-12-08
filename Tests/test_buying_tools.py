"""
Tests for the buying tools (Agent/tools/buying_tools.py):
erp_buying_options and erp_next_number. ERPNext is replaced by a fake client.
"""

import pytest

from Agent.tools import buying_tools
from Agent.tools.buying_tools import buying_options, next_number, run_buying_tool


ITEMS = [
    {"name": "RM-001", "item_name": "Wheat Flour Type 550", "stock_uom": "Kg", "is_purchase_item": 1, "disabled": 0,
     "default_supplier": "Rhineland Mill GmbH"},
    {"name": "RM-002", "item_name": "Rye Flour Type 1150", "stock_uom": "Kg", "is_purchase_item": 1, "disabled": 0,
     "default_supplier": "Rhineland Mill GmbH"},
    {"name": "RM-003", "item_name": "Spelt Flour Type 630", "stock_uom": "Kg", "is_purchase_item": 1, "disabled": 0,
     "default_supplier": "Rhineland Mill GmbH"},
    {"name": "RM-013", "item_name": "Apples", "stock_uom": "Kg", "is_purchase_item": 1, "disabled": 0,
     "default_supplier": "Kettwig Farm"},
    {"name": "FG-012", "item_name": "Apple Cake (Slice)", "stock_uom": "Nos", "is_purchase_item": 0, "disabled": 0},
]

ORDERS = [  # item lines of submitted Purchase Orders
    {"docstatus": 1, "name": "PO-1", "supplier": "Rhineland Mill GmbH", "transaction_date": "2026-10-19", "item_code": "RM-001", "qty": 500, "rate": 0.6},
    {"docstatus": 1, "name": "PO-1", "supplier": "Rhineland Mill GmbH", "transaction_date": "2026-10-19", "item_code": "RM-002", "qty": 200, "rate": 0.75},
    {"docstatus": 1, "name": "PO-2", "supplier": "Rhineland Mill GmbH", "transaction_date": "2026-11-05", "item_code": "RM-001", "qty": 500, "rate": 0.6},
    {"docstatus": 1, "name": "PO-3", "supplier": "Kettwig Farm", "transaction_date": "2026-12-04", "item_code": "RM-001", "qty": 10, "rate": 2.0},
    {"docstatus": 1, "name": "PO-4", "supplier": "Kettwig Farm", "transaction_date": "2026-11-30", "item_code": "RM-013", "qty": 30, "rate": 1.5},
    {"docstatus": 1, "name": "PO-5", "supplier": "Kettwig Farm", "transaction_date": "2026-12-04", "item_code": "RM-013", "qty": 40, "rate": 1.4},
]

PRICE_LISTS = [{"name": n, "buying": 1, "enabled": 1} for n in
               ("Purchase Prices", "Rhineland Mill GmbH Prices", "Ruhr Baking Supplies GmbH Prices")]
SUPPLIERS = [{"name": "Rhineland Mill GmbH", "default_price_list": "Rhineland Mill GmbH Prices", "disabled": 0},
             {"name": "Ruhr Baking Supplies GmbH", "default_price_list": None, "disabled": 0},
             {"name": "Kettwig Farm", "default_price_list": None, "disabled": 0}]
ITEM_PRICES = [
    {"buying": 1, "item_code": "RM-001", "price_list": "Purchase Prices", "price_list_rate": 0.6, "supplier": None, "uom": "Kg"},
    {"buying": 1, "item_code": "RM-001", "price_list": "Rhineland Mill GmbH Prices", "price_list_rate": 0.58, "supplier": None, "uom": "Kg"},
    {"buying": 1, "item_code": "RM-001", "price_list": "Ruhr Baking Supplies GmbH Prices", "price_list_rate": 0.65,
     "supplier": "Ruhr Baking Supplies GmbH", "uom": "Kg"},
    {"buying": 1, "item_code": "RM-001", "price_list": "Ruhr Baking Supplies GmbH Prices", "price_list_rate": 15.0,
     "supplier": "Ruhr Baking Supplies GmbH", "uom": "Sack"},        # other unit: ignored
    {"buying": 1, "item_code": "RM-002", "price_list": "Old List", "price_list_rate": 0.1, "supplier": "X", "uom": "Kg"},  # disabled list
    {"buying": 1, "item_code": "RM-013", "price_list": "Purchase Prices", "price_list_rate": 2.2, "supplier": None, "uom": "Kg"},
]

INVOICES = [
    {"name": "PINV-1", "supplier": "Kettwig Farm", "bill_no": "KF-INV-4201", "creation": "2026-12-04 09:00"},
    {"name": "PINV-2", "supplier": "Kettwig Farm", "bill_no": "KF-INV-4104", "creation": "2026-12-03 09:00"},
    {"name": "PINV-3", "supplier": "Kettwig Farm", "bill_no": "INV-KETTWIG-APPLES", "creation": "2026-12-04 10:00"},
    {"name": "PINV-4", "supplier": "Rhineland Mill GmbH", "bill_no": "RM-INV-1001", "creation": "2026-11-30 09:00"},
]
PAYMENTS = [
    {"name": "PAY-1", "party_type": "Supplier", "party": "Kettwig Farm", "reference_no": "KF-PAY-3008", "creation": "2026-12-04 09:00"},
    {"name": "PAY-2", "party_type": "Supplier", "party": "Kettwig Farm", "reference_no": "KF-PAY-3009", "creation": "2026-12-04 08:00"},
]


def _match(row, flt):
    if len(flt) == 4:                       # child table filter: [child, field, op, value]
        _, field, op, value = flt
    else:
        field, op, value = flt
    have = row.get(field)
    if op == "=":
        return have == value
    if op == "!=":
        return have != value
    if op == "like":
        return value.strip("%").lower() in str(have or "").lower()
    if op == "in":
        return have in value
    if op == "is":
        return bool(have) if value == "set" else not have
    raise AssertionError(f"unsupported operator {op}")


class FakeClient:
    def __init__(self):
        self.calls = []

    def get_list(self, doctype, filters, fields, limit=0):
        self.calls.append(doctype)
        rows = {
            "Item": ITEMS, "Purchase Order": ORDERS, "Price List": PRICE_LISTS,
            "Supplier": SUPPLIERS, "Item Price": ITEM_PRICES,
            "Purchase Invoice": INVOICES, "Payment Entry": PAYMENTS,
        }[doctype]
        found = [dict(r) for r in rows if all(_match(r, f) for f in filters)]
        return found[:limit] if limit else found


@pytest.fixture(autouse=True)
def fake_client(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(buying_tools, "client", client)
    return client


# ------------------------------------------------------------ erp_buying_options

def test_flour_most_often_ordered_item_first():
    rows = buying_options("flour")
    assert [r["item_code"] for r in rows] == ["RM-001", "RM-002", "RM-003"]
    assert rows[0]["most_likely"] is True and not any(r["most_likely"] for r in rows[1:])
    assert rows[0]["times_ordered"] == 3 and rows[0]["ordered_qty"] == 1010
    assert rows[2]["times_ordered"] == 0


def test_offers_cheapest_first_price_list_wins_over_last_order():
    wheat = buying_options("flour")[0]
    offers = [(o["supplier"], o["rate"]) for o in wheat["offers"]]
    # Rhineland: own price list (0.58) wins over its last order (0.6);
    # Ruhr: price list per Kg (the per-Sack price is ignored); Kettwig: last order
    assert offers == [("Rhineland Mill GmbH", 0.58), ("Ruhr Baking Supplies GmbH", 0.65), ("Kettwig Farm", 2.0)]
    assert wheat["cheapest_supplier"] == "Rhineland Mill GmbH" and wheat["cheapest_rate"] == 0.58
    assert wheat["offers"][0]["source"] == "price list Rhineland Mill GmbH Prices"
    assert wheat["list_rate"] == 0.6                      # general buying price list
    assert wheat["default_supplier"] == "Rhineland Mill GmbH"


def test_disabled_price_list_is_ignored():
    rye = buying_options("RM-002")[0]
    assert [o["supplier"] for o in rye["offers"]] == ["Rhineland Mill GmbH"]


def test_plural_keyword_and_only_purchase_items():
    rows = buying_options("apples")
    assert [r["item_code"] for r in rows] == ["RM-013"]   # not the Apple Cake (no purchase item)
    assert rows[0]["offers"][0] == {"supplier": "Kettwig Farm", "rate": 1.4,
                                    "source": "last purchase order (2026-12-04)"}


def test_supplier_filter():
    wheat = buying_options("flour", "ruhr baking")[0]
    assert [o["supplier"] for o in wheat["offers"]] == ["Ruhr Baking Supplies GmbH"]
    assert wheat["cheapest_rate"] == 0.65


def test_nothing_found_is_no_error():
    assert run_buying_tool("erp_buying_options", {"item": "caviar", "supplier": ""}) == {
        "status": "completed", "result": {"found": False, "count": 0, "name": None, "data": []}}


def test_envelope_name_is_the_most_likely_item():
    result = run_buying_tool("erp_buying_options", {"item": "flour", "supplier": ""})["result"]
    assert result["found"] is True and result["count"] == 3 and result["name"] == "RM-001"


# ------------------------------------------------------------ erp_next_number

def test_next_invoice_number_follows_the_newest_numbered_invoice():
    row = next_number("Purchase Invoice", "bill_no", "Kettwig Farm")
    # INV-KETTWIG-APPLES is newer but has no number at the end
    assert row["last"] == "KF-INV-4201" and row["name"] == "KF-INV-4202"
    assert row["based_on"] == "PINV-1"


def test_next_number_is_unique_and_keeps_the_format():
    # newest is KF-PAY-3008, but KF-PAY-3009 exists already
    assert next_number("Payment Entry", "reference_no", "Kettwig Farm")["name"] == "KF-PAY-3010"
    assert next_number("Purchase Invoice", "bill_no", "Rhineland Mill GmbH")["name"] == "RM-INV-1002"


def test_first_number_of_a_supplier():
    row = next_number("Purchase Invoice", "bill_no", "Ruhr Baking Supplies GmbH")
    assert row["name"] == "RBS-INV-0001" and row["last"] is None


def test_unsupported_number_is_a_failed_step():
    result = run_buying_tool("erp_next_number", {"doctype": "Item", "field": "name", "supplier": "X"})
    assert result["status"] == "failed" and "supports" in result["errors"][0]


def test_tools_are_registered_as_read_tools():
    from Agent.tools.register_tools import create_tool_registry

    specs = {s["name"]: s for s in create_tool_registry().get_specs()}
    for name in ("erp_buying_options", "erp_next_number"):
        assert specs[name]["risk"] == "read"
        assert specs[name]["result_fields"]["found"] == "bool"


# ------------------------------------------------------------ price rule: the supplier's price

def test_supplier_prices_price_list_before_last_order():
    from Agent.tools.buying_tools import supplier_prices
    assert supplier_prices("Rhineland Mill GmbH", ["RM-001", "RM-002"]) == {"RM-001": 0.58, "RM-002": 0.75}
    assert supplier_prices("Kettwig Farm", ["RM-001", "RM-013"]) == {"RM-001": 2.0, "RM-013": 1.4}
    assert supplier_prices("Ruhr Baking Supplies GmbH", ["RM-001"]) == {"RM-001": 0.65}
    assert supplier_prices("Nobody", ["RM-001"]) == {} and supplier_prices("", ["RM-001"]) == {}


def test_price_rule_compares_with_the_suppliers_price():
    # Team decision 04.12.: the last purchase of RM-001 at Kettwig Farm (2.00)
    # must not stop an order at Rhineland Mill's list price (0.58)
    from Governance import rule_context
    from Governance.rule_context import StaticSource
    from Governance.rules import check_rules, describe_hits

    cfg = {"rules": {"max_price_deviation": 0.15, "escalate_new_supplier": False}}
    rules = cfg["rules"]
    source = StaticSource(last_rates={"RM-001": 2.0},
                          supplier_rates={"Rhineland Mill GmbH": {"RM-001": 0.58}})

    def po(rate):
        return {"tool": "erp_create", "args": {"doctype": "Purchase Order", "data": {
            "supplier": "Rhineland Mill GmbH", "items": [{"item_code": "RM-001", "qty": 50, "rate": rate}]}}}

    ok = rule_context.build(po(0.58), "draft", {}, cfg, source)
    assert ok.facts["last_prices"] == {"RM-001": 0.58} and ok.facts["price_basis"] == "Rhineland Mill GmbH"
    assert check_rules(ok.action, "draft", ok.facts, rules) == []

    high = rule_context.build(po(0.80), "draft", {}, cfg, source)
    assert check_rules(high.action, "draft", high.facts, rules) == ["price_deviation"]
    (text,) = describe_hits(["price_deviation"], high.action, high.facts, rules)
    assert "instead of €0.58 at Rhineland Mill GmbH" in text
    assert "last_purchase_rates" not in source.calls


# ------------------------------------------------------------ supplier named by the employee

def test_named_supplier_is_checked():
    rows = buying_options("flour", "Rhineland")
    assert rows[0]["supplier_found"] is True and rows[0]["named_supplier"] == "Rhineland"
    assert [o["supplier"] for o in rows[0]["offers"]] == ["Rhineland Mill GmbH"]


def test_unknown_supplier_is_not_replaced():
    # Stress test 04.12.: "salt from Müller GmbH" -> some samples took Ruhr instead
    rows = buying_options("flour", "Müller GmbH")
    assert all(r["supplier_found"] is False and r["offers"] == [] for r in rows)
    assert rows[0]["cheapest_supplier"] is None and rows[0]["similar_suppliers"] == []


def test_typo_lists_similar_suppliers():
    row = buying_options("flour", "Rhinland Mill")[0]
    assert row["supplier_found"] is False
    assert [s["name"] for s in row["similar_suppliers"]] == ["Rhineland Mill GmbH"]


def test_no_supplier_named_no_check():
    assert "supplier_found" not in buying_options("flour", "")[0]
