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
from copy import deepcopy
from datetime import date
from decimal import Decimal
from dataclasses import dataclass, field
from typing import Any, Protocol

from Governance.fingerprint import canon
from Governance.rules import (
    SELLING_DOCTYPES, NOT_BUYING_DOCTYPES, _flat, action_amount, action_customer, action_supplier,
)


# Fields of a loaded document the rules look at
HEADER_FIELDS = ("supplier", "party_type", "party", "grand_total", "total", "paid_amount", "customer",  "quotation_to", "party_name", 
                 "company", "transaction_date", "schedule_date", "currency", "conversion_rate", "payment_type",  "paid_from", "paid_to", "docstatus", "base_paid_amount",
                 "paid_from_account_currency","paid_to_account_currency", "source_exchange_rate","target_exchange_rate","delivery_date","base_grand_total",
                 "work_order", "stock_entry_type",)
ITEM_FIELDS = ("item_code", "qty", "rate", "conversion_factor", "schedule_date", "warehouse", "uom","stock_uom", "weight_per_unit", "weight_uom", 
               "total_weight", "delivery_date", "delivered_qty", "material_request", "material_request_item",) 
REFERENCE_FIELDS = ("reference_doctype", "reference_name", "allocated_amount",)


class Source(Protocol):
    def get_doc(self, doctype: str, name: str) -> dict[str, Any] | None: ...
    def submitted_orders(self, supplier: str) -> int | None: ...   # None = no information
    def last_purchase_rates(self, item_codes: list[str]) -> dict[str, float]: ...
    def supplier_prices(self, supplier: str, item_codes: list[str]) -> dict[str, float] | None: ...
    # None = this source has no supplier prices -> last_purchase_rates
    def submitted_sales(self, customer: str) -> int | None: ...     # None = no information
    def item_costs(self, item_codes: list[str]) -> dict[str, float]: ...   # valuation rate
    def monthly_procurement_commitments( self, company: str, month_start: str, month_end: str, exclude_order: str | None = None ) -> Decimal: ...
    def sales_revenue(self, company: str, period_start: str, period_end: str,) -> Decimal: ...
    def liquid_funds( self, company: str, as_of: str, ) -> Decimal: ...
    def open_purchase_liabilities( self,  company: str,  as_of: str,) -> dict[str, Decimal]: ...
    def unbilled_purchase_commitments( self,  company: str,  as_of: str,) -> dict[str, Decimal]: ...
    def open_sales_orders( self, company: str,) -> list[dict[str, Any]]: ...
    def item_weights(self, item_codes: list[str],) -> dict[str, Decimal]: ...
    def packaging_units( self, item_codes: list[str],) -> dict[str, Decimal]: ...
    def stock_quantities( self, company: str, item_codes: list[str],) -> dict[str, dict[str, Decimal]]: ...
    def daily_consumption( self,  company: str, item_codes: list[str],) -> dict[str, Decimal]: ...
    def supplier_minimum_order_value(self, supplier: str) -> Decimal | None: ...  # None = no minimum

