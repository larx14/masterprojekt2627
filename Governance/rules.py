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
from decimal import Decimal


Rule = Callable[[dict, str, dict, dict], str | None]


def format_eur(value: float) -> str:
    """1200.5 -> '€1,200.50' (English number format)."""
    return f"€{value:,.2f}"

def _decimal(value: Any) -> Decimal | None:
    """Convert a numeric value to a finite Decimal."""

    if value is None or isinstance(value, bool):
        return None

    try:
        result = Decimal(str(value))
    except (ValueError, ArithmeticError):
        return None

    return result if result.is_finite() else None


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


# Selling documents: the supplier price rule does not apply to them, the
# customer rules do (rule_new_customer, rule_below_cost).
SELLING_DOCTYPES = frozenset({"Quotation", "Sales Order", "Delivery Note", "Sales Invoice"})
NOT_BUYING_DOCTYPES = SELLING_DOCTYPES | {"Work Order", "Stock Entry", "Customer"}


def action_customer(args):
    """Customer of an action: customer field, party of a Payment Entry from a
    customer, or party_name of a Quotation."""
    args = args or {}
    if args.get("customer"):
        return args["customer"]
    if args.get("party_type") == "Customer" and args.get("party"):
        return args["party"]
    if args.get("quotation_to") == "Customer" and args.get("party_name"):
        return args["party_name"]
    return None


def rule_new_customer(action, risk, facts, cfg):
    """First business with a customer (no submitted sales order yet): a human
    checks who it is (credit, delivery, terms)."""
    if not cfg.get("escalate_new_customer"):
        return None
    args = action.get("args", {})
    if args.get("doctype") not in SELLING_DOCTYPES:
        return None
    customer = action_customer(args)
    known = facts.get("known_customers")
    if customer is None or not isinstance(known, list):
        return None
    return "new_customer" if customer not in known else None


def _below_cost(action, facts, cfg) -> list[tuple[str, float, float]]:
    """(item_code, rate, cost) for every sold item below its cost (valuation rate)."""
    if not cfg.get("block_below_cost"):
        return []
    args = action.get("args", {})
    costs = facts.get("item_costs")
    if args.get("doctype") not in SELLING_DOCTYPES or not isinstance(costs, dict):
        return []
    found = []
    for item in args.get("items") or []:
        if not isinstance(item, dict):
            continue
        cost, rate = costs.get(item.get("item_code")), item.get("rate")
        if not isinstance(cost, (int, float)) or not isinstance(rate, (int, float)) or cost <= 0:
            continue
        factor = item.get("conversion_factor")
        if isinstance(factor, (int, float)) and not isinstance(factor, bool) and factor > 0:
            rate = rate / factor
        if rate < cost:
            found.append((item.get("item_code"), rate, cost))
    return found


def rule_below_cost(action, risk, facts, cfg):
    return "below_cost" if _below_cost(action, facts, cfg) else None


# Orders and requests: cancelling them reverses no stock and no accounting entry
ORDER_DOCTYPES = frozenset({"Material Request", "Purchase Order", "Quotation", "Sales Order", "Work Order"})
MASTER_DOCTYPES = frozenset({"Supplier", "Customer"})


def cancel_hit(action, facts):
    """Own order of this process or any other document (rule_modes decides)."""
    doctype = (action.get("args") or {}).get("doctype")
    own = bool((facts or {}).get("own_document")) and doctype in ORDER_DOCTYPES
    return "cancel_own_order" if own else "cancel_document"


def rule_cancel_document(action, risk, facts, cfg):
    """Cancelling a submitted document reverses stock and accounting: always a human."""
    if action.get("tool") == "erp_cancel" and cfg.get("approve_cancel", True):
        return cancel_hit(action, facts)
    return None


