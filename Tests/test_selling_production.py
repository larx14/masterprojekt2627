"""
Selling and production: new tools (erp_production_check, erp_situation_report),
new mappings (Sales Invoice -> Payment Entry, Work Order -> Stock Entry) and
the selling rules (new_customer, below_cost). No ERPNext: fake client / StaticSource.
"""

from Agent.tools import business_tools, erp_create, erp_map
from Agent.tools.register_tools import create_tool_registry
from Governance.config import get_config
from Governance.rule_context import StaticSource, build
from Governance.rules import check_rules, describe_hits

CFG = get_config()
RULES = {**CFG["rules"], "max_amount": 100000}


# ------------------------------------------------------------ fake ERPNext

class FakeERP:
    def __init__(self, lists=None, docs=None, methods=None):
        self.lists = lists or {}        # doctype -> rows
        self.docs = docs or {}          # (doctype, name) -> doc
        self.methods = methods or {}    # method -> result (or Exception)
        self.calls = []

    def get_list(self, doctype, filters=None, fields=None, limit=0):
        rows = self.lists.get(doctype, [])
        for field, op, value in filters or []:
            if op == "=":
                rows = [r for r in rows if r.get(field, value if field in ("docstatus", "disabled", "is_group") else None) == value]
            elif op == "in":
                rows = [r for r in rows if r.get(field) in value]
            elif op == ">":
                rows = [r for r in rows if (r.get(field) or 0) > value]
            elif op == "like":
                needle = value.strip("%").lower()
                rows = [r for r in rows if needle in str(r.get(field) or "").lower()]
        return [dict(r) for r in rows]

    def get_doc(self, doctype, name):
        return self.docs.get((doctype, name))

    def call_method(self, method, params=None):
        self.calls.append((method, params))
        result = self.methods.get(method)
        if isinstance(result, Exception):
            raise result
        return result


def use(monkeypatch, erp):
    for name in ("get_list", "get_doc", "call_method"):
        monkeypatch.setattr(business_tools.client, name, getattr(erp, name))


STOLLEN_BOM = {
    "name": "BOM-FG-STOLLEN-001", "item": "FG-STOLLEN", "quantity": 10,
    "items": [
        {"item_code": "RM-FLOUR", "item_name": "Flour", "stock_qty": 5, "stock_uom": "kg"},
        {"item_code": "RM-BUTTER", "item_name": "Butter", "stock_qty": 2, "stock_uom": "kg"},
    ],
}


def bakery(**extra):
    lists = {
        "Item": [
            {"name": "FG-STOLLEN", "item_name": "Stollen", "stock_uom": "Nos", "default_bom": "BOM-FG-STOLLEN-001",
             "is_stock_item": 1, "disabled": 0, "safety_stock": 0},
            {"name": "RM-FLOUR", "item_name": "Flour", "stock_uom": "kg", "is_stock_item": 1, "disabled": 0,
             "safety_stock": 50},
            {"name": "RM-BUTTER", "item_name": "Butter", "stock_uom": "kg", "is_stock_item": 1, "disabled": 0,
             "safety_stock": 0},
        ],
        "Bin": [
            {"item_code": "RM-FLOUR", "actual_qty": 30, "projected_qty": 30, "ordered_qty": 0},
            {"item_code": "RM-BUTTER", "actual_qty": 4, "projected_qty": -2, "ordered_qty": 0},
            {"item_code": "FG-STOLLEN", "actual_qty": 3, "projected_qty": 3},
        ],
        **extra,
    }
    return FakeERP(lists=lists, docs={("BOM", "BOM-FG-STOLLEN-001"): STOLLEN_BOM})


# ------------------------------------------------------------ registration

def test_tools_are_registered_as_read():
    specs = {s["name"]: s for s in create_tool_registry().get_specs()}
    for name in ("erp_production_check", "erp_situation_report"):
        assert specs[name]["risk"] == "read" and not specs[name].get("side_effect")


def test_selling_and_production_doctypes_can_be_created():
    for doctype in ("Customer", "Quotation", "Sales Order", "Delivery Note", "Sales Invoice",
                    "Work Order", "Stock Entry"):
        assert doctype in erp_create.SUPPORTED_DOCTYPES


# ------------------------------------------------------------ production check