def _required_decimal(value: Any) -> Decimal:
    """Return a finite Decimal or raise an error."""

    if value is None or isinstance(value, bool):
        raise ValueError("Missing or invalid numeric value.")

    result = Decimal(str(value))

    if not result.is_finite():
        raise ValueError("Non-finite numeric value.")

    return result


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

    def sales_revenue(self, company: str, period_start: str,  period_end: str, ) -> Decimal:
        """Return net invoiced sales revenue in company currency."""

        client = self._client()

        filters = [
            ["company", "=", company],
            ["docstatus", "=", 1],
            ["posting_date", ">=", period_start],
            ["posting_date", "<", period_end],
        ]

        rows = client.get_list(
            "Sales Invoice",
            filters,
            ["name", "base_net_total"],
            0,
        )

        expected_count = client.get_count(
            "Sales Invoice",
            filters,
        )

        if len(rows) != expected_count:
            raise RuntimeError(
                "Incomplete sales invoice data."
            )

        total = Decimal("0")

        for row in rows:

            amount = row.get("base_net_total")

            if amount is None or isinstance(amount, bool):
                raise ValueError(
                    f"Missing invoice amount: {row.get('name')}"
                )

            amount = Decimal(str(amount))

            if not amount.is_finite():
                raise ValueError(
                    f"Invalid invoice amount: {row.get('name')}"
                )

            total += amount

        return total


    # Get the monthly commitments so it doesn't exceed budget 
    def monthly_procurement_commitments(self, company: str, month_start: str, month_end: str,  exclude_order: str | None = None,) -> Decimal:
     """Return submitted purchase commitments for one month."""

     filters = [
            ["company", "=", company],
            ["docstatus", "=", 1],
            ["transaction_date", ">=", month_start],
            ["transaction_date", "<", month_end],
        ]

     if exclude_order:
            filters.append(
                ["name", "!=", exclude_order]
            )

     rows = self._client().get_list(
            "Purchase Order",
            filters,
            ["name", "base_grand_total"],
            0,
        )

     expected_count = self._client().get_count(
            "Purchase Order",
            filters,
        )

     if len(rows) != expected_count:
            raise RuntimeError(
                "Incomplete purchase order data."
            )

     total = Decimal("0")

     for row in rows:

            amount = row.get("base_grand_total")

            if amount is None or isinstance(amount, bool):
                raise ValueError(
                    f"Missing purchase order amount: "
                    f"{row.get('name')}"
                )

            amount = Decimal(str(amount))

            if not amount.is_finite() or amount < 0:
                raise ValueError(
                    f"Invalid purchase order amount: "
                    f"{row.get('name')}"
                )

            total += amount

     return total

    def liquid_funds(
        self,
        company: str,
        as_of: str,
    ) -> Decimal:
        """Return the combined balance of bank and cash accounts."""

        client = self._client()

        filters = [
            ["company", "=", company],
            ["account_type", "in", ["Bank", "Cash"]],
            ["is_group", "=", 0],
            ["disabled", "=", 0],
        ]

        accounts = client.get_list(
            "Account",
            filters,
            ["name", "account_type"],
            0,
        )

        expected_count = client.get_count(
            "Account",
            filters,
        )

        if len(accounts) != expected_count:
            raise RuntimeError(
                "Incomplete bank and cash account data."
            )

        if not accounts:
            raise LookupError(
                "No bank or cash accounts found."
            )

        total = Decimal("0")

        for account in accounts:

            balance = client.call_method(
                "erpnext.accounts.utils.get_balance_on",
                {
                    "account": account["name"],
                    "date": as_of,
                    "in_account_currency": 0,
                },
            )

            if balance is None or isinstance(balance, bool):
                raise ValueError(
                    f"Missing balance for {account['name']}."
                )

            balance = Decimal(str(balance))

            if not balance.is_finite():
                raise ValueError(
                    f"Invalid balance for {account['name']}."
                )

            total += balance

        return total
    
    def open_purchase_liabilities(
        self,
        company: str,
        as_of: str,
    ) -> dict[str, Decimal]:
        """Return outstanding supplier invoices in EUR."""

        client = self._client()

        filters = [
            ["company", "=", company],
            ["docstatus", "=", 1],
            ["posting_date", "<=", as_of],
            ["outstanding_amount", ">", 0],
        ]

        rows = client.get_list(
            "Purchase Invoice",
            filters,
            ["name", "outstanding_amount", "currency"],
            0,
        )

        expected_count = client.get_count(
            "Purchase Invoice",
            filters,
        )

        if len(rows) != expected_count:
            raise RuntimeError(
                "Incomplete purchase invoice data."
            )

        liabilities = {}

        for row in rows:

            if row.get("currency") != "EUR":
                raise ValueError(
                    "Foreign currency invoices are not supported."
                )

            amount = _required_decimal(
                row.get("outstanding_amount")
            )

            if amount < 0:
                raise ValueError(
                    "Invalid outstanding invoice amount."
                )

            liabilities[row["name"]] = amount

        return liabilities

    
    def unbilled_purchase_commitments(
        self,
        company: str,
        as_of: str,
    ) -> dict[str, Decimal]:
        """Estimate remaining unbilled purchase commitments."""

        client = self._client()

        filters = [
            ["company", "=", company],
            ["docstatus", "=", 1],
            ["transaction_date", "<=", as_of],
            ["status", "not in", ["Closed", "Completed"]],
            ["per_billed", "<", 100],
        ]

        rows = client.get_list(
            "Purchase Order",
            filters,
            [
                "name",
                "base_grand_total",
                "per_billed",
            ],
            0,
        )

        expected_count = client.get_count(
            "Purchase Order",
            filters,
        )

        if len(rows) != expected_count:
            raise RuntimeError(
                "Incomplete purchase commitment data."
            )

        commitments = {}

        for row in rows:

            amount = _required_decimal(
                row.get("base_grand_total")
            )

            billed_percentage = _required_decimal(
                row.get("per_billed")
            )

            if amount < 0 or not 0 <= billed_percentage <= 100:
                raise ValueError(
                    "Invalid purchase commitment data."
                )

            remaining_ratio = (
                Decimal("1")
                - billed_percentage / Decimal("100")
            )

            remaining_amount = amount * remaining_ratio

            commitments[row["name"]] = remaining_amount

        return commitments

    def open_sales_orders(
        self,
        company: str,
    ) -> list[dict[str, Any]]:
        """Return submitted sales orders with pending deliveries."""

        client = self._client()

        filters = [
            ["company", "=", company],
            ["docstatus", "=", 1],
            ["status", "not in", ["Closed", "Completed"]],
            ["per_delivered", "<", 100],
        ]

        rows = client.get_list(
            "Sales Order",
            filters,
            ["name"],
            0,
        )

        expected_count = client.get_count(
            "Sales Order",
            filters,
        )

        if len(rows) != expected_count:
            raise RuntimeError(
                "Incomplete sales order data."
            )

        orders = []

        for row in rows:

            order = client.get_doc(
                "Sales Order",
                row["name"],
            )

            if not isinstance(order, dict):
                raise LookupError(
                    f"Sales Order {row['name']} not found."
                )

            orders.append(order)

        return orders

    def item_weights(
        self,
        item_codes: list[str],
    ) -> dict[str, Decimal]:
        """Return item weights in kilograms per stock unit."""

        if not item_codes:
            return {}

        client = self._client()

        rows = client.get_list(
            "Item",
            [["name", "in", list(item_codes)]],
            [
                "name",
                "weight_per_unit",
                "weight_uom",
            ],
            0,
        )

        weights = {}

        for row in rows:

            weight = _required_decimal(
                row.get("weight_per_unit")
            )

            weight_uom = row.get("weight_uom")

            if weight <= 0:
                raise ValueError(
                    f"Invalid weight for item {row['name']}."
                )

            if weight_uom == "Gram":
                weight /= Decimal("1000")

            elif weight_uom != "Kg":
                raise ValueError(
                    f"Unsupported weight unit: {weight_uom}."
                )

            weights[row["name"]] = weight

        missing = set(item_codes) - set(weights)

        if missing:
            raise LookupError(
                f"Missing item weights: {sorted(missing)}."
            )

        return weights

    def supplier_minimum_order_value(
        self,
        supplier: str,
    ) -> Decimal | None:
        """Minimum net value of one Purchase Order (Custom Field
        Supplier.minimum_order_value). None: no minimum or unknown supplier."""

        rows = self._client().get_list(
            "Supplier",
            [["name", "=", supplier]],
            ["name", "minimum_order_value"],
            1,
        )

        value = (rows or [{}])[0].get("minimum_order_value")

        if value is None or value == "":
            return None

        minimum = _required_decimal(value)

        return minimum if minimum > 0 else None

    def packaging_units(
        self,
        item_codes: list[str],
    ) -> dict[str, Decimal]:
        """Load purchase packaging units from item master data."""

        result = {}

        for code in sorted(set(item_codes)):

            item = self.get_doc("Item", code)

            if not isinstance(item, dict):
                raise LookupError(
                    f"Item {code} not found."
                )

            result[code] = item_packaging_unit(item)

        return result

    def stock_quantities(
        self,
        company: str,
        item_codes: list[str],
    ) -> dict[str, dict[str, Decimal]]:
        """Return actual and ordered stock quantities per item."""

        if not item_codes:
            return {}

        client = self._client()

        warehouse_filters = [
            ["company", "=", company],
        ]

        warehouses = client.get_list(
            "Warehouse",
            warehouse_filters,
            ["name"],
            0,
        )

        expected_count = client.get_count(
            "Warehouse",
            warehouse_filters,
        )

        if len(warehouses) != expected_count:
            raise RuntimeError(
                "Incomplete warehouse data."
            )

        if not warehouses:
            raise LookupError(
                f"No warehouses found for {company}."
            )

        warehouse_names = [
            warehouse["name"]
            for warehouse in warehouses
        ]

        filters = [
            ["item_code", "in", list(item_codes)],
            ["warehouse", "in", warehouse_names],
        ]

        rows = client.get_list(
            "Bin",
            filters,
            [
                "item_code",
                "actual_qty",
                "ordered_qty",
            ],
            0,
        )

        expected_count = client.get_count(
            "Bin",
            filters,
        )

        if len(rows) != expected_count:
            raise RuntimeError(
                "Incomplete inventory data."
            )

        result = {
            code: {
                "actual_qty": Decimal("0"),
                "ordered_qty": Decimal("0"),
            }
            for code in item_codes
        }

        for row in rows:

            code = row["item_code"]

            actual_qty = _required_decimal(
                row.get("actual_qty")
            )

            ordered_qty = _required_decimal(
                row.get("ordered_qty")
            )

            if ordered_qty < 0:
                raise ValueError(
                    f"Invalid ordered quantity for {code}."
                )

            result[code]["actual_qty"] += actual_qty
            result[code]["ordered_qty"] += ordered_qty

        return result
    
    def daily_consumption(
        self,
        company: str,
        item_codes: list[str],
    ) -> dict[str, Decimal]:
        """Return validated consumption values for stock coverage checks."""

        from config import clock

        from autonomy.forecast_repository import (
            load_weekly_forecasts,
            week_start_for,
        )

        if not item_codes:
            return {}

        now = clock.now()

        today = clock.local(now).date()

        forecasts = load_weekly_forecasts(
            company=company,
            item_codes=item_codes,
            as_of=today,
        )

        result = {}

        for code in item_codes:

            forecast = forecasts.get(code)

            if not forecast:
                raise LookupError(
                    f"Missing forecast for {code}."
                )

            if forecast["week_start"] != week_start_for(today):
                raise ValueError(
                    f"Outdated forecast for {code}."
                )

            calculated_at = forecast.get("calculated_at")

            if (
                calculated_at is None
                or calculated_at.tzinfo is None
            ):
                raise ValueError(
                    f"Invalid forecast timestamp for {code}."
                )

            if calculated_at > now:
                raise ValueError(
                    f"Future forecast timestamp for {code}."
                )

            if clock.local(calculated_at).date() < week_start_for(today):
                raise ValueError(
                    f"Outdated forecast timestamp for {code}."
                )

            item = self.get_doc(
                "Item",
                code,
            )

            if not item:
                raise LookupError(
                    f"Unknown item: {code}."
                )

            if (
                not item.get("stock_uom")
                or item["stock_uom"] != forecast.get("stock_uom")
            ):
                raise ValueError(
                    f"Forecast stock UOM mismatch for {code}."
                )

            baseline = _required_decimal(
                forecast.get("base_per_day")
            )

            adjusted = _required_decimal(
                forecast.get("per_day")
            )

            if baseline <= 0 or adjusted <= 0:
                raise ValueError(
                    f"Invalid daily consumption for {code}."
                )

            # LLM adjustments must not relax the hard
            # inventory coverage constraint.
            result[code] = min(
                baseline,
                adjusted,
            )

        return result


