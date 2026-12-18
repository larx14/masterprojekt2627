"""
Buying tools: deterministic helpers for purchasing decisions (no LLM).

    erp_buying_options  Which purchase items fit a word ("flour"), the item
                        ordered most often first, and which suppliers offer
                        each item at which price, the cheapest first.
    erp_next_number     The next supplier invoice number (bill_no) or payment
                        reference (reference_no) of a supplier: the newest
                        number of this supplier + 1, in the same format.

Both are read-only. They return the same envelope as the read tools, so the
Condition Evaluator can use found / count / name:

    {"found": bool, "count": int, "name": str | None, "data": list}

Where the prices come from (per item and supplier, the first one wins):
1. a buying price list of the supplier: Item Price with supplier = this
   supplier, or on the price list that is the supplier's default price list
2. the rate of the last submitted Purchase Order of this supplier
The rate of a buying price list without supplier (e.g. "Purchase Prices")
is returned as list_rate of the item (fallback if a supplier has no price).
"""

import difflib
import re
from collections import defaultdict
from decimal import ROUND_CEILING, Decimal
from typing import Any

from Agent.tools import erpnext_client as client
from Agent.tools.erpnext_client import ERPNextError

RESULT_FIELDS = {"found": "bool", "count": "int", "name": "str", "data": "list"}
MAX_ITEMS = 10

# Supported numbers: (doctype, field) -> filters that select the supplier
NUMBER_SOURCES = {
    ("Purchase Invoice", "bill_no"): lambda s: [["supplier", "=", s]],
    ("Payment Entry", "reference_no"): lambda s: [["party_type", "=", "Supplier"], ["party", "=", s]],
}
NUMBER_KIND = {"bill_no": "INV", "reference_no": "PAY"}
LEGAL_FORMS = {"gmbh", "eg", "ag", "kg", "ohg", "gbr", "ug", "ltd", "inc", "co", "e.k.", "mbh"}


def get_buying_tool_specs() -> list[dict]:
    """Tool catalog entries for Planner and Action Preparer."""

    return [
        {
            "name": "erp_buying_options",
            "description": (
                "Buying options for an item. item: an English keyword of the item "
                "name (e.g. 'flour', 'apples') or an exact item code (e.g. 'RM-001'). "
                "supplier: the supplier the employee names, or \"\" for all suppliers. "
                "Returns the matching purchase items, the item ordered most often first "
                "(most_likely true, times_ordered), and per item the suppliers with "
                "their price per stock unit (offers, cheapest first; cheapest_supplier, "
                "cheapest_rate) from the supplier price lists or the last purchase order. "
                "list_rate is the general buying price. Use it to choose item, supplier "
                "and price when the employee does not name them. Per item also packaging "
                "(unit and size: how many stock units one package holds, e.g. 1 Bag = 25 Kg; "
                "order quantities in stock units as whole multiples of size) and "
                "shelf_life_days; per offer minimum_order_value (minimum net value in EUR of "
                "one Purchase Order with this supplier, if it has one) and minimum_order_qty "
                "(the quantity in stock units that reaches it at this rate: a smaller order "
                "does not reach the supplier's minimum)."
            ),
            "risk": "read",
            "parameters": {"item": "str", "supplier": "str"},
            "result_fields": RESULT_FIELDS,
        },
        {
            "name": "erp_next_number",
            "description": (
                "The next number of a supplier for a field the employee did not give: "
                "doctype 'Purchase Invoice' with field 'bill_no' (supplier invoice "
                "number) or doctype 'Payment Entry' with field 'reference_no' (payment "
                "reference). supplier: the exact supplier name. Returns name = the next "
                "number (newest number of this supplier + 1, same format, e.g. "
                "KF-INV-4201 -> KF-INV-4202) and last = the number it is based on."
            ),
            "risk": "read",
            "parameters": {"doctype": "str", "field": "str", "supplier": "str"},
            "result_fields": RESULT_FIELDS,
        },
    ]


def _envelope(data: list[dict]) -> dict:
    name = data[0].get("name") if data else None
    return {"found": bool(data), "count": len(data), "name": name, "data": data}


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


# ---------------------------------------------------------------- items

def _find_items(item: str) -> list[dict]:
    """Purchase items for an item code or a keyword of the item name."""

    fields = ["name", "item_name", "stock_uom"]
    text = (item or "").strip()
    if not text:
        return []

    # Exact item code (e.g. "RM-001")
    exact = client.get_list("Item", [["name", "=", text]], fields, 1)
    if exact:
        return exact

    base = [["is_purchase_item", "=", 1], ["disabled", "=", 0]]
    keywords = [text]
    if len(text) > 3 and text.lower().endswith("s"):
        keywords.append(text[:-1])          # "apples" -> "apple"

    for keyword in keywords:
        rows = client.get_list("Item", base + [["item_name", "like", f"%{keyword}%"]], fields, 50)
        if rows:
            return rows
    return []


