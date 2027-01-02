"""
Change, cancel and delete ERPNext documents.

    erp_update   risk "draft":  change fields / item lines of a DRAFT document
    erp_cancel   risk "submit": cancel a SUBMITTED document (docstatus 1 -> 2);
                 a human approves it, except an order of the own process on L3
                 (Governance/rules.py cancel_hit, config.yaml rule_modes)
    erp_delete   risk "draft":  delete a DRAFT document (never a submitted one)

How ERPNext works:
- Drafts (docstatus 0) can be changed and deleted freely.
- Submitted documents (docstatus 1) cannot be deleted, only cancelled. A
  cancelled document stays in ERPNext (docstatus 2) for the audit trail.
  Quantity and rate of submitted orders: erp_update_order /
  erp_update_sales_order (Agent/tools/order_tools.py).
- Cancel fails in ERPNext if a submitted document is linked to it (e.g. a
  Delivery Note of the Sales Order): cancel the later document first.

Every tool reads the document again afterwards and only reports success if
ERPNext really shows the change. ERP errors on a write = "unconfirmed" (the
change may have happened), never retried automatically.
"""

from copy import deepcopy
from typing import Any

from Agent.tools import erpnext_client as client
from Agent.tools.erpnext_client import ERPNextError
from Agent.tools.erp_create import SUPPORTED_DOCTYPES

# Fields that are never changed with erp_update
PROTECTED_FIELDS = frozenset({
    "name", "doctype", "docstatus", "owner", "creation", "modified", "modified_by",
    "amended_from", "idx", "naming_series",
})


TOTAL_FIELDS = ("grand_total", "total", "net_total", "rounded_total", "base_grand_total",
                "base_total", "base_net_total", "base_rounded_total", "outstanding_amount")


def get_change_tool_specs() -> list[dict]:
    doctypes = ", ".join(sorted(SUPPORTED_DOCTYPES))
    return [
        {
            "name": "erp_update",
            "description": (
                "Change a DRAFT document (docstatus 0), e.g. a wrong date, quantity or price "
                "before it is submitted. doctype and name: the draft. changes: the fields to "
                "change, e.g. {\"delivery_date\": \"2026-12-18\"}. Item lines: \"items\": "
                "[{\"item_code\": \"FG-003\", \"qty\": 40, \"rate\": 0.7}] changes the line of "
                "that item (only the given fields), adds the item if it is not in the document, "
                "qty 0 removes the line. Submitted documents cannot be changed with this tool "
                "(orders: erp_update_order / erp_update_sales_order, otherwise erp_cancel). "
                f"DocTypes: {doctypes}."
            ),
            "risk": "draft",
            "parameters": {"doctype": "str", "name": "str", "changes": "dict"},
            "result_fields": {"updated": "bool", "doctype": "str", "name": "str", "docstatus": "int",
                              "changed_fields": "list"},
            "verified_by_tool": True,
        },
        {
            "name": "erp_cancel",
            "description": (
                "Cancel a SUBMITTED document (docstatus 1), e.g. the customer cancels the order, "
                "or a document was booked wrongly. Stock and accounting entries of the document "
                "are reversed; the document stays in ERPNext as cancelled. The governance "
                "gate decides whether a human approves it. If later documents are linked (e.g. a Delivery Note of the Sales "
                "Order), cancel those first. reason: why it is cancelled (shown to the human). "
                f"DocTypes: {doctypes}."
            ),
            "risk": "submit",
            "parameters": {"doctype": "str", "name": "str", "reason": "str"},
            "result_fields": {"cancelled": "bool", "doctype": "str", "name": "str", "docstatus": "int"},
            "verified_by_tool": True,
        },
        {
            "name": "erp_delete",
            "description": (
                "Delete a DRAFT document (docstatus 0) that is wrong or not needed, e.g. a "
                "duplicate draft. Submitted documents can never be deleted (use erp_cancel). "
                f"DocTypes: {doctypes}."
            ),
            "risk": "draft",
            "parameters": {"doctype": "str", "name": "str"},
            "result_fields": {"deleted": "bool", "doctype": "str", "name": "str"},
            "verified_by_tool": True,
        },
    ]


# ------------------------------------------------------------ helpers

def _load(doctype: str, name: str) -> dict[str, Any]:
    if doctype not in SUPPORTED_DOCTYPES:
        raise ValueError(f"DocType '{doctype}' is not allowed.")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name must be a nonempty document name.")
    doc = client.get_doc(doctype, name)
    if not isinstance(doc, dict) or doc.get("name") != name:
        raise ValueError(f"{doctype} {name} was not found.")
    return doc