class StaticSource:
    """
    Fixed data, no ERPNext. For tests and scenario runs.
    Without submitted_orders it has no information about suppliers, so the
    supplier rule does not fire (with a dict, a missing supplier counts 0).
    """

    def __init__(self, documents=None, submitted_orders=None, last_rates=None, error=None,
                 supplier_rates=None, submitted_sales=None, costs=None, procurement_commitments=None, sales_invoices=None, 
                 liquid_balances=None, purchase_liabilities=None, unbilled_commitments=None, sales_orders=None, weights=None, packaging=None,
                 stock=None, consumption=None, minimum_order_values=None,):
        self.documents = documents or {}            # {(doctype, name): doc}
        self.orders = submitted_orders              # {supplier: count} or None
        self.rates = last_rates or {}               # {item_code: rate}
        self.supplier_rates = supplier_rates        # {supplier: {item_code: rate}} or None
        self.sales = submitted_sales                # {customer: count} or None
        self.costs = costs or {}                    # {item_code: valuation rate}
        self.error = error                          # simulate an unreachable ERPNext
        self.calls: list[str] = []
        self.procurement_commitments = procurement_commitments
        self.sales_invoices = sales_invoices
        self.liquid_balances = liquid_balances
        self.purchase_liabilities = purchase_liabilities
        self.unbilled_commitments = unbilled_commitments
        self.sales_orders = sales_orders
        self.weights = weights
        self.packaging = packaging
        self.stock = stock
        self.consumption = consumption
        self.minimum_order_values = minimum_order_values or {}   # {supplier: amount}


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

    def monthly_procurement_commitments( self, company: str,  month_start: str, month_end: str, exclude_order: str | None = None, ) -> Decimal:
        """Return static procurement commitments for tests."""

        self._call("monthly_procurement_commitments")

        if self.procurement_commitments is None:
            raise LookupError(
                "No static procurement commitment data configured."
            )

        total = Decimal("0")

        for order in self.procurement_commitments:

            if order.get("company") != company:
                continue

            if order.get("docstatus") != 1:
                continue

            if order.get("name") == exclude_order:
                continue

            order_date = order["transaction_date"]

            if month_start <= order_date < month_end:
                total += Decimal(
                    str(order["base_grand_total"])
                )

        return total

    def sales_revenue( self, company: str,   period_start: str,  period_end: str,) -> Decimal:
        """Return static sales revenue for tests."""

        self._call("sales_revenue")

        if self.sales_invoices is None:
                raise LookupError(
                    "No static sales invoice data configured."
                )

        total = Decimal("0")

        for invoice in self.sales_invoices:

                if invoice.get("company") != company:
                    continue

                if invoice.get("docstatus") != 1:
                    continue

                posting_date = invoice["posting_date"]

                if period_start <= posting_date < period_end:
                    total += Decimal(
                        str(invoice["base_net_total"])
                    )

        return total
    
    def liquid_funds(
        self,
        company: str,
        as_of: str,
    ) -> Decimal:
        """Return static liquid funds for tests."""

        self._call("liquid_funds")

        if (
            self.liquid_balances is None
            or company not in self.liquid_balances
        ):
            raise LookupError(
                f"No liquid funds configured for {company}."
            )

        balance = Decimal(
            str(self.liquid_balances[company])
        )

        if not balance.is_finite():
            raise ValueError("Invalid liquid funds.")

        return balance

    def open_purchase_liabilities(
        self,
        company: str,
        as_of: str,
    ) -> dict[str, Decimal]:
        """Return static supplier liabilities for tests."""

        self._call("open_purchase_liabilities")

        if (
            self.purchase_liabilities is None
            or company not in self.purchase_liabilities
        ):
            raise LookupError(
                f"No purchase liabilities configured for {company}."
            )

        return {
            name: _required_decimal(amount)
            for name, amount
            in self.purchase_liabilities[company].items()
        }


    def unbilled_purchase_commitments(
        self,
        company: str,
        as_of: str,
    ) -> dict[str, Decimal]:
        """Return static unbilled commitments for tests."""

        self._call("unbilled_purchase_commitments")

        if (
            self.unbilled_commitments is None
            or company not in self.unbilled_commitments
        ):
            raise LookupError(
                f"No purchase commitments configured for {company}."
            )

        return {
            name: _required_decimal(amount)
            for name, amount
            in self.unbilled_commitments[company].items()
        }
    def open_sales_orders(
        self,
        company: str,
    ) -> list[dict[str, Any]]:
        """Return static open sales orders for tests."""

        self._call("open_sales_orders")

        if self.sales_orders is None:
            raise LookupError(
                "No static sales orders configured."
            )

        return [
            deepcopy(order)
            for order in self.sales_orders
            if order.get("company") == company
            and order.get("docstatus") == 1
            and order.get("status") not in (
                "Closed",
                "Completed",
            )
        ]


    def item_weights(
            self,
            item_codes: list[str],
        ) -> dict[str, Decimal]:
            """Return static item weights for tests."""

            self._call("item_weights")

            if self.weights is None:
                raise LookupError(
                    "No static item weights configured."
                )

            result = {}

            for code in item_codes:

                if code not in self.weights:
                    raise LookupError(
                        f"Missing weight for item {code}."
                    )

                weight = _required_decimal(
                    self.weights[code]
                )

                if weight <= 0:
                    raise ValueError(
                        f"Invalid weight for item {code}."
                    )

                result[code] = weight

            return result

    def supplier_minimum_order_value(self, supplier: str) -> Decimal | None:
        """Return the static minimum order value of a supplier (None: no minimum)."""

        self._call("supplier_minimum_order_value")

        value = self.minimum_order_values.get(supplier)

        if value is None:
            return None

        minimum = _required_decimal(value)

        return minimum if minimum > 0 else None

    def packaging_units(
        self,
        item_codes: list[str],
    ) -> dict[str, Decimal]:
        """Return static packaging units for tests."""

        self._call("packaging_units")

        if self.packaging is None:
            raise LookupError(
                "No static packaging data configured."
            )

        result = {}

        for code in sorted(set(item_codes)):

            if code not in self.packaging:
                raise LookupError(
                    f"Missing packaging unit for item {code}."
                )

            unit = _required_decimal(
                self.packaging[code]
            )

            if unit <= 0:
                raise ValueError(
                    f"Invalid packaging unit for item {code}."
                )

            result[code] = unit

        return result

    def stock_quantities(
        self,
        company: str,
        item_codes: list[str],
    ) -> dict[str, dict[str, Decimal]]:
        """Return static inventory quantities for tests."""

        self._call("stock_quantities")

        if self.stock is None or company not in self.stock:
            raise LookupError(
                f"No stock data configured for {company}."
            )

        company_stock = self.stock[company]

        result = {}

        for code in item_codes:

            if code not in company_stock:
                raise LookupError(
                    f"Missing stock data for {code}."
                )

            entry = company_stock[code]

            result[code] = {
                "actual_qty": _required_decimal(
                    entry.get("actual_qty")
                ),
                "ordered_qty": _required_decimal(
                    entry.get("ordered_qty")
                ),
            }

        return result


    def daily_consumption(
            self,
            company: str,
            item_codes: list[str],
        ) -> dict[str, Decimal]:
            """Return static daily demand forecasts for tests."""

            self._call("daily_consumption")

            if (
                self.consumption is None
                or company not in self.consumption
            ):
                raise LookupError(
                    f"No forecast data configured for {company}."
                )

            forecasts = self.consumption[company]

            result = {}

            for code in item_codes:

                if code not in forecasts:
                    raise LookupError(
                        f"Missing forecast for {code}."
                    )

                consumption = _required_decimal(
                    forecasts[code]
                )

                if consumption <= 0:
                    raise ValueError(
                        f"Invalid daily consumption for {code}."
                    )

                result[code] = consumption

            return result

    

    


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
    document: dict[str, Any] | None = None         # submit: the document as it is in ERPNext


