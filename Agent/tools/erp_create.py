"""Generic draft creation for an allowlisted set of ERPNext DocTypes.

Requires Agent.tools.erpnext_client.create_doc(doctype, data) -> dict.
Return format matches run_read_tool: status/result/errors.
"""

from copy import deepcopy
from typing import Any

from Agent.tools import erpnext_client as client
from Agent.tools.erpnext_client import ERPNextError
from Agent.tools.registry import render_required_fields

# Preliminary MVP (Purchase-to-Pay)
SUPPORTED_DOCTYPES = frozenset({
    "Material Request",
    "Purchase Order",
    "Purchase Receipt",
    "Purchase Invoice",
    "Payment Entry",
    "Supplier",
    # Selling
    "Customer",
    "Quotation",
    "Sales Order",
    "Delivery Note",
    "Sales Invoice",
    # Production
    "Work Order",
    "Stock Entry",
})

RESULT_FIELDS = {
    "created": "bool",
    "doctype": "str",
    "name": "str",
    "docstatus": "int",
    "data": "dict",
}

_FORBIDDEN_FIELDS = frozenset({
    "name", "doctype", "docstatus", "owner", "creation", "modified",
    "modified_by", "workflow_state", "amended_from",
})


def get_create_tool_specs() -> list[dict[str, Any]]:
    """Return the generic create tool spec for Planner and Action Preparer."""
    return [{
        "name": "erp_create",
        "description": (
            "Create a draft ERPNext document (docstatus 0). Supported DocTypes: "
            "buying (Material Request, Purchase Order, Purchase Receipt, Purchase Invoice, "
            "Supplier), selling (Customer, Quotation, Sales Order, Delivery Note, Sales Invoice), "
            "production (Work Order, Stock Entry) and Payment Entry. Use verified field names and "
            "business values. For documents based on earlier documents, "
            "preserve source-document and source-row references. "
            "This tool never submits documents. "
            "Never set name or docstatus.\n"
            + render_required_fields()
        ),
        "risk": "draft",
        "parameters": {"doctype": "str", "data": "dict"},
        "result_fields": RESULT_FIELDS,
    }]


