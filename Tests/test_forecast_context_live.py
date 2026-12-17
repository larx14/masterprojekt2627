import json

from config import clock

from autonomy.forecast_context import build_forecast_context
from autonomy.forecast_repository import week_start_for


def test_live_forecast_context():

    today = clock.local().date()

    context = build_forecast_context(
        company="Masterprojekt",
        item_code="RM-001",
        week_start=week_start_for(today),
        as_of=today,
        data_source="Simulation",
    )

    print(
        json.dumps(
            context.to_prompt_data(),
            indent=2,
            ensure_ascii=False,
        )
    )

    assert len(context.daily_usage) == 56

    assert context.baseline_per_day > 0

    history = [
        evidence
        for evidence in context.evidence
        if evidence["source"] == "consumption_history"
    ]

    assert len(history) == 8

    evidence_ids = [
        evidence["evidence_id"]
        for evidence in context.evidence
    ]

    assert len(evidence_ids) == len(set(evidence_ids))
    