def rule_master_data_change(action, risk, facts, cfg):
    """An existing supplier or customer applies to all later processes: a human decides."""
    if (action.get("tool") == "erp_update" and not facts.get("own_document")
            and (action.get("args") or {}).get("doctype") in MASTER_DOCTYPES):
        return "master_data_change"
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
    if action.get("args", {}).get("doctype") == "Payment Entry":
        limit = cfg.get("max_payment", limit)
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

    # Purchase prices only: a sales price is not compared with a supplier price
    if action.get("args", {}).get("doctype") in NOT_BUYING_DOCTYPES:
        return []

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


def invoice_differences(action, facts, cfg) -> list[str]:
    """
    Three-way match: the Purchase Invoice (quantities from the goods
    receipt, prices from the order) against the supplier's invoice that
    arrived by e-mail (facts["invoice"], Mail/).
    """

    invoice = facts.get("invoice")
    args = action.get("args", {})
    if not isinstance(invoice, dict) or args.get("doctype") != "Purchase Invoice":
        return []

    match = cfg.get("invoice_match") or {}
    qty_tol = float(match.get("qty_tolerance", 0))
    price_tol = float(match.get("price_tolerance", 0.02))
    total_tol = float(match.get("total_tolerance", 1.0))

    ours = {i.get("item_code"): i for i in args.get("items") or [] if isinstance(i, dict)}
    theirs = {i.get("item_code"): i for i in invoice.get("items") or [] if isinstance(i, dict)}
    found = []

    for code, line in theirs.items():
        own = ours.get(code)
        if own is None:
            found.append(f"{code} is on the supplier's invoice but not in the goods receipt.")
            continue
        qty, rate = own.get("qty"), own.get("rate")
        if isinstance(qty, (int, float)) and abs(line["qty"] - qty) > qty_tol:
            found.append(f"{code}: invoiced quantity {line['qty']:g} instead of received {qty:g}.")
        if isinstance(rate, (int, float)) and rate > 0 and abs(line["rate"] - rate) / rate > price_tol:
            found.append(f"{code}: invoiced price {format_eur(line['rate'])} instead of "
                         f"{format_eur(rate)} ordered ({(line['rate'] - rate) / rate:+.0%}).")

    for code in ours:
        if code not in theirs:
            found.append(f"{code} was received but is not on the supplier's invoice.")

    own_total = _amount(args)
    if not found and own_total is not None and abs(float(invoice.get("total") or 0) - own_total) > total_tol:
        found.append(f"Invoice total {format_eur(float(invoice['total']))} instead of {format_eur(own_total)}.")

    return found


def invoice_as_billed(action: dict, invoice: dict) -> dict:
    """
    The Purchase Invoice exactly as the supplier billed it: quantities and
    prices of the invoice instead of order / goods receipt. On a mismatch
    this is what the employee approves (booking another amount than the
    supplier's document would be wrong); rejecting means: dispute it.
    """

    from copy import deepcopy

    billed = deepcopy(action)
    args = billed.get("args") or {}
    target = args["data"] if isinstance(args.get("data"), dict) else args
    lines = {i.get("item_code"): i for i in invoice.get("items") or [] if isinstance(i, dict)}

    for item in target.get("items") or []:
        line = lines.get(item.get("item_code")) if isinstance(item, dict) else None
        if line:
            item["qty"] = line["qty"]
            item["rate"] = line["rate"]
            item.pop("amount", None)
    return billed


def rule_invoice_mismatch(action, risk, facts, cfg):
    return "invoice_mismatch" if invoice_differences(action, facts, cfg) else None

# This function checks for procurement budget 
def rule_procurement_budget(action, risk, facts, cfg):
    """Require approval when the monthly budget is reached."""

    args = action.get("args") or {}

    if args.get("doctype") != "Purchase Order":
        return None

    finance = cfg.get("finance") or {}

    budget = _decimal(
        finance.get("monthly_procurement_budget")
    )

    committed = _decimal(
        facts.get("monthly_committed_amount")
    )

    amount = _decimal(action_amount(action))

    if (
        budget is None
        or budget <= 0
        or committed is None
        or committed < 0
        or amount is None
        or amount < 0
    ):
        return "procurement_budget_data_unavailable"

    if committed + amount >= budget:
        return "procurement_budget_exceeded"

    return None

