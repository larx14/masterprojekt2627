"""
Whole processes in a simulated bakery (Tests/bakery_sim.py): production,
missing raw materials with an own purchase, sale, supply of a branch. The
graph, the tools, the governance gate with policy/rules.yaml, the waiting
points and the services are the real ones.

Start: python -m pytest Tests/test_processes.py
"""

import re
from types import SimpleNamespace

import pytest

from Tests.bakery_sim import BAKEHOUSE, BRANCH, STORE, WIP, Bakery, Office, Robot, document, step

SUPPLIER = "Ruhr Baking Supplies GmbH"
FULL = {("RM-001", STORE): 100, ("RM-004", STORE): 5, ("FG-003", BRANCH): 4}


# ------------------------------------------------------------ plans (as the playbooks ask for them)

def production(item, when=None, after=()):
    """Work Order, material transfer and manufacture of one item."""
    return [document(f"wo{item}", "work_order", "Work Order", after=after, when=when),
            document(f"mt{item}", "material_transfer", "Stock Entry", "Work Order", after=[f"wo{item}_book"]),
            document(f"mf{item}", "manufacture", "Stock Entry", "Work Order", after=[f"mt{item}_book"])]


def bake(item, qty, sales_order=None):
    """The answers of the models for these steps."""
    order = {"production_item": item, "qty": qty, "company": "Masterprojekt", "wip_warehouse": WIP,
             "fg_warehouse": BAKEHOUSE, "planned_start_date": "2026-12-23"}

    def mapping(purpose):
        def args(ctx):
            less = re.search(r"nur (\d+)", ctx.facts) if purpose == "Manufacture" else None
            return {"source_doctype": "Work Order", "source_name": ctx.name(f"wo{item}_new"),
                    "target_doctype": "Stock Entry",
                    "mapping_args": {"purpose": purpose, "qty": int(less.group(1)) if less else qty}}
        return args

    return {f"check{item}": {"item": item, "qty": qty},
            f"wo{item}_new": {"doctype": "Work Order", "data": order},
            f"mt{item}_map": mapping("Material Transfer for Manufacture"), f"mf{item}_map": mapping("Manufacture")}


def check(item, stage=None):
    return step(f"check{item}", "erp_production_check", stage, "Check the stock and the recipe")


def map_from(source, target, step_id, **mapping_args):
    return lambda ctx: {"source_doctype": source, "source_name": ctx.name(step_id), "target_doctype": target,
                        "mapping_args": mapping_args}


PURCHASE = [
    step("options", "erp_buying_options", "order", "Look up supplier and price"),
    *document("mr", "demand", "Material Request", after=["options"]),
    *document("po", "order", "Purchase Order", "Material Request", after=["mr_book"]),
    *document("pr", "goods_receipt", "Purchase Receipt", "Purchase Order", after=["po_book"]),
    *document("pi", "invoice", "Purchase Invoice", "Purchase Receipt", after=["pr_book"]),
    *document("pay", "payment", "Payment Entry", "Purchase Invoice", after=["pi_book"]),
]


def yeast(ctx):
    return float(re.search(r"- ([\d.]+) Kg RM-004", ctx.message).group(1))


def rows(ctx, sid, **values):
    keep = ("item_code", "qty", "rate", "warehouse", "uom")
    return [{**{k: r[k] for k in keep if k in r}, **values} for r in ctx.draft(sid)["items"]]


BUY = {
    "options": {"item": "RM-004", "supplier": SUPPLIER},
    "mr_new": lambda ctx: {"doctype": "Material Request", "data": {
        "material_request_type": "Purchase", "company": "Masterprojekt",
        "items": [{"item_code": "RM-004", "qty": yeast(ctx), "schedule_date": "2026-12-22", "warehouse": STORE}]}},
    "po_map": map_from("Material Request", "Purchase Order", "mr_new", supplier=SUPPLIER),
    # exactly what the models send: no currency, no total (ERPNext calculates them)
    "po_new": lambda ctx: {"doctype": "Purchase Order", "data": {
        "supplier": SUPPLIER, "company": "Masterprojekt", "items": rows(ctx, "po_map", rate=3.5)}},
    "pr_map": map_from("Purchase Order", "Purchase Receipt", "po_new"),
    "pr_new": lambda ctx: {"doctype": "Purchase Receipt", "data": {
        "supplier": SUPPLIER, "company": "Masterprojekt", "items": rows(ctx, "pr_map")}},
    "pi_map": map_from("Purchase Receipt", "Purchase Invoice", "pr_new"),
    "pi_new": lambda ctx: {"doctype": "Purchase Invoice", "data": {
        "supplier": SUPPLIER, "company": "Masterprojekt", "bill_no": "RBS-1", "items": rows(ctx, "pi_map")}},
    "pay_map": map_from("Purchase Invoice", "Payment Entry", "pi_new", bank_account="1810 - Bank 1 - MP"),
}


