"""
Hard rules that force an escalation regardless of confidence.

They cover the weakness of consistency-based confidence:
an LLM that is consistently wrong still looks confident.

Each rule receives the action, its risk, the business facts
and the rule configuration, and returns a rule id when it fires.

The data the rules need (known suppliers, last purchase rates, the
document of a submit) is loaded by Governance/rule_context.py.
Data that does not exist (e.g. no purchase history yet) -> the rule
does not fire (no guessing). Data that could not be loaded (ERPNext
error) -> rule_data_unavailable, added by the gate (rules.fail_closed).
"""

from typing import Any, Callable


Rule = Callable[[dict, str, dict, dict], str | None]


def format_eur(value: float) -> str:
    """1200.5 -> '€1,200.50' (English number format)."""
    return f"€{value:,.2f}"


def action_amount(action: dict[str, Any] | None) -> float | None:
    """Total amount of an action, or None if it cannot be determined."""
    args = (action or {}).get("args") or {}
    if isinstance(args.get("data"), dict):
        args = args["data"]
    return _amount(args)


def _amount(args: dict[str, Any]) -> float | None:
    """Total amount from explicit fields or item lines."""

    for field in ("grand_total", "total", "amount", "paid_amount"):
        value = args.get(field)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)

    items = args.get("items")
    if isinstance(items, list) and items:
        total = 0.0
        for item in items:
            if not isinstance(item, dict):
                return None
            qty, rate = item.get("qty"), item.get("rate")
            if not isinstance(qty, (int, float)) or not isinstance(rate, (int, float)):
                return None
            total += qty * rate
        return total

    return None


def action_supplier(args: dict[str, Any] | None) -> str | None:
    """Supplier of an action: supplier field, or party of a Payment Entry to a supplier."""
    args = args or {}
    if args.get("supplier"):
        return args["supplier"]
    if args.get("party_type") == "Supplier" and args.get("party"):
        return args["party"]
    return None


def rule_new_supplier(action, risk, facts, cfg):
    if not cfg.get("escalate_new_supplier"):
        return None

    supplier = action_supplier(action.get("args", {}))
    known = facts.get("known_suppliers")

    if supplier is None or not isinstance(known, list):
        return None

    if supplier not in known:
        return "new_supplier"

    return None


def rule_amount_limit(action, risk, facts, cfg):
    limit = cfg.get("max_amount")
    amount = _amount(action.get("args", {}))

    if limit is None or amount is None:
        return None

    if amount > limit:
        return "amount_over_limit"

    return None


def _price_deviations(action, facts, cfg) -> list[tuple[str, float, float, float]]:
    """(item_code, rate, last_price, deviation) for every item above the limit."""

    max_dev = cfg.get("max_price_deviation")
    last_prices = facts.get("last_prices")
    items = action.get("args", {}).get("items")

    if max_dev is None or not isinstance(last_prices, dict) or not isinstance(items, list):
        return []

    found = []

    for item in items:
        if not isinstance(item, dict):
            continue

        last = last_prices.get(item.get("item_code"))
        rate = item.get("rate")

        if not isinstance(last, (int, float)) or not isinstance(rate, (int, float)) or last == 0:
            continue

        # last_purchase_rate is per stock unit, rate per purchase unit
        # (e.g. per sack of 25 kg): compare per stock unit.
        factor = item.get("conversion_factor")
        if isinstance(factor, (int, float)) and not isinstance(factor, bool) and factor > 0:
            rate = rate / factor

        deviation = (rate - last) / last
        if abs(deviation) > max_dev:
            found.append((item.get("item_code"), rate, last, deviation))

    return found


def rule_price_deviation(action, risk, facts, cfg):
    return "price_deviation" if _price_deviations(action, facts, cfg) else None


RULES: list[Rule] = [
    rule_new_supplier,
    rule_amount_limit,
    rule_price_deviation,
]


def check_rules(
    action: dict[str, Any],
    risk: str,
    facts: dict[str, Any] | None,
    cfg: dict[str, Any]
) -> list[str]:
    """
    Return the ids of all hard rules that fire.
    Read-only actions are never blocked by rules.
    """

    if risk == "read":
        return []

    facts = facts or {}   
    action = _flat(action)
    hits = []

    for rule in RULES:
        hit = rule(action, risk, facts, cfg)
        if hit:
            hits.append(hit)

    return hits


def describe_hits(
    hits: list[str],
    action: dict[str, Any],
    facts: dict[str, Any] | None,
    cfg: dict[str, Any]
) -> list[str]:
    """
    English explanation with the concrete values for each rule hit,
    e.g. 'Amount €1,200.00 is above the limit of €1,000.00.'
    """

    facts = facts or {}
    action = _flat(action)
    details = []

    for hit in hits:
        if hit == "new_supplier":
            supplier = action_supplier(action.get("args", {}))
            details.append(f"Supplier {supplier} is not a known supplier yet "
                           f"(no submitted purchase order).")

        elif hit == "amount_over_limit":
            amount = action_amount(action)
            details.append(f"Amount {format_eur(amount)} is above the limit "
                           f"of {format_eur(float(cfg['max_amount']))}.")

        elif hit == "price_deviation":
            # price_basis: the supplier whose price the rate was compared with
            # (Governance/rule_context.py); without it: the last purchase price
            basis = facts.get("price_basis")
            usual = f"at {basis}" if basis else "last time"
            for code, rate, last, deviation in _price_deviations(action, facts, cfg):
                details.append(f"{code}: price {format_eur(rate)} instead of {format_eur(last)} {usual} "
                               f"({deviation:+.0%}, allowed is ±{cfg['max_price_deviation']:.0%}).")

        elif hit == "rule_data_unavailable":
            error = facts.get("rule_data_error") or "unknown error"
            details.append(f"The data for the rule checks could not be loaded from ERPNext "
                           f"({error}), so a human has to check.")

        else:
            details.append(f"Rule {hit} triggered.")

    return details

def _flat(action):
    action = action or {}
    args = action.get("args") or {}
    if isinstance(args.get("data"), dict):
        return {**action, "args": {"doctype": args.get("doctype"), **args["data"]}}
    return action