# This function checks for liquidity rule 
def rule_liquidity_reserve(action, risk, facts, cfg):
    """Prevent actions violating the minimum liquidity reserve."""

    args = action.get("args") or {}

    doctype = args.get("doctype")

    if doctype not in ("Purchase Order", "Payment Entry"):
        return None

    if doctype == "Payment Entry" and (
        risk != "payment" or args.get("payment_type") == "Receive"
    ):
        return None

    finance = cfg.get("finance") or {}

    ratio = _decimal(
        finance.get("minimum_liquidity_ratio")
    )

    average_revenue = _decimal(
        facts.get("monthly_average_revenue")
    )

    projected_liquidity = _decimal(
        facts.get("projected_liquidity_after_action")
    )

    if (
        ratio is None
        or not 0 <= ratio <= 1
        or average_revenue is None
        or average_revenue < 0
        or projected_liquidity is None
    ):
        return "liquidity_data_unavailable"

    minimum_reserve = average_revenue * ratio

    if projected_liquidity < minimum_reserve:
        return "liquidity_reserve_violated"

    return None

def rule_daily_delivery_capacity(action, risk, facts, cfg):
    """Prevent outgoing deliveries exceeding the daily vehicle capacity."""

    args = action.get("args") or {}

    if args.get("doctype") != "Sales Order":
        return None

    outbound = (
        cfg.get("logistics", {})
        .get("outbound", {})
    )

    maximum_weight = _decimal(
        outbound.get("maximum_daily_delivery_weight_kg")
    )

    projected_weights = facts.get(
        "projected_outbound_delivery_weights_kg"
    )

    if (
        maximum_weight is None
        or maximum_weight <= 0
        or not isinstance(projected_weights, dict)
        or not projected_weights
    ):
        return "delivery_capacity_data_unavailable"

    for delivery_date, weight in projected_weights.items():

        weight = _decimal(weight)

        if weight is None or weight < 0:
            return "delivery_capacity_data_unavailable"

        if weight > maximum_weight:
            return "daily_delivery_capacity_exceeded"

    return None

def rule_packaging_unit(action, risk, facts, cfg):
    """Require purchase quantities to match packaging units."""

    args = action.get("args") or {}

    if args.get("doctype") != "Purchase Order":
        return None

    procurement = (cfg.get("logistics", {}).get("procurement", {}))

    if not procurement.get("enforce_packaging_units", True):
        return None
    
    packaging_units = facts.get("packaging_units")

    if not isinstance(packaging_units, dict):
        return "packaging_data_unavailable"

    items = args.get("items")

    if not isinstance(items, list) or not items:
        return "packaging_data_unavailable"

    for item in items:

        item_code = item.get("item_code")

        quantity = _decimal(item.get("qty"))

        conversion_factor = _decimal(
            item.get("conversion_factor", 1)
        )

        packaging_unit = _decimal(
            packaging_units.get(item_code)
        )

        if (
            quantity is None
            or quantity <= 0
            or conversion_factor is None
            or conversion_factor <= 0
            or packaging_unit is None
            or packaging_unit <= 0
        ):
            return "packaging_data_unavailable"

        stock_quantity = quantity * conversion_factor

        if stock_quantity % packaging_unit != 0:
            return "invalid_packaging_quantity"

    return None

def _order_net_value(args: dict[str, Any]) -> Decimal | None:
    """Net value of a purchase order: net total, else the sum of qty x rate."""

    for field in ("net_total", "total"):
        value = _decimal(args.get(field))
        if value is not None:
            return value

    items = args.get("items")
    if not isinstance(items, list) or not items:
        return None

    total = Decimal("0")
    for item in items:
        if not isinstance(item, dict):
            return None
        qty, rate = _decimal(item.get("qty")), _decimal(item.get("rate"))
        if qty is None or rate is None:
            return None
        total += qty * rate
    return total


