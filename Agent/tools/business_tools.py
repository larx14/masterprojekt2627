"""
Business overview tools (read only, no LLM, deterministic):

    erp_production_check   Can we produce <qty> of an item? Recipe (BOM),
                           required raw materials, stock, shortages,
                           how many we can produce with the stock today.
    erp_situation_report   One picture of the company: stock (low items),
                           open and overdue purchase orders, open and late
                           sales orders, open work orders, receivables and
                           payables (overdue), bank/cash balance, open
                           follow-ups and e-mails of the agent.

Why: the Investigator and the Planner otherwise need many single lookups
(erp_search ...) to see the situation. These tools collect it in one
call, in fixed rules, so the numbers are not guessed by the LLM.

Every section of the report is loaded on its own: if one fails (e.g. no
permission), the others are still returned and "errors" says what is missing.
"""

from datetime import date
from typing import Any

from Agent.tools import erpnext_client as client
from Agent.tools.erpnext_client import ERPNextError
from dataclasses import asdict
from decimal import Decimal
from policy.loader import load_rules

from autonomy import monitor


ENVELOPE = {"found": "bool", "count": "int", "name": "str", "data": "list"}
SECTIONS = ("stock", "purchasing", "selling", "production", "finance", "agent")
TOP = 10
LIMIT = 200


def get_business_tool_specs() -> list[dict]:
    return [
        {
            "name": "erp_production_check",
            "description": (
                "Check whether an item can be produced: its recipe (default BOM), the raw "
                "materials needed for qty, the stock of each material, the shortages and how "
                "many can be produced with today's stock (max_producible). item: the item code "
                "(e.g. 'FG-STOLLEN') or a word of the item name. qty: the quantity to produce "
                "in the item's stock unit. Use it before a Work Order, before confirming a sales "
                "order and to know what to buy. For goods that are needed (sales order, branch): "
                "needs_production is true if the finished goods in stock in the bakehouse "
                "(finished_goods_in_stock) do not cover qty, to_produce is the missing quantity."
            ),
            "risk": "read",
            "parameters": {"item": "str", "qty": "float"},
            "result_fields": {**ENVELOPE, "producible": "bool", "max_producible": "float",
                              "shortages": "list", "bom": "str", "item_name": "str",
                              "finished_goods_in_stock": "float", "qty": "float",
                              "needs_production": "bool", "to_produce": "float"},
        },
        {
            "name": "erp_situation_report",
            "description": (
                "A report of the whole company in one call: stock (items below safety stock or "
                "with negative projected quantity), purchasing (open and overdue purchase "
                "orders), selling (open and late sales orders), production (open work orders), "
                "finance (open and overdue receivables and payables, bank/cash balance) and "
                "agent (open follow-ups, e-mails and drafts). sections: \"\" or \"all\" for "
                "everything, or a comma list of stock, purchasing, selling, production, finance, "
                "agent. Use it to get the big picture before deciding, e.g. at the start of a "
                "follow-up or when asked how the business is doing."
            ),
            "risk": "read",
            "parameters": {"sections": "str"},
            "result_fields": {**ENVELOPE, "report": "dict", "errors": "list"},
        },
        {
            "name": "erp_inventory_goal",
            "description": (
                "Check the current material availability goal "
                "for an exact item code and company. "
                "Uses current inventory, outstanding orders and "
                "the valid weekly forecast. "
                "Returns whether intervention is required and "
                "the current stock finding, if any. "
                "For an inventory deviation, the finding includes "
                "actual stock, outstanding order quantities, "
                "inventory position, forecast daily consumption, "
                "safety stock, reorder point, forecast lead time, "
                "forecast week start and maximum stock coverage "
                "from the business policy, when available. "
                "Use this information to evaluate replenishment "
                "requirements before preparing purchasing actions. "
                "The forecast lead time does not represent "
                "a confirmed delivery date from a specific supplier. "
                "Do not invent missing values."
            ),
            "risk": "read",
            "parameters": {
                "company": "str",
                "item_code": "str",
            },
            "result_fields": {
                **ENVELOPE,
                "requires_action": "bool",
            },
        },
    ]


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _today() -> str:
    from config import clock
    return clock.local().date().isoformat()


