"""
Tests for the master data from ERPNext (18.12.):
- erp_create books buying rows without unit in the stock unit of the item
  (the items have a purchase unit, e.g. Bag = 25 Kg, since 18.12.)
- erp_buying_options shows packaging, shelf life and minimum order value
- business rule: minimum order value of the supplier (Supplier.minimum_order_value)
ERPNext is replaced by fakes, no network.
"""

from copy import deepcopy
from decimal import Decimal

import pytest

from Agent.tools import buying_tools, erp_create
from Governance.rule_context import (
    StaticSource,
    load_minimum_order_value_facts,
    purchase_order_stock_quantities,
)
from Governance.rules import (
    APPROVAL_RULE_HITS,
    BUSINESS_RULES,
    describe_hits,
    has_blocking_rule_hit,
    rule_minimum_order_value,
)
from policy.loader import load_rules


# ------------------------------------------------ erp_create: stock units

STOCK_UOMS = [{"name": "RM-001", "stock_uom": "Kg"}, {"name": "RM-009", "stock_uom": "Nos"}]


@pytest.fixture
def fake_erpnext(monkeypatch):
    created = []

    def get_list(doctype, filters, fields, limit=0):
        assert doctype == "Item"
        codes = filters[0][2]
        return [row for row in STOCK_UOMS if row["name"] in codes]

    def create_doc(doctype, data):
        created.append((doctype, deepcopy(data)))
        return {"name": "DRAFT-1", "docstatus": 0, **data}

    monkeypatch.setattr(erp_create.client, "get_list", get_list, raising=False)
    monkeypatch.setattr(erp_create.client, "create_doc", create_doc, raising=False)
    return created


def test_row_without_unit_gets_the_stock_unit(fake_erpnext):
    data = {"supplier": "Rhineland Mill GmbH",
            "items": [{"item_code": "RM-001", "qty": 50, "rate": 0.6},
                      {"item_code": "RM-009", "qty": 30, "rate": 0.25, "conversion_factor": 1}]}

    response = erp_create.run_create_tool("erp_create", {"doctype": "Purchase Order", "data": data})

    assert response["status"] == "completed"
    rows = fake_erpnext[0][1]["items"]
    assert rows[0] == {"item_code": "RM-001", "qty": 50, "rate": 0.6, "uom": "Kg", "conversion_factor": 1}
    assert rows[1]["uom"] == "Nos" and rows[1]["conversion_factor"] == 1
    assert "uom" not in data["items"][0]                 # the action itself is not changed


def test_row_with_own_unit_is_not_changed(fake_erpnext):
    row = {"item_code": "RM-001", "qty": 2, "rate": 15.0, "uom": "Bag", "conversion_factor": 25}

    erp_create.run_create_tool("erp_create", {"doctype": "Purchase Order", "data": {"items": [row]}})

    assert fake_erpnext[0][1]["items"] == [row]


def test_selling_documents_are_not_changed(fake_erpnext):
    data = {"customer": "Café Rüttenscheid", "items": [{"item_code": "FG-001", "qty": 100, "rate": 0.5}]}

    erp_create.run_create_tool("erp_create", {"doctype": "Sales Order", "data": data})

    assert fake_erpnext[0][1] == data


def test_unknown_item_writes_nothing(fake_erpnext):
    data = {"items": [{"item_code": "RM-999", "qty": 1}]}

    response = erp_create.run_create_tool("erp_create", {"doctype": "Material Request", "data": data})

    assert response["status"] == "failed"
    assert "RM-999" in response["errors"][0]
    assert fake_erpnext == []


def test_stock_quantity_of_a_row_without_unit_is_the_qty():
    order = {"items": [{"item_code": "RM-001", "qty": 50, "rate": 0.6},
                       {"item_code": "RM-002", "qty": 2, "rate": 18.75, "uom": "Bag", "conversion_factor": 25}]}

    assert purchase_order_stock_quantities(order) == {"RM-001": Decimal("50"), "RM-002": Decimal("50")}


def test_row_with_unit_but_without_factor_is_still_an_error():
    with pytest.raises(ValueError):
        purchase_order_stock_quantities({"items": [{"item_code": "RM-001", "qty": 2, "uom": "Bag"}]})


# ------------------------------------------------ erp_buying_options: master data

