"""
Units of the item rows, for comparing the proposals of the samples.

"25 Kg" and "1 Bag" (1 Bag = 25 Kg) are the same decision, "25 Kg" and
"25 Bag" are not. The unit itself is not part of the fingerprint
(config.yaml ignore_fields), because a sample may leave out the default
unit. So the gate gives every sample the conversion factor of each row
(unit_factors) and the fingerprint compares in stock units.

The proposal itself is not converted: ERPNext gets what the sample wrote.
Only a conversion_factor the sample set itself and that is wrong is
corrected, because ERPNext would book the wrong stock quantity with it.
"""

from typing import Any, Callable


# Without a unit ERPNext takes the sales unit here. Buying rows without a
# unit are in the stock unit (Agent/tools/erp_create.py complete_stock_units).
SELLING_DOCTYPES = ("Quotation", "Sales Order")


def positive(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _same(a: Any, b: Any) -> bool:
    return str(a).strip().lower() == str(b).strip().lower()


def unit_factor(row: dict[str, Any], doctype: str | None, item: dict[str, Any]) -> float | None:
    """Stock units per unit of this row, None if the item does not know the unit."""

    unit = row.get("uom") or (item.get("sales_uom") if doctype in SELLING_DOCTYPES else None)
    if not unit:
        own = row.get("conversion_factor")
        return float(own) if positive(own) else 1.0
    if item.get("stock_uom") and _same(unit, item["stock_uom"]):
        return 1.0
    return next((float(u["conversion_factor"]) for u in item.get("uoms") or []
                 if _same(u.get("uom"), unit) and positive(u.get("conversion_factor"))), None)


def with_unit_factors(
    candidates: list[dict[str, Any]],
    get_doc: Callable[[str, str], dict[str, Any] | None],
) -> list[dict[str, Any]]:
    """
    The samples with "unit_factors" (one per item row). Every item is read
    once. If ERPNext cannot be reached the factors stay unknown: samples with
    different units then count as different decisions.
    """

    items: dict[str, dict[str, Any]] = {}

    def item_of(code: Any) -> dict[str, Any]:
        if not code:
            return {}
        if code not in items:
            try:
                items[code] = get_doc("Item", code) or {}
            except Exception:
                items[code] = {}
        return items[code]

    def with_factors(candidate: dict[str, Any]) -> dict[str, Any]:
        args = candidate.get("args")
        data = args.get("data") if isinstance(args, dict) else None
        rows = data.get("items") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            return candidate

        factors = [unit_factor(row, args.get("doctype"), item_of(row.get("item_code"))) for row in rows]
        rows = [
            {**row, "conversion_factor": factor}
            if factor and row.get("uom") and row.get("conversion_factor") not in (None, "", factor) else row
            for row, factor in zip(rows, factors)
        ]
        return {**candidate, "args": {**args, "data": {**data, "items": rows}}, "unit_factors": factors}

    return [with_factors(c) for c in candidates]