# ------------------------------------------------------------ production

def inventory_goal(
    company: str,
    item_code: str,
) -> dict[str, Any]:
    """Return the current inventory goal deviation."""

    if not company.strip() or not item_code.strip():

        raise ValueError(
            "Company and item code are required."
        )

    result = monitor.scan_inventory(
        company=company,
        item_codes=[item_code],
    )

    if result.errors:

        raise ValueError(
            f"Inventory goal data unavailable: "
            f"{result.errors}"
        )

    findings = []
    rules = load_rules()

    coverage_limits = (
        (rules.get("supply") or {})
        .get("max_stock_coverage_days") or {}
    )

    for finding in result.findings:

        data = {
            key: (
                str(value)
                if isinstance(value, Decimal)
                else value
            )
            for key, value in asdict(finding).items()
        }
        data["max_stock_coverage_days"] = (
            coverage_limits.get(finding.item_code)
        )


        findings.append(data)

    return {
        "found": True,
        "count": len(findings),
        "name": item_code,
        "data": findings,
        "requires_action": bool(findings),
    }

def _find_item(item: str) -> dict[str, Any]:
    text = (item or "").strip()
    if not text:
        raise ValueError("item is empty.")
    fields = ["name", "item_name", "stock_uom", "default_bom"]
    rows = client.get_list("Item", [["name", "=", text]], fields, 1)
    if not rows:
        rows = client.get_list("Item", [["item_name", "like", f"%{text}%"], ["disabled", "=", 0]], fields, 5)
    if not rows:
        raise ValueError(f"No item '{text}' found.")
    if len(rows) > 1:
        names = ", ".join(f"{r['name']} ({r.get('item_name')})" for r in rows)
        raise ValueError(f"Several items fit '{text}': {names}. Use the item code.")
    return rows[0]


def _default_bom(item: dict[str, Any]) -> str:
    if item.get("default_bom"):
        return item["default_bom"]
    rows = client.get_list("BOM", [["item", "=", item["name"]], ["is_default", "=", 1], ["docstatus", "=", 1]],
                           ["name"], 1)
    if not rows:
        rows = client.get_list("BOM", [["item", "=", item["name"]], ["is_active", "=", 1], ["docstatus", "=", 1]],
                               ["name"], 1)
    if not rows:
        raise ValueError(f"{item['name']} has no submitted BOM (recipe).")
    return rows[0]["name"]


def _stock(item_codes: list[str], warehouse: str | None = None) -> dict[str, dict[str, float]]:
    """Stock over all warehouses (or in one): {item_code: {actual, projected, reserved, ordered}}."""
    if not item_codes:
        return {}
    rows = client.get_list("Bin", [["item_code", "in", item_codes]],
                           ["item_code", "warehouse", "actual_qty", "projected_qty", "reserved_qty", "ordered_qty"],
                           LIMIT)
    stock = {code: {"actual": 0.0, "projected": 0.0, "reserved": 0.0, "ordered": 0.0} for code in item_codes}
    for row in rows:
        if warehouse and row.get("warehouse") not in (None, warehouse):
            continue
        entry = stock.setdefault(row["item_code"], {"actual": 0.0, "projected": 0.0, "reserved": 0.0, "ordered": 0.0})
        entry["actual"] += _num(row.get("actual_qty"))
        entry["projected"] += _num(row.get("projected_qty"))
        entry["reserved"] += _num(row.get("reserved_qty"))
        entry["ordered"] += _num(row.get("ordered_qty"))
    return stock