def _order_history(codes: list[str]) -> list[dict]:
    """Item lines of submitted Purchase Orders for these items."""

    return client.get_list(
        "Purchase Order",
        [["docstatus", "=", 1], ["Purchase Order Item", "item_code", "in", codes]],
        ["name", "supplier", "transaction_date",
         "`tabPurchase Order Item`.item_code", "`tabPurchase Order Item`.qty",
         "`tabPurchase Order Item`.rate"],
        0,
    )


def _price_list_rows(codes: list[str]) -> tuple[list[dict], dict[str, str], set[str]]:
    """Item Prices of buying price lists, {price_list: supplier}, enabled buying lists."""

    lists = client.get_list("Price List", [["buying", "=", 1], ["enabled", "=", 1]], ["name"], 0)
    enabled = {row.get("name") for row in lists}

    suppliers = client.get_list("Supplier", [["default_price_list", "is", "set"]],
                                ["name", "default_price_list"], 0)
    owner = {row["default_price_list"]: row["name"] for row in suppliers if row.get("default_price_list")}

    prices = client.get_list(
        "Item Price",
        [["item_code", "in", codes], ["buying", "=", 1]],
        ["item_code", "price_list", "price_list_rate", "supplier", "uom"],
        0,
    )
    return prices, owner, enabled


def _default_suppliers(codes: list[str]) -> dict[str, str]:
    rows = client.get_list("Item", [["name", "in", codes]],
                           ["name", "`tabItem Default`.default_supplier"], 0)
    return {row["name"]: row["default_supplier"] for row in rows if row.get("default_supplier")}


def _item_units(codes: list[str]) -> dict[str, dict]:
    """
    Packaging and shelf life per item: {code: {"packaging": {...} | None,
    "shelf_life_days": int | None}}. The packaging size is the conversion
    factor of the purchase unit (uoms row of the item), in stock units.
    Missing master data only leaves the fields empty.
    """

    try:
        rows = client.get_list(
            "Item", [["name", "in", codes]],
            ["name", "stock_uom", "purchase_uom", "shelf_life_in_days",
             "`tabUOM Conversion Detail`.uom", "`tabUOM Conversion Detail`.conversion_factor"],
            0,
        )
    except ERPNextError:
        return {}

    result: dict[str, dict] = {}
    for row in rows or []:
        code = row.get("name")
        stock_uom, purchase_uom = row.get("stock_uom"), row.get("purchase_uom")
        shelf_life = row.get("shelf_life_in_days")
        entry = result.setdefault(code, {
            "packaging": None,
            "shelf_life_days": int(shelf_life) if _number(shelf_life) and shelf_life > 0 else None,
        })
        if not purchase_uom or not stock_uom:
            continue
        size = None
        if purchase_uom == stock_uom:
            size = 1.0
        elif row.get("uom") == purchase_uom and _number(row.get("conversion_factor")) and row["conversion_factor"] > 0:
            size = float(row["conversion_factor"])
        if size is not None:
            entry["packaging"] = {
                "unit": purchase_uom,
                "size": size,
                "text": f"1 {purchase_uom} = {size:g} {stock_uom}",
            }
    return result


def minimum_order_qty(minimum: Any, rate: Any) -> float | None:
    """
    Quantity (stock units) that reaches a minimum order value at this rate,
    e.g. 50 EUR at 0.60 EUR/Kg -> 83.334 Kg. The models compare it with the
    ordered quantity more reliably than a value they would have to compute.
    None: no rate (no comparison possible).
    """

    if not _number(minimum) or not _number(rate) or rate <= 0 or minimum <= 0:
        return None
    qty = Decimal(str(minimum)) / Decimal(str(rate))
    return float(qty.quantize(Decimal("0.001"), rounding=ROUND_CEILING))


def _minimum_order_values(suppliers: set[str]) -> dict[str, float]:
    """Minimum order value (EUR) per supplier (Custom Field minimum_order_value)."""

    if not suppliers:
        return {}
    try:
        rows = client.get_list("Supplier", [["name", "in", sorted(suppliers)]],
                               ["name", "minimum_order_value"], 0)
    except ERPNextError:
        return {}       # field not on this ERPNext instance: no minimum known
    return {
        row["name"]: float(row["minimum_order_value"])
        for row in rows or []
        if row.get("name") and _number(row.get("minimum_order_value")) and row["minimum_order_value"] > 0
    }


def _plain(name: str) -> str:
    """'Rhineland Mill GmbH' -> 'rhineland mill' (for comparing names)."""
    return " ".join(w for w in re.split(r"\s+", (name or "").lower()) if w and w not in LEGAL_FORMS)


