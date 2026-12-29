"""
Normalise prepared actions into comparable fingerprints.

Two candidates with the same fingerprint describe the same
business decision and end up in the same cluster.
"""

import json
import re
from typing import Any, Iterable


from Governance.units import positive


MISSING = "MISSING"
INVALID = "INVALID"

# "2026-12-30 08:00:00", "2026-12-30T00:00": the time is not a decision
# (planned_start_date of a Work Order), only the day is compared.
DAY_WITH_TIME = re.compile(r"(\d{4}-\d{2}-\d{2})[ t]\d{2}:\d{2}")


def canon(value: Any, ignore_fields: Iterable[str] = ()) -> Any:
    """
    Normalise a value recursively:
    - dicts: sorted keys, ignored and empty fields removed
    - lists: elements normalised and sorted (order-independent)
    - numbers: float rounded to two decimals (50 == 50.0)
    - strings: stripped and lower-cased, dates without the time
    """

    ignore = set(ignore_fields)

    if isinstance(value, dict):
        return {
            key: canon(val, ignore)
            for key, val in sorted(value.items())
            if key not in ignore and val is not None and val != "" and val != []
        }

    if isinstance(value, (list, tuple)):
        items = [canon(item, ignore) for item in value]
        return sorted(
            items,
            key=lambda item: json.dumps(item, sort_keys=True)
        )

    if isinstance(value, bool):
        return value

    if isinstance(value, (int, float)):
        return round(float(value), 2)

    if isinstance(value, str):
        text = value.strip().lower()
        day = DAY_WITH_TIME.match(text)
        return day.group(1) if day else text

    return value


def find_reference(
    step_results: dict[str, Any] | None,
    doctype: str | None,
    depends_on: Iterable[str] | None = None,
) -> dict[str, Any] | None:
    """
    The draft ERPNext prepared for this DocType in an earlier step (erp_map),
    e.g. the Purchase Invoice prepared from the Purchase Receipt.
    Several drafts of the DocType (two Work Orders, two Stock Entries): the one
    the step depends on (depends_on of the plan step), else the latest.
    """

    latest, own = None, None
    for step_id, record in (step_results or {}).items():
        result = (record or {}).get("result") or {}
        if result.get("mapped") and result.get("target_doctype") == doctype:
            latest = result.get("data")
            if step_id in (depends_on or ()):
                own = latest
    reference = own if isinstance(own, dict) else latest
    return reference if isinstance(reference, dict) else None


def current_dependencies(state: dict[str, Any]) -> list[str]:
    """depends_on of the current plan step."""
    plan, index = state.get("plan") or [], state.get("current_step", 0)
    step = plan[index] if isinstance(index, int) and 0 <= index < len(plan) else {}
    return list(step.get("depends_on") or [])


def strip_reference(data: Any, reference: Any) -> Any:
    """
    Drop fields whose value equals the reference document.

    The reference is the draft ERPNext prepared from the source document
    (erp_map, e.g. Purchase Receipt -> Purchase Invoice). Whether a sample
    copies such a field (warehouse, credit_to, update_stock ...) or leaves
    it out does not change the decision. What remains are the values the
    LLM decided itself: changed or added values (rate, bill_no, ...).
    List rows (items, references) are compared by position.
    """

    if not isinstance(data, dict) or not isinstance(reference, dict):
        return data

    result = {}
    for key, value in data.items():
        ref = reference.get(key)
        if isinstance(value, list) and isinstance(ref, list):
            result[key] = [
                strip_reference(row, ref[i]) if i < len(ref) else row
                for i, row in enumerate(value)
            ]
        elif key in reference and canon(value) == canon(ref):
            continue
        else:
            result[key] = value
    return result


# Dates ERPNext copies between the document and its rows
ROW_DATES = ("delivery_date", "schedule_date")


def _dates_once(data: Any) -> Any:
    """
    Name a date only once: ERPNext copies the date of the document to its rows
    (and the date of the rows to the document), so it is the same decision
    whether a sample sets it at the top, in the rows or in both.
    """

    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return data
    rows = [dict(row) if isinstance(row, dict) else row for row in data["items"]]
    result = {**data, "items": rows}
    for key in ROW_DATES:
        days = {canon(row.get(key)) for row in rows if isinstance(row, dict)}
        if not result.get(key) and len(days) == 1 and None not in days:
            result[key] = days.pop()
        for row in rows:
            if isinstance(row, dict) and row.get(key) and canon(row[key]) == canon(result.get(key)):
                row.pop(key)
    return result


# Prices per unit of an item row
UNIT_PRICES = ("rate", "price_list_rate")


def in_stock_units(data: Any, factors: list[float | None] | None = None) -> Any:
    """
    The item rows in stock units: quantity x factor, price / factor, so
    25 Kg = 1 Bag, but 25 Kg != 25 Bag (Governance/units.py).

    factors: one per row (from the gate), else the conversion_factor of the
    row. Without a known factor the unit itself stays part of the decision.
    """

    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return data

    rows = []
    for i, row in enumerate(data["items"]):
        if isinstance(row, dict):
            row = dict(row)
            factor = factors[i] if factors and i < len(factors) else row.get("conversion_factor")
            if positive(factor):
                if positive(row.get("qty")):
                    row["qty"] = row["qty"] * factor
                for key in UNIT_PRICES:
                    if positive(row.get(key)):
                        row[key] = row[key] / factor
            elif row.get("uom"):
                row["unknown_unit"] = row["uom"]
        rows.append(row)
    return {**data, "items": rows}


def fingerprint(
    candidate: dict[str, Any],
    ignore_fields: Iterable[str] = (),
    reference: dict[str, Any] | None = None,
) -> str:
    """
    Return a deterministic string key for a candidate.

    Candidates reporting missing information or failing
    validation get special keys and form their own clusters.
    """

    if candidate.get("missing_info"):
        return MISSING

    if not candidate.get("valid", True):
        return INVALID

    args = candidate.get("args", {})
    if isinstance(args, dict) and isinstance(args.get("data"), dict):
        data = in_stock_units(args["data"], candidate.get("unit_factors"))
        data = strip_reference(data, in_stock_units(reference)) if reference else _dates_once(data)
        args = {**args, "data": data}

    key = {
        "tool": candidate.get("tool"),
        "args": canon(args, ignore_fields),
    }

    return json.dumps(key, sort_keys=True, ensure_ascii=False)