# ------------------------------------------------------------------ helpers

def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


# Needed fo monthly budget 
def _month_bounds(today: date) -> tuple[str, str]:
    """Return the inclusive start and exclusive end of a month."""

    start = today.replace(day=1)

    if today.month == 12:
        end = date(today.year + 1, 1, 1)
    else:
        end = date(today.year, today.month + 1, 1)

    return start.isoformat(), end.isoformat()

def _revenue_period(
    today: date,
    months: int,
 ) -> tuple[str, str]:
    """Return the last completed calendar months."""

    if isinstance(months, bool) or not isinstance(months, int):
        raise ValueError("Reference months must be an integer.")

    if months <= 0:
        raise ValueError("Reference months must be positive.")

    end = today.replace(day=1)

    start_month_index = (
        end.year * 12 + end.month - 1 - months
    )

    year, month = divmod(start_month_index, 12)

    start = date(year, month + 1, 1)

    return start.isoformat(), end.isoformat()

def _today() -> date:
    """Return the current business date."""

    from config import clock

    return clock.local().date()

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

    # This is needed for liquidity calculation 
    references = [
    {
        key: reference[key]
        for key in REFERENCE_FIELDS
        if reference.get(key) is not None
    }
    for reference in doc.get("references") or []
    if isinstance(reference, dict)
]

    if references:
        data["references"] = references
    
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

def calculate_average_monthly_revenue(
    source: Source,
    company: str,
    today: date,
    reference_months: int,
) -> Decimal:
    """Calculate average revenue over completed months."""

    period_start, period_end = _revenue_period(
        today,
        reference_months,
    )

    revenue = source.sales_revenue(
        company=company,
        period_start=period_start,
        period_end=period_end,
    )

    if revenue < 0:
        raise ValueError(
            "Revenue reference period has negative net revenue."
        )

    return revenue / Decimal(reference_months)

def calculate_projected_liquidity(
    liquid_funds: Decimal,
    liabilities: dict[str, Decimal],
    commitments: dict[str, Decimal],
    additional_commitment: Decimal = Decimal("0"),
    outgoing_payment: Decimal = Decimal("0"),
    settled_liabilities: Decimal = Decimal("0"),
) -> Decimal:
    """Calculate liquidity after a proposed business action."""

    total_liabilities = sum(
        liabilities.values(),
        Decimal("0"),
    )

    total_commitments = sum(
        commitments.values(),
        Decimal("0"),
    )

    if any(
        not amount.is_finite() or amount < 0
        for amount in (
            *liabilities.values(),
            *commitments.values(),
            additional_commitment,
            outgoing_payment,
            settled_liabilities,
        )
    ):
        raise ValueError(
            "Invalid liquidity projection input."
        )

    if not liquid_funds.is_finite():
        raise ValueError("Invalid liquid funds.")

    if settled_liabilities > total_liabilities:
        raise ValueError(
            "Settled liabilities exceed outstanding liabilities."
        )

    if settled_liabilities > outgoing_payment:
        raise ValueError(
            "Settled liabilities exceed the outgoing payment."
        )

    remaining_funds = (
        liquid_funds - outgoing_payment
    )

    remaining_liabilities = (
        total_liabilities - settled_liabilities
    )

    projected_liquidity = (
        remaining_funds
        - remaining_liabilities
        - total_commitments
        - additional_commitment
    )

    return min(
        remaining_funds,
        projected_liquidity,
    )


def with_conversion_factors(
    action: dict[str, Any],
    source: Source,
) -> dict[str, Any]:
    """
    Add the conversion factor to the rows of a new order.

    The agent sends item, quantity and unit; ERPNext adds the factor when it
    saves the draft. The rules calculate in stock units before that, so the
    factor of the unit is read from the item (as ERPNext does).
    """

    args = action.get("args") or {}
    data = args.get("data")
    doctype = args.get("doctype")

    if doctype not in ("Purchase Order", "Sales Order") or not isinstance(data, dict):
        return action

    rows = []

    for row in data.get("items") or []:

        # A purchase row without a unit is in the stock unit
        # (purchase_order_stock_quantities).
        if (
            isinstance(row, dict)
            and row.get("item_code")
            and row.get("conversion_factor") is None
            and (row.get("uom") or doctype == "Sales Order")
        ):
            item = source.get_doc("Item", row["item_code"]) or {}
            unit = row.get("uom") or item.get("sales_uom") or item.get("stock_uom")
            factor = 1 if unit and unit == item.get("stock_uom") else next(
                (u.get("conversion_factor") for u in item.get("uoms") or [] if u.get("uom") == unit),
                None,
            )
            if factor is not None:
                row = {**row, "conversion_factor": factor}

        rows.append(row)

    return {**action, "args": {**args, "data": {**data, "items": rows}}}


def purchase_order_commitment(
    action: dict[str, Any],
    commitments: dict[str, Decimal],
) -> Decimal:
    """
    Return the additional commitment of a new purchase order.

    ERPNext sets currency and base_grand_total only when the draft is
    saved. A new order without them is in the company currency and is
    checked with quantity x rate; the submit checks the saved document.
    """

    raw_args = action.get("args") or {}
    args = _flat(action).get("args") or {}

    if (args.get("currency") or "EUR") != "EUR":
        raise ValueError(
            "Only EUR purchase orders are supported."
        )

    amount = args.get("base_grand_total")

    if amount is None and "data" in raw_args:
        amount = action_amount(action)

    amount = _required_decimal(amount)

    if amount < 0:
        raise ValueError(
            "Purchase order amount cannot be negative."
        )

    document_name = raw_args.get("name")

    if document_name in commitments:
        raise ValueError(
            "Changes to existing purchase commitments "
            "require separate validation."
        )

    return amount

