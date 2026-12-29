"""
Digital Twin (frontend/digital_twin.*): the current state of the bakery next
to its target state, read only. Nothing here writes ERPNext or starts a run.

    snapshot() -> {
        "materials":  stock vs. forecast target per item (public.forecast,
                      the same values the goal monitor uses),
        "finance":    liquidity vs. minimum reserve, month budget
                      (policy/rules.yaml, same formulas as the hard rules),
        "deliveries": open purchase orders (goods on the way),
        "delivery_trips": outgoing deliveries per day with weight and vehicle capacity,
        "sales":      open sales orders (to deliver),
        "production": open work orders,
        "agent":      kill switch, open goal processes,
        "events":     latest goal processes and agent decisions,
        "errors":     {section: message} - a section that could not be read
    }

Each section is read on its own: if ERPNext or a table is missing, the page
still shows the rest. Short cache, the page polls.
"""

import os
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Callable

from config import clock
from config.business_time import column
from services.cache import pmap, ttl_cache

COMPANY_ENV = "AUTONOMY_COMPANY"
DEFAULT_COMPANY = "Masterprojekt"
CACHE_SECONDS = 20
MAX_EVENTS = 25


def _company() -> str:
    return os.getenv(COMPANY_ENV, DEFAULT_COMPANY)


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def _iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value) if value else None


def _source():
    from Governance.rule_context import ERPNextSource
    return ERPNextSource()


def _client():
    from Agent.tools import erpnext_client
    return erpnext_client


def _db():
    from config.db_connection import db
    return db


# ============================================================ materials

def material_status(actual: Decimal, ordered: Decimal, forecast: dict[str, Any] | None,
                    max_days: Any) -> tuple[str, str | None]:
    """(status, kind) like the goal monitor (autonomy/monitor.evaluate_stock):
    order  = inventory position at or below the reorder point
    review = actual stock at or below safety stock, an order is on the way
    over   = more than the maximum stock coverage (hard rule)
    ok     = within the target state
    unknown = no valid forecast for this week"""
    if not forecast:
        return "unknown", None
    from autonomy.monitor import evaluate_stock
    finding = evaluate_stock("-", "-", forecast.get("stock_uom") or "",
                             {"actual_qty": actual, "ordered_qty": ordered}, forecast)
    if finding is not None:
        return ("order" if finding.kind == "replenishment_required" else "review"), finding.kind
    per_day = Decimal(str(forecast["per_day"]))
    if max_days and per_day > 0 and actual > per_day * Decimal(str(max_days)):
        return "over", None
    return "ok", None


def _materials(company: str, rules: dict[str, Any]) -> list[dict[str, Any]]:
    from autonomy.forecast_repository import load_weekly_forecasts

    coverage = (rules.get("supply") or {}).get("max_stock_coverage_days") or {}
    codes = sorted(coverage)
    if not codes:
        return []
    source = _source()
    stock = source.stock_quantities(company=company, item_codes=codes)
    items = dict(zip(codes, pmap(lambda c: source.get_doc("Item", c) or {}, codes)))
    today = clock.today()

    result = []
    for code in codes:
        item = items.get(code) or {}
        try:
            forecast = load_weekly_forecasts(company=company, item_codes=[code], as_of=today).get(code)
            forecast_error = None
        except Exception as exc:                     # missing forecast: show the stock anyway
            forecast, forecast_error = None, f"{type(exc).__name__}: {exc}"
        actual = Decimal(str((stock.get(code) or {}).get("actual_qty") or 0))
        ordered = Decimal(str((stock.get(code) or {}).get("ordered_qty") or 0))
        try:
            status, kind = material_status(actual, ordered, forecast, coverage.get(code))
        except Exception as exc:
            status, kind, forecast_error = "unknown", None, f"{type(exc).__name__}: {exc}"

        per_day = Decimal(str(forecast["per_day"])) if forecast else None
        max_days = coverage.get(code)
        result.append({
            "item_code": code,
            "item_name": item.get("item_name") or code,
            "uom": item.get("stock_uom") or (forecast or {}).get("stock_uom") or "",
            "actual_qty": _num(actual),
            "ordered_qty": _num(ordered),
            "position": _num(actual + ordered),
            "per_day": _num(per_day),
            "safety_stock": _num((forecast or {}).get("safety_stock")),
            "reorder_point": _num((forecast or {}).get("reorder_point")),
            "lead_time_days": (forecast or {}).get("lead_time_days"),
            "max_coverage_days": max_days,
            "max_stock": _num(per_day * Decimal(str(max_days))) if per_day and max_days else None,
            "coverage_days": _num(actual / per_day) if per_day else None,
            "status": status,
            "finding": kind,
            "forecast_week": _iso((forecast or {}).get("week_start")),
            "forecast_reason": (forecast or {}).get("reason"),
            "forecast_calculated_at": _iso((forecast or {}).get("calculated_at")),
            "error": forecast_error,
        })
    return result