def confidences(o):
    """Of everything the models prepared; a booking has no own confidence (Governance/booking.py)."""
    return {d["conf_consistency"] for d in o.decisions() if d["tool"] != "erp_submit"}


@pytest.fixture
def office(monkeypatch):
    def open_office(stock, plans, answers, level="L3"):
        return Office(monkeypatch, Bakery(stock), Robot(plans, answers), level)
    return open_office


def flat(*parts):
    return [s for part in parts for s in (flat(*part) if isinstance(part, list) else [part])]


# ------------------------------------------------------------ production

BAKE_PLAN = {"production": flat(check("FG-003", "check"), production("FG-003", after=["checkFG-003"])),
             "purchase_to_pay": PURCHASE}


@pytest.mark.parametrize("level", ["L2", "L3"])
def test_production_waits_only_until_it_is_finished(office, level):
    o = office(FULL, BAKE_PLAN, bake("FG-003", 50), level)
    pid = o.new("Brezeln")

    answer = o.say(pid, "Backe 50 Brezeln.")
    # enough raw materials: moved at once, then the agent waits for the bakehouse
    assert o.waits_for(pid) == "production_finished"
    assert answer.startswith("Ich habe den Arbeitsauftrag MFG-WO-2026-00001 und die Lagerbuchung MAT-STE-2026-00001 "
                             "angelegt. Sag mir Bescheid, wenn die Produktion fertig ist")
    assert o.bakery.stock[("RM-001", WIP)] == 3 and ("FG-003", BAKEHOUSE) not in o.bakery.stock
    assert len(o.processes) == 1                                       # nothing to buy

    # less than planned: the reported quantity is booked
    assert o.say(pid, "fertig, aber nur 45") == "Fertig."
    assert o.bakery.stock[("FG-003", BAKEHOUSE)] == 45
    assert o.bakery.created == ["Work Order", "Stock Entry", "Stock Entry"]

    # five models copy the ERPNext draft differently: the same decision, no approval
    entries = [d for d in o.decisions() if d["tool"] == "erp_create"]
    assert [d["conf_consistency"] for d in entries] == [1.0, 1.0, 1.0]
    assert {d["decision"] for d in o.decisions()} == {"auto"}
    assert "posting_time" not in o.bakery.docs[("Stock Entry", "MAT-STE-2026-00002")]


def test_finished_report_starts_the_booking_without_waiting(office):
    plan = {"production": document("mfFG-003", "manufacture", "Stock Entry", "Work Order")}
    o = office({**FULL, ("RM-001", WIP): 3, ("RM-004", WIP): 0.1}, plan, {
        "mfFG-003_map": {"source_doctype": "Work Order", "source_name": "MFG-WO-2026-00001",
                         "target_doctype": "Stock Entry", "mapping_args": {"purpose": "Manufacture", "qty": 50}}})
    order = o.bakery.create_doc("Work Order", {"production_item": "FG-003", "qty": 50})
    o.bakery.submit_doc("Work Order", order["name"])

    assert o.say(o.new("Brezeln"), "MFG-WO-2026-00001 ist fertig") == "Fertig."
    assert o.bakery.stock[("FG-003", BAKEHOUSE)] == 50


# ------------------------------------------------------------ missing raw materials