def payment_liquidity_effect(
    action: dict[str, Any],
    liabilities: dict[str, Decimal],
) -> tuple[Decimal, Decimal]:
    """Return outgoing payment and settled liabilities."""

    args = _flat(action).get("args") or {}

    payment_type = args.get("payment_type")

    if payment_type != "Pay":
        raise ValueError(
            "Only outgoing payments are supported "
            "by this liquidity calculation."
        )

    if (
        args.get("paid_from_account_currency") != "EUR"
        or args.get("paid_to_account_currency") != "EUR"
    ):
        raise ValueError(
            "Only EUR payments are supported."
        )

    outgoing_payment = _required_decimal(
        args.get("paid_amount")
    )

    if outgoing_payment <= 0:
        raise ValueError(
            "Outgoing payment must be positive."
        )

    allocations = {}

    references = args.get("references") or []

    if not isinstance(references, list):
        raise ValueError(
            "Invalid payment references."
        )

    for reference in references:

        if not isinstance(reference, dict):
            raise ValueError(
                "Invalid payment reference."
            )

        if reference.get("reference_doctype") != "Purchase Invoice":
            continue

        name = reference.get("reference_name")

        if not name or name not in liabilities:
            raise ValueError(
                f"Unknown outstanding invoice: {name}"
            )

        allocated_amount = _required_decimal(
            reference.get("allocated_amount")
        )

        if allocated_amount < 0:
            raise ValueError(
                "Allocated amount cannot be negative."
            )

        allocations[name] = (
            allocations.get(name, Decimal("0"))
            + allocated_amount
        )

        if allocations[name] > liabilities[name]:
            raise ValueError(
                f"Allocation exceeds outstanding "
                f"amount of invoice {name}."
            )

    settled_liabilities = sum(
        allocations.values(),
        Decimal("0"),
    )

    if settled_liabilities > outgoing_payment:
        raise ValueError(
            "Settled liabilities exceed the outgoing payment."
        )

    return outgoing_payment, settled_liabilities

def exclude_existing_purchase_commitment(
    action: dict[str, Any],
    commitments: dict[str, Decimal],
) -> dict[str, Decimal]:
    """Remove the commitment replaced by a purchase order update."""

    metadata = action.get("purchase_order_update")

    if not isinstance(metadata, dict):
        raise ValueError(
            "Missing validated purchase order update data."
        )

    name = (action.get("args") or {}).get("name")

    if not name or name not in commitments:
        raise ValueError(
            "Existing purchase commitment could not be found."
        )

    old_total = _required_decimal(
        metadata.get("old_total")
    )

    if commitments[name] != old_total:
        raise ValueError(
            "Existing purchase commitment does not match "
            "the original purchase order."
        )

    result = dict(commitments)
    del result[name]

    return result

def load_liquidity_facts(
    action: dict[str, Any],
    facts: dict[str, Any],
    source: Source,
    business_cfg: dict[str, Any],
) -> None:
    """Load and calculate liquidity facts for a proposed action."""

    args = _flat(action).get("args") or {}

    doctype = args.get("doctype")

    if doctype not in ("Purchase Order", "Payment Entry"):
        return

    # Never reuse previously calculated liquidity facts.
    facts.pop("monthly_average_revenue", None)
    facts.pop("projected_liquidity_after_action", None)

    # Money a customer pays only increases the liquidity.
    if doctype == "Payment Entry" and args.get("payment_type") == "Receive":
        return

    company = args.get("company")

    if not company:
        raise ValueError(
            "Company is required for liquidity checks."
        )

    finance = business_cfg.get("finance") or {}

    reference_months = finance.get(
        "revenue_reference_months", 3
    )

    today = _today()

    as_of = today.isoformat()

    average_revenue = calculate_average_monthly_revenue(
        source=source,
        company=company,
        today=today,
        reference_months=reference_months,
    )

    liquid_funds = source.liquid_funds(
        company=company,
        as_of=as_of,
    )

    liabilities = source.open_purchase_liabilities(
        company=company,
        as_of=as_of,
    )

    commitments = source.unbilled_purchase_commitments(
        company=company,
        as_of=as_of,
    )

    additional_commitment = Decimal("0")
    outgoing_payment = Decimal("0")
    settled_liabilities = Decimal("0")

    if doctype == "Purchase Order":

        if action.get("tool") == "erp_update_order":

            commitments = exclude_existing_purchase_commitment(
                action,
                commitments,
            )

        additional_commitment = purchase_order_commitment(
            action,
            commitments,
        )

    elif doctype == "Payment Entry":

        outgoing_payment, settled_liabilities = (
            payment_liquidity_effect(
                action,
                liabilities,
            )
        )

    projected_liquidity = calculate_projected_liquidity(
        liquid_funds=liquid_funds,
        liabilities=liabilities,
        commitments=commitments,
        additional_commitment=additional_commitment,
        outgoing_payment=outgoing_payment,
        settled_liabilities=settled_liabilities,
    )

    facts["monthly_average_revenue"] = average_revenue

    facts["projected_liquidity_after_action"] = (
        projected_liquidity
    )


def sales_order_delivery_weights(
    order: dict[str, Any],
    item_weights: dict[str, Decimal],
) -> dict[str, Decimal]:
    """Calculate outstanding delivery weight per delivery date."""

    result = {}

    items = order.get("items")

    if not isinstance(items, list) or not items:
        raise ValueError(
            "Sales Order contains no valid items."
        )

    for item in items:

        code = item.get("item_code")

        qty = _required_decimal(
            item.get("qty")
        )

        delivered_qty = _required_decimal(
            item.get("delivered_qty", 0)
        )

        conversion_factor = _required_decimal(
            item.get("conversion_factor")
        )

        if (
            qty < 0
            or delivered_qty < 0
            or conversion_factor <= 0
        ):
            raise ValueError(
                f"Invalid quantity data for item {code}."
            )

        remaining_qty = max(
            Decimal("0"),
            qty - delivered_qty,
        )

        if remaining_qty == 0:
            continue

        delivery_date = (
            item.get("delivery_date")
            or order.get("delivery_date")
        )

        if not delivery_date:
            raise ValueError(
                f"Missing delivery date for item {code}."
            )

        delivery_date = date.fromisoformat(
            delivery_date
        ).isoformat()

        weight_per_unit = item_weights.get(code)

        if (
            weight_per_unit is None
            or not weight_per_unit.is_finite()
            or weight_per_unit <= 0
        ):
            raise ValueError(
                f"Missing or invalid weight for item {code}."
            )

        stock_qty = (
            remaining_qty * conversion_factor
        )

        total_weight = (
            stock_qty * weight_per_unit
        )

        result[delivery_date] = (
            result.get(delivery_date, Decimal("0"))
            + total_weight
        )

    return result

def calculate_projected_delivery_weights(
    existing_orders: list[dict[str, Any]],
    proposed_order: dict[str, Any],
    item_weights: dict[str, Decimal],
    exclude_order: str | None = None,
) -> dict[str, Decimal]:
    """Calculate projected delivery weights including a proposed order."""

    result = {}

    orders = [
        order
        for order in existing_orders
        if not exclude_order
        or order.get("name") != exclude_order
    ]

    orders.append(proposed_order)

    for order in orders:

        weights = sales_order_delivery_weights(
            order,
            item_weights,
        )

        for delivery_date, weight in weights.items():

            result[delivery_date] = (
                result.get(
                    delivery_date,
                    Decimal("0"),
                )
                + weight
            )

    return result

def load_delivery_capacity_facts(
    action: dict[str, Any],
    facts: dict[str, Any],
    source: Source,
    business_cfg: dict[str, Any],
) -> None:
    """Load projected outbound delivery weights."""

    args = _flat(action).get("args") or {}

    if args.get("doctype") != "Sales Order":
        return

    facts.pop(
        "projected_outbound_delivery_weights_kg",
        None,
    )

    company = args.get("company")

    if not company:
        raise ValueError(
            "Company is required for delivery checks."
        )

    existing_orders = source.open_sales_orders(
        company
    )

    document_name = (
        action.get("args") or {}
    ).get("name")

    existing_orders = [
        order
        for order in existing_orders
        if not document_name
        or order.get("name") != document_name
    ]

    item_codes = sorted({
        item["item_code"]
        for order in [*existing_orders, args]
        for item in order.get("items") or []
        if item.get("item_code")
    })

    weights = source.item_weights(
        item_codes
    )

    projected_weights = (
        calculate_projected_delivery_weights(
            existing_orders=existing_orders,
            proposed_order=args,
            item_weights=weights,
        )
    )

    facts["projected_outbound_delivery_weights_kg"] = (
        projected_weights
    )