# ============================================================ finance

def _finance(company: str, rules: dict[str, Any]) -> dict[str, Any]:
    """Same formulas as Governance (rule_context.load_liquidity_facts,
    rules.rule_liquidity_reserve / rule_procurement_budget)."""
    from Governance.rule_context import (_revenue_period, calculate_average_monthly_revenue,
                                         calculate_projected_liquidity)

    finance = rules.get("finance") or {}
    source = _source()
    today = clock.today()
    as_of = today.isoformat()

    funds, liabilities, commitments = pmap(lambda f: f(), [
        lambda: source.liquid_funds(company=company, as_of=as_of),
        lambda: source.open_purchase_liabilities(company=company, as_of=as_of),
        lambda: source.unbilled_purchase_commitments(company=company, as_of=as_of),
    ])
    projected = calculate_projected_liquidity(liquid_funds=funds, liabilities=liabilities,
                                              commitments=commitments)
    months = int(finance.get("revenue_reference_months") or 3)
    revenue_error = None
    try:
        average_revenue = calculate_average_monthly_revenue(source, company, today, months)
    except Exception as exc:
        average_revenue, revenue_error = None, f"{type(exc).__name__}: {exc}"
    ratio = Decimal(str(finance.get("minimum_liquidity_ratio") or 0))
    reserve = average_revenue * ratio if average_revenue is not None else None

    month_start = today.replace(day=1)
    next_month = date(month_start.year + (month_start.month // 12), month_start.month % 12 + 1, 1)
    committed = source.monthly_procurement_commitments(
        company=company, month_start=month_start.isoformat(), month_end=next_month.isoformat())
    budget = Decimal(str(finance.get("monthly_procurement_budget") or 0))
    warning = Decimal(str(finance.get("budget_warning_ratio") or 0))

    if reserve is None:
        liquidity_status = "unknown"
    elif projected < reserve:
        liquidity_status = "bad"
    elif projected < reserve * Decimal("1.2"):
        liquidity_status = "warn"
    else:
        liquidity_status = "ok"
    if budget <= 0:
        budget_status = "unknown"
    elif committed >= budget:
        budget_status = "bad"
    elif committed >= budget * warning:
        budget_status = "warn"
    else:
        budget_status = "ok"

    return {
        "currency": finance.get("currency") or "EUR",
        "liquid_funds": _num(funds),
        "open_liabilities": _num(sum(liabilities.values(), Decimal("0"))),
        "open_commitments": _num(sum(commitments.values(), Decimal("0"))),
        "projected_liquidity": _num(projected),
        "average_monthly_revenue": _num(average_revenue),
        "revenue_period": list(_revenue_period(today, months)),
        "minimum_liquidity_ratio": _num(ratio),
        "minimum_reserve": _num(reserve),
        "liquidity_status": liquidity_status,
        "monthly_budget": _num(budget),
        "budget_warning_ratio": _num(warning),
        "committed_this_month": _num(committed),
        "budget_status": budget_status,
        "po_approval_threshold": _num(finance.get("purchase_order_approval_threshold")),
        "error": revenue_error,
    }


# ============================================================ documents

def _deliveries(company: str) -> list[dict[str, Any]]:
    rows = _client().get_list("Purchase Order", [
        ["company", "=", company], ["docstatus", "=", 1],
        ["status", "in", ["To Receive and Bill", "To Receive"]]],
        ["name", "supplier", "transaction_date", "schedule_date", "grand_total", "per_received", "status"], 100)
    return sorted(({"name": r.get("name"), "supplier": r.get("supplier"),
                    "transaction_date": r.get("transaction_date"),
                    "schedule_date": r.get("schedule_date"), "grand_total": _num(r.get("grand_total")),
                    "per_received": _num(r.get("per_received")) or 0} for r in rows),
                  key=lambda r: (r["schedule_date"] or "", r["name"] or ""))


def _sales(company: str) -> list[dict[str, Any]]:
    rows = _client().get_list("Sales Order", [
        ["company", "=", company], ["docstatus", "=", 1],
        ["status", "in", ["To Deliver and Bill", "To Deliver", "To Bill"]]],
        ["name", "customer", "delivery_date", "grand_total", "per_delivered", "per_billed", "status"], 100)
    return sorted(({"name": r.get("name"), "customer": r.get("customer"),
                    "delivery_date": r.get("delivery_date"), "grand_total": _num(r.get("grand_total")),
                    "per_delivered": _num(r.get("per_delivered")) or 0,
                    "per_billed": _num(r.get("per_billed")) or 0, "status": r.get("status")} for r in rows),
                  key=lambda r: (r["delivery_date"] or "", r["name"] or ""))


def _weights(source, codes: list[str]) -> dict[str, Decimal]:
    """kg per stock unit; an item without a valid weight is left out (shown as missing)."""
    try:
        return source.item_weights(codes)
    except Exception:
        weights = {}
        for code in codes:
            try:
                weights.update(source.item_weights([code]))
            except Exception:
                pass
        return weights


def _delivery_trips(company: str, rules: dict[str, Any]) -> dict[str, Any]:
    """
    Outgoing deliveries per day: one vehicle, one trip a day (policy/rules.yaml
    logistics.outbound). Same weights as the capacity rule (Governance/
    rule_context.py: remaining qty x Item.weight_per_unit per delivery date),
    so the twin shows what the governance decides on.
    """
    from Governance.rule_context import sales_order_delivery_weights

    outbound = (rules.get("logistics") or {}).get("outbound") or {}
    capacity = _num(outbound.get("maximum_daily_delivery_weight_kg"))
    source = _source()
    orders = source.open_sales_orders(company)
    codes = sorted({i.get("item_code") for o in orders for i in o.get("items") or [] if i.get("item_code")})
    weights = _weights(source, codes)

    days: dict[str, dict[str, Any]] = {}
    for order in orders:
        entry = {"name": order.get("name"), "customer": order.get("customer"),
                 "grand_total": _num(order.get("grand_total"))}
        try:
            per_day = sales_order_delivery_weights(order, weights)
        except Exception as exc:                       # e.g. an item without weight
            day = str(order.get("delivery_date") or "")
            trip = days.setdefault(day, {"date": day or None, "orders": [], "weight_kg": 0.0, "missing": []})
            trip["orders"].append({**entry, "weight_kg": None})
            trip["missing"].append(f"{order.get('name')}: {exc}")
            continue
        for day, kg in per_day.items():
            trip = days.setdefault(day, {"date": day, "orders": [], "weight_kg": 0.0, "missing": []})
            trip["orders"].append({**entry, "weight_kg": _num(kg)})
            trip["weight_kg"] += float(kg)

    trips = []
    for day in sorted(days):
        trip = days[day]
        weight = round(trip["weight_kg"], 2)
        if trip["missing"]:
            status = "unknown"
        elif capacity and weight > capacity:
            status = "bad"
        elif capacity and weight >= 0.8 * capacity:
            status = "warn"
        else:
            status = "ok"
        trips.append({**trip, "weight_kg": weight, "capacity_kg": capacity,
                      "free_kg": round(capacity - weight, 2) if capacity is not None else None,
                      "utilisation": round(weight / capacity, 3) if capacity else None, "status": status})
    return {"capacity_kg": capacity, "vehicles": outbound.get("vehicles"),
            "trips_per_vehicle_per_day": outbound.get("trips_per_vehicle_per_day"), "trips": trips}


def _production(company: str) -> list[dict[str, Any]]:
    rows = _client().get_list("Work Order", [
        ["company", "=", company], ["docstatus", "=", 1],
        ["status", "not in", ["Completed", "Stopped", "Cancelled", "Closed"]]],
        ["name", "production_item", "item_name", "qty", "produced_qty", "status",
         "planned_start_date", "stock_uom"], 50)
    return [{"name": r.get("name"), "item_code": r.get("production_item"),
             "item_name": r.get("item_name") or r.get("production_item"),
             "qty": _num(r.get("qty")), "produced_qty": _num(r.get("produced_qty")) or 0,
             "uom": r.get("stock_uom"), "status": r.get("status"),
             "planned_start_date": _iso(r.get("planned_start_date"))} for r in rows]


def _customers() -> int:
    return _client().get_count("Customer", [["disabled", "=", 0]])


# ============================================================ agent + events

def _agent() -> dict[str, Any]:
    from autonomy import kill_switch

    try:
        control = kill_switch.get_control()
        stopped, reason = control.stopped, control.reason
    except Exception:
        stopped, reason = None, None
    goals = [{"process_id": str(r[0]), "name": r[1], "goal_key": r[2], "created_at": _iso(r[3]),
              "autonomy_level": r[4]}
             for r in _db().execute(
                 f"SELECT id, name, goal_key, {column('process_list')}, autonomy_level FROM public.process_list "
                 "WHERE origin = 'goal' AND goal_resolved_at IS NULL ORDER BY created_at DESC LIMIT 20") or []]
    return {"stopped": stopped, "stop_reason": reason, "open_goals": goals,
            "goal_autonomy_level": os.getenv("GOAL_AUTONOMY_LEVEL", "L1")}


def _events() -> list[dict[str, Any]]:
    from services.process_service import started_by

    db = _db()
    events = [{"at": _iso(r[3]), "kind": "process", "process_id": str(r[0]),
               "started_by": started_by(r[2]), "origin": r[2] or "unknown", "text": r[1]}
              for r in db.execute(
                  f"SELECT id, name, origin, {column('process_list')} FROM public.process_list "
                  "ORDER BY created_at DESC LIMIT 15") or []]
    from services.dashboard_service import _action_summary
    import json
    for created, pid, tool, decision, description, action in db.execute(
            f"SELECT {column('decision_log')}, process_id, tool, decision, step_description, chosen_action "
            "FROM public.decision_log WHERE risk IS DISTINCT FROM 'read' "
            "ORDER BY created_at DESC LIMIT 15") or []:
        if isinstance(action, str):
            try:
                action = json.loads(action)
            except ValueError:
                action = None
        events.append({"at": _iso(created), "kind": "decision", "process_id": str(pid) if pid else None,
                       "decision": decision, "text": description or _action_summary(action) or tool})
    events.sort(key=lambda e: e["at"] or "", reverse=True)
    return events[:MAX_EVENTS]


# ============================================================ snapshot

def _guard(name: str, function: Callable[[], Any], errors: dict[str, str], default: Any) -> Any:
    try:
        return function()
    except Exception as exc:
        errors[name] = f"{type(exc).__name__}: {exc}"
        return default


@ttl_cache(CACHE_SECONDS)
def snapshot() -> dict[str, Any]:
    from policy.loader import load_rules

    company = _company()
    errors: dict[str, str] = {}
    rules = _guard("rules", load_rules, errors, {})

    parts = {
        "materials": (lambda: _materials(company, rules), []),
        "finance": (lambda: _finance(company, rules), None),
        "deliveries": (lambda: _deliveries(company), []),
        "sales": (lambda: _sales(company), []),
        "delivery_trips": (lambda: _delivery_trips(company, rules), None),
        "production": (lambda: _production(company), []),
        "customers": (_customers, None),
        "agent": (_agent, None),
        "events": (_events, []),
    }
    values = pmap(lambda item: _guard(item[0], item[1][0], errors, item[1][1]), list(parts.items()))
    data = dict(zip(parts, values))
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        # business time (simulated clock, config/clock.py): "today" for due dates
        "business_now": clock.local().isoformat(),
        "business_today": clock.today().isoformat(),
        "simulated": clock.sim_enabled(),
        "company": company,
        "mission": " ".join(str(rules.get("mission") or "").split()),
        "goal_priorities": rules.get("goal_priorities") or [],
        **data,
        "errors": errors,
    }
