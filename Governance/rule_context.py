"""
Data for the hard rules (Governance/rules.py), loaded right before the check.

The rules need data the prepared action does not carry itself:
- new_supplier:     is the supplier known? Known = at least
                    rules.known_supplier_min_orders submitted Purchase Orders.
- price_deviation:  the usual price per item of the action's supplier: its
                    price list, else its last submitted Purchase Order
                    (Agent/tools/buying_tools.py, supplier_prices; team
                    decision 04.12.: compare with the supplier's price, not
                    with the last purchase from any supplier). Sources
                    without supplier prices (tests): last purchase rate per
                    item (Item.last_purchase_rate).
- every rule on a submit: the action is only {doctype, name}. The document
                    is loaded, so amount, supplier and prices are checked too.

Rules:
- Explicit rule data in state["facts"] (tests, scenarios) wins; ERPNext
  only fills what is missing.
- The data is used inside the gate only and is NOT written to
  state["facts"] (those reach the planner prompt as verified facts and
  persist for the whole chat).
- Data that does not exist (e.g. no purchase history) -> the rule does not
  fire. Data that cannot be loaded (ERPNext error) -> error; the gate
  escalates if rules.fail_closed is set.
- A document submitted in the same run in which the agent created it,
  unchanged since then, is not checked again: its creation already went
  through the rules (avoids asking twice for the same document).

Sources are exchangeable (like the decision_log backends):

    from Governance import rule_context
    rule_context.set_source(rule_context.StaticSource())   # tests: no ERPNext
"""

from dataclasses import dataclass, field
from typing import Any, Protocol

from Governance.fingerprint import canon
from Governance.rules import (
    SELLING_DOCTYPES, NOT_BUYING_DOCTYPES, _flat, action_customer, action_supplier,
)


# Fields of a loaded document the rules look at
HEADER_FIELDS = ("supplier", "party_type", "party", "grand_total", "total", "paid_amount", "customer",  "quotation_to", "party_name", "company", "transaction_date", "schedule_date", "currency", )
ITEM_FIELDS = ("item_code", "qty", "rate", "conversion_factor", "schedule_date", "warehouse", "uom","stock_uom",) 


class Source(Protocol):
    def get_doc(self, doctype: str, name: str) -> dict[str, Any] | None: ...
    def submitted_orders(self, supplier: str) -> int | None: ...   # None = no information
    def last_purchase_rates(self, item_codes: list[str]) -> dict[str, float]: ...
    def supplier_prices(self, supplier: str, item_codes: list[str]) -> dict[str, float] | None: ...
    # None = this source has no supplier prices -> last_purchase_rates
    def submitted_sales(self, customer: str) -> int | None: ...     # None = no information
    def item_costs(self, item_codes: list[str]) -> dict[str, float]: ...   # valuation rate


class ERPNextSource:
    """Reads via Agent.tools.erpnext_client (imported lazily)."""

    @staticmethod
    def _client():
        from Agent.tools import erpnext_client
        return erpnext_client

    def get_doc(self, doctype, name):
        return self._client().get_doc(doctype, name)

    def submitted_orders(self, supplier):
        return int(self._client().get_count(
            "Purchase Order", [["supplier", "=", supplier], ["docstatus", "=", 1]]))

    def last_purchase_rates(self, item_codes):
        rows = self._client().get_list(
            "Item", [["name", "in", list(item_codes)]], ["name", "last_purchase_rate"], 0)
        return {r.get("name"): r.get("last_purchase_rate") for r in rows or []}

    def supplier_prices(self, supplier, item_codes):
        from Agent.tools.buying_tools import supplier_prices
        return supplier_prices(supplier, list(item_codes))

    def submitted_sales(self, customer):
        return int(self._client().get_count(
            "Sales Order", [["customer", "=", customer], ["docstatus", "=", 1]]))

    def item_costs(self, item_codes):
        """Cost per stock unit: Item.valuation_rate; without it (finished goods
        that were never produced in ERPNext) the cost of the default BOM per
        unit (total_cost / quantity)."""
        client = self._client()
        rows = client.get_list(
            "Item", [["name", "in", list(item_codes)]], ["name", "valuation_rate", "default_bom"], 0)
        costs = {}
        for row in rows or []:
            cost = row.get("valuation_rate") or 0
            if not cost and row.get("default_bom"):
                bom = client.get_list("BOM", [["name", "=", row["default_bom"]]],
                                      ["total_cost", "quantity"], 1)
                if bom and (bom[0].get("quantity") or 0) > 0:
                    cost = (bom[0].get("total_cost") or 0) / bom[0]["quantity"]
            costs[row.get("name")] = cost
        return costs