def item_packaging_unit(
    item: dict[str, Any],
) -> Decimal:
    """Return the purchase packaging size in stock units."""

    stock_uom = item.get("stock_uom")
    purchase_uom = item.get("purchase_uom")

    if not stock_uom or not purchase_uom:
        raise ValueError(
            f"Missing UOM configuration for item "
            f"{item.get('name')}."
        )

    if purchase_uom == stock_uom:
        return Decimal("1")

    conversions = [
        row
        for row in item.get("uoms") or []
        if row.get("uom") == purchase_uom
    ]

    if len(conversions) != 1:
        raise ValueError(
            f"Missing or ambiguous purchase UOM "
            f"conversion for item {item.get('name')}."
        )

    factor = _required_decimal(
        conversions[0].get("conversion_factor")
    )

    if factor <= 0:
        raise ValueError(
            f"Invalid packaging unit for item "
            f"{item.get('name')}."
        )

    return factor

def load_packaging_facts(
    action: dict[str, Any],
    facts: dict[str, Any],
    source: Source,
    business_cfg: dict[str, Any],
) -> None:
    """Load packaging requirements for purchase order items."""

    args = _flat(action).get("args") or {}

    if args.get("doctype") != "Purchase Order":
        return

    facts.pop("packaging_units", None)

    procurement = (
        business_cfg.get("logistics", {})
        .get("procurement", {})
    )

    if not procurement.get(
        "enforce_packaging_units", True
    ):
        return

    items = args.get("items")

    if not isinstance(items, list) or not items:
        raise ValueError(
            "Purchase Order contains no valid items."
        )

    item_codes = set()

    for item in items:

        if not isinstance(item, dict):
            raise ValueError(
                "Invalid purchase order item."
            )

        code = item.get("item_code")

        if not code:
            raise ValueError(
                "Missing purchase order item code."
            )

        item_codes.add(code)

    facts["packaging_units"] = (
        source.packaging_units(
            sorted(item_codes)
        )
    )


def purchase_order_stock_quantities(
        order: dict[str, Any],
    ) -> dict[str, Decimal]:
    """Aggregate purchase quantities in stock units."""

    items = order.get("items")

    if not isinstance(items, list) or not items:
        raise ValueError(
            "Purchase Order contains no valid items."
        )

    result = {}

    for item in items:

        if not isinstance(item, dict):
            raise ValueError(
                "Invalid purchase order item."
            )

        code = item.get("item_code")

        if not code:
            raise ValueError(
                "Missing purchase order item code."
            )

        qty = _required_decimal(
            item.get("qty")
        )

        # A row without unit and conversion factor is booked in the stock
        # unit of the item (erp_create.complete_stock_units).
        if item.get("uom") in (None, "") and item.get("conversion_factor") is None:
            conversion_factor = Decimal("1")
        else:
            conversion_factor = _required_decimal(
                item.get("conversion_factor")
            )

        if qty <= 0 or conversion_factor <= 0:
            raise ValueError(
                f"Invalid purchase quantity for {code}."
            )

        stock_qty = qty * conversion_factor

        result[code] = (
            result.get(code, Decimal("0"))
            + stock_qty
        )

    return result

def calculate_projected_stock_coverage(
    actual_qty: Decimal,
    ordered_qty: Decimal,
    new_qty: Decimal,
    daily_consumption: Decimal,
) -> Decimal:
    """Calculate projected inventory coverage in days."""

    if any(
        not value.is_finite()
        for value in (
            actual_qty,
            ordered_qty,
            new_qty,
            daily_consumption,
        )
    ):
        raise ValueError(
            "Non-finite stock coverage input."
        )

    if ordered_qty < 0 or new_qty < 0:
        raise ValueError(
            "Purchase quantities cannot be negative."
        )

    if daily_consumption <= 0:
        raise ValueError(
            "Daily consumption must be positive."
        )

    projected_stock = (
        max(actual_qty, Decimal("0"))
        + ordered_qty
        + new_qty
    )

    return projected_stock / daily_consumption

def remaining_ordered_quantity(
    action: dict[str, Any],
    item_code: str,
    ordered_qty: Decimal,
) -> Decimal:
    """Exclude the original quantity of an updated purchase order."""

    if action.get("tool") != "erp_update_order":
        return ordered_qty

    metadata = action.get("purchase_order_update")

    if not isinstance(metadata, dict):
        raise ValueError(
            "Missing validated purchase order update data."
        )

    old_quantities = metadata.get("old_stock_quantities")

    if (
        not isinstance(old_quantities, dict)
        or item_code not in old_quantities
    ):
        raise ValueError(
            f"Missing original purchase quantity for {item_code}."
        )

    old_qty = _required_decimal(
        old_quantities[item_code]
    )

    if old_qty < 0 or old_qty > ordered_qty:
        raise ValueError(
            f"Inconsistent ordered quantity for {item_code}."
        )

    return ordered_qty - old_qty


def load_stock_coverage_facts(
    action: dict[str, Any],
    facts: dict[str, Any],
    source: Source,
    business_cfg: dict[str, Any],
) -> None:
    """Load projected inventory coverage for a purchase order."""

    args = _flat(action).get("args") or {}

    if args.get("doctype") != "Purchase Order":
        return

    facts.pop(
        "projected_stock_coverage_days",
        None,
    )

    if action.get("tool") not in (
        "erp_create",
        "erp_update",
        "erp_submit",
        "erp_update_order",
    ):
        raise ValueError(
            "Stock coverage calculation for purchase order "
            "updates is not supported yet."
        )

    if (
        action.get("tool") == "erp_submit"
        and args.get("docstatus") != 0
    ):
        raise ValueError(
            "Stock coverage requires an unsubmitted purchase order."
        )

    company = args.get("company")

    if not company:
        raise ValueError(
            "Company is required for stock coverage checks."
        )

    quantities = purchase_order_stock_quantities(
        args
    )

    # Only items with a maximum in policy/rules.yaml are limited (and only
    # these have a weekly forecast).
    limits = (
        business_cfg.get("supply") or {}
    ).get("max_stock_coverage_days")

    item_codes = sorted(
        code
        for code in quantities
        if limits is None or code in limits
    )

    if not item_codes:
        facts["projected_stock_coverage_days"] = {}
        return

    stock = source.stock_quantities(
        company=company,
        item_codes=item_codes,
    )

    forecasts = source.daily_consumption(
        company=company,
        item_codes=item_codes,
    )

    coverage = {}

    for code in item_codes:

        if code not in stock:
            raise LookupError(
                f"Missing stock data for {code}."
            )

        if code not in forecasts:
            raise LookupError(
                f"Missing forecast for {code}."
            )

        item_stock = stock[code]

        ordered_qty = remaining_ordered_quantity(
            action=action,
            item_code=code,
            ordered_qty=item_stock["ordered_qty"],
        )

        coverage[code] = (
            calculate_projected_stock_coverage(
                actual_qty=item_stock["actual_qty"],
                ordered_qty=ordered_qty,
                new_qty=quantities[code],
                daily_consumption=forecasts[code],
            )
        )

    facts["projected_stock_coverage_days"] = coverage