def rule_minimum_order_value(action, risk, facts, cfg):
    """A purchase order below the supplier's minimum order value needs approval."""

    args = action.get("args") or {}

    if args.get("doctype") != "Purchase Order":
        return None

    if action.get("tool") in ("erp_cancel", "erp_delete"):
        return None

    if not (cfg.get("suppliers") or {}).get("enforce_minimum_order_value", True):
        return None

    minimum = _decimal(facts.get("supplier_minimum_order_value"))
    if minimum is None or minimum <= 0:
        return None                     # supplier without a minimum

    value = _order_net_value(args)
    if value is None:
        return None                     # no amount: the other rules escalate

    return "minimum_order_value_not_reached" if value < minimum else None


def rule_max_stock_coverage(action, risk, facts, cfg):
    """Prevent purchases exceeding the maximum stock coverage."""

    args = action.get("args") or {}

    if args.get("doctype") != "Purchase Order":
        return None

    limits = (
        cfg.get("supply", {})
        .get("max_stock_coverage_days", {})
    )

    projected_coverage = facts.get(
        "projected_stock_coverage_days"
    )

    if not isinstance(projected_coverage, dict):
        return "stock_coverage_data_unavailable"

    for item in args.get("items") or []:

        item_code = item.get("item_code")

        # Items without a configured maximum are not limited.
        if item_code not in limits:
            continue

        maximum = _decimal(limits.get(item_code))
        coverage = _decimal(
            projected_coverage.get(item_code)
        )

        if (
            maximum is None
            or maximum <= 0
            or coverage is None
            or coverage < 0
        ):
            return "stock_coverage_data_unavailable"

        if coverage > maximum:
            return "maximum_stock_coverage_exceeded"

    return None

def rule_payment_approval(action, risk, facts, cfg):
    """Require human approval for payments if configured."""

    args = action.get("args") or {}
    finance = cfg.get("finance") or {}

    if (
        finance.get("payment_approval_required", False)
        and args.get("doctype") == "Payment Entry"
        and risk == "payment"
    ):
        return "payment_approval_required"

    return None


def rule_outgoing_mail(action, risk, facts, cfg):
    """An e-mail leaves the company: a human always reads and approves it."""
    if action.get("tool") == "mail_send" and cfg.get("approve_outgoing_mail", True):
        return "outgoing_mail"
    return None


def rule_stock_without_reference(action, risk, facts, cfg):
    """A Stock Entry changes the stock on which all later decisions are based. It belongs
    to a work order or a material request; without one it is a manual correction."""
    args = action.get("args") or {}
    if args.get("doctype") != "Stock Entry" or action.get("tool") in ("erp_cancel", "erp_delete"):
        return None
    if args.get("work_order"):
        return None
    items = [item for item in args.get("items") or [] if isinstance(item, dict)]
    if items and all(item.get("material_request") for item in items):
        return None
    return "stock_without_reference"


RULES: list[Rule] = [
    rule_new_supplier,
    rule_amount_limit,
    rule_price_deviation,
    rule_invoice_mismatch,
    rule_outgoing_mail,
    rule_new_customer,
    rule_below_cost,
    rule_cancel_document,
    rule_master_data_change,
    rule_stock_without_reference,
]

def rule_document_deletion(action, risk, facts, cfg):
    """Prevent document deletion when prohibited by policy."""

    if risk == "read":
        return None

    safety = cfg.get("safety") or {}

    if safety.get("allow_document_deletion", False):
        return None

    if action.get("tool") == "erp_delete":
        own = (facts or {}).get("own_document") and (action.get("args") or {}).get("doctype") not in MASTER_DOCTYPES
        return "delete_own_draft" if own else "document_deletion_forbidden"

    return None

BANK_MASTER_DOCTYPES = frozenset({
    "Bank",
    "Bank Account",
})

BANK_DETAIL_FIELDS = frozenset({
    "iban",
    "bic",
    "swift_code",
    "swift_number",
    "bank",
    "bank_name",
    "bank_account",
    "bank_account_no",
    "bank_account_number",
    "default_bank_account",
    "supplier_bank_account",
    "party_bank_account",
    "bank_details",
    "routing_number",
    "account_number",
})