def test_missing_materials_are_bought_by_the_agent_itself(office):
    o = office({("RM-001", STORE): 100, ("RM-004", STORE): 0.02}, BAKE_PLAN, {**bake("FG-003", 50), **BUY})
    pid = o.new("Brezeln")

    answer = o.say(pid, "Backe 50 Brezeln.")
    assert o.waits_for(pid) == "materials_available"
    # 50 pretzels need 0.1 kg yeast, 0.02 kg are there; one own purchase, whole
    # packages and the minimum order value (25 €) of the supplier
    assert "fehlt noch Material: 0,08 Kg Fresh Yeast." in answer
    assert "Einkauf dafür selbst gestartet: „Einkauf: Fresh Yeast“ bei Ruhr Baking Supplies GmbH" in answer
    [purchase] = [p for p in o.processes if p != pid]
    assert o.processes[purchase]["level"] == "L3"
    assert "- 7.5 Kg RM-004 Fresh Yeast" in o.chats[purchase][0][1]

    # it is a normal purchase: Material Request, Purchase Order (not blocked by the
    # business rules), then it waits for the warehouse
    assert o.waits_for(purchase) == "goods_received"
    assert o.bakery.created == ["Work Order", "Material Request", "Purchase Order"]

    # still missing: no second purchase, not by the scheduler and not by the button
    assert o.scheduler() == 0
    assert "fehlt noch Material: 0,08 Kg Fresh Yeast. Es ist schon bestellt (PUR-ORD-2026-00001)." in o.say(
        pid, "Das Material ist da")
    assert o.waits_for(pid) == "materials_available" and len(o.processes) == 2

    # the goods arrive: the production goes on by itself, the purchase waits for its invoice
    o.warehouse("in", "PUR-ORD-2026-00001")
    assert o.waits_for(purchase) == "invoice_received"
    assert o.scheduler() == 1
    assert "Das Material für MFG-WO-2026-00001 ist im Lager" in o.chats[pid][-2][1]
    assert o.waits_for(pid) == "production_finished"
    assert o.bakery.stock[("RM-004", STORE)] == 7.42

    o.say(pid, "Die Produktion ist fertig")
    assert o.bakery.stock[("FG-003", BAKEHOUSE)] == 50
    # the purchase up to the payment
    o.say(purchase, "Rechnung manuell freigeben")
    payment = o.bakery.docs[("Payment Entry", "ACC-PAY-2026-00001")]
    assert payment["docstatus"] == 1 and payment["paid_amount"] == 26.25


def test_goods_on_the_way_are_not_ordered_again(office):
    o = office({("RM-001", STORE): 100}, BAKE_PLAN, {**bake("FG-003", 50), **BUY})
    first, second = o.new("Brezeln"), o.new("Mehr Brezeln")
    o.say(first, "Backe 50 Brezeln.")
    assert "Es ist schon bestellt (PUR-ORD-2026-00001)." in o.say(second, "Backe 50 Brezeln.")
    assert len(o.processes) == 3                                       # two productions, one purchase

    o.warehouse("in", "PUR-ORD-2026-00001")
    assert o.scheduler() == 2                                          # enough for both


def test_cancel_while_materials_are_missing(office):
    o = office({("RM-001", STORE): 100}, BAKE_PLAN, {**bake("FG-003", 50), **BUY})
    pid = o.new("Brezeln")
    o.say(pid, "Backe 50 Brezeln.")
    assert o.say(pid, "Abbrechen") == "Fertig."
    assert o.waits_for(pid) is None and o.scheduler() == 0
    assert "Stock Entry" not in o.bakery.created


# ------------------------------------------------------------ sale

def needed(item):
    return {"all": [{"source_step": f"check{item}", "field": "needs_production", "operator": "eq", "value": True}]}


SALE = {"order_to_cash": flat(
    check("FG-001"), check("FG-003"),
    document("so", "sales_order", "Sales Order"),
    # the condition stands only on the Work Order: the steps after it follow
    production("FG-001", needed("FG-001"), ["so_book"]), production("FG-003", needed("FG-003"), ["so_book"]),
    document("dn", "delivery", "Delivery Note", "Sales Order", after=["so_book", "mfFG-003_book"]),
    document("si", "invoice", "Sales Invoice", "Delivery Note", after=["dn_book"]),
    document("pay", "payment", "Payment Entry", "Sales Invoice", after=["si_book"]),
)}
SELL = {
    **bake("FG-001", 30), **bake("FG-003", 50),
    "so_new": {"doctype": "Sales Order", "data": {
        "customer": "Grugapark Bistro", "company": "Masterprojekt", "delivery_date": "2026-12-23",
        "items": [{"item_code": "FG-001", "qty": 30, "rate": 0.35, "warehouse": BAKEHOUSE},
                  {"item_code": "FG-003", "qty": 50, "rate": 0.7, "warehouse": BAKEHOUSE}]}},
    "dn_map": map_from("Sales Order", "Delivery Note", "so_new"),
    "si_map": map_from("Delivery Note", "Sales Invoice", "dn_new"),
    "pay_map": map_from("Sales Invoice", "Payment Entry", "si_new", bank_account="1810 - Bank 1 - MP"),
}


