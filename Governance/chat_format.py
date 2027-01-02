"""
Format governance decisions as English chat messages.

format_for_chat(governance)  -> message after a decision/review
format_escalation(payload)   -> question for the human (interrupt payload)

Confidence is shown as votes (e.g. 8/10), not as a percentage:
it is a count of agreeing samples, not a probability.

Readability rules for the chat:
- one fact per line, lists with "- ", choices numbered "1.", "2."
- IDs always together with their name, e.g. "RM-001 (Wheat Flour Type 550)"
  (names come from the search steps of the current run, see collect_names)
"""

import json
import re
from typing import Any

from Governance.config import get_config
from Governance.fingerprint import strip_reference
from Governance.labels import EMPLOYEE_CHANGE, INVOICE_MISMATCH
from Governance.rules import action_amount, format_eur


RISK_LABELS = {
    "read": "read",
    "draft": "draft",
    "submit": "submit",
    "payment": "payment",
}

RULE_LABELS = {
    "new_supplier": "new supplier",
    "amount_over_limit": "amount above the limit",
    "price_deviation": "price differs from the supplier's price",
    "rule_data_unavailable": "rule data could not be loaded",
    "off_playbook": "step outside the process playbook",
    "outgoing_mail": "outgoing e-mail",
    "new_customer": "new customer",
    "below_cost": "sales price below cost",
    "cancel_document": "cancelling a booked document",
    "invoice_mismatch": "invoice does not match order and receipt",
    "invalid_packaging_quantity": "no whole packages",
    "maximum_stock_coverage_exceeded": "more stock than allowed",
    "substitute_item_not_approved": "substitute item without approval",
    "minimum_order_value_not_reached": "below the supplier's minimum order value",
    "payment_without_invoice": "payment without a purchase invoice",
    "stock_without_reference": "stock change without a work order or material request",
    "master_data_change": "change of an existing supplier or customer",
    "cancel_own_order": "cancelling an order of this process",
    "delete_own_draft": "deleting a draft of this process",
    EMPLOYEE_CHANGE: "changed by the employee",
}

# Steps that only name an existing document: there is no content to change.
NAMES_A_DOCUMENT = ("erp_submit", "erp_cancel", "erp_delete", "mail_send")
NOT_CHANGEABLE = ("This step cannot be changed here. Reject it and tell me afterwards "
                  "what should be different.")

LEVEL_LABELS = {
    "L1": "every change needs approval",
    "L2": "confidence below the threshold",
    "L3": "",
}

# Readable verbs instead of technical tool names
TOOL_VERBS = {
    "erp_create": "Create",
    "erp_submit": "Submit",
    "erp_map": "Prepare",
    "erp_search": "Search",
    "erp_get": "Read",
    "erp_count": "Count",
    "erp_buying_options": "Find buying options",
    "erp_next_number": "Find the next number",
    "erp_update_order": "Change the order",
    "erp_update_sales_order": "Change the customer order",
    "erp_update": "Change the draft",
    "erp_cancel": "Cancel",
    "erp_delete": "Delete the draft",
    "mail_send": "Send the e-mail draft",
}


def votes(g: dict[str, Any]) -> str | None:
    """'8/10' from the governance record."""

    n = g.get("n_samples")
    distribution = g.get("distribution") or []

    if not n or not distribution:
        return None

    return f"{distribution[0]['count']}/{n}"