def production_check(item: str, qty: float) -> dict[str, Any]:
    if not isinstance(qty, (int, float)) or isinstance(qty, bool) or qty <= 0:
        raise ValueError("qty must be a positive number.")

    product = _find_item(item)
    bom_name = _default_bom(product)
    bom = client.get_doc("BOM", bom_name) or {}
    batch = _num(bom.get("quantity")) or 1.0

    materials = [row for row in bom.get("items") or [] if row.get("item_code")]
    if not materials:
        raise ValueError(f"BOM {bom_name} has no raw materials.")
    # Only what the production and the delivery can take: raw materials in the
    # store, finished goods in the bakehouse (not the goods in our shops).
    from Agent.playbooks import get_playbook, playbook_defaults
    warehouses = playbook_defaults(get_playbook("production"))
    stock = _stock(sorted({row["item_code"] for row in materials}), warehouses.get("source_warehouse"))
    finished = _stock([product["name"]], warehouses.get("fg_warehouse")).get(product["name"], {}).get("actual", 0.0)

    data, shortages, max_producible = [], [], None
    for row in materials:
        per_unit = _num(row.get("stock_qty") or row.get("qty")) / batch
        required = per_unit * qty
        available = stock.get(row["item_code"], {}).get("actual", 0.0)
        shortage = max(0.0, required - available)
        possible = available / per_unit if per_unit > 0 else None
        if possible is not None:
            max_producible = possible if max_producible is None else min(max_producible, possible)
        line = {
            "item_code": row["item_code"], "item_name": row.get("item_name"),
            "uom": row.get("stock_uom") or row.get("uom"), "per_unit": round(per_unit, 4),
            "required": round(required, 3), "in_stock": round(available, 3),
            "already_ordered": round(stock.get(row["item_code"], {}).get("ordered", 0.0), 3),
            "shortage": round(shortage, 3),
        }
        data.append(line)
        if shortage > 0:
            shortages.append({k: line[k] for k in ("item_code", "item_name", "shortage", "uom", "already_ordered")})

    return {
        "found": True, "count": len(data), "name": product["name"], "data": data,
        "bom": bom_name, "producible": not shortages,
        "max_producible": float(int(max_producible or 0)),
        "shortages": shortages,
        "finished_goods_in_stock": round(finished, 3),
        "needs_production": finished < qty, "to_produce": round(max(0.0, qty - max(0.0, finished)), 3),
        "item_name": product.get("item_name"), "qty": qty,
    }


# ------------------------------------------------------------ report

def _stock_section(today: str) -> dict[str, Any]:
    items = client.get_list("Item", [["is_stock_item", "=", 1], ["disabled", "=", 0]],
                            ["name", "item_name", "stock_uom", "safety_stock"], LIMIT)
    stock = _stock([i["name"] for i in items])
    low = []
    for item in items:
        s = stock.get(item["name"], {})
        safety = _num(item.get("safety_stock"))
        if s.get("projected", 0) < 0 or (safety and s.get("actual", 0) < safety):
            low.append({"item_code": item["name"], "item_name": item.get("item_name"),
                        "uom": item.get("stock_uom"), "in_stock": round(s.get("actual", 0), 3),
                        "projected": round(s.get("projected", 0), 3), "safety_stock": safety,
                        "already_ordered": round(s.get("ordered", 0), 3)})
    low.sort(key=lambda r: r["projected"])
    return {"stock_items": len(items), "low_count": len(low), "low_items": low[:TOP]}


def _open(doctype, filters, fields, date_field, today, done_field=None):
    rows = client.get_list(doctype, [["docstatus", "=", 1], *filters], fields, LIMIT)
    late = [r for r in rows if r.get(date_field) and str(r[date_field]) < today
            and (done_field is None or _num(r.get(done_field)) < 100)]
    rows.sort(key=lambda r: str(r.get(date_field) or "9999"))
    return {"open_count": len(rows), "open_value": round(sum(_num(r.get("grand_total")) for r in rows), 2),
            "late_count": len(late), "late": late[:TOP], "next": rows[:TOP]}


def _purchasing_section(today):
    return _open("Purchase Order", [["status", "in", ["To Receive and Bill", "To Receive"]]],
                 ["name", "supplier", "schedule_date", "grand_total", "per_received", "status"],
                 "schedule_date", today, "per_received")


def _selling_section(today):
    return _open("Sales Order", [["status", "in", ["To Deliver and Bill", "To Deliver", "To Bill"]]],
                 ["name", "customer", "delivery_date", "grand_total", "per_delivered", "per_billed", "status"],
                 "delivery_date", today, "per_delivered")