def test_production_check_finds_shortages(monkeypatch):
    use(monkeypatch, bakery())
    result = business_tools.run_business_tool("erp_production_check", {"item": "FG-STOLLEN", "qty": 100})
    assert result["status"] == "completed"
    check = result["result"]
    assert check["bom"] == "BOM-FG-STOLLEN-001"
    assert check["producible"] is False
    lines = {line["item_code"]: line for line in check["data"]}
    assert lines["RM-FLOUR"]["required"] == 50 and lines["RM-FLOUR"]["shortage"] == 20
    assert lines["RM-BUTTER"]["required"] == 20 and lines["RM-BUTTER"]["shortage"] == 16
    # flour 30 kg / 0.5 = 60, butter 4 kg / 0.2 = 20 -> 20 Stollen
    assert check["max_producible"] == 20
    assert check["finished_goods_in_stock"] == 3


def test_production_check_by_item_name_and_enough_stock(monkeypatch):
    use(monkeypatch, bakery())
    check = business_tools.production_check("stollen", 10)
    assert check["producible"] is True and check["shortages"] == []


def test_production_check_without_bom_fails(monkeypatch):
    erp = bakery()
    erp.lists["Item"][0]["default_bom"] = None
    use(monkeypatch, erp)
    result = business_tools.run_business_tool("erp_production_check", {"item": "FG-STOLLEN", "qty": 5})
    assert result["status"] == "failed" and "BOM" in result["errors"][0]


# ------------------------------------------------------------ situation report

def test_situation_report_collects_all_sections(monkeypatch):
    erp = bakery(**{
        "Purchase Order": [{"name": "PO-1", "supplier": "Mill", "schedule_date": "2000-01-01", "grand_total": 100,
                            "per_received": 0, "status": "To Receive and Bill", "docstatus": 1}],
        "Sales Order": [{"name": "SO-1", "customer": "Café", "delivery_date": "2999-01-01", "grand_total": 250,
                         "per_delivered": 0, "status": "To Deliver and Bill", "docstatus": 1}],
        "Work Order": [],
        "Sales Invoice": [{"name": "SI-1", "customer": "Café", "due_date": "2000-01-01",
                           "outstanding_amount": 80, "docstatus": 1}],
        "Purchase Invoice": [{"name": "PI-1", "supplier": "Mill", "due_date": "2999-01-01",
                              "outstanding_amount": 40, "docstatus": 1}],
        "Account": [{"name": "1810 - Bank 1 - MP", "account_type": "Bank", "is_group": 0, "disabled": 0}],
    })
    erp.methods["erpnext.accounts.utils.get_balance_on"] = 1234.5
    use(monkeypatch, erp)

    result = business_tools.run_business_tool("erp_situation_report", {"sections": ""})
    assert result["status"] == "completed"
    report = result["result"]["report"]
    assert result["result"]["errors"] == []
    assert {i["item_code"] for i in report["stock"]["low_items"]} == {"RM-FLOUR", "RM-BUTTER"}
    assert report["purchasing"]["late_count"] == 1
    assert report["selling"]["open_count"] == 1 and report["selling"]["late_count"] == 0
    assert report["finance"]["receivables"]["overdue_amount"] == 80
    assert report["finance"]["payables"]["overdue_count"] == 0
    assert report["finance"]["bank_cash_total"] == 1234.5
    assert "open_followups" in report["agent"]


def test_situation_report_one_failing_section_does_not_break_it(monkeypatch):
    erp = bakery()

    def broken(doctype, *args, **kwargs):
        if doctype == "Sales Order":
            raise business_tools.ERPNextError("no permission")
        return FakeERP.get_list(erp, doctype, *args, **kwargs)

    use(monkeypatch, erp)
    monkeypatch.setattr(business_tools.client, "get_list", broken)
    result = business_tools.situation_report("stock,selling")
    assert "stock" in result["report"] and "selling" not in result["report"]
    assert result["errors"] and result["errors"][0].startswith("selling")


def test_situation_report_unknown_section():
    result = business_tools.run_business_tool("erp_situation_report", {"sections": "weather"})
    assert result["status"] == "failed"


# ------------------------------------------------------------ mappings

