from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from config import clock

from autonomy import forecast_repository

from Governance.rule_context import ERPNextSource


NOW = datetime(
    2026, 12, 17, 12, 0,
    tzinfo=timezone.utc,
)


@pytest.fixture
def integration(monkeypatch):

    forecast = {
        "item_code": "RM-001",
        "stock_uom": "Kg",
        "week_start": date(2026, 12, 14),
        "calculated_at": NOW,
        "base_per_day": Decimal("100"),
        "per_day": Decimal("120"),
    }

    loader = Mock(
        return_value={
            "RM-001": forecast,
        }
    )

    monkeypatch.setattr(
        forecast_repository,
        "load_weekly_forecasts",
        loader,
    )

    monkeypatch.setattr(
        clock,
        "now",
        lambda: NOW,
    )

    source = ERPNextSource()

    monkeypatch.setattr(
        source,
        "get_doc",
        Mock(
            return_value={
                "name": "RM-001",
                "stock_uom": "Kg",
            }
        ),
    )

    return source, forecast, loader


def test_forecast_loaded_for_governance(integration):

    source, forecast, loader = integration

    result = source.daily_consumption(
        company="Masterprojekt",
        item_codes=["RM-001"],
    )

    assert result == {
        "RM-001": Decimal("100"),
    }

    loader.assert_called_once_with(
        company="Masterprojekt",
        item_codes=["RM-001"],
        as_of=NOW.date(),
    )


def test_reduced_forecast_used(integration):

    source, forecast, _ = integration

    forecast["per_day"] = Decimal("80")

    assert source.daily_consumption(
        "Masterprojekt",
        ["RM-001"],
    ) == {
        "RM-001": Decimal("80"),
    }


def test_missing_forecast_rejected(integration):

    source, _, loader = integration

    loader.return_value = {}

    with pytest.raises(LookupError):

        source.daily_consumption(
            "Masterprojekt",
            ["RM-001"],
        )


def test_outdated_forecast_rejected(integration):

    source, forecast, _ = integration

    forecast["week_start"] = date(2026, 12, 7)

    with pytest.raises(
        ValueError,
        match="Outdated forecast",
    ):

        source.daily_consumption(
            "Masterprojekt",
            ["RM-001"],
        )


def test_future_forecast_rejected(integration):

    source, forecast, _ = integration

    forecast["calculated_at"] = datetime(
        2026, 12, 18, 12, 0,
        tzinfo=timezone.utc,
    )

    with pytest.raises(
        ValueError,
        match="Future forecast",
    ):

        source.daily_consumption(
            "Masterprojekt",
            ["RM-001"],
        )


def test_forecast_uom_mismatch(integration):

    source, forecast, _ = integration

    forecast["stock_uom"] = "Gram"

    with pytest.raises(
        ValueError,
        match="UOM mismatch",
    ):

        source.daily_consumption(
            "Masterprojekt",
            ["RM-001"],
        )


@pytest.mark.parametrize(
    "consumption",
    [
        Decimal("0"),
        Decimal("-1"),
        Decimal("NaN"),
    ],
)
def test_invalid_forecast_rejected(
    integration,
    consumption,
):

    source, forecast, _ = integration

    forecast["per_day"] = consumption

    with pytest.raises(ValueError):

        source.daily_consumption(
            "Masterprojekt",
            ["RM-001"],
        )