class StaticSource:
    """
    Fixed data, no ERPNext. For tests and scenario runs.
    Without submitted_orders it has no information about suppliers, so the
    supplier rule does not fire (with a dict, a missing supplier counts 0).
    """

    def __init__(self, documents=None, submitted_orders=None, last_rates=None, error=None,
                 supplier_rates=None, submitted_sales=None, costs=None):
        self.documents = documents or {}            # {(doctype, name): doc}
        self.orders = submitted_orders              # {supplier: count} or None
        self.rates = last_rates or {}               # {item_code: rate}
        self.supplier_rates = supplier_rates        # {supplier: {item_code: rate}} or None
        self.sales = submitted_sales                # {customer: count} or None
        self.costs = costs or {}                    # {item_code: valuation rate}
        self.error = error                          # simulate an unreachable ERPNext
        self.calls: list[str] = []

    def _call(self, name):
        self.calls.append(name)
        if self.error:
            raise RuntimeError(self.error)

    def get_doc(self, doctype, name):
        self._call("get_doc")
        return self.documents.get((doctype, name))

    def submitted_orders(self, supplier):
        self._call("submitted_orders")
        if self.orders is None:
            return None
        return self.orders.get(supplier, 0)

    def last_purchase_rates(self, item_codes):
        self._call("last_purchase_rates")
        return {c: self.rates[c] for c in item_codes if c in self.rates}

    def submitted_sales(self, customer):
        self._call("submitted_sales")
        if self.sales is None:
            return None
        return self.sales.get(customer, 0)

    def item_costs(self, item_codes):
        self._call("item_costs")
        return {c: self.costs[c] for c in item_codes if c in self.costs}

    def supplier_prices(self, supplier, item_codes):
        if self.supplier_rates is None:
            return None
        self._call("supplier_prices")
        prices = self.supplier_rates.get(supplier) or {}
        return {c: prices[c] for c in item_codes if c in prices}


_source: Source = ERPNextSource()


def set_source(source: Source) -> None:
    global _source
    _source = source


def get_source() -> Source:
    return _source


@dataclass
class RuleContext:
    action: dict[str, Any]                         # what the rules check
    facts: dict[str, Any] = field(default_factory=dict)
    error: str | None = None                       # data could not be loaded
    checked_at_creation: bool = False              # submit of an unchanged own draft


# ------------------------------------------------------------------ helpers

def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def rule_subject(doc: dict[str, Any]) -> dict[str, Any]:
    """The fields of a document the rules look at."""

    data = {k: doc[k] for k in HEADER_FIELDS if doc.get(k) is not None}
    items = [
        {k: item[k] for k in ITEM_FIELDS if item.get(k) is not None}
        for item in doc.get("items") or []
        if isinstance(item, dict)
    ]
    if items:
        data["items"] = items
    return data


def _is_reference(args: dict[str, Any]) -> bool:
    """Action that names an existing document instead of carrying its data (submit)."""
    return bool(args.get("doctype")) and bool(args.get("name")) and "data" not in args


def unchanged_since_create(
    step_results: dict[str, Any] | None,
    doctype: str,
    name: str,
    subject: dict[str, Any],
) -> bool:
    """True if this run created the document and its rule fields did not change since."""

    for record in (step_results or {}).values():
        if not isinstance(record, dict) or record.get("status") != "completed":
            continue
        result = record.get("result") or {}
        if result.get("created") and result.get("doctype") == doctype and result.get("name") == name:
            created = rule_subject(result.get("data") or {})
            return bool(created) and canon(created) == canon(subject)
    return False


# ------------------------------------------------------------------ main