class UnitClient:
    """Item rows joined with their uoms rows (one row per uoms row), suppliers."""

    def __init__(self, fail_supplier=False):
        self.fail_supplier = fail_supplier

    def get_list(self, doctype, filters, fields, limit=0):
        if doctype == "Item":
            return [
                {"name": "RM-001", "stock_uom": "Kg", "purchase_uom": "Bag", "shelf_life_in_days": 180,
                 "uom": "Kg", "conversion_factor": 1},
                {"name": "RM-001", "stock_uom": "Kg", "purchase_uom": "Bag", "shelf_life_in_days": 180,
                 "uom": "Bag", "conversion_factor": 25},
                {"name": "RM-016", "stock_uom": "Kg", "purchase_uom": None, "shelf_life_in_days": 0,
                 "uom": "Kg", "conversion_factor": 1},
            ]
        if doctype == "Supplier":
            if self.fail_supplier:
                raise buying_tools.ERPNextError("Field not permitted in query: minimum_order_value")
            return [{"name": "Rhineland Mill GmbH", "minimum_order_value": 50.0},
                    {"name": "Kettwig Farm", "minimum_order_value": 0}]
        raise AssertionError(doctype)


def test_packaging_and_shelf_life(monkeypatch):
    monkeypatch.setattr(buying_tools, "client", UnitClient())

    units = buying_tools._item_units(["RM-001", "RM-016"])

    assert units["RM-001"] == {
        "packaging": {"unit": "Bag", "size": 25.0, "text": "1 Bag = 25 Kg"},
        "shelf_life_days": 180,
    }
    assert units["RM-016"] == {"packaging": None, "shelf_life_days": None}


def test_minimum_order_values(monkeypatch):
    monkeypatch.setattr(buying_tools, "client", UnitClient())

    values = buying_tools._minimum_order_values({"Rhineland Mill GmbH", "Kettwig Farm"})

    assert values == {"Rhineland Mill GmbH": 50.0}        # 0 = no minimum


def test_minimum_order_values_without_the_field(monkeypatch):
    monkeypatch.setattr(buying_tools, "client", UnitClient(fail_supplier=True))

    assert buying_tools._minimum_order_values({"Rhineland Mill GmbH"}) == {}


# ------------------------------------------------ rule: minimum order value

def order(qty, rate=0.6, supplier="Rhineland Mill GmbH", tool="erp_create"):
    return {"tool": tool, "args": {"doctype": "Purchase Order", "supplier": supplier,
                                   "items": [{"item_code": "RM-001", "qty": qty, "rate": rate}]}}


CFG = {"suppliers": {"enforce_minimum_order_value": True}}


def test_order_below_the_minimum_needs_approval():
    facts = {"supplier_minimum_order_value": Decimal("50")}

    hit = rule_minimum_order_value(order(25), "draft", facts, CFG)      # 15 EUR

    assert hit == "minimum_order_value_not_reached"
    assert hit in APPROVAL_RULE_HITS and not has_blocking_rule_hit([hit])
    text = describe_hits([hit], order(25), facts, {})[0]
    assert "below the minimum order value" in text and "Rhineland Mill GmbH" in text


@pytest.mark.parametrize("facts, cfg, action", [
    ({"supplier_minimum_order_value": Decimal("50")}, CFG, order(100)),            # 60 EUR: reached
    ({"supplier_minimum_order_value": Decimal("15")}, CFG, order(25)),             # exactly the minimum
    ({"supplier_minimum_order_value": None}, CFG, order(1)),                      # supplier without minimum
    ({}, CFG, order(1)),                                                          # not loaded
    ({"supplier_minimum_order_value": Decimal("50")},
     {"suppliers": {"enforce_minimum_order_value": False}}, order(1)),            # switched off
    ({"supplier_minimum_order_value": Decimal("50")}, CFG, order(1, tool="erp_cancel")),
])
def test_no_hit(facts, cfg, action):
    assert rule_minimum_order_value(action, "draft", facts, cfg) is None


def test_net_total_of_a_loaded_order_counts():
    action = {"tool": "erp_submit", "args": {"doctype": "Purchase Order", "supplier": "Rhineland Mill GmbH",
                                             "total": 75.0, "grand_total": 89.25, "items": []}}

    assert rule_minimum_order_value(action, "submit", {"supplier_minimum_order_value": Decimal("80")}, CFG) \
        == "minimum_order_value_not_reached"


def test_rule_is_a_business_rule_and_configured():
    assert rule_minimum_order_value in BUSINESS_RULES
    assert load_rules()["suppliers"]["enforce_minimum_order_value"] is True


def test_facts_load_the_minimum_of_the_supplier():
    source = StaticSource(minimum_order_values={"Rhineland Mill GmbH": 50})
    facts = {}

    load_minimum_order_value_facts(order(10), facts, source, {"suppliers": {}})

    assert facts == {"supplier_minimum_order_value": Decimal("50")}


def test_facts_for_a_supplier_without_minimum():
    facts = {}

    load_minimum_order_value_facts(order(10, supplier="Kettwig Farm"), facts, StaticSource(), {"suppliers": {}})

    assert facts == {"supplier_minimum_order_value": None}