def _num(value: Any) -> str:
    """50 -> '50', 2.5 -> '2.5'."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if float(value).is_integer():
        return str(int(value))
    return f"{value:g}"


def _flat(action: dict[str, Any] | None) -> dict[str, Any] | None:
    """
    Unpack args.data (erp_create wraps all fields in "data").

    {"tool": "erp_create", "args": {"doctype": "Purchase Order", "data": {"supplier": ...}}}
    ->
    {"tool": "erp_create", "args": {"doctype": "Purchase Order", "supplier": ...}}
    """

    if not action:
        return action

    args = action.get("args") or {}

    if isinstance(args.get("data"), dict):
        return {**action, "args": {"doctype": args.get("doctype"), **args["data"]}}

    return action


# --------------------------------------------------------------------------
# Fields
# --------------------------------------------------------------------------

# Shown first and always in this order
_LEAD_FIELDS = ("supplier", "customer", "company", "transaction_date")

# Fields action_amount() builds the total from (shown once as "Total")
_AMOUNT_FIELDS = ("grand_total", "total", "amount", "paid_amount")

# Readable labels. Cosmetic only: a field without an entry is still shown,
# e.g. "received_amount" -> "Received amount". New processes need no entry.
FIELD_LABELS = {
    "supplier": "Supplier",
    "customer": "Customer",
    "company": "Company",
    "transaction_date": "Date",
    "name": "Document",
    "schedule_date": "Required by",
    "production_item": "Item",
    "posting_date": "Posting date",
    "due_date": "Due date",
    "warehouse": "Warehouse",
    "set_warehouse": "Warehouse",
    "material_request_type": "Type",
    "bill_no": "Invoice no.",
    "bill_date": "Invoice date",
    "paid_from": "From account",
    "paid_to": "To account",
    "reference_no": "Reference",
    "reference_date": "Reference date",
    "source_doctype": "From",
    "source_name": "Source document",
    "target_doctype": "To",
    "references": "Allocation",
    "reference_doctype": "Document type",
    "reference_name": "Document",
    "allocated_amount": "Allocated",
    "s_warehouse": "From warehouse",
    "t_warehouse": "To warehouse",
}

# Technical fields without meaning for a human (row IDs, exchange rates
# and account currencies when everything is in one currency)
_TECHNICAL_FIELDS = {
    "received_amount", "source_exchange_rate", "target_exchange_rate",
    "paid_from_account_currency", "paid_to_account_currency", "exchange_rate",
}
_TECHNICAL_SUFFIXES = ("_item", "_detail")  # e.g. material_request_item, pr_detail
_NOT_TECHNICAL = {"production_item"}         # the product of a Work Order, no row ID

# Fields that hold the readable name of a record
NAME_FIELDS = ("item_name", "supplier_name", "customer_name", "warehouse_name", "company_name")


def _ignore_fields() -> set[str]:
    """Free-text fields from config.yaml (ignore_fields), not shown."""
    try:
        return set(get_config().get("ignore_fields") or [])
    except Exception:
        return set()


def _label(key: str) -> str:
    return FIELD_LABELS.get(key) or key.replace("_", " ").capitalize()


def _hidden(key: str, ignore: set[str], show: frozenset[str] = frozenset()) -> bool:
    # show: fields that must stay visible because they are the only
    # difference between two options (otherwise the options look identical)
    if key in ignore:
        return True
    if key in show:
        return False
    if key in _NOT_TECHNICAL:
        return False
    return key in _TECHNICAL_FIELDS or key.endswith(_TECHNICAL_SUFFIXES)


def _shown(value: Any) -> bool:
    return value is not None and value != "" and value != [] and value != {}


def _named(value: Any, names: dict[str, str] | None) -> Any:
    """'RM-001' -> 'RM-001 (Wheat Flour Type 550)' if the name is known."""
    if isinstance(value, str) and names:
        display = names.get(value)
        if display and str(display) not in value:
            return f"{value} ({display})"
    return value


def _value(
    value: Any,
    ignore: set[str],
    names: dict[str, str] | None,
    max_len: int = 60,
    show: frozenset[str] = frozenset(),
) -> str:
    """One field value, short and readable (also lists and sub-objects)."""

    if isinstance(value, bool):
        return "yes" if value else "no"

    if isinstance(value, (int, float)):
        return _num(value)

    if isinstance(value, dict):
        inner = ", ".join(
            f"{_label(k)}: {_value(v, ignore, names, show=show)}"
            for k, v in value.items()
            if not _hidden(k, ignore, show) and _shown(v)
        )
        return f"({inner})"

    if isinstance(value, list):
        return "; ".join(_value(v, ignore, names, show=show) for v in value if _shown(v))

    text = str(value)
    text = text if len(text) <= max_len else text[: max_len - 3] + "..."
    return str(_named(text, names))


def _item_text(
    item: dict[str, Any],
    header: dict[str, Any],
    ignore: set[str],
    names: dict[str, str] | None,
    show: frozenset[str] = frozenset(),
) -> str:
    """'10 Kg × RM-001 (Wheat Flour Type 550) at €0.60, Warehouse: Raw Materials Store - MP'."""

    # Mark missing values instead of showing "10 × ?"
    qty = _num(item["qty"]) if _shown(item.get("qty")) else "[quantity missing]"
    code = _named(item.get("item_code"), names) if item.get("item_code") else "[item missing]"

    # The unit belongs to the quantity (25 Kg or 25 Bag?). "Nos" = pieces.
    unit = str(item.get("uom") or "").strip()
    line = f"{qty} {unit} × {code}" if unit and unit.lower() != "nos" else f"{qty} × {code}"

    rate = item.get("rate")
    if isinstance(rate, (int, float)) and not isinstance(rate, bool):
        line += f" at {format_eur(rate)}"

    # All other fields of the line, unless they are already in the header
    # with the same value (e.g. schedule_date) or are free text.
    extras = [
        f"{_label(k)}: {_value(v, ignore, names, show=show)}"
        for k, v in item.items()
        if k not in ("qty", "uom", "item_code", "rate", "item_name")
        and not _hidden(k, ignore, show)
        and _shown(v)
        and header.get(k) != v
    ]

    if extras:
        line += ", " + ", ".join(extras)

    return line


def action_lines(
    action: dict[str, Any] | None,
    with_tool: bool = True,
    with_total: bool = True,
    names: dict[str, str] | None = None,
    header: dict[str, Any] | None = None,
    show: frozenset[str] = frozenset(),
    max_items: int | None = 3,
) -> list[str]:
    """
    Readable lines for one prepared action, e.g.

        Create Material Request
        Company: Masterprojekt
        Date: 2026-11-30
        Required by: 2026-11-30
        10 × RM-001 (Wheat Flour Type 550), Warehouse: Raw Materials Store - MP

    Shows ALL fields of the action, so the human sees what they approve.
    Hidden are only free-text fields (config.yaml ignore_fields) and purely
    technical fields (row IDs, exchange rates). New processes or DocTypes
    need no change here.
    """

    if not action:
        return []

    action = _flat(action)

    args = action.get("args") or {}
    ignore = _ignore_fields()
    total = action_amount(action) if with_total else None
    lines = []

    doctype = args.get("doctype")
    verb = TOOL_VERBS.get(action.get("tool"), action.get("tool")) if with_tool else None
    head = " ".join(str(p) for p in (verb, doctype) if p)
    if head:
        lines.append(head)

    for key in _LEAD_FIELDS:
        if _shown(args.get(key)):
            lines.append(f"{_label(key)}: {_value(args[key], ignore, names, show=show)}")

    # All other fields, generic
    for key, value in args.items():
        if key in _LEAD_FIELDS or key in ("doctype", "items") or _hidden(key, ignore, show) or not _shown(value):
            continue
        if total is not None and key in _AMOUNT_FIELDS:
            continue  # shown below as "Total"
        lines.append(f"{_label(key)}: {_value(value, ignore, names, show=show)}")

    items = args.get("items")
    if isinstance(items, list):
        # header: the full action, if only a part of it is shown (options)
        header_args = (_flat(header) or {}).get("args") or args
        shown = items[:max_items]               # None = all items
        for item in shown:
            if isinstance(item, dict):
                lines.append(_item_text(item, header_args, ignore, names, show))
        if len(items) > len(shown):
            lines.append(f"+{len(items) - len(shown)} more items")

    if not lines and args:
        compact = json.dumps(args, ensure_ascii=False, default=str)
        lines.append(compact if len(compact) <= 120 else compact[:117] + "...")

    if total is not None:
        lines.append(f"Total: {format_eur(total)}")

    return lines


def summarize_action(
    action: dict[str, Any] | None,
    with_tool: bool = True,
    with_total: bool = True,
    names: dict[str, str] | None = None,
) -> str:
    """The same as action_lines(), as one line."""

    if not action:
        return "no action"

    return ", ".join(action_lines(action, with_tool, with_total, names))


# --------------------------------------------------------------------------
# Content of an existing document (approval of a booking, label_tool)
# --------------------------------------------------------------------------

# Fields of an ERPNext document that show whether a step is right
DOC_FIELDS = (
    "supplier", "customer", "party", "payment_type", "purpose", "material_request_type",
    "production_item", "qty", "work_order", "sales_order", "bill_no", "schedule_date",
    "delivery_date", "paid_amount", "references", "grand_total", "status",
)
ROW_FIELDS = (
    "item_code", "item_name", "qty", "uom", "rate", "warehouse", "from_warehouse", "s_warehouse", "t_warehouse",
    "reference_doctype", "reference_name", "allocated_amount",
)


def document_names(data: dict[str, Any]) -> dict[str, str]:
    """{"RM-001": "Wheat Flour Type 550"} from the rows of a document or a proposal."""

    rows = data.get("items") if isinstance(data.get("items"), list) else []
    names = {r["item_code"]: r["item_name"] for r in rows
             if isinstance(r, dict) and r.get("item_code") and r.get("item_name")}
    if data.get("production_item") and data.get("item_name"):
        names[data["production_item"]] = data["item_name"]
    return names


def document_content(doc: dict[str, Any]) -> dict[str, Any]:
    """The fields of an ERPNext document a human needs to judge it."""

    def rows(key):
        return [{k: row[k] for k in ROW_FIELDS if row.get(k)} for row in doc.get(key) or [] if isinstance(row, dict)]

    data = {k: doc[k] for k in (*DOC_FIELDS, "item_name") if doc.get(k) and k != "references"}
    return data | {key: rows(key) for key in ("items", "references") if doc.get(key)}


def document_lines(doctype: str, doc: dict[str, Any], names: dict[str, str] | None = None) -> list[str]:
    """The content of an ERPNext document, as short as the proposals."""

    data = document_content(doc)
    names = {**(names or {}), **document_names(data)}
    data.pop("item_name", None)
    action = {"args": {"doctype": doctype, "data": data}}
    return action_lines(action, with_tool=False, names=names, max_items=None)[1:]


def _bullets(lines: list[str]) -> list[str]:
    return [f"- {line}" for line in lines]


# --------------------------------------------------------------------------
# Names and suggestions from the search steps of the current run
# --------------------------------------------------------------------------

def _records(step_results: dict[str, Any] | None) -> list[dict[str, Any]]:
    records = []
    for record in (step_results or {}).values():
        data = ((record or {}).get("result") or {}).get("data")
        if isinstance(data, list):
            records.extend(r for r in data if isinstance(r, dict))
    return records


def collect_names(step_results: dict[str, Any] | None) -> dict[str, str]:
    """{'RM-001': 'Wheat Flour Type 550', ...} from all records found in this run."""

    names = {}

    def add(r: dict[str, Any]) -> None:
        # Child rows (e.g. items of a Material Request) have a row ID as
        # name, the readable name belongs to the item_code.
        if r.get("item_code") and r.get("item_name"):
            names[str(r["item_code"])] = str(r["item_name"])
        name = r.get("name")
        display = next((r[f] for f in NAME_FIELDS if r.get(f)), None)
        if name and display and "item_code" not in r:
            names[str(name)] = str(display)
        for value in r.values():
            if isinstance(value, list):
                for row in value:
                    if isinstance(row, dict):
                        add(row)

    for r in _records(step_results):
        add(r)
    return names


# Missing field -> (field that marks matching records, label)
SUGGESTION_SOURCES = {
    "item_code": ("item_name", "items"),
    "item": ("item_name", "items"),
    "supplier": ("supplier_name", "suppliers"),
    "warehouse": ("warehouse_name", "warehouses"),
    "set_warehouse": ("warehouse_name", "warehouses"),
    "company": ("company_name", "companies"),
    "customer": ("customer_name", "customers"),
}
MAX_SUGGESTIONS = 8


def _field_of(missing: str) -> str:
    """'item_code for flour (...)' -> 'item_code'."""
    match = re.match(r"\s*([A-Za-z_]+)", str(missing))
    return match.group(1).lower() if match else ""


def collect_suggestions(
    step_results: dict[str, Any] | None,
    missing_info: list[str] | None,
) -> list[dict[str, Any]]:
    """
    Real records from the search steps of this run that fit the missing
    information, e.g.
    [{"field": "item_code", "label": "items",
      "values": [{"id": "RM-001", "text": "RM-001 (Wheat Flour Type 550)"}, ...],
      "more": 0}]
    """

    records = _records(step_results)
    suggestions, seen_fields = [], set()

    for missing in missing_info or []:
        field = _field_of(missing)
        if field not in SUGGESTION_SOURCES or field in seen_fields:
            continue
        seen_fields.add(field)

        marker, label = SUGGESTION_SOURCES[field]

        # How often each record was ordered (erp_buying_options): the item
        # ordered most often is listed first and the count is shown.
        ordered = {}
        for r in records:
            times = r.get("times_ordered")
            if r.get("name") and isinstance(times, int) and not isinstance(times, bool):
                ordered[str(r["name"])] = max(ordered.get(str(r["name"]), 0), times)

        values, ids = [], set()
        for r in records:
            if marker not in r or not r.get("name") or r["name"] in ids:
                continue
            ids.add(r["name"])
            name, display = str(r["name"]), r.get(marker)
            text = f"{name} ({display})" if display and str(display) not in name else name
            value = {"id": name, "text": text}
            if display:
                value["label"] = str(display)
            if name in ordered:
                times = ordered[name]
                value["text"] += (f", ordered {times} time{'s' if times != 1 else ''}"
                                  if times else ", not ordered yet")
            values.append(value)

        if ordered:
            values.sort(key=lambda v: -ordered.get(v["id"], -1))

        if values:
            suggestions.append({
                "field": field,
                "label": label,
                "values": values[:MAX_SUGGESTIONS],
                "more": max(0, len(values) - MAX_SUGGESTIONS),
            })

    return suggestions


_SINGULAR = {"items": "item", "suppliers": "supplier", "warehouses": "warehouse",
             "companies": "company", "customers": "customer"}


def _blank_missing(action: dict[str, Any] | None, fields: set[str]) -> dict[str, Any] | None:
    """
    Remove the missing values from the shown proposal. Some samples may
    already contain a guess (e.g. RM-001); showing it next to "missing"
    is confusing.
    """

    action = _flat(action)
    if not action or not fields:
        return action

    args = dict(action.get("args") or {})
    for field in fields:
        if field in args and field != "items":
            args[field] = "[missing]"

    if isinstance(args.get("items"), list):
        args["items"] = [
            {k: (None if k == "item_code" else "[missing]") if k in fields else v
             for k, v in item.items()} if isinstance(item, dict) else item
            for item in args["items"]
        ]

    return {**action, "args": args}


def numbered_suggestions(suggestions: list[dict[str, Any]] | None) -> list[tuple[str, str]]:
    """[(field, id), ...] in the order they are numbered in the chat (1, 2, 3 ...)."""
    return [(s["field"], v["id"]) for s in suggestions or [] for v in s["values"]]


# --------------------------------------------------------------------------
# Options
# --------------------------------------------------------------------------

def _diff_keys(actions: list[dict[str, Any]]) -> list[str]:
    """Argument names whose values differ between the actions ('tool' if the tool differs)."""

    def dump(value):
        return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)

    keys = []
    if len({str(a.get("tool")) for a in actions}) > 1:
        keys.append("tool")

    names = []
    for a in actions:
        for key in (a.get("args") or {}):
            if key not in names:
                names.append(key)

    for key in names:
        if len({dump((a.get("args") or {}).get(key)) for a in actions}) > 1:
            keys.append(key)

    return keys


def _differing_fields(actions: list[dict[str, Any]]) -> frozenset[str]:
    """Field names (also inside items) whose values differ between the options."""

    def dump(value):
        return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)

    keys = set()

    def compare(rows: list[Any]) -> None:
        dicts = [r if isinstance(r, dict) else {} for r in rows]
        for key in set().union(*(d.keys() for d in dicts)):
            if len({dump(d.get(key)) for d in dicts}) > 1:
                keys.add(key)

    args_list = [(a.get("args") or {}) for a in actions]
    compare(args_list)

    item_lists = [a.get("items") if isinstance(a.get("items"), list) else [] for a in args_list]
    for i in range(max((len(items) for items in item_lists), default=0)):
        compare([items[i] if i < len(items) else {} for items in item_lists])

    return frozenset(keys)


def _compared(actions: list[dict[str, Any]], reference: dict[str, Any] | None) -> list[dict[str, Any]]:
    """
    The options as the Gate compares them: without the fields copied
    unchanged from the ERPNext draft. Then only the decisions of the
    samples count as differences (not e.g. copied exchange rates).
    """
    if not reference:
        return actions
    return [{**a, "args": strip_reference(a.get("args") or {}, reference)} for a in actions]


SNIPPET_BEFORE = 30   # characters shown before the first difference
SNIPPET_LENGTH = 55   # characters shown in total


def _snippets(values: list[Any]) -> list[Any]:
    """
    Long texts that differ only somewhere in the middle (e.g. a long account
    name) are shown around the first different character:
    '...ungen und Leistungen ohne Kontokorrent - MP' instead of cutting off
    the end, where the difference is.
    """

    texts = [v for v in values if isinstance(v, str)]
    if len(texts) < 2 or max(len(t) for t in texts) <= 60:
        return values

    same = 0
    while all(same < len(t) for t in texts) and len({t[same] for t in texts}) == 1:
        same += 1

    start = max(0, same - SNIPPET_BEFORE)
    end = start + SNIPPET_LENGTH

    def cut(value: Any) -> Any:
        if not isinstance(value, str):
            return value
        return ("…" if start else "") + value[start:end] + ("…" if len(value) > end else "")

    return [cut(v) for v in values]


def _shorten_differences(actions: list[dict[str, Any]], diff: list[str]) -> list[dict[str, Any]]:
    shown = [{**a, "args": dict(a.get("args") or {})} for a in actions]
    for key in diff:
        if key in ("tool", "items"):
            continue
        values = [s["args"].get(key) for s in shown]
        for s, value in zip(shown, _snippets(values)):
            if key in s["args"]:
                s["args"][key] = value
    return shown


def _subset(action: dict[str, Any], keys: list[str]) -> dict[str, Any]:
    args = action.get("args") or {}
    return {"tool": action.get("tool"), "args": {k: args[k] for k in keys if k in args}}


# --------------------------------------------------------------------------
# Messages
# --------------------------------------------------------------------------

def _confidence_line(g: dict[str, Any]) -> str:
    v = votes(g)
    risk = RISK_LABELS.get(g.get("risk"), g.get("risk") or "?")
    return f"Confidence {v} (risk: {risk})" if v else f"Risk: {risk}"


def _escalation_reason(g: dict[str, Any]) -> str:
    """Reason for an escalation, from the governance record (after the decision)."""

    rule_hits = g.get("rule_hits") or []

    if g.get("rule_details"):
        return "Approval needed: " + " ".join(g["rule_details"]).rstrip(".")

    if rule_hits:
        return "Rule triggered: " + ", ".join(RULE_LABELS.get(r, r) for r in rule_hits)

    if g.get("decision") == "needs_human":
        return "Some information is missing"

    distribution = g.get("distribution") or []

    if distribution and distribution[0].get("key") == "INVALID":
        return "I could not prepare a valid action"

    level = g.get("autonomy_level")

    if level in ("L2", "L3") and g.get("risk") == "payment":
        return "Payments always need approval"

    if level == "L2" and g.get("draft"):
        return _draft_reason(g["draft"])

    if level == "L2" and g.get("threshold") is not None and g.get("conf_consistency") is not None:
        if len(distribution) > 1 and distribution[0]["count"] == distribution[1]["count"]:
            return "Two variants are tied"
        return (f"I am not confident enough "
                f"({votes(g)}, {g['threshold']:.0%} agreement required)")

    return LEVEL_LABELS.get(level) or "Approval needed"


def _draft_reason(draft: dict[str, Any]) -> str:
    """Why a booking is asked: the draft itself was not certain (Governance/booking.py)."""
    votes_text = f" ({draft['votes']} votes for this version)" if draft.get("votes") else ""
    return f"I was not confident enough when I prepared this draft{votes_text}. Please check it before it is booked"


def _sentence(text: str) -> str:
    return text if text.endswith((".", "!", "?")) else text + "."


def can_change(g: dict[str, Any]) -> bool:
    """
    May the human ask for a change of this proposal ("change: 50 Kg")?
    g: governance record or interrupt payload. Not for a supplier invoice
    that does not match: it is booked as billed or not at all.
    """
    tool = (g.get("proposal") or {}).get("tool")
    return ((g.get("decision") or g.get("type")) == "escalate"
            and tool not in NAMES_A_DOCUMENT
            and INVOICE_MISMATCH not in (g.get("rule_hits") or []))


def _reply_line(payload: dict[str, Any], options: list[dict[str, Any]]) -> str:
    """
    'Reply with "approve", "change: ...", "reject" or "cancel".'
    The chat page builds its buttons from this line (frontend/ai_process_app.js),
    services/review_answer.py reads the answer.
    """
    if INVOICE_MISMATCH in (payload.get("rule_hits") or []):
        return 'Reply with "approve" or "reject".'

    answers = []
    if approvable(payload) is not None:
        answers.append('"approve"')
    if len(options) > 1:
        answers.append("an option number")
    if can_change(payload):
        answers.append('"change: ..."')
    answers.append('"reject"')
    return "Reply with " + ", ".join(answers) + ' or "cancel".'


def approvable(payload: dict[str, Any]) -> dict[str, Any] | None:
    """
    The option an "approve" means: the proposal of the agent. If most samples
    were invalid there is none, but a single executable option is shown as
    the proposal and can be approved. With several the human has to choose.
    """
    options = executable_options(payload)
    if options and (len(options) == 1 or options[0] is (payload.get("options") or [None])[0]):
        return options[0]
    return None


def executable_options(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """
    The options shown to the human, in the order they are numbered in the
    chat (1, 2, 3 ...). Only executable options are shown, so "Option 1" is
    not always payload["options"][0]. The chat answer parser
    (services/review_answer.py) uses the same list to map a number back.
    """
    return [o for o in payload.get("options") or [] if o.get("executable", True)]


def format_escalation(payload: dict[str, Any]) -> str:
    """Question for the human, built from the interrupt payload."""

    names = payload.get("names") or {}
    lines = []

    if payload.get("step_description"):
        lines.append(f"Step: {payload['step_description']}")

    # Missing information: ask a concrete question, with real examples.
    if payload.get("type") == "needs_human":
        missing = payload.get("missing_info") or []
        suggestions = payload.get("suggestions") or []

        # With suggestions the list below says it all; the free text of the
        # Action Preparer would only repeat it.
        suggested = {s["field"]: s["label"] for s in suggestions}
        missing_lines = []
        for m in missing:
            field = _field_of(m)
            if field in suggested:
                label = suggested[field]
                missing_lines.append(f"Which {_SINGULAR.get(label, label)} is meant? Several {label} match.")
            else:
                text = str(m)
                missing_lines.append(text if len(text) <= 120 else text[:117] + "...")

        lines.append("I am missing some information:")
        lines.extend(_bullets(missing_lines or ["unknown"]))

        number = 0
        for s in suggestions:
            lines.append(f"Matching {s['label']}:")
            for v in s["values"]:
                number += 1
                lines.append(f"{number}. {v['text']}")
            if s.get("more"):
                lines.append(f"(and {s['more']} more)")

        proposal = _blank_missing(payload.get("proposal"), {_field_of(m) for m in missing})
        lines.append("Current proposal:")
        lines.extend(_bullets(action_lines(proposal, names=names)))

        if suggestions:
            first = suggestions[0]["values"][0]["id"]
            lines.append(f'Reply with a number from the list (e.g. "1"), '
                         f'the value itself (e.g. "{first}") or "cancel".')
        else:
            field = (_field_of(missing[0]) if missing else "") or "field"
            lines.append(f'Reply with the missing value (e.g. "{field}: <value>") or "cancel".')
        return "\n".join(lines)

    options = [
        {**o, "action": _flat(o.get("action"))}
        for o in executable_options(payload)
    ]
    risk = RISK_LABELS.get(payload.get("risk"), payload.get("risk") or "?")
    top_votes = (payload.get("options") or [{}])[0].get("votes")

    # Why a human has to decide.
    if payload.get("rule_details"):
        reason = "Approval needed: " + " ".join(payload["rule_details"])
    elif payload.get("rule_hits"):
        reason = "Rule triggered: " + ", ".join(RULE_LABELS.get(r, r) for r in payload["rule_hits"])
    elif payload.get("autonomy_level") == "L1":
        reason = "At level L1 every change needs your approval"
    elif not options:
        reason = "I could not prepare a valid action"
    elif len(options) > 1 and options[0].get("votes") == options[1].get("votes"):
        reason = f"Two variants are tied ({options[0]['votes']} to {options[1]['votes']} votes)"
    elif payload.get("risk") == "payment":
        reason = "Payments always need approval"
    elif payload.get("draft"):
        reason = _draft_reason(payload["draft"])
    else:
        reason = f"I am not confident enough ({top_votes} votes for the best variant)"

    lines.append(f"I need your decision. {_sentence(reason)} Risk: {risk}.")

    if len(options) == 1:
        o = options[0]
        lines.append(f"Proposal ({o['votes']} votes):" if o.get("votes") else "Proposal:")
        lines.extend(_bullets(action_lines(o["action"], names=names)))
        # Booking: the number of the document alone says nothing
        if payload.get("document"):
            document = {k: v for k, v in payload["document"].items() if k != "status"}
            lines.extend(_bullets(document_lines(o["action"]["args"].get("doctype"), document, names)))

    elif len(options) > 1:
        actions = [o["action"] for o in options]
        compare = _compared(actions, payload.get("reference"))
        diff = _diff_keys(compare)
        show = _differing_fields(compare)
        shown_actions = _shorten_differences(actions, diff)
        totals = [action_amount(a) for a in actions]
        same_total = len(set(totals)) == 1 and totals[0] is not None

        if diff:
            common = [k for k in (actions[0].get("args") or {}) if k not in diff]
            common_lines = action_lines(_subset(actions[0], common), with_tool="tool" not in diff,
                                        with_total=False, names=names)
            if same_total:
                common_lines.append(f"Total: {format_eur(totals[0])}")
            if common_lines:
                lines.append("Same in all options:")
                lines.extend(_bullets(common_lines))

        for number, (option, shown, total) in enumerate(zip(options, shown_actions, totals), start=1):
            lines.append(f"Option {number} ({option['votes']} votes):")
            if diff:
                option_lines = action_lines(_subset(shown, diff), with_tool="tool" in diff,
                                            with_total=False, names=names, header=option["action"],
                                            show=show)
                # A field that only the other options set: say so explicitly
                option_args = option["action"].get("args") or {}
                option_lines += [
                    f"{_label(k)}: not set" for k in diff
                    if k not in ("tool", "items") and not _shown(option_args.get(k))
                ]
                if not same_total and total is not None:
                    option_lines.append(f"Total: {format_eur(total)}")
            else:
                option_lines = action_lines(option["action"], names=names, show=show)
            lines.extend(_bullets(option_lines or ["(no difference)"]))

    if payload.get("error") == NOT_CHANGEABLE:
        lines.append(f"Note: {NOT_CHANGEABLE} Nothing was executed.")
    elif payload.get("error"):
        lines.append("Note: I did not understand that, nothing was executed."
                     + (' To change the proposal, write "change:" and what should be different, '
                        'e.g. "change: 50 Kg".' if can_change(payload) else ""))

    lines.append(_reply_line(payload, options))
    return "\n".join(lines)


def format_for_chat(
    g: dict[str, Any],
    result: dict[str, Any] | None = None
) -> str:
    """
    Message after a governance decision.

    g:      state["governance"]
    result: optional executor result, e.g. {"name": "PUR-ORD-0012"}
    """

    decision = g.get("decision")
    human = g.get("human_action")
    # After a review the executed action can differ from the proposal (select/edit).
    executed = g.get("final_action") or g.get("chosen_action") or g.get("proposal")
    action = summarize_action(executed)
    doc = f" ({result['name']})" if result and result.get("name") else ""

    if human == "reject":
        comment = g.get("human_comment")
        return "Cancelled, the action was not executed." + (f" Reason: {comment}" if comment else "")

    if human == "cancel":
        return "Stopped, the action was not executed."

    if human == "revise":
        return "Thanks, I will prepare the step again with your change."

    if human == "provide_info":
        return "Thanks, I will prepare the step again with your information."

    if human in ("approve", "select", "edit"):
        how = {"approve": "after your approval",
               "select": "with the variant you chose",
               "edit": "with your correction"}[human]
        return f"Done {how}: {action}{doc}."

    if decision == "auto":
        return f"Done: {action}{doc}. {_confidence_line(g)}, decided autonomously."

    if decision in ("escalate", "needs_human"):
        return f"{_escalation_reason(g)}. {_confidence_line(g)}. Proposal: {action}."

    return f"Status: {decision or 'unknown'}."