def load_procurement_budget_facts(
    action: dict[str, Any],
    facts: dict[str, Any],
    source: Source,
    business_cfg: dict[str, Any],
) -> None:
    """Load current monthly procurement commitments."""

    args = _flat(action).get("args") or {}

    if args.get("doctype") != "Purchase Order":
        return

    facts.pop("monthly_committed_amount", None)

    company = args.get("company")

    if not company:
        raise ValueError(
            "Company is required for procurement checks."
        )

    month_start, month_end = _month_bounds(
        _today()
    )

    facts["monthly_committed_amount"] = (
        source.monthly_procurement_commitments(
            company=company,
            month_start=month_start,
            month_end=month_end,
            exclude_order=(
                action.get("args") or {}
            ).get("name"),
        )
    )

def load_substitute_item_facts(
    action: dict[str, Any],
    facts: dict[str, Any],
    source: Source,
    business_cfg: dict[str, Any],
) -> None:
    """Identify substitutions using linked material request items."""

    facts.pop("substitute_items", None)

    suppliers = business_cfg.get("suppliers") or {}

    if not suppliers.get(
        "approved_substitute_items_only",
        False,
    ):
        return

    args = _flat(action).get("args") or {}

    if args.get("doctype") != "Purchase Order":
        return

    substitutions = []

    for item in args.get("items") or []:

        request_name = item.get("material_request")
        request_item = item.get("material_request_item")

        # An independent order has no material request reference.
        if not request_name and not request_item:
            continue

        if not request_name or not request_item:
            raise ValueError(
                "Incomplete material request reference."
            )

        request = source.get_doc(
            "Material Request",
            request_name,
        )

        if (
            not isinstance(request, dict)
            or request.get("name") != request_name
            or request.get("docstatus") != 1
            or request.get("company") != args.get("company")
        ):
            raise ValueError(
                "Invalid material request reference."
            )

        matching_items = [
            row
            for row in request.get("items") or []
            if row.get("name") == request_item
        ]

        if len(matching_items) != 1:
            raise ValueError(
                "Original material request item not found."
            )

        original_item = matching_items[0].get("item_code")
        proposed_item = item.get("item_code")

        if not original_item or not proposed_item:
            raise ValueError(
                "Missing item code for substitution check."
            )

        if original_item != proposed_item:

            substitutions.append({
                "original_item": original_item,
                "substitute_item": proposed_item,
            })

    facts["substitute_items"] = substitutions



def load_minimum_order_value_facts(
    action: dict[str, Any],
    facts: dict[str, Any],
    source: Source,
    business_cfg: dict[str, Any],
) -> None:
    """Load the minimum order value of the supplier of a purchase order."""

    args = _flat(action).get("args") or {}

    if args.get("doctype") != "Purchase Order":
        return

    suppliers = business_cfg.get("suppliers", {})

    if not suppliers.get("enforce_minimum_order_value", True):
        return

    supplier = action_supplier(args)

    if not supplier:
        return

    facts["supplier_minimum_order_value"] = (
        source.supplier_minimum_order_value(supplier)
    )


def _optional(load, action, facts, source, business_cfg) -> None:
    """
    Facts of one single rule. If they cannot be loaded, only this rule reports
    "..._data_unavailable" (config.yaml rule_modes decides what that means),
    the other rules are still checked. Budget and liquidity stay fail closed.
    """
    try:
        load(action, facts, source, business_cfg)
    except Exception as exc:
        facts["rule_data_missing"] = [
            *(facts.get("rule_data_missing") or []), f"{type(exc).__name__}: {exc}"]


def is_own_document(state: dict[str, Any], doctype: Any, name: Any) -> bool:
    """Was this document created in this process? Unknown counts as no."""
    for record in (state.get("step_results") or {}).values():
        result = (record or {}).get("result") or {}
        if result.get("created") and (result.get("doctype"), result.get("name")) == (doctype, name):
            return True
    process_id = state.get("process_id")
    if not (process_id and doctype and name):
        return False
    try:
        from services import process_documents
        return process_documents.find_process(doctype, name) == str(process_id)
    except Exception:
        return False


def load_business_facts(
    action: dict[str, Any],
    facts: dict[str, Any],
    source: Source,
    business_cfg: dict[str, Any],
    *,
    risk: str,
) -> None:
    """Load all business facts relevant to the proposed action."""

    args = _flat(action).get("args") or {}
    doctype = args.get("doctype")

    # Never reuse previously calculated business facts.
    for key in (
        "monthly_committed_amount",
        "monthly_average_revenue",
        "projected_liquidity_after_action",
        "projected_outbound_delivery_weights_kg",
        "packaging_units",
        "projected_stock_coverage_days",
        "substitute_items",
        "supplier_minimum_order_value",
        "rule_data_missing",
    ):
        facts.pop(key, None)

    # Read-only actions do not require business rule checks.
    if risk == "read":
        return

    if doctype == "Purchase Order":

        _optional(
            load_substitute_item_facts,
            action,
            facts,
            source,
            business_cfg,
        )

        load_procurement_budget_facts(
            action, facts, source, business_cfg
        )

        load_liquidity_facts(
            action, facts, source, business_cfg
        )

        _optional(
            load_packaging_facts,
            action, facts, source, business_cfg
        )

        _optional(
            load_stock_coverage_facts,
            action, facts, source, business_cfg
        )

        load_minimum_order_value_facts(
            action, facts, source, business_cfg
        )

    elif doctype == "Sales Order":

        load_delivery_capacity_facts(
            action, facts, source, business_cfg
        )

    elif doctype == "Payment Entry" and risk == "payment":

        load_liquidity_facts(
            action, facts, source, business_cfg
        )


def simple_purchase_order_total(
    order: dict[str, Any],
) -> Decimal:
    """Calculate the total of a simple purchase order."""

    total = Decimal("0")

    items = order.get("items")

    if not isinstance(items, list) or not items:
        raise ValueError("Purchase order contains no items.")

    for item in items:

        qty = _required_decimal(item.get("qty"))
        rate = _required_decimal(item.get("rate"))

        if qty <= 0 or rate < 0:
            raise ValueError(
                "Invalid purchase order quantity or rate."
            )

        amount = qty * rate

        if amount != amount.quantize(Decimal("0.01")):
            raise ValueError(
                "Purchase order requires unsupported rounding."
            )

        total += amount

    return total

def prepare_purchase_order_update(
    original: dict[str, Any],
    projected: dict[str, Any],
) -> dict[str, Any]:
    """Prepare a validated projection of a purchase order update."""

    if original.get("docstatus") != 1:
        raise ValueError(
            "Only submitted purchase order updates are supported."
        )

    if original.get("currency") != "EUR":
        raise ValueError(
            "Only EUR purchase orders are supported."
        )

    if _required_decimal(
        original.get("conversion_rate")
    ) != Decimal("1"):
        raise ValueError(
            "Unsupported currency conversion."
        )

    month_start, month_end = _month_bounds(_today())

    transaction_date = original.get("transaction_date")

    if (
        not isinstance(transaction_date, str)
        or not month_start <= transaction_date < month_end
    ):
        raise ValueError(
            "Only current-month purchase order updates are supported."
        )

    for field in (
        "per_received",
        "per_billed",
        "advance_paid",
    ):
        if _required_decimal(
            original.get(field)
        ) != Decimal("0"):
            raise ValueError(
                f"Purchase order update with {field} "
                "is not supported."
            )

    if original.get("taxes") != []:
        raise ValueError(
            "Purchase order updates with taxes are not supported."
        )

    for field in (
        "discount_amount",
        "additional_discount_percentage",
    ):
        if _required_decimal(
            original.get(field, 0)
        ) != Decimal("0"):
            raise ValueError(
                "Discounted purchase orders are not supported."
            )

    for item in original.get("items") or []:

        if _required_decimal(
            item.get("received_qty")
        ) != Decimal("0"):
            raise ValueError(
                "Partially received purchase orders "
                "are not supported."
            )

    old_total = simple_purchase_order_total(original)
    new_total = simple_purchase_order_total(projected)

    if (
        old_total
        != _required_decimal(original.get("base_grand_total"))
        or old_total
        != _required_decimal(original.get("grand_total"))
    ):
        raise ValueError(
            "Original purchase order total cannot be reproduced."
        )

    return {
        "old_total": old_total,
        "new_total": new_total,
        "old_stock_quantities":
            purchase_order_stock_quantities(original),
    }

