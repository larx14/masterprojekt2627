from datetime import date

from autonomy.forecast_context import BusinessObservation
from autonomy.forecast_service import prepare_item_forecast


def test_unexpected_business_event():

    company = "Masterprojekt"
    item_code = "RM-001"

    week_start = date(2026, 12, 14)
    as_of = date(2026, 12, 17)

    normal = prepare_item_forecast(
        company=company,
        item_code=item_code,
        week_start=week_start,
        as_of=as_of,
        data_source="Simulation",
    )

    observation = BusinessObservation(
        observation_id="unexpected-event-001",
        source="simulation_production_message",
        source_reference="SCENARIO-001",
        observed_on=as_of,
        description=(
            "Production planning confirms an unexpected "
            "additional customer order. Additional production "
            "requires 250 kg of Wheat Flour Type 550 per day "
            "from December 18 through December 20, 2026. "
            "This demand is additional to the regular production "
            "schedule and is not included in historical consumption."
        ),
    )

    unexpected = prepare_item_forecast(
        company=company,
        item_code=item_code,
        week_start=week_start,
        as_of=as_of,
        data_source="Simulation",
        observations=[observation],
    )

    print("\nNORMAL FORECAST")

    print(f"Baseline: {normal.values.base_per_day:.2f}")
    print(f"Adjustment: {normal.adjustment.factor}")
    print(f"Daily consumption: {normal.values.per_day:.2f}")
    print(f"Reason: {normal.adjustment.reason}")

    print("\nFORECAST AFTER UNEXPECTED EVENT")

    print(f"Baseline: {unexpected.values.base_per_day:.2f}")
    print(f"Adjustment: {unexpected.adjustment.factor}")
    print(f"Daily consumption: {unexpected.values.per_day:.2f}")
    print(f"Reason: {unexpected.adjustment.reason}")
    print(f"Evidence: {unexpected.adjustment.evidence_ids}")
    print(f"Follow-up: {unexpected.adjustment.follow_up}")

    print(
        f"\nChange in daily consumption: "
        f"{unexpected.values.per_day - normal.values.per_day:.2f}"
    )

    assert normal.adjustment.source == "llm"
    assert unexpected.adjustment.source == "llm"

    assert (
        normal.values.base_per_day
        == unexpected.values.base_per_day
    )

    assert (
        "business:unexpected-event-001"
        in unexpected.adjustment.evidence_ids
    )