def build(
    action: dict[str, Any] | None,
    risk: str,
    state: dict[str, Any],
    cfg: dict[str, Any],
    source: Source | None = None,
) -> RuleContext:
    """Rule subject and rule data for one action (see module doc)."""

    facts = dict(state.get("facts") or {})
    action = action if isinstance(action, dict) else {}

    if risk == "read":
        return RuleContext(action, facts)

    source = source or _source
    rules_cfg = cfg.get("rules") or {}
    args = action.get("args") if isinstance(action.get("args"), dict) else {}

    try:
        subject_action = action

        # Sending an e-mail: the draft, so the approval shows the whole e-mail.
        if action.get("tool") == "mail_send":
            from Agent.tools.mail_tools import load_draft
            facts["mail_draft"] = load_draft(args.get("draft_id", ""), state.get("process_id"))
            return RuleContext(action, facts)

        # Cancel / delete: no new values to check; cancelling always asks a
        # human (rule cancel_document), deleting only touches drafts.
        if action.get("tool") in ("erp_cancel", "erp_delete"):
            return RuleContext(action, facts)

        # Change a draft: the rules check the document WITH the changes.
        if action.get("tool") == "erp_update":
            from Agent.tools.change_tools import apply_changes
            doc = source.get_doc(args.get("doctype"), args.get("name"))
            if not isinstance(doc, dict):
                raise LookupError(f"{args.get('doctype')} '{args.get('name')}' was not found.")
            subject = rule_subject(apply_changes(doc, args.get("changes") or {}))
            subject_action = {**action, "args": {"doctype": args["doctype"], "data": subject}}

        # Submit: load the document, so the rules see amount, supplier and prices.
        elif _is_reference(args):
            doc = source.get_doc(args["doctype"], args["name"])
            if not isinstance(doc, dict):
                raise LookupError(f"{args['doctype']} '{args['name']}' was not found.")
            subject = rule_subject(doc)
            if unchanged_since_create(state.get("step_results"), args["doctype"], args["name"], subject):
                return RuleContext(action, facts, checked_at_creation=True)
            subject_action = {**action, "args": {"doctype": args["doctype"], "data": subject}}

        flat = _flat(subject_action).get("args") or {}

        supplier = action_supplier(flat)
        if supplier and rules_cfg.get("escalate_new_supplier") and "known_suppliers" not in facts:
            minimum = int(rules_cfg.get("known_supplier_min_orders", 1))
            orders = source.submitted_orders(supplier)
            if orders is not None:
                facts["known_suppliers"] = [supplier] if orders >= minimum else []

        codes = sorted({
            item["item_code"] for item in flat.get("items") or []
            if isinstance(item, dict) and item.get("item_code") and _number(item.get("rate"))
        })
        doctype = flat.get("doctype")

        # Selling: is the customer known, is the price above the cost?
        if doctype in SELLING_DOCTYPES:
            customer = action_customer(flat)
            sales = getattr(source, "submitted_sales", None)
            if customer and sales and rules_cfg.get("escalate_new_customer") and "known_customers" not in facts:
                count = sales(customer)
                if count is not None:
                    facts["known_customers"] = [customer] if count >= 1 else []
            costs = getattr(source, "item_costs", None)
            if codes and costs and rules_cfg.get("block_below_cost") and "item_costs" not in facts:
                facts["item_costs"] = {c: float(r) for c, r in costs(codes).items() if _number(r) and r > 0}

        if (codes and doctype not in NOT_BUYING_DOCTYPES
                and rules_cfg.get("max_price_deviation") is not None and "last_prices" not in facts):
            # The supplier's price (price list, else its last order); sources
            # without supplier prices: the last purchase rate of the item
            lookup = getattr(source, "supplier_prices", None)
            rates = lookup(supplier, codes) if supplier and lookup else None
            if rates is not None:
                facts["price_basis"] = supplier
            else:
                rates = source.last_purchase_rates(codes)
            # 0 / missing = no price known -> no price comparison
            facts["last_prices"] = {c: float(r) for c, r in rates.items() if _number(r) and r > 0}

        return RuleContext(subject_action, facts)

    except Exception as exc:
        return RuleContext(action, facts, error=f"{type(exc).__name__}: {exc}")