def normalize_order_update(
    action: dict[str, Any],
    source: Source,
) -> dict[str, Any]:
    """Build the projected document for an order modification."""

    from Agent.tools.order_tools import (
        ORDER_TYPES,
        CLOSED_STATUSES,
    )

    from Agent.tools.change_tools import TOTAL_FIELDS

    tool = action.get("tool")
    args = action.get("args") or {}

    if tool == "erp_update_order":
        doctype = "Purchase Order"
        document_name = args.get("purchase_order")

    elif tool == "erp_update_sales_order":
        doctype = "Sales Order"
        document_name = args.get("sales_order")

    else:
        raise ValueError(
            f"Unsupported order modification tool: {tool}."
        )

    item_code = args.get("item_code")

    if not document_name or not item_code:
        raise ValueError(
            "Order name and item code are required."
        )

    qty = _required_decimal(args.get("qty"))
    rate = _required_decimal(args.get("rate", 0))

    if qty <= 0:
        raise ValueError(
            "Order quantity must be greater than zero."
        )

    if rate < 0:
        raise ValueError(
            "Order rate cannot be negative."
        )

    # Load the existing document.
    document = source.get_doc(
        doctype,
        document_name,
    )

    if (
        not isinstance(document, dict)
        or document.get("name") != document_name
    ):
        raise LookupError(
            f"{doctype} {document_name} was not found."
        )

    if (
        document.get("docstatus") not in (0, 1)
        or document.get("status") in CLOSED_STATUSES
    ):
        raise ValueError(
            f"{doctype} {document_name} cannot be modified."
        )

    # Never modify the original document.
    projected = deepcopy(document)

    matching_items = [
        item
        for item in projected.get("items") or []
        if item.get("item_code") == item_code
    ]

    if len(matching_items) != 1:
        raise ValueError(
            f"Expected exactly one order line for {item_code}."
        )

    line = matching_items[0]

    done_field = ORDER_TYPES[doctype]["done"]

    completed_qty = _required_decimal(
        line.get(done_field, 0)
    )

    if completed_qty < 0:
        raise ValueError(
            "Previously completed quantity is invalid."
        )

    if qty < completed_qty:
        raise ValueError(
            f"New quantity cannot be below {completed_qty} "
            f"already received or delivered."
        )

    current_rate = _required_decimal(
        line.get("rate")
    )

    if current_rate < 0:
        raise ValueError(
            "Current order rate is invalid."
        )

    # A rate of zero means keeping the previous rate.
    new_rate = current_rate if rate == 0 else rate

    line["qty"] = float(qty)
    line["rate"] = float(new_rate)

    # Old amounts are no longer valid.
    line.pop("amount", None)
    line.pop("base_amount", None)

    for field in TOTAL_FIELDS:
        projected.pop(field, None)
    normalized = {
    "tool": tool,
    "args": {
        "doctype": doctype,
        "name": document_name,
        "data": rule_subject(projected),
    },
}

    if doctype == "Purchase Order":

        update = prepare_purchase_order_update(
            original=document,
            projected=projected,
        )

        normalized["purchase_order_update"] = update

        normalized["args"]["data"]["grand_total"] = float(
            update["new_total"]
        )

        normalized["args"]["data"]["base_grand_total"] = float(
            update["new_total"]
        )

    return normalized
# ------------------------------------------------------------------ main

def build(
    action: dict[str, Any] | None,
    risk: str,
    state: dict[str, Any],
    cfg: dict[str, Any],
    source: Source | None = None,
    business_cfg: dict[str, Any] | None = None,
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
        # necessary so that business facts need to be loaded at submit 
        checked_at_creation = False
        document = None

        # Sending an e-mail: the draft, so the approval shows the whole e-mail.
        if action.get("tool") == "mail_send":
            from Agent.tools.mail_tools import load_draft
            facts["mail_draft"] = load_draft(args.get("draft_id", ""), state.get("process_id"))
            return RuleContext(action, facts)

        # Cancel / delete: no new values to check; cancelling always asks a
        # human (rule cancel_document), deleting only touches drafts.
        if action.get("tool") in ("erp_cancel", "erp_delete", "erp_update"):
            facts["own_document"] = is_own_document(state, args.get("doctype"), args.get("name"))
        if action.get("tool") in ("erp_cancel", "erp_delete"):
            return RuleContext(action, facts)


        # Normalize modifications of existing orders.
        if (
            business_cfg is not None
            and action.get("tool") in (
                "erp_update_sales_order",
                "erp_update_order",
            )
        ):
            subject_action = normalize_order_update(
                action,
                source,
            )


        # Change a draft: the rules check the document WITH the changes. -> cahnged if to elif
        elif action.get("tool") == "erp_update":
            from Agent.tools.change_tools import apply_changes
            doc = source.get_doc(args.get("doctype"), args.get("name"))
            if not isinstance(doc, dict):
                raise LookupError(f"{args.get('doctype')} '{args.get('name')}' was not found.")
            subject = rule_subject(apply_changes(doc, args.get("changes") or {}))
            subject_action = {**action, "args": {"doctype": args["doctype"], "data": subject}}

            # Submit: load the document, so the rules see amount, supplier and prices.
            '''
            elif _is_reference(args):
                doc = source.get_doc(args["doctype"], args["name"])
                if not isinstance(doc, dict):
                    raise LookupError(f"{args['doctype']} '{args['name']}' was not found.")
                subject = rule_subject(doc)
                if unchanged_since_create(state.get("step_results"), args["doctype"], args["name"], subject):
                    return RuleContext(action, facts, checked_at_creation=True)
                subject_action = {**action, "args": {"doctype": args["doctype"], "data": subject}}
            '''

        # New submit block, so business facts are checked 
        elif _is_reference(args):

            doc = source.get_doc(
                args["doctype"],
                args["name"]
            )

            if not isinstance(doc, dict):
                raise LookupError(
                    f"{args['doctype']} "
                    f"'{args['name']}' was not found."
                )

            document = doc
            subject = rule_subject(doc)

            checked_at_creation = unchanged_since_create(
                state.get("step_results"),
                args["doctype"],
                args["name"],
                subject,
            )

            subject_action = {
                **action,
                "args": {
                    "doctype": args["doctype"],
                    "name": args["name"],
                    "data": subject,
                },
            }
     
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

        if business_cfg is not None:
            subject_action = with_conversion_factors(subject_action, source)
            load_business_facts(
                action=subject_action,
                facts=facts,
                source=source,
                business_cfg=business_cfg,
                risk=risk,
            )

        #return RuleContext(subject_action, facts)
        return RuleContext( action=subject_action,  facts=facts, checked_at_creation=checked_at_creation, document=document )

    except Exception as exc:
        return RuleContext(action, facts, error=f"{type(exc).__name__}: {exc}")