def test_sale_bakes_only_what_is_missing(office):
    # 4 pretzels in a branch are not available for the customer
    o = office({**FULL, ("FG-001", BAKEHOUSE): 100}, SALE, SELL)
    pid = o.new("Bestellung")

    o.say(pid, "Das Grugapark Bistro bestellt 30 Brötchen und 50 Brezeln für morgen.")
    assert o.waits_for(pid) == "production_finished"
    assert o.bakery.created == ["Sales Order", "Work Order", "Stock Entry"]       # only the pretzels
    assert o.bakery.docs[("Work Order", "MFG-WO-2026-00001")]["production_item"] == "FG-003"

    o.say(pid, "Die Produktion ist fertig")
    assert o.waits_for(pid) == "goods_delivered"                       # only the warehouse can release it
    o.warehouse("out", "SAL-ORD-2026-00001")
    assert o.waits_for(pid) == "payment_received"
    assert o.bakery.stock[("FG-003", BAKEHOUSE)] == 0 and o.bakery.stock[("FG-001", BAKEHOUSE)] == 70

    assert o.say(pid, "Die Zahlung ist eingegangen") == "Fertig."
    assert o.bakery.docs[("Payment Entry", "ACC-PAY-2026-00001")]["paid_amount"] == 45.5
    assert confidences(o) == {1.0}


# ------------------------------------------------------------ supply of a branch

BRANCH_PLAN = {"branch_supply": flat(
    check("FG-003"),
    document("mr", "request", "Material Request", after=["checkFG-003"]),
    production("FG-003", needed("FG-003"), ["mr_book"]),
    document("se", "transfer", "Stock Entry", "Material Request", after=["mr_book"]),
)}
SUPPLY = {
    **bake("FG-003", 20),
    "mr_new": {"doctype": "Material Request", "data": {
        "material_request_type": "Material Transfer", "company": "Masterprojekt",
        "items": [{"item_code": "FG-003", "qty": 20, "schedule_date": "2026-12-22",
                   "from_warehouse": BAKEHOUSE, "warehouse": BRANCH}]}},
    "se_map": map_from("Material Request", "Stock Entry", "mr_new"),
}


@pytest.mark.parametrize("in_stock", [100, 0])
def test_branch_supply(office, in_stock):
    o = office({**FULL, ("FG-003", BAKEHOUSE): in_stock}, BRANCH_PLAN, SUPPLY, "L2")
    pid = o.new("Borbeck")
    o.say(pid, "Die Filiale Borbeck braucht 20 Brezeln.")

    if not in_stock:                                                   # bake first
        assert o.waits_for(pid) == "production_finished"
        o.say(pid, "Die Produktion ist fertig")
    assert o.waits_for(pid) == "branch_received"
    assert "Sag mir Bescheid, wenn die Ware in der Filiale angekommen ist" in o.last(pid)
    assert o.bakery.stock[("FG-003", BRANCH)] == 4                     # nothing booked yet

    assert o.say(pid, "Die Ware ist in der Filiale angekommen") == "Fertig."
    assert o.bakery.stock[("FG-003", BRANCH)] == 24
    entry = o.bakery.docs[("Stock Entry", f"MAT-STE-2026-0000{1 if in_stock else 3}")]
    assert entry["purpose"] == "Material Transfer"
    assert entry["items"][0]["material_request"] == "MAT-MR-2026-00001"
    assert confidences(o) == {1.0}


# ------------------------------------------------------------ what to buy (services/material_supply.py)

def options(**suppliers):
    """erp_buying_options of one item: supplier=(rate, minimum order value)."""
    return [{"supplier": name, "rate": rate, "minimum_order_value": minimum,
             "minimum_order_qty": minimum / rate if minimum else None}
            for name, (rate, minimum) in sorted(suppliers.items(), key=lambda s: s[1][0])]


