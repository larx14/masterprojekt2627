from datetime import date
from decimal import Decimal

from autonomy.forecast import calculate_forecast
from autonomy.forecast_context import build_forecast_context
from autonomy.forecast_lead_time import resolve_lead_time
from autonomy.forecast_llm import suggest_adjustment


def test_live_context_aware_forecast():

    company = "Masterprojekt"
    item_code = "RM-001"

    week_start = date(2026, 12, 14)

    context = build_forecast_context(
        company=company,
        item_code=item_code,
        week_start=week_start,
        as_of=date(2026, 12, 17),
        data_source="Simulation",
    )

    lead_time = resolve_lead_time(
        company=company,
        item_code=item_code,
        as_of=week_start,
    )

    baseline = calculate_forecast(
        daily_usage=context.daily_usage,
        lead_time_days=lead_time.days,
    )

    adjustment = suggest_adjustment(context)

    adjusted = calculate_forecast(
        daily_usage=context.daily_usage,
        lead_time_days=lead_time.days,
        adjustment_factor=adjustment.factor,
    )

    print(f"\nItem: {context.item_name}")
    print(f"Item code: {item_code}")
    print(f"Forecast week: {week_start}")
    print(f"Lead time: {lead_time.days} days")

    print("\nStatistical forecast:")
    print(f"Daily consumption: {baseline.per_day:.2f}")
    print(f"Safety stock: {baseline.safety_stock:.2f}")
    print(f"Reorder point: {baseline.reorder_point:.2f}")

    print("\nLLM adjustment:")
    print(f"Source: {adjustment.source}")
    print(f"Factor: {adjustment.factor}")
    print(f"Reason: {adjustment.reason}")
    print(f"Evidence: {adjustment.evidence_ids}")
    print(f"Follow-up: {adjustment.follow_up}")

    print("\nAdjusted forecast:")
    print(f"Daily consumption: {adjusted.per_day:.2f}")
    print(f"Safety stock: {adjusted.safety_stock:.2f}")
    print(f"Reorder point: {adjusted.reorder_point:.2f}")

    assert adjustment.source == "llm"

    assert (
        Decimal("0.75")
        <= adjustment.factor
        <= Decimal("1.50")
    )

    assert adjusted.per_day == (
        baseline.base_per_day * adjustment.factor
    )

    assert adjusted.lead_time_days == baseline.lead_time_days

    assert adjusted.safety_stock == baseline.safety_stock

    assert set(adjustment.evidence_ids).issubset({
        evidence["evidence_id"]
        for evidence in context.evidence
    })