def apply_changes(doc: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """The document with the changes applied (also used by the governance gate,
    so the rules check the NEW values, e.g. the new amount)."""
    if not isinstance(changes, dict) or not changes:
        raise ValueError("changes must be a nonempty object.")
    blocked = sorted(set(changes) & PROTECTED_FIELDS)
    if blocked:
        raise ValueError(f"These fields cannot be changed: {', '.join(blocked)}.")

    new = deepcopy(doc)
    for field, value in changes.items():
        if field == "items":
            continue
        if isinstance(value, (list, dict)):
            raise ValueError(f"{field}: only simple values can be changed (item lines: \"items\").")
        new[field] = value

    if "items" in changes:
        if not isinstance(changes["items"], list):
            raise ValueError("items must be a list of {item_code, ...}.")
        lines = [dict(row) for row in new.get("items") or []]
        for change in changes["items"]:
            if not isinstance(change, dict) or not change.get("item_code"):
                raise ValueError("Every item change needs an item_code.")
            code = change["item_code"]
            found = [row for row in lines if row.get("item_code") == code]
            if len(found) > 1:
                raise ValueError(f"{doc.get('name')} has {len(found)} lines with {code}; change it in ERPNext.")
            qty = change.get("qty")
            if qty is not None and (not isinstance(qty, (int, float)) or isinstance(qty, bool) or qty < 0):
                raise ValueError(f"{code}: qty must be a number >= 0.")
            if found:
                if qty == 0:
                    lines.remove(found[0])
                else:
                    found[0].update({k: v for k, v in change.items() if k not in PROTECTED_FIELDS})
                    found[0].pop("amount", None)
            elif qty:
                lines.append({k: v for k, v in change.items() if k not in PROTECTED_FIELDS})
            else:
                raise ValueError(f"{code} is not in {doc.get('name')}; to add it give a qty > 0.")
        if not lines:
            raise ValueError("A document needs at least one item line (to drop it use erp_delete).")
        new["items"] = lines
        # The old totals are no longer true: the rules compute the amount
        # from the item lines (ERPNext recalculates them on save).
        for field in TOTAL_FIELDS:
            new.pop(field, None)
    return new


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 1e-6
    return str(a or "") == str(b or "")


# ------------------------------------------------------------ tools

def update(doctype: str, name: str, changes: dict[str, Any]) -> dict[str, Any]:
    doc = _load(doctype, name)
    if doc.get("docstatus") != 0:
        raise ValueError(f"{name} is not a draft (docstatus {doc.get('docstatus')}); only drafts can be "
                         "changed. Orders: erp_update_order / erp_update_sales_order, else erp_cancel.")
    new = apply_changes(doc, changes)
    payload = {k: new[k] for k in changes if k != "items"}
    if "items" in changes:
        payload["items"] = new["items"]

    try:
        client.update_doc(doctype, name, payload)
    except ERPNextError as exc:
        raise _Unconfirmed(f"ERPNext change failed or outcome is unknown: {exc}. Check the document.") from exc

    saved = client.get_doc(doctype, name) or {}
    wrong = [f for f in changes if f != "items" and not _same(saved.get(f), changes[f])]
    for change in changes.get("items") or []:
        rows = [r for r in saved.get("items") or [] if r.get("item_code") == change["item_code"]]
        if change.get("qty") == 0:
            if rows:
                wrong.append(f"items.{change['item_code']}")
        elif not rows or ("qty" in change and not _same(rows[0].get("qty"), change["qty"])):
            wrong.append(f"items.{change['item_code']}")
    if wrong:
        raise _Unconfirmed(f"ERPNext does not show the change of {', '.join(wrong)}.")

    return {"updated": True, "doctype": doctype, "name": name, "docstatus": 0,
            "changed_fields": sorted(changes)}


def cancel(doctype: str, name: str, reason: str = "") -> dict[str, Any]:
    doc = _load(doctype, name)
    if doc.get("docstatus") == 2:
        raise ValueError(f"{name} is already cancelled.")
    if doc.get("docstatus") != 1:
        raise ValueError(f"{name} is a draft; delete it with erp_delete instead of cancelling.")
    try:
        client.cancel_doc(doctype, name)
    except ERPNextError as exc:
        text = str(exc)
        if "link" in text.lower():
            raise ValueError(f"{name} cannot be cancelled, later documents are linked to it: {text[:300]}") from exc
        raise _Unconfirmed(f"ERPNext cancel failed or outcome is unknown: {text}. Check the document.") from exc
    saved = client.get_doc(doctype, name) or {}
    if saved.get("docstatus") != 2:
        raise _Unconfirmed(f"ERPNext still shows docstatus {saved.get('docstatus')} for {name}.")
    return {"cancelled": True, "doctype": doctype, "name": name, "docstatus": 2}


def delete(doctype: str, name: str) -> dict[str, Any]:
    doc = _load(doctype, name)
    if doc.get("docstatus") != 0:
        raise ValueError(f"{name} is submitted or cancelled; submitted documents are never deleted "
                         "(use erp_cancel).")
    try:
        client.delete_doc(doctype, name)
    except ERPNextError as exc:
        raise _Unconfirmed(f"ERPNext delete failed or outcome is unknown: {exc}. Check the document.") from exc
    if client.get_doc(doctype, name) is not None:
        raise _Unconfirmed(f"{name} still exists in ERPNext.")
    return {"deleted": True, "doctype": doctype, "name": name}


class _Unconfirmed(Exception):
    """The write may or may not have happened."""


def run_change_tool(tool: str, args: dict) -> dict:
    try:
        if tool == "erp_update":
            result = update(args["doctype"], args["name"], args["changes"])
        elif tool == "erp_cancel":
            result = cancel(args["doctype"], args["name"], args.get("reason") or "")
        elif tool == "erp_delete":
            result = delete(args["doctype"], args["name"])
        else:
            return {"status": "failed", "result": None, "errors": [f"Unknown tool '{tool}'."]}
        return {"status": "completed", "result": result}
    except (KeyError, ValueError, TypeError) as exc:
        return {"status": "failed", "result": None, "errors": [str(exc)]}
    except (_Unconfirmed, ERPNextError) as exc:
        return {"status": "unconfirmed", "result": None, "errors": [str(exc)]}