def test_work_order_to_stock_entry(monkeypatch):
    erp = FakeERP(methods={erp_map.WORK_ORDER_METHOD: {
        "doctype": "Stock Entry", "docstatus": 0, "purpose": "Manufacture",
        "items": [{"item_code": "FG-STOLLEN", "qty": 10}]}})
    monkeypatch.setattr(erp_map.client, "call_method", erp.call_method)
    result = erp_map.run_map_tool("erp_map_document", {
        "source_doctype": "Work Order", "source_name": "MFG-WO-1", "target_doctype": "Stock Entry",
        "mapping_args": {"purpose": "Manufacture", "qty": 10}})
    assert result["status"] == "completed", result
    assert erp.calls == [(erp_map.WORK_ORDER_METHOD,
                          {"work_order_id": "MFG-WO-1", "purpose": "Manufacture", "qty": 10})]


def test_work_order_mapping_rejects_unknown_purpose(monkeypatch):
    result = erp_map.run_map_tool("erp_map_document", {
        "source_doctype": "Work Order", "source_name": "MFG-WO-1", "target_doctype": "Stock Entry",
        "mapping_args": {"purpose": "Material Issue", "qty": 10}})
    assert result["status"] == "failed"


def test_sales_invoice_payment_uses_sales_invoice(monkeypatch):
    calls = []

    def fake_prepare(name, *, bank_account, reference_date=None, source_doctype="Purchase Invoice"):
        calls.append((name, source_doctype))
        return {"doctype": "Payment Entry", "docstatus": 0, "payment_type": "Receive",
                "references": [{"reference_doctype": "Sales Invoice", "reference_name": name}]}

    monkeypatch.setattr(erp_map.client, "prepare_payment_entry", fake_prepare)
    result = erp_map.run_map_tool("erp_map_document", {
        "source_doctype": "Sales Invoice", "source_name": "ACC-SINV-1", "target_doctype": "Payment Entry",
        "mapping_args": {"bank_account": "1810 - Bank 1 - MP", "reference_date": "2026-12-14"}})
    assert result["status"] == "completed", result
    assert calls == [("ACC-SINV-1", "Sales Invoice")]


def test_selling_mappings_are_known():
    for pair in (("Quotation", "Sales Order"), ("Sales Order", "Delivery Note"),
                 ("Sales Order", "Sales Invoice"), ("Delivery Note", "Sales Invoice")):
        assert pair in erp_map.MAPPING_METHODS


# ------------------------------------------------------------ selling rules

def sales_order(customer="Café Neu", rate=2.0):
    return {"tool": "erp_create", "args": {"doctype": "Sales Order", "data": {
        "customer": customer, "items": [{"item_code": "FG-STOLLEN", "qty": 10, "rate": rate}]}}}


def rule_hits(action, source):
    ctx = build(action, "draft", {}, {"rules": RULES}, source)
    return ctx, check_rules(ctx.action, "draft", ctx.facts, RULES)


def test_new_customer_and_below_cost_fire():
    source = StaticSource(submitted_sales={"Café Alt": 4}, costs={"FG-STOLLEN": 3.5},
                          last_rates={"FG-STOLLEN": 20})
    ctx, hits = rule_hits(sales_order(), source)
    assert set(hits) == {"new_customer", "below_cost"}
    # the purchase price rule is not used for a sales price
    assert "price_deviation" not in hits and "last_prices" not in ctx.facts
    text = " ".join(describe_hits(hits, ctx.action, ctx.facts, RULES))
    assert "Café Neu" in text and "below the cost" in text


def test_known_customer_and_good_price_pass():
    source = StaticSource(submitted_sales={"Café Alt": 4}, costs={"FG-STOLLEN": 3.5})
    _, hits = rule_hits(sales_order("Café Alt", rate=8.0), source)
    assert hits == []


def test_purchase_rules_unchanged_for_purchase_orders():
    source = StaticSource(submitted_orders={"SUP-MILL": 2}, last_rates={"RM-FLOUR": 1.0})
    action = {"tool": "erp_create", "args": {"doctype": "Purchase Order", "data": {
        "supplier": "SUP-MILL", "items": [{"item_code": "RM-FLOUR", "qty": 10, "rate": 2.0}]}}}
    _, hits = rule_hits(action, source)
    assert hits == ["price_deviation"]