def _production_section(today):
    rows = client.get_list("Work Order", [["docstatus", "=", 1], ["status", "in", ["Not Started", "In Process"]]],
                           ["name", "production_item", "qty", "produced_qty", "planned_start_date",
                            "expected_delivery_date", "status", "sales_order"], LIMIT)
    late = [r for r in rows if r.get("expected_delivery_date") and str(r["expected_delivery_date"]) < today]
    rows.sort(key=lambda r: str(r.get("planned_start_date") or "9999"))
    return {"open_count": len(rows), "late_count": len(late), "late": late[:TOP], "next": rows[:TOP]}


def _invoices(doctype, party):
    rows = client.get_list(doctype, [["docstatus", "=", 1], ["outstanding_amount", ">", 0]],
                           ["name", party, "due_date", "outstanding_amount", "grand_total"], LIMIT)
    return rows


def _finance_section(today):
    result: dict[str, Any] = {}
    for key, doctype, party in (("receivables", "Sales Invoice", "customer"),
                                ("payables", "Purchase Invoice", "supplier")):
        rows = _invoices(doctype, party)
        overdue = [r for r in rows if r.get("due_date") and str(r["due_date"]) < today]
        overdue.sort(key=lambda r: str(r["due_date"]))
        result[key] = {
            "open_count": len(rows),
            "open_amount": round(sum(_num(r.get("outstanding_amount")) for r in rows), 2),
            "overdue_count": len(overdue),
            "overdue_amount": round(sum(_num(r.get("outstanding_amount")) for r in overdue), 2),
            "overdue": overdue[:TOP],
        }

    accounts = client.get_list("Account", [["account_type", "in", ["Bank", "Cash"]], ["is_group", "=", 0],
                                           ["disabled", "=", 0]], ["name", "account_type"], 20)
    balances = []
    for account in accounts:
        try:
            balance = client.call_method("erpnext.accounts.utils.get_balance_on",
                                         {"account": account["name"], "date": today})
            balances.append({"account": account["name"], "type": account.get("account_type"),
                             "balance": round(_num(balance), 2)})
        except ERPNextError as exc:
            balances.append({"account": account["name"], "error": str(exc)[:120]})
    result["bank_cash"] = balances
    result["bank_cash_total"] = round(sum(b.get("balance", 0) for b in balances), 2)
    return result


def _agent_section(today):
    from Mail import mail_store
    from autonomy import agenda
    store = mail_store.get_backend()
    return {
        "open_followups": len(agenda.get_backend().upcoming(100)),
        "mails_waiting": len(store.with_status("matched")),
        "drafts_not_sent": len(store.with_status("draft")),
    }


BUILDERS = {
    "stock": _stock_section,
    "purchasing": _purchasing_section,
    "selling": _selling_section,
    "production": _production_section,
    "finance": _finance_section,
    "agent": _agent_section,
}


def situation_report(sections: str = "") -> dict[str, Any]:
    wanted = [s.strip().lower() for s in (sections or "").split(",") if s.strip()]
    if not wanted or wanted == ["all"]:
        wanted = list(SECTIONS)
    unknown = [s for s in wanted if s not in BUILDERS]
    if unknown:
        raise ValueError(f"Unknown sections {unknown}; use {', '.join(SECTIONS)}.")

    today = _today()
    report: dict[str, Any] = {"date": today}
    errors = []
    for section in wanted:
        try:
            report[section] = BUILDERS[section](today)
        except Exception as exc:                       # one section must not break the report
            errors.append(f"{section}: {type(exc).__name__}: {str(exc)[:200]}")

    return {"found": True, "count": len(report) - 1, "name": today,
            "data": [{"section": s} for s in wanted if s in report], "report": report, "errors": errors}


def run_business_tool(tool: str, args: dict) -> dict:
    try:
        if tool == "erp_production_check":
            return {"status": "completed", "result": production_check(args["item"], args["qty"])}
        if tool == "erp_situation_report":
            return {"status": "completed", "result": situation_report(args.get("sections") or "")}
        if tool == "erp_inventory_goal":

         return {
        "status": "completed",
        "result": inventory_goal(
            company=args["company"],
            item_code=args["item_code"],
        ),
    }
        return {"status": "failed", "result": None, "errors": [f"Unknown tool '{tool}'."]}
    except (KeyError, ValueError, TypeError, ERPNextError) as exc:
        return {"status": "failed", "result": None, "errors": [str(exc)]}