def test_purchase_plan_follows_the_company_rules(monkeypatch):
    from Agent.tools import buying_tools
    from services.material_supply import purchase_plan

    items = {
        "RM-001": {"packaging": {"size": 25}, "offers": options(Mill=(0.6, 50), Ruhr=(0.7, 0))},
        "RM-004": {"packaging": {"size": 0.5}, "offers": options(Ruhr=(3.5, 25))},
        "RM-005": {"packaging": {"size": 25}, "offers": options(Ruhr=(0.5, 25))},
        "RM-016": {"packaging": None, "offers": []},
    }
    monkeypatch.setattr(buying_tools, "buying_options", lambda code: [{"item_code": code, **items[code]}])

    def buy(**missing):
        lines = [{"item_code": c.replace("_", "-"), "item_name": c, "uom": "Kg", "missing": q}
                 for c, q in missing.items()]
        return {g["supplier"]: [(l["item_code"], l["qty"]) for l in g["lines"]] for g in purchase_plan(lines)}

    # the cheapest supplier whose minimum order is reached, whole packages
    assert buy(RM_001=100) == {"Mill": [("RM-001", 100)]}
    assert buy(RM_001=10) == {"Ruhr": [("RM-001", 25)]}
    # nobody's minimum is reached: the cheapest one, filled up to the minimum order value (25 €)
    assert buy(RM_004=0.1) == {"Ruhr": [("RM-004", 7.5)]}
    # two items of one supplier are one order; together they reach the minimum
    assert buy(RM_004=0.1, RM_005=60) == {"Ruhr": [("RM-004", 0.5), ("RM-005", 75)]}
    # no supplier known: the purchase process has to find one
    assert buy(RM_016=5) == {None: [("RM-016", 5)]}


def test_purchase_waits_for_the_emergency_stop(office, monkeypatch):
    from services import material_supply
    o = office({("RM-001", STORE): 100}, BAKE_PLAN, {**bake("FG-003", 50), **BUY})
    pid = o.new("Brezeln")
    stopped = SimpleNamespace(is_stopped=lambda: True)          # stopped after the Work Order
    monkeypatch.setattr(material_supply, "kill_switch", stopped)
    assert "Der Agent ist gerade angehalten" in o.say(pid, "Backe 50 Brezeln.")
    assert len(o.processes) == 1

    # running again: the scheduler starts the purchase, but only once
    stopped.is_stopped = lambda: False
    material_supply._last_try.clear()
    assert o.scheduler() == 0 and len(o.processes) == 2
    material_supply._last_try.clear()
    assert o.scheduler() == 0 and len(o.processes) == 2


def test_cancelled_purchase_is_reported_and_not_repeated(office):
    o = office({("RM-001", STORE): 100}, BAKE_PLAN, {**bake("FG-003", 50), **BUY})
    pid = o.new("Brezeln")
    o.say(pid, "Backe 50 Brezeln.")
    [purchase] = [p for p in o.processes if p != pid]
    o.say(purchase, "Abbrechen")
    assert "ist beendet, ohne dass Ware gekommen ist: „Einkauf: Fresh Yeast“" in o.say(pid, "Das Material ist da")
    assert o.scheduler() == 0 and len(o.processes) == 2


def test_partial_delivery_that_is_not_enough_is_bought_again(office):
    o = office({("RM-001", STORE): 100}, BAKE_PLAN, {**bake("FG-003", 50), **BUY})
    pid = o.new("Brezeln")
    o.say(pid, "Backe 50 Brezeln.")
    o.warehouse("in", "PUR-ORD-2026-00001")
    o.bakery.stock[("RM-004", STORE)] = 0.04                            # another production took the yeast
    assert o.scheduler() == 0
    assert "Einkauf dafür selbst gestartet" in o.say(pid, "Das Material ist da")
    assert len(o.processes) == 3 and o.waits_for(pid) == "materials_available"


def test_two_items_share_one_check_and_one_report(office):
    """Both Work Orders first, then both transfers: the materials are added up."""
    first, second = production("FG-001"), production("FG-003")
    plan = {"production": flat(first[0], second[0], first[1], second[1], first[2], second[2])}
    answers = {**bake("FG-001", 100), **bake("FG-003", 50), **BUY}
    # 0.15 kg + 0.1 kg yeast are needed, 0.2 kg are there
    o = office({("RM-001", STORE): 100, ("RM-004", STORE): 0.2}, {**plan, "purchase_to_pay": PURCHASE}, answers)
    pid = o.new("Backen")
    assert "fehlt noch Material: 0,05 Kg Fresh Yeast." in o.say(pid, "Backe 100 Brötchen und 50 Brezeln.")
    o.warehouse("in", "PUR-ORD-2026-00001")
    o.scheduler()
    assert o.waits_for(pid) == "production_finished"
    assert o.say(pid, "Die Produktion ist fertig") == "Fertig."        # one report for both
    assert o.bakery.stock[("FG-001", BAKEHOUSE)] == 100 and o.bakery.stock[("FG-003", BAKEHOUSE)] == 50