PAYMENT_ACCOUNT_FIELDS = frozenset({
    "paid_from",
    "paid_to",
    "party",
    "party_type",
    "company",
    "payment_type",
})

def contains_protected_fields(
    value: Any,
    protected_fields: frozenset[str],
) -> bool:
    """Detect protected fields in nested action arguments."""

    if isinstance(value, dict):

        for key, entry in value.items():

            if (
                isinstance(key, str)
                and key.strip().lower() in protected_fields
            ):
                return True

            if contains_protected_fields(
                entry,
                protected_fields,
            ):
                return True

    elif isinstance(value, list):

        return any(
            contains_protected_fields(
                entry,
                protected_fields,
            )
            for entry in value
        )

    return False

def rule_bank_details_changes(
    action,
    risk,
    facts,
    cfg,
):
    """Prevent unauthorized modifications of bank details."""

    if risk == "read":
        return None

    suppliers = cfg.get("suppliers") or {}

    if suppliers.get(
        "allow_bank_details_changes",
        False,
    ):
        return None

    tool = action.get("tool")
    args = action.get("args") or {}
    doctype = args.get("doctype")

    # Bank master data cannot be modified by the agent.
    if doctype in BANK_MASTER_DOCTYPES:
        return "bank_details_change_forbidden"

    if tool not in (
        "erp_create",
        "erp_update",
    ):
        return None

    protected_fields = BANK_DETAIL_FIELDS

    # Existing payment account assignments cannot be changed.
    if (
        doctype == "Payment Entry"
        and tool == "erp_update"
    ):
        protected_fields = (
            BANK_DETAIL_FIELDS | PAYMENT_ACCOUNT_FIELDS
        )

    if contains_protected_fields(
        args,
        protected_fields,
    ):
        return "bank_details_change_forbidden"

    return None

def rule_purchase_order_approval_threshold(
    action,
    risk,
    facts,
    cfg,
):
    """Require approval for orders exceeding the policy threshold."""

    args = action.get("args") or {}

    if args.get("doctype") != "Purchase Order":
        return None

    finance = cfg.get("finance") or {}

    threshold = _decimal(
        finance.get("purchase_order_approval_threshold")
    )

    amount = _decimal(
        args.get("base_grand_total")
    )

    if amount is None:
        amount = _decimal(
            action_amount(action)
        )

    if (
        threshold is None
        or threshold <= 0
        or amount is None
        or amount < 0
    ):
        return "purchase_order_amount_data_unavailable"

    if amount > threshold:
        return "purchase_order_approval_required"

    return None

def rule_approved_substitute_items(
    action,
    risk,
    facts,
    cfg,
):
    """Prevent unauthorized item substitutions."""

    args = action.get("args") or {}

    if args.get("doctype") != "Purchase Order":
        return None

    suppliers = cfg.get("suppliers") or {}

    if not suppliers.get(
        "approved_substitute_items_only",
        False,
    ):
        return None

    substitutions = facts.get("substitute_items")

    approved = suppliers.get("approved_substitute_items")

    if (
        not isinstance(substitutions, list)
        or not isinstance(approved, dict)
    ):
        return "substitute_item_data_unavailable"

    for substitution in substitutions:

        if not isinstance(substitution, dict):
            return "substitute_item_data_unavailable"

        original_item = substitution.get("original_item")
        substitute_item = substitution.get("substitute_item")

        if not original_item or not substitute_item:
            return "substitute_item_data_unavailable"

        alternatives = approved.get(original_item, [])

        if not isinstance(alternatives, list):
            return "substitute_item_data_unavailable"

        if substitute_item not in alternatives:
            return "substitute_item_not_approved"

    return None


