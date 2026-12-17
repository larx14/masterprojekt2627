from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from autonomy import forecast_service

from autonomy.forecast_context import ForecastContext
from autonomy.forecast_lead_time import LeadTimeResult
from autonomy.forecast_llm import ForecastAdjustment


WEEK_START = date(2026, 12, 14)

NOW = datetime(
    2026, 12, 17, 12, 0,
    tzinfo=timezone.utc,
)


@pytest.fixture
def dependencies(monkeypatch):

    context = ForecastContext(
        company="Masterprojekt",
        item_code="RM-001",
        item_name="Wheat Flour",
        item_group="Raw Material",
        item_description="",
        stock_uom="Kg",
        as_of=NOW.date(),
        week_start=WEEK_START,
        history_start=date(2026, 10, 19),
        data_source="Simulation",
        daily_usage=(Decimal("100"),) * 56,
        evidence=(),
    )

    context_mock = Mock(return_value=context)

    lead_time_mock = Mock(
        return_value=LeadTimeResult(
            days=5,
            source="item_master",
            sample_count=0,
            reason="Configured lead time: 5 days.",
        )
    )

    adjustment_mock = Mock(
        return_value=ForecastAdjustment(
            factor=Decimal("1.20"),
            reason="Expected demand increase.",
            source="llm",
            evidence_ids=(),
        )
    )

    save_mock = Mock()

    monkeypatch.setattr(
        forecast_service,
        "build_forecast_context",
        context_mock,
    )

    monkeypatch.setattr(
        forecast_service,
        "resolve_lead_time",
        lead_time_mock,
    )

    monkeypatch.setattr(
        forecast_service,
        "suggest_adjustment",
        adjustment_mock,
    )

    monkeypatch.setattr(
        forecast_service,
        "save_forecast",
        save_mock,
    )

    monkeypatch.setattr(
        forecast_service.clock,
        "now",
        lambda: NOW,
    )

    return {
        "context": context_mock,
        "lead_time": lead_time_mock,
        "adjustment": adjustment_mock,
        "save": save_mock,
    }


def refresh(item_codes, persist=False):

    return forecast_service.refresh_forecasts(
        company="Masterprojekt",
        item_codes=item_codes,
        data_source="Simulation",
        persist=persist,
    )


def test_complete_forecast_calculation(dependencies):

    result = refresh(["RM-001"])

    forecast = result.forecasts["RM-001"]

    assert result.successful

    assert forecast.values.base_per_day == Decimal("100")
    assert forecast.values.per_day == Decimal("120")
    assert forecast.values.lead_time_days == 5
    assert forecast.values.reorder_point == Decimal("600")

    assert result.week_start == WEEK_START


def test_dry_run_does_not_save(dependencies):

    result = refresh(
        ["RM-001"],
        persist=False,
    )

    assert result.saved_items == ()

    dependencies["save"].assert_not_called()


def test_forecast_saved(dependencies):

    result = refresh(
        ["RM-001"],
        persist=True,
    )

    assert result.saved_items == ("RM-001",)

    dependencies["save"].assert_called_once()

    kwargs = dependencies["save"].call_args.kwargs

    assert kwargs["company"] == "Masterprojekt"
    assert kwargs["item_code"] == "RM-001"
    assert kwargs["week_start"] == WEEK_START
    assert kwargs["values"].per_day == Decimal("120")
    assert kwargs["calculated_at"] == NOW

    assert "Adjustment source: llm" in kwargs["reason"]


def test_duplicate_items_processed_once(dependencies):

    result = refresh(
        ["RM-001", "RM-001"],
        persist=True,
    )

    assert result.saved_items == ("RM-001",)

    dependencies["context"].assert_called_once()
    dependencies["save"].assert_called_once()


def test_failed_item_is_reported(dependencies):

    dependencies["lead_time"].side_effect = (
        LookupError("Missing lead time.")
    )

    result = refresh(
        ["RM-001"],
        persist=True,
    )

    assert not result.successful
    assert result.forecasts == {}

    assert "RM-001" in result.errors
    assert "Missing lead time" in result.errors["RM-001"]

    dependencies["save"].assert_not_called()


def test_remaining_items_processed_after_failure(dependencies):

    original_context = (
        dependencies["context"].return_value
    )

    from dataclasses import replace

    def load_context(**kwargs):

        return replace(
            original_context,
            item_code=kwargs["item_code"],
        )

    dependencies["context"].side_effect = load_context

    lead_time = (
        dependencies["lead_time"].return_value
    )

    dependencies["lead_time"].side_effect = [
        LookupError("Missing lead time."),
        lead_time,
    ]

    result = refresh(
        ["RM-001", "RM-002"],
        persist=True,
    )

    assert "RM-001" in result.errors
    assert "RM-002" in result.forecasts

    assert result.saved_items == ("RM-002",)


def test_failed_persistence_reported(dependencies):

    dependencies["save"].side_effect = (
        RuntimeError("Database unavailable.")
    )

    result = refresh(
        ["RM-001"],
        persist=True,
    )

    assert not result.successful
    assert result.saved_items == ()
    assert "RM-001" in result.errors


def test_actual_forecast_persistence_not_supported():

    with pytest.raises(
        ValueError,
        match="Only simulation forecasts",
    ):

        forecast_service.refresh_forecasts(
            company="Masterprojekt",
            item_codes=["RM-001"],
            data_source="Actual",
            persist=True,
        )