def test_cost_falls_back_to_the_recipe(monkeypatch):
    """Finished goods without a valuation rate: cost of the default BOM per unit."""
    from Governance.rule_context import ERPNextSource
    erp = FakeERP(lists={
        "Item": [{"name": "FG-001", "valuation_rate": 0, "default_bom": "BOM-FG-001-001"},
                 {"name": "FG-002", "valuation_rate": 0.3, "default_bom": "BOM-FG-002-001"}],
        "BOM": [{"name": "BOM-FG-001-001", "total_cost": 2.5, "quantity": 10}],
    })
    monkeypatch.setattr(ERPNextSource, "_client", staticmethod(lambda: erp))
    assert ERPNextSource().item_costs(["FG-001", "FG-002"]) == {"FG-001": 0.25, "FG-002": 0.3}


# ------------------------------------------------------------ stock that can really be used

def test_production_check_counts_only_the_bakehouse(monkeypatch):
    """Goods in our shops cannot be delivered, materials in production cannot be moved again."""
    erp = bakery()
    erp.lists["Bin"] = [
        {"item_code": "RM-FLOUR", "warehouse": "Raw Materials Store - MP", "actual_qty": 3},
        {"item_code": "RM-FLOUR", "warehouse": "Bakehouse WIP - MP", "actual_qty": 100},
        {"item_code": "RM-BUTTER", "warehouse": "Raw Materials Store - MP", "actual_qty": 50},
        {"item_code": "FG-STOLLEN", "warehouse": "Finished Goods Bakehouse - MP", "actual_qty": 4},
        {"item_code": "FG-STOLLEN", "warehouse": "Werden Branch - MP", "actual_qty": 20},
    ]
    use(monkeypatch, erp)
    check = business_tools.production_check("FG-STOLLEN", 10)
    assert check["finished_goods_in_stock"] == 4
    assert check["needs_production"] is True and check["to_produce"] == 6
    assert [s["item_code"] for s in check["shortages"]] == ["RM-FLOUR"]

    check = business_tools.production_check("FG-STOLLEN", 4)
    assert check["needs_production"] is False and check["to_produce"] == 0


def test_goods_for_a_branch_are_mapped_from_the_material_request(monkeypatch):
    calls = []

    def fake_map(method, source_name, mapping_args=None):
        calls.append((method, source_name, mapping_args))
        return {"doctype": "Stock Entry", "docstatus": 0, "purpose": "Material Transfer",
                "items": [{"item_code": "FG-003", "qty": 20}]}

    monkeypatch.setattr(erp_map.client, "map_document", fake_map)
    args = {"source_doctype": "Material Request", "source_name": "MAT-MR-1", "target_doctype": "Stock Entry",
            "mapping_args": {}}
    assert erp_map.run_map_tool("erp_map_document", args)["status"] == "completed"
    assert calls == [("erpnext.stock.doctype.material_request.material_request.make_stock_entry", "MAT-MR-1", {})]
    # purpose and quantity are only for a Work Order
    args["mapping_args"] = {"purpose": "Manufacture", "qty": 5}
    assert erp_map.run_map_tool("erp_map_document", args)["status"] == "failed"


# ------------------------------------------------------------ test run of 22.12.2026

def test_only_the_work_order_of_this_process_is_continued():
    """The agent booked 20 pretzels on the open Work Order of another customer order."""
    from Agent.playbooks import get_playbook
    how = next(s["how"] for s in get_playbook("production")["stages"] if s["id"] == "work_order")
    assert "Always create a new Work Order" in how and "DOCUMENTS OF THIS PROCESS" in how


def test_search_understands_the_operators_of_the_plan_conditions(monkeypatch):
    """["work_order", "eq", ...] ended the run: ERPNext does not know "eq"."""
    from Agent.tools import read_tools

    calls = []
    monkeypatch.setattr(read_tools.client, "get_list", lambda doctype, filters, *rest: calls.append(filters) or [])
    monkeypatch.setattr(read_tools.client, "get_count", lambda doctype, filters: calls.append(filters) or 0)
    filters = [["work_order", "eq", "MFG-WO-1"], ["docstatus", "ne", 2], ["qty", ">", 5]]
    for tool in ("erp_search", "erp_count"):
        assert read_tools.run_read_tool(tool, {"doctype": "Stock Entry", "filters": filters})["status"] == "completed"
    assert calls == [[["work_order", "=", "MFG-WO-1"], ["docstatus", "!=", 2], ["qty", ">", 5]]] * 2