def payment_without_invoice(args: dict[str, Any]) -> Decimal | None:
    """The part of an outgoing payment no purchase invoice covers (None: nothing is missing)."""
    kind = args.get("payment_type")
    if kind in ("Receive", "Internal Transfer") or (not kind and args.get("party_type") == "Customer"):
        return None
    paid = _decimal(args.get("paid_amount"))
    covered = sum((
        _decimal(ref.get("allocated_amount")) or Decimal("0") for ref in args.get("references") or []
        if isinstance(ref, dict) and ref.get("reference_doctype") == "Purchase Invoice" and ref.get("reference_name")
    ), Decimal("0"))
    if paid is None:
        return None if covered > 0 else Decimal("0")
    return paid - covered if paid - covered > Decimal("0.01") else None


def rule_payment_without_invoice(action, risk, facts, cfg):
    """Money only leaves the company for a purchase invoice."""
    args = action.get("args") or {}
    if args.get("doctype") != "Payment Entry" or action.get("tool") in ("erp_cancel", "erp_delete"):
        return None
    return "payment_without_invoice" if payment_without_invoice(args) is not None else None


BUSINESS_RULES: list[Rule] = [
    rule_document_deletion,
    rule_procurement_budget,
    rule_purchase_order_approval_threshold,
    rule_liquidity_reserve,
    rule_daily_delivery_capacity,
    rule_packaging_unit,
    rule_max_stock_coverage,
    rule_payment_approval,
    rule_payment_without_invoice,
    rule_approved_substitute_items,
    rule_minimum_order_value,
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

def check_business_rules(
    action: dict[str, Any],
    risk: str,
    facts: dict[str, Any] | None,
    cfg: dict[str, Any],
    *,
    raw_action: dict[str, Any] | None = None,
) -> list[str]:
    """Return all violated business policies."""

    if risk == "read":
        return []

    facts = facts or {}

    # Check the original action before fields are normalized.
    bank_details_hit = rule_bank_details_changes(
        raw_action if raw_action is not None else action,
        risk,
        facts,
        cfg,
    )

    if bank_details_hit:
        return [bank_details_hit]

    action = _flat(action)

    # Cancellations require explicit human approval (own orders: rule_modes).
    # Procurement, liquidity and delivery projections do not apply.
    if action.get("tool") == "erp_cancel":
        return [cancel_hit(action, facts)]

    # Deleting: no amounts, quantities or deliveries to check
    if action.get("tool") == "erp_delete":
        hit = rule_document_deletion(action, risk, facts, cfg)
        return [hit] if hit else []

    hits = []

    for rule in BUSINESS_RULES:

          hit = rule(action, risk, facts, cfg)

          if hit:
            hits.append(hit)

    return hits


def get_business_warnings(
    action: dict[str, Any],
    risk: str,
    facts: dict[str, Any],
    cfg: dict[str, Any],
) -> list[str]:
    """Return informational business policy warnings."""

    if risk == "read":
        return []

    action = _flat(action)

    args = action.get("args") or {}

    if args.get("doctype") != "Purchase Order":
        return []

    if action.get("tool") in (
        "erp_cancel",
        "erp_delete",
    ):
        return []

    finance = cfg.get("finance") or {}

    budget = _decimal(
        finance.get("monthly_procurement_budget")
    )

    warning_ratio = _decimal(
        finance.get("budget_warning_ratio")
    )

    committed = _decimal(
        facts.get("monthly_committed_amount")
    )

    amount = _decimal(action_amount(action))

    if (
        budget is None
        or budget <= 0
        or warning_ratio is None
        or not 0 <= warning_ratio <= 1
        or committed is None
        or committed < 0
        or amount is None
        or amount < 0
    ):
        return []

    projected_amount = committed + amount

    utilization = projected_amount / budget

    if warning_ratio <= utilization < 1:
        return [
            "The proposed purchase order would result in "
            f"monthly budget utilization of {utilization:.1%} "
            f"({format_eur(projected_amount)} of "
            f"{format_eur(budget)})."
        ]

    return []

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

        elif hit == "new_customer":
            customer = action_customer(action.get("args", {}))
            details.append(f"Customer {customer} is a new customer "
                           f"(no submitted sales order yet).")

        elif hit == "below_cost":
            for code, rate, cost in _below_cost(action, facts, cfg):
                details.append(f"{code}: sales price {format_eur(rate)} is below the cost "
                               f"of {format_eur(cost)} (valuation rate).")

        elif hit == "outgoing_mail":
            draft = facts.get("mail_draft") or {}
            body = " ".join((draft.get("body") or "").split())
            body = body if len(body) <= 700 else body[:700] + " …"
            details.append(f"E-mail to {draft.get('recipient') or '?'}, subject "
                           f"\"{draft.get('subject') or ''}\": {body} "
                           f"Approve sends it now; cancel keeps it as a draft.")

        elif hit == "cancel_document":
            args = action.get("args", {})
            details.append(f"Cancel {args.get('doctype')} {args.get('name')}: stock and accounting "
                           f"entries are reversed. Reason: {args.get('reason') or '-'}")

        elif hit == "off_playbook":
            details.append("This step is not part of the process playbook: the agent's own "
                           "solution for an exception, so a human approves it.")

        elif hit == "employee_change":
            details.append("This is the proposal with your change, please check it.")

        elif hit == "invoice_mismatch":
            invoice = facts.get("invoice") or {}
            details.append(
                "The supplier's invoice does not match order and goods receipt: "
                + " ".join(invoice_differences(action, facts, cfg))
                + f" Approve books the invoice as billed ({format_eur(float(invoice.get('total') or 0))})."
                + " Reject books nothing: clarify the difference with the supplier,"
                + " I keep waiting for a corrected invoice."
            )

        elif hit == "minimum_order_value_not_reached":
            args = action.get("args", {})
            value = _order_net_value(args)
            minimum = _decimal(facts.get("supplier_minimum_order_value"))
            details.append(
                f"Order value {format_eur(float(value or 0))} is below the minimum order value "
                f"of {format_eur(float(minimum or 0))} of supplier {action_supplier(args)}. "
                "Approve orders anyway (the supplier may charge a small-quantity surcharge); "
                "otherwise add items of this supplier or order more."
            )

        elif hit == "invalid_packaging_quantity":
            units = facts.get("packaging_units") or {}
            for item in action.get("args", {}).get("items") or []:
                if not isinstance(item, dict):
                    continue
                size = _decimal(units.get(item.get("item_code")))
                qty = _decimal(item.get("qty"))
                factor = _decimal(item.get("conversion_factor", 1)) or Decimal("1")
                if size and qty is not None and (qty * factor) % size != 0:
                    details.append(
                        f"{item.get('item_code')}: {qty * factor:g} stock units are not a whole "
                        f"number of packages ({size:g} per package)."
                    )

        elif hit == "maximum_stock_coverage_exceeded":
            days = facts.get("projected_stock_coverage_days") or {}
            details.append("The order exceeds the maximum stock coverage: " + ", ".join(
                f"{code} would last {float(value):.0f} days" for code, value in days.items()) + ".")

        elif hit == "substitute_item_not_approved":
            details.append("Substitute item without approval: " + ", ".join(
                f"{s.get('substitute_item')} instead of {s.get('original_item')}"
                for s in facts.get("substitute_items") or []) + ".")

        elif hit in ("cancel_own_order", "delete_own_draft"):
            args = action.get("args", {})
            verb = "Cancel" if hit == "cancel_own_order" else "Delete the draft"
            details.append(f"{verb} {args.get('doctype')} {args.get('name')}, created in this process.")

        elif hit == "payment_without_invoice":
            args = action.get("args", {})
            open_amount = payment_without_invoice(args)
            details.append(
                f"Payment of {format_eur(float(_decimal(args.get('paid_amount')) or 0))} to {args.get('party') or '?'}: "
                f"{format_eur(float(open_amount or 0))} are not covered by a purchase invoice. Prepare the payment "
                "from the submitted Purchase Invoice (erp_map_document Purchase Invoice -> Payment Entry).")

        elif hit == "stock_without_reference":
            args = action.get("args", {})
            kind = args.get("stock_entry_type") or args.get("purpose") or "Stock Entry"
            rows = ", ".join(f"{float(_decimal(i.get('qty')) or 0):g} {i.get('uom') or ''} {i.get('item_code')}".replace("  ", " ")
                             for i in args.get("items") or [] if isinstance(i, dict))
            details.append(f"{kind} without a work order or material request: {rows or 'no items'}.")

        elif hit == "master_data_change":
            args = action.get("args", {})
            details.append(f"Change of the existing {args.get('doctype')} {args.get('name')}: "
                           "it applies to all later processes.")

        elif hit in ("packaging_data_unavailable", "stock_coverage_data_unavailable",
                     "substitute_item_data_unavailable") and facts.get("rule_data_missing"):
            what = {"packaging_data_unavailable": "package size",
                    "stock_coverage_data_unavailable": "stock coverage"}.get(hit, "substitute item")
            details.append(f"The {what} could not be checked ({'; '.join(facts['rule_data_missing'])}).")

        elif hit in ("rule_data_unavailable", "business_rule_data_unavailable"):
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

BLOCKING_RULE_HITS = frozenset({
    "liquidity_reserve_violated",
    "daily_delivery_capacity_exceeded",
    "invalid_packaging_quantity",
    "maximum_stock_coverage_exceeded",
    "bank_details_change_forbidden",
    "procurement_budget_data_unavailable",
    "liquidity_data_unavailable",
    "delivery_capacity_data_unavailable",
    "packaging_data_unavailable",
    "stock_coverage_data_unavailable",
    "business_policy_unavailable",
    "business_rule_data_unavailable",
    "document_deletion_forbidden",
    "purchase_order_amount_data_unavailable",
    "substitute_item_not_approved",
    "substitute_item_data_unavailable",
})


APPROVAL_RULE_HITS = frozenset({
    "procurement_budget_exceeded",
    "payment_approval_required",
    "purchase_order_approval_required",
     "cancel_document",
    "minimum_order_value_not_reached",
})


# Allowed steps the log names, but no violations of a rule
NO_VIOLATION = frozenset({"cancel_own_order", "delete_own_draft"})


def rule_mode(hit: str, level: str | None = None, cfg: dict[str, Any] | None = None) -> str:
    """
    "block" | "approve" | "log": what a rule hit does on this autonomy level
    (config.yaml rule_modes). Without an entry: BLOCKING_RULE_HITS block, all others need approval.
    """
    entry = ((cfg or {}).get("rule_modes") or {}).get(hit) or {}
    return entry.get(level) or ("block" if hit in BLOCKING_RULE_HITS else "approve")


def split_hits(hits: list[str], level: str | None, cfg: dict[str, Any] | None) -> tuple[list[str], list[str]]:
    """(hits that stop the action, hits that are only logged)"""
    logged = [hit for hit in hits if rule_mode(hit, level, cfg) == "log"]
    return [hit for hit in hits if hit not in logged], logged


def has_blocking_rule_hit(
    hits: list[str],
    level: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> bool:
    """Return whether a non-overridable policy was violated."""

    return any(rule_mode(hit, level, cfg) == "block" for hit in hits)


def with_level_limits(
    rules_cfg: dict[str, Any],
    business_cfg: dict[str, Any] | None,
    level: str | None,
    cfg: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Both rule configurations with the amount limit of this level (level_max_amount)."""
    limit = (cfg.get("level_max_amount") or {}).get(level)
    if limit is None:
        return rules_cfg, business_cfg
    if rules_cfg.get("max_amount") is not None:
        rules_cfg = {**rules_cfg, "max_amount": limit, "max_payment": rules_cfg["max_amount"]}
    if business_cfg is not None:
        business_cfg = {**business_cfg, "finance": {
            **(business_cfg.get("finance") or {}), "purchase_order_approval_threshold": limit}}
    return rules_cfg, business_cfg
