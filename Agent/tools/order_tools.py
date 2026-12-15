"""
Change an existing Purchase Order or Sales Order (quantity and/or rate of one item).

    erp_update_order         risk "submit": it changes a binding order (Purchase Order)
    erp_update_sales_order   risk "submit": the same for a customer order (Sales Order)

Split an order = reduce it here + create a second order for the rest
(e.g. at another supplier) with erp_create. This tool never deletes or
cancels anything.

- Draft (docstatus 0): the item line is changed and saved (PUT).
- Submitted (docstatus 1): ERPNext's "Update Items"
  (erpnext.controllers.accounts_controller.update_child_qty_rate),
  the same function as the button in the ERPNext form. All item lines
  are sent (lines that are missing would be deleted by ERPNext).
- Cancelled, closed or completed orders cannot be changed.
- The new quantity must be > 0 and not below what was already received.

After the change the order is read again: the tool only reports success
if ERPNext really has the new quantity.
"""

import json
from typing import Any

from Agent.tools import erpnext_client as client
from Agent.tools.erpnext_client import ERPNextError


UPDATE_METHOD = "erpnext.controllers.accounts_controller.update_child_qty_rate"
# Per order type: field of the quantity already done, date field of a line
ORDER_TYPES = {
    "Purchase Order": {"done": "received_qty", "done_text": "received", "date": "schedule_date"},
    "Sales Order": {"done": "delivered_qty", "done_text": "delivered", "date": "delivery_date"},
}
CLOSED_STATUSES = {"Closed", "Completed", "Cancelled", "Delivered"}
RESULT_FIELDS = {
    "updated": "bool", "doctype": "str", "name": "str", "docstatus": "int",
    "item_code": "str", "old_qty": "float", "new_qty": "float", "rate": "float",
}


def get_order_tool_specs() -> list[dict]:
    return [{
        "name": "erp_update_order",
        "description": (
            "Change the quantity (and optionally the rate) of ONE item of an existing "
            "Purchase Order, draft or submitted, e.g. after a partial delivery or when the "
            "supplier can only deliver less. purchase_order: the order name (e.g. "
            "PUR-ORD-2026-00117). item_code: the item of the line. qty: the new total quantity "
            "of this line (> 0, not below the quantity already received). rate: the new rate "
            "per unit, or 0 to keep the current rate. To split an order, reduce it with this "
            "tool and create a second Purchase Order for the rest with erp_create. Nothing is "
            "deleted or cancelled."
        ),
        "risk": "submit",
        "parameters": {"purchase_order": "str", "item_code": "str", "qty": "float", "rate": "float"},
        "result_fields": RESULT_FIELDS,
    }, {
        "name": "erp_update_sales_order",
        "description": (
            "Change the quantity (and optionally the rate) of ONE item of an existing customer "
            "order (Sales Order), draft or submitted, e.g. when the customer wants more or less. "
            "sales_order: the order name (e.g. SAL-ORD-2026-00012). item_code: the item of the "
            "line. qty: the new total quantity of this line (> 0, not below the quantity already "
            "delivered). rate: the new rate per unit, or 0 to keep the current rate. To cancel "
            "the whole order use erp_cancel."
        ),
        "risk": "submit",
        "parameters": {"sales_order": "str", "item_code": "str", "qty": "float", "rate": "float"},
        "result_fields": RESULT_FIELDS,
    }]


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _line(order: dict[str, Any], item_code: str) -> dict[str, Any]:
    lines = [row for row in order.get("items") or [] if row.get("item_code") == item_code]
    if not lines:
        raise ValueError(f"{order.get('name')} has no line with item {item_code}.")
    if len(lines) > 1:
        raise ValueError(f"{order.get('name')} has {len(lines)} lines with item {item_code}; "
                         "change it in ERPNext.")
    return lines[0]


def update_order(purchase_order: str, item_code: str, qty: float, rate: float = 0,
                 doctype: str = "Purchase Order") -> dict[str, Any]:
    kind = ORDER_TYPES[doctype]
    if not purchase_order or not item_code:
        raise ValueError("order name and item_code are required.")
    if not _number(qty) or qty <= 0:
        raise ValueError("qty must be a number > 0 (cancelling a line is not supported).")
    if not _number(rate) or rate < 0:
        raise ValueError("rate must be 0 (keep) or a positive number.")

    order = client.get_doc(doctype, purchase_order)
    if not isinstance(order, dict):
        raise ValueError(f"{doctype} {purchase_order} was not found.")
    docstatus = order.get("docstatus")
    if docstatus not in (0, 1) or order.get("status") in CLOSED_STATUSES:
        raise ValueError(f"{purchase_order} is {order.get('status') or 'cancelled'} and cannot be changed.")

    line = _line(order, item_code)
    old_qty = float(line.get("qty") or 0)
    received = float(line.get(kind["done"]) or 0)
    if qty < received:
        raise ValueError(f"{received:g} of {item_code} were already {kind['done_text']}; qty cannot be lower.")
    new_rate = float(rate) if rate else float(line.get("rate") or 0)

    if docstatus == 0:
        items = []
        for row in order.get("items") or []:
            row = dict(row)
            if row.get("name") == line.get("name"):
                row.update(qty=qty, rate=new_rate)
            items.append(row)
        client.update_doc(doctype, purchase_order, {"items": items})
    else:
        trans_items = []
        for row in order.get("items") or []:
            is_line = row.get("name") == line.get("name")
            trans_items.append({
                "docname": row.get("name"),
                "item_code": row.get("item_code"),
                "qty": qty if is_line else row.get("qty"),
                "rate": new_rate if is_line else row.get("rate"),
                "conversion_factor": row.get("conversion_factor") or 1,
                "uom": row.get("uom"),
                kind["date"]: row.get(kind["date"]),
            })
        client.call_method(UPDATE_METHOD, {
            "parent_doctype": doctype,
            "trans_items": json.dumps(trans_items, default=str),
            "parent_doctype_name": purchase_order,
            "child_docname": "items",
        })

    # Check that ERPNext really has the new values.
    updated = client.get_doc(doctype, purchase_order) or {}
    new_line = _line(updated, item_code)
    if abs(float(new_line.get("qty") or 0) - qty) > 1e-9:
        raise ERPNextError(f"ERPNext still shows qty {new_line.get('qty')} instead of {qty:g}.")

    return {
        "updated": True, "doctype": doctype, "name": purchase_order,
        "docstatus": int(updated.get("docstatus", docstatus)), "item_code": item_code,
        "old_qty": old_qty, "new_qty": float(qty), "rate": float(new_line.get("rate") or new_rate),
    }


def run_order_tool(tool: str, args: dict) -> dict:
    if tool not in ("erp_update_order", "erp_update_sales_order"):
        return {"status": "failed", "result": None, "errors": [f"Unknown tool '{tool}'."]}
    try:
        if tool == "erp_update_order":
            result = update_order(args["purchase_order"], args["item_code"], args["qty"], args.get("rate") or 0)
        else:
            result = update_order(args["sales_order"], args["item_code"], args["qty"], args.get("rate") or 0,
                                  doctype="Sales Order")
        return {"status": "completed", "result": result}
    except (KeyError, ValueError, TypeError) as exc:
        return {"status": "failed", "result": None, "errors": [str(exc)]}
    except ERPNextError as exc:
        # The change may have happened: no automatic retry.
        return {"status": "unconfirmed", "result": None,
                "errors": [f"ERPNext change failed or outcome is unknown: {exc}. Check the order before retrying."]}
