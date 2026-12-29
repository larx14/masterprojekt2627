"""Digital Twin: current state vs. target state, read only (services/twin_service.py)."""

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from services import twin_service
from services.twin_service import material_status

RULES = {
    "mission": "Maintain reliable\n material availability.",
    "goal_priorities": ["supply_availability"],
    "supply": {"max_stock_coverage_days": {"RM-001": 30, "RM-002": 30, "RM-004": 7}},
    "finance": {"currency": "EUR", "monthly_procurement_budget": 15000, "budget_warning_ratio": 0.8,
                "minimum_liquidity_ratio": 0.2, "revenue_reference_months": 3,
                "purchase_order_approval_threshold": 5000},
    "logistics": {"outbound": {"vehicles": 1, "trips_per_vehicle_per_day": 1,
                               "maximum_daily_delivery_weight_kg": 800}},
}

FORECASTS = {
    # position 120 + 0 <= reorder point 150 -> order
    "RM-001": {"stock_uom": "Kg", "per_day": Decimal("20"), "safety_stock": Decimal("60"),
               "reorder_point": Decimal("150"), "lead_time_days": 4, "week_start": date(2026, 12, 14),
               "reason": "Weihnachten", "calculated_at": datetime(2026, 12, 14, tzinfo=timezone.utc)},
    # 400 kg, 7 days max at 10/day = 70 -> over
    "RM-004": {"stock_uom": "Kg", "per_day": Decimal("10"), "safety_stock": Decimal("10"),
               "reorder_point": Decimal("30"), "lead_time_days": 2, "week_start": date(2026, 12, 14),
               "reason": "normal", "calculated_at": datetime(2026, 12, 14, tzinfo=timezone.utc)},
}   # RM-002: no forecast this week


class FakeSource:
    def stock_quantities(self, company, item_codes):
        return {"RM-001": {"actual_qty": Decimal("120"), "ordered_qty": Decimal("0")},
                "RM-002": {"actual_qty": Decimal("50"), "ordered_qty": Decimal("0")},
                "RM-004": {"actual_qty": Decimal("400"), "ordered_qty": Decimal("0")}}

    def get_doc(self, doctype, name):
        return {"item_name": {"RM-001": "Flour", "RM-002": "Sugar", "RM-004": "Butter"}[name],
                "stock_uom": "Kg"}

    def liquid_funds(self, company, as_of):
        return Decimal("20000")

    def open_purchase_liabilities(self, company, as_of):
        return {"PINV-1": Decimal("1000")}

    def unbilled_purchase_commitments(self, company, as_of):
        return {"PO-1": Decimal("500")}

    def sales_revenue(self, company, period_start, period_end):
        return Decimal("90000")                      # 30 000 per month -> reserve 6 000

    def monthly_procurement_commitments(self, company, month_start, month_end, exclude_order=None):
        return Decimal("12500")                      # >= 80 % of 15 000 -> warn

    # Kundenaufträge mit Positionen für die Lieferfahrten
    orders = [
        {"name": "SO-1", "customer": "Bistro", "delivery_date": "2027-01-07", "grand_total": 21,
         "items": [{"item_code": "FG-001", "qty": 100, "delivered_qty": 0, "conversion_factor": 1}]},
        {"name": "SO-2", "customer": "Hotel", "delivery_date": "2027-01-07", "grand_total": 90,
         "items": [{"item_code": "FG-003", "qty": 600, "delivered_qty": 100, "conversion_factor": 1}]},
        {"name": "SO-3", "customer": "Kita", "delivery_date": "2027-01-08", "grand_total": 10,
         "items": [{"item_code": "FG-009", "qty": 5, "delivered_qty": 0, "conversion_factor": 1}]},
    ]
    weights = {"FG-001": Decimal("0.5"), "FG-003": Decimal("1.4")}   # FG-009 ohne Gewicht

    def open_sales_orders(self, company):
        return self.orders

    def item_weights(self, item_codes):
        missing = [c for c in item_codes if c not in self.weights]
        if missing:
            raise LookupError(f"Missing item weights: {missing}.")
        return {c: self.weights[c] for c in item_codes}


class FakeClient:
    def get_list(self, doctype, filters, fields, limit=0):
        return {"Purchase Order": [{"name": "PO-2", "supplier": "Mill", "schedule_date": "2026-12-20",
                                    "grand_total": 300, "per_received": 0}],
                "Sales Order": [{"name": "SO-1", "customer": "Bistro", "delivery_date": "2026-12-19",
                                 "grand_total": 21, "per_delivered": 0, "per_billed": 0}],
                "Work Order": [{"name": "WO-1", "production_item": "FG-001", "item_name": "Roll",
                                "qty": 100, "produced_qty": 40, "status": "In Process"}]}[doctype]

    def get_count(self, doctype, filters):
        return 7


class FakeDb:
    def execute(self, query, params=None):
        q = " ".join(query.split())
        if "origin = 'goal'" in q:
            return [("p-goal", "Review flour replenishment", "stock:Masterprojekt:RM-001",
                     datetime(2026, 12, 19, 8, tzinfo=timezone.utc), "L1")]
        if "FROM public.process_list" in q:
            return [("p-goal", "Review flour replenishment", "goal", datetime(2026, 12, 19, 8, tzinfo=timezone.utc)),
                    ("p-web", "Portal-Bestellung: Bistro", "web", datetime(2026, 12, 19, 7, tzinfo=timezone.utc))]
        if "FROM public.decision_log" in q:
            return [(datetime(2026, 12, 19, 9, tzinfo=timezone.utc), "p-goal", "erp_create", "escalate",
                     "Create purchase order", None)]
        raise AssertionError(q)