def _validate_args(args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Enforce basic tool-contract checks before calling ERPNext."""
    if not isinstance(args, dict):
        raise ValueError("Arguments must be an object.")
    if set(args) != {"doctype", "data"}:
        raise ValueError("Expected exactly 'doctype' and 'data'.")

    doctype = args["doctype"]
    data = args["data"]
    if not isinstance(doctype, str) or doctype not in SUPPORTED_DOCTYPES:
        raise ValueError(f"DocType '{doctype}' is not allowed for creation.")
    if not isinstance(data, dict) or not data:
        raise ValueError("Document data must be a nonempty object.")
    if any(field in data for field in _FORBIDDEN_FIELDS):
        raise ValueError("Document data contains a protected field.")
    if any(not isinstance(field, str) for field in data):
        raise ValueError("Document field names must be strings.")

    # A separate DocType-specific schema / policy validator is required
    # before enabling write operations on a production ERPNext instance.
    return doctype, deepcopy(data)


def _erp_datetime(value: Any) -> Any:
    """'2026-12-14T16:51:00+01:00' -> '2026-12-14 16:51:00' (ERPNext format, local time)."""
    if isinstance(value, str) and "T" in value:
        text = value.replace("T", " ")
        for sep in ("+", "Z"):
            if sep in text[10:]:
                text = text[:10] + text[10:].split(sep)[0]
        if text.count("-") > 2:                      # negative offset
            text = text[:10] + text[10:].rsplit("-", 1)[0]
        return text if len(text) > 16 else text + ":00"
    return value


def complete_work_order(data: dict[str, Any]) -> dict[str, Any]:
    """bom_no = the default BOM of the item (fixed rule, not an LLM decision);
    dates in ERPNext format."""
    data = deepcopy(data)
    item = (data.get("production_item") or "").strip()
    if not item:
        raise ValueError("Work Order needs production_item (the item code, e.g. FG-003).")

    # The item code; an item name (e.g. "Soft Pretzel") is resolved to its code.
    rows = client.get_list("Item", [["name", "=", item]], ["name", "default_bom"], 1)
    if not rows:
        rows = client.get_list("Item", [["item_name", "like", f"%{item.rstrip('s')}%"], ["disabled", "=", 0]],
                               ["name", "default_bom"], 2)
        if len(rows) != 1:
            raise ValueError(f"production_item '{item}' is not an item code (use the item_code, e.g. FG-003).")
    data["production_item"] = item = rows[0]["name"]

    if not data.get("bom_no"):
        bom = rows[0].get("default_bom")
        for filters in ([["is_default", "=", 1]], [["is_active", "=", 1]]):   # default, else any active
            if bom:
                break
            found = client.get_list("BOM", [["item", "=", item], ["docstatus", "=", 1], *filters], ["name"], 1)
            bom = found[0]["name"] if found else None
        if not bom:
            raise ValueError(f"{item} has no submitted BOM (recipe); it cannot be produced.")
        data["bom_no"] = bom
    for field in ("planned_start_date", "planned_end_date", "expected_delivery_date"):
        if field in data:
            data[field] = _erp_datetime(data[field])
    return data


# Buying documents whose item rows are booked in the stock unit of the item.
STOCK_UNIT_DOCTYPES = frozenset({
    "Material Request",
    "Purchase Order",
    "Purchase Receipt",
    "Purchase Invoice",
})


def complete_stock_units(doctype: str, data: dict[str, Any]) -> dict[str, Any]:
    """Item rows without a unit get the stock unit of the item (uom, conversion_factor 1).

    Since items have a purchase unit (e.g. Bag = 25 Kg), ERPNext takes that
    unit for a buying row without uom and reads qty and rate per bag. The
    agent, the price lists and the governance rules count in stock units
    (Kg, Litre, Nos), so a row without uom is set to the stock unit here.
    Rows with their own uom are not changed.
    """

    if doctype not in STOCK_UNIT_DOCTYPES or not isinstance(data.get("items"), list):
        return data

    def open_row(row: Any) -> bool:
        return (
            isinstance(row, dict)
            and bool(row.get("item_code"))
            and row.get("uom") in (None, "")
            and row.get("conversion_factor") in (None, "", 1, 1.0)
        )

    codes = sorted({row["item_code"] for row in data["items"] if open_row(row)})
    if not codes:
        return data

    found = client.get_list("Item", [["name", "in", codes]], ["name", "stock_uom"], 0)
    stock_uoms = {row.get("name"): row.get("stock_uom") for row in found or []}

    data = deepcopy(data)
    for row in data["items"]:
        if not open_row(row):
            continue
        unit = stock_uoms.get(row["item_code"])
        if not unit:
            raise ValueError(f"Item {row['item_code']} was not found (no stock unit).")
        row["uom"] = unit
        row["conversion_factor"] = 1
    return data


# Document date of each DocType. ERPNext only knows the real date: a document
# prepared by erp_map (e.g. a Delivery Note from a Sales Order) carries the real
# today. With the simulated clock (config/clock.py, SIM_CLOCK=on) these fields
# get the simulated date; a date the agent set itself is kept.
TRANSACTION_DATE_DOCTYPES = frozenset({"Material Request", "Purchase Order", "Sales Order", "Quotation"})
POSTING_DATE_DOCTYPES = frozenset({"Purchase Receipt", "Purchase Invoice", "Delivery Note",
                                   "Sales Invoice", "Stock Entry", "Payment Entry"})
INVOICE_DOCTYPES = frozenset({"Purchase Invoice", "Sales Invoice"})


def apply_simulated_dates(doctype: str, data: dict[str, Any]) -> dict[str, Any]:
    """Missing dates, or the real today, become the simulated date."""
    from config import clock

    if not clock.sim_enabled():
        return data
    sim = clock.local()
    sim_day, real_day = sim.date().isoformat(), clock.local(clock.real_now()).date().isoformat()
    if sim_day == real_day:
        return data

    def stale(value: Any) -> bool:
        return value in (None, "") or str(value)[:10] == real_day

    data = deepcopy(data)
    if doctype in TRANSACTION_DATE_DOCTYPES and stale(data.get("transaction_date")):
        data["transaction_date"] = sim_day
    if doctype in POSTING_DATE_DOCTYPES and stale(data.get("posting_date")):
        data["posting_date"] = sim_day
        data["posting_time"] = sim.strftime("%H:%M:%S")
        data["set_posting_time"] = 1          # else ERPNext books it on the real date
    if doctype == "Payment Entry" and stale(data.get("reference_date")) and data.get("reference_no"):
        data["reference_date"] = sim_day
    if doctype in INVOICE_DOCTYPES:
        posting = str(data.get("posting_date") or sim_day)[:10]
        if data.get("due_date") and str(data["due_date"])[:10] < posting:
            # due date calculated by ERPNext from the real date: let it recalculate
            data.pop("due_date", None)
            data.pop("payment_schedule", None)
    return data


def run_create_tool(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    """Create one draft; never submit or automatically retry a write."""
    if tool != "erp_create":
        return {"status": "failed", "result": None,
                "errors": [f"Unknown tool '{tool}'."]}

    try:
        doctype, data = _validate_args(args)
    except (ValueError, TypeError) as exc:
        return {"status": "failed", "result": None, "errors": [str(exc)]}

    try:
        if doctype == "Work Order":
            data = complete_work_order(data)
        data = complete_stock_units(doctype, data)
        data = apply_simulated_dates(doctype, data)
    except (ValueError, ERPNextError) as exc:
        return {"status": "failed", "result": None, "errors": [str(exc)]}

    try:
        document = client.create_doc(doctype, data)
    except ERPNextError as exc:
        # Remote write outcome may be uncertain after transport failure.
        return {"status": "failed", "result": None,
                "errors": [f"ERPNext create failed or outcome is unknown: {exc}"]}

    if not isinstance(document, dict):
        return {"status": "unconfirmed", "result": None,
                "errors": ["ERPNext returned a non-object response; check for an existing document before retrying."]}

    name = document.get("name")
    docstatus = document.get("docstatus")
    if not isinstance(name, str) or not name or type(docstatus) is not int or docstatus != 0:
        return {"status": "unconfirmed", "result": None,
                "errors": ["ERPNext did not confirm a named draft; reconcile before retrying."]}

    return {
        "status": "completed",
        "result": {
            "created": True,
            "doctype": doctype,
            "name": name,
            "docstatus": 0,
            "data": deepcopy(document),
        },
    }