def named_supplier(supplier: str) -> dict[str, Any]:
    """
    Does the supplier the employee named exist?
    {"found": True, "matches": [...]} or {"found": False, "similar": [...]}.
    A part of the name is enough ("Rhineland" -> "Rhineland Mill GmbH").
    """

    wanted = _plain(supplier)
    rows = client.get_list("Supplier", [["disabled", "=", 0]], ["name", "supplier_name"], 0)
    names = [str(r["name"]) for r in rows if r.get("name")]

    matches = [n for n in names if wanted and wanted in _plain(n)]
    if matches:
        return {"found": True, "matches": matches}

    # Similar names (typos like "Rhinland"), the closest first
    plain = {_plain(n): n for n in names}
    close = difflib.get_close_matches(wanted, list(plain), n=3, cutoff=0.6)
    return {"found": False, "similar": [plain[c] for c in close]}


def buying_options(item: str, supplier: str = "") -> list[dict]:
    """Rows for erp_buying_options (see module doc)."""

    items = _find_items(item)[:MAX_ITEMS * 3]
    if not items:
        return []

    # The supplier the employee named must exist; otherwise the rows say so
    # (supplier_found false) and the run stops with a question before any
    # document is written (Agent/write_checks.py).
    named = named_supplier(supplier) if (supplier or "").strip() else None

    codes = [row["name"] for row in items]
    history = _order_history(codes)
    prices, owner, enabled = _price_list_rows(codes)
    defaults = _default_suppliers(codes)

    # How often and how much was ordered; last rate per (item, supplier)
    orders, qty = defaultdict(set), defaultdict(float)
    last = {}
    for row in sorted(history, key=lambda r: (str(r.get("transaction_date")), str(r.get("name")))):
        code = row.get("item_code")
        orders[code].add(row.get("name"))
        if _number(row.get("qty")):
            qty[code] += float(row["qty"])
        if _number(row.get("rate")) and row.get("supplier"):
            last[(code, row["supplier"])] = (float(row["rate"]), str(row.get("transaction_date")))

    # Price list rates per (item, supplier) and general list rates per item
    listed, general = {}, {}
    uoms = {row["name"]: row.get("stock_uom") for row in items}
    for row in prices:
        code, rate, plist = row.get("item_code"), row.get("price_list_rate"), row.get("price_list")
        if plist not in enabled or not _number(rate) or rate <= 0:
            continue
        if row.get("uom") and uoms.get(code) and row["uom"] != uoms[code]:
            continue        # price per another unit (e.g. per sack): not comparable
        owner_supplier = row.get("supplier") or owner.get(plist)
        if owner_supplier:
            listed[(code, owner_supplier)] = (float(rate), plist)
        else:
            general.setdefault(code, float(rate))

    units = _item_units(codes)

    result = []
    for row in items:
        code = row["name"]
        default = defaults.get(code)

        offers = {}
        for (c, s), (rate, date) in last.items():
            if c == code:
                offers[s] = {"supplier": s, "rate": rate, "source": f"last purchase order ({date})"}
        for (c, s), (rate, plist) in listed.items():
            if c == code:
                offers[s] = {"supplier": s, "rate": rate, "source": f"price list {plist}"}

        offers = sorted(offers.values(),
                        key=lambda o: (o["rate"], o["supplier"] != default, o["supplier"]))
        if named is not None:
            offers = [o for o in offers if named["found"] and o["supplier"] in named["matches"]]

        entry = {
            "name": code,
            "item_code": code,
            "item_name": row.get("item_name"),
            "stock_uom": row.get("stock_uom"),
            "times_ordered": len(orders[code]),
            "ordered_qty": round(qty[code], 3),
            "default_supplier": default,
            "list_rate": general.get(code),
            "offers": offers,
            "cheapest_supplier": offers[0]["supplier"] if offers else None,
            "cheapest_rate": offers[0]["rate"] if offers else None,
            "packaging": (units.get(code) or {}).get("packaging"),
            "shelf_life_days": (units.get(code) or {}).get("shelf_life_days"),
        }
        if named is not None:
            entry["named_supplier"] = supplier.strip()
            entry["supplier_found"] = named["found"]
            if not named["found"]:
                entry["similar_suppliers"] = [
                    {"name": s, "supplier_name": s} for s in named["similar"]
                ]
        result.append(entry)

    result.sort(key=lambda r: (-r["times_ordered"], -r["ordered_qty"], r["item_code"]))
    result = result[:MAX_ITEMS]

    minimums = _minimum_order_values({o["supplier"] for entry in result for o in entry["offers"]})
    for index, entry in enumerate(result):
        entry["most_likely"] = index == 0
        for offer in entry["offers"]:
            if offer["supplier"] in minimums:
                offer["minimum_order_value"] = minimums[offer["supplier"]]
                qty_needed = minimum_order_qty(minimums[offer["supplier"]], offer.get("rate"))
                if qty_needed is not None:
                    offer["minimum_order_qty"] = qty_needed
    return result


def supplier_prices(supplier: str, item_codes: list[str]) -> dict[str, float]:
    """
    The usual price per stock unit of these items at this supplier: its price
    list, else the rate of its last submitted Purchase Order. Items without a
    price are left out. Used by the price rule (Governance/rule_context.py).
    """

    codes = sorted({c for c in item_codes if c})
    if not supplier or not codes:
        return {}

    stock = {row["name"]: row.get("stock_uom")
             for row in client.get_list("Item", [["name", "in", codes]], ["name", "stock_uom"], 0)}
    prices, owner, enabled = _price_list_rows(codes)

    result = {}
    history = [row for row in _order_history(codes) if row.get("supplier") == supplier]
    for row in sorted(history, key=lambda r: (str(r.get("transaction_date")), str(r.get("name")))):
        if _number(row.get("rate")) and row["rate"] > 0:
            result[row.get("item_code")] = float(row["rate"])

    for row in prices:
        code, rate, plist = row.get("item_code"), row.get("price_list_rate"), row.get("price_list")
        if plist not in enabled or not _number(rate) or rate <= 0:
            continue
        if row.get("uom") and stock.get(code) and row["uom"] != stock[code]:
            continue
        if (row.get("supplier") or owner.get(plist)) == supplier:
            result[code] = float(rate)

    return {code: rate for code, rate in result.items() if code in codes}


# ---------------------------------------------------------------- numbers

def _initials(supplier: str) -> str:
    words = [w for w in re.split(r"[\s\-]+", supplier or "") if w and w.lower() not in LEGAL_FORMS]
    return "".join(w[0] for w in words).upper() or "SUP"


def next_number(doctype: str, field: str, supplier: str) -> dict | None:
    """The next number of this supplier for doctype.field (see module doc)."""

    source = NUMBER_SOURCES.get((doctype, field))
    if source is None:
        raise ValueError(f"erp_next_number supports {sorted(NUMBER_SOURCES)} only, "
                         f"not ({doctype!r}, {field!r}).")
    if not (supplier or "").strip():
        raise ValueError("supplier is required.")

    rows = client.get_list(
        doctype,
        source(supplier) + [[field, "is", "set"], ["docstatus", "!=", 2]],
        ["name", field, "creation"],
        0,
    )
    values = [str(r.get(field)).strip() for r in rows if str(r.get(field) or "").strip()]
    existing = set(values)

    # Newest number of this supplier that ends with digits
    newest = None
    for row in sorted(rows, key=lambda r: (str(r.get("creation") or ""), str(r.get("name"))), reverse=True):
        value = str(row.get(field) or "").strip()
        if re.search(r"\d+$", value):
            newest = row
            break

    if newest is None:
        prefix, number, width = f"{_initials(supplier)}-{NUMBER_KIND[field]}-", 1, 4
        last, based_on = None, None
    else:
        last, based_on = str(newest[field]).strip(), newest.get("name")
        prefix, digits = re.match(r"^(.*?)(\d+)$", last).groups()
        width = len(digits)
        same = [int(m.group(1)) for v in values
                if (m := re.match(rf"^{re.escape(prefix)}(\d+)$", v))]
        number = max(same + [int(digits)]) + 1

    value = f"{prefix}{str(number).zfill(width)}"
    while value in existing:
        number += 1
        value = f"{prefix}{str(number).zfill(width)}"

    return {"name": value, "next": value, "last": last, "based_on": based_on,
            "doctype": doctype, "field": field, "supplier": supplier}


# ---------------------------------------------------------------- entry point

def run_buying_tool(tool: str, args: dict) -> dict:
    """
    Run a buying tool. Result in the format of step_results:
        {"status": "completed", "result": {...}}
        {"status": "failed", "result": None, "errors": [...]}
    "Nothing found" is no error: completed with found=False.
    """

    try:
        if tool == "erp_buying_options":
            rows = buying_options(args["item"], args.get("supplier") or "")
            return {"status": "completed", "result": _envelope(rows)}

        if tool == "erp_next_number":
            row = next_number(args["doctype"], args["field"], args["supplier"])
            return {"status": "completed", "result": _envelope([row] if row else [])}

        return {"status": "failed", "result": None, "errors": [f"Unknown tool '{tool}'."]}

    except (ERPNextError, KeyError, ValueError) as exc:
        return {"status": "failed", "result": None, "errors": [repr(exc)]}