@pytest.fixture
def twin(monkeypatch):
    from autonomy import forecast_repository, kill_switch
    from policy import loader

    def forecasts(company, item_codes, as_of):
        missing = [c for c in item_codes if c not in FORECASTS]
        if missing:
            raise LookupError(f"Missing weekly forecasts: {missing}.")
        return {c: FORECASTS[c] for c in item_codes}

    monkeypatch.setattr(twin_service, "_source", lambda: FakeSource())
    monkeypatch.setattr(twin_service, "_client", lambda: FakeClient())
    monkeypatch.setattr(twin_service, "_db", lambda: FakeDb())
    monkeypatch.setattr(forecast_repository, "load_weekly_forecasts", forecasts)
    monkeypatch.setattr(loader, "load_rules", lambda: RULES)
    monkeypatch.setattr(kill_switch, "get_control",
                        lambda: kill_switch.AgentControl(stopped=False, reason="", updated_at=None))
    twin_service.snapshot.cache_clear()
    yield
    twin_service.snapshot.cache_clear()


def test_material_status_follows_the_goal_monitor():
    f = FORECASTS["RM-001"]
    assert material_status(Decimal("120"), Decimal("0"), f, 30) == ("order", "replenishment_required")
    assert material_status(Decimal("100"), Decimal("80"), f, 30) == ("ok", None)       # order on the way
    assert material_status(Decimal("50"), Decimal("200"), f, 30) == ("review", "delivery_review_required")
    assert material_status(Decimal("700"), Decimal("0"), f, 30) == ("over", None)      # > 30 days × 20
    assert material_status(Decimal("700"), Decimal("0"), None, 30) == ("unknown", None)


def test_snapshot_shows_state_and_target(twin):
    data = twin_service.snapshot()
    assert data["errors"] == {} and data["mission"] == "Maintain reliable material availability."

    m = {x["item_code"]: x for x in data["materials"]}
    assert m["RM-001"]["status"] == "order" and m["RM-001"]["reorder_point"] == 150
    assert m["RM-001"]["coverage_days"] == 6 and m["RM-001"]["max_stock"] == 600
    assert m["RM-001"]["item_name"] == "Flour" and m["RM-001"]["forecast_reason"] == "Weihnachten"
    assert m["RM-002"]["status"] == "unknown" and "Missing weekly forecasts" in m["RM-002"]["error"]
    assert m["RM-002"]["actual_qty"] == 50                    # stock is shown without a forecast
    assert m["RM-004"]["status"] == "over"

    f = data["finance"]
    # 20 000 - 1 000 liabilities - 500 commitments
    assert f["projected_liquidity"] == 18500 and f["minimum_reserve"] == 6000
    assert f["liquidity_status"] == "ok" and f["budget_status"] == "warn"
    assert f["committed_this_month"] == 12500

    assert data["deliveries"][0]["name"] == "PO-2" and data["sales"][0]["customer"] == "Bistro"
    assert data["production"][0]["produced_qty"] == 40 and data["customers"] == 7
    assert data["agent"]["stopped"] is False and data["agent"]["open_goals"][0]["goal_key"].endswith("RM-001")
    kinds = [e["kind"] for e in data["events"]]
    assert kinds[0] == "decision" and data["events"][1]["started_by"] == "agent"


def test_a_broken_section_does_not_break_the_page(twin, monkeypatch):
    class Broken(FakeClient):
        def get_list(self, doctype, filters, fields, limit=0):
            raise ConnectionError("ERPNext down")
    monkeypatch.setattr(twin_service, "_client", lambda: Broken())
    data = twin_service.snapshot()
    assert set(data["errors"]) == {"deliveries", "sales", "production"}
    assert data["deliveries"] == [] and data["materials"]          # the rest is there


def test_route_is_registered():
    from api.twin_routes import router
    assert "/twin" in {r.path for r in router.routes}


def test_delivery_trips_sum_the_weight_per_day_like_the_capacity_rule(twin):
    trips = twin_service.snapshot()["delivery_trips"]
    assert trips["capacity_kg"] == 800 and trips["vehicles"] == 1

    day1, day2 = trips["trips"]
    # 100 x 0,5 kg + (600 - 100) x 1,4 kg = 50 + 700 = 750 kg -> über 80 %
    assert day1["date"] == "2027-01-07" and day1["weight_kg"] == 750
    assert day1["free_kg"] == 50 and day1["status"] == "warn"
    assert [o["name"] for o in day1["orders"]] == ["SO-1", "SO-2"]
    assert [o["weight_kg"] for o in day1["orders"]] == [50, 700]
    # Artikel ohne Gewicht: Tag "unknown", der Auftrag steht ohne kg drin
    assert day2["status"] == "unknown" and day2["orders"][0]["weight_kg"] is None
    assert "FG-009" in day2["missing"][0]


def test_an_overbooked_day_is_red(twin, monkeypatch):
    monkeypatch.setattr(FakeSource, "orders", [
        {"name": "SO-9", "customer": "Hotel", "delivery_date": "2027-01-07", "grand_total": 1,
         "items": [{"item_code": "FG-003", "qty": 700, "delivered_qty": 0, "conversion_factor": 1}]}])
    trip = twin_service.snapshot()["delivery_trips"]["trips"][0]
    assert trip["weight_kg"] == 980 and trip["free_kg"] == -180 and trip["status"] == "bad"
