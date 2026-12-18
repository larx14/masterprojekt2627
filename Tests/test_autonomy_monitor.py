from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from config import clock

from autonomy.monitor import (
    evaluate_stock,
    scan_inventory,
)


NOW = datetime(
    2026, 12, 17, 12, 0,
    tzinfo=timezone.utc,
)


@pytest.fixture
def forecast():

    return {
        "week_start": date(2026, 12, 14),
        "calculated_at": NOW,
        "stock_uom": "Kg",
        "per_day": Decimal("100"),
        "safety_stock": Decimal("100"),
        "reorder_point": Decimal("500"),
    }


def evaluate(forecast, actual, ordered):

    return evaluate_stock(
        company="Masterprojekt",
        item_code="RM-001",
        stock_uom="Kg",
        stock={
            "actual_qty": actual,
            "ordered_qty": ordered,
        },
        forecast=forecast,
    )


def test_healthy_inventory(forecast):

    assert evaluate(
        forecast,
        actual=800,
        ordered=0,
    ) is None


def test_replenishment_required(forecast):

    finding = evaluate(
        forecast,
        actual=300,
        ordered=0,
    )

    assert finding is not None

    assert finding.kind == "replenishment_required"

    assert finding.inventory_position == Decimal("300")

    assert finding.goal_key == (
        "stock:Masterprojekt:RM-001"
    )


def test_reorder_point_reached(forecast):

    finding = evaluate(
        forecast,
        actual=500,
        ordered=0,
    )

    assert finding.kind == "replenishment_required"


def test_existing_orders_cover_requirement(forecast):

    finding = evaluate(
        forecast,
        actual=300,
        ordered=400,
    )

    assert finding is None


def test_critical_stock_with_existing_orders(forecast):

    finding = evaluate(
        forecast,
        actual=50,
        ordered=600,
    )

    assert finding.kind == "delivery_review_required"


def test_negative_stock_detected(forecast):

    finding = evaluate(
        forecast,
        actual=-50,
        ordered=0,
    )

    assert finding.kind == "replenishment_required"


def test_invalid_ordered_quantity(forecast):

    with pytest.raises(ValueError):

        evaluate(
            forecast,
            actual=200,
            ordered=-100,
        )


def test_invalid_forecast(forecast):

    forecast["reorder_point"] = Decimal("0")

    with pytest.raises(ValueError):

        evaluate(
            forecast,
            actual=200,
            ordered=0,
        )


@pytest.fixture
def dependencies(monkeypatch, forecast):

    monkeypatch.setattr(
        clock,
        "now",
        lambda: NOW,
    )

    source = Mock()

    source.stock_quantities.return_value = {
        "RM-001": {
            "actual_qty": Decimal("300"),
            "ordered_qty": Decimal("0"),
        },
    }

    source.get_doc.return_value = {
        "name": "RM-001",
        "stock_uom": "Kg",
    }

    loader = Mock(
        return_value={
            "RM-001": forecast,
        },
    )

    return source, loader


def scan(dependencies):

    source, loader = dependencies

    return scan_inventory(
        company="Masterprojekt",
        item_codes=["RM-001"],
        source=source,
        forecast_loader=loader,
    )


def test_complete_inventory_scan(dependencies):

    result = scan(dependencies)

    assert result.successful

    assert len(result.findings) == 1

    assert result.findings[0].kind == (
        "replenishment_required"
    )


def test_missing_forecast(dependencies):

    _, loader = dependencies

    loader.return_value = {}

    result = scan(dependencies)

    assert not result.successful
    assert result.findings == ()
    assert "RM-001" in result.errors


def test_outdated_forecast(dependencies, forecast):

    forecast["week_start"] = date(2026, 12, 7)

    result = scan(dependencies)

    assert not result.successful
    assert result.findings == ()


def test_future_forecast(dependencies, forecast):

    forecast["calculated_at"] = datetime(
        2026, 12, 18, 12, 0,
        tzinfo=timezone.utc,
    )

    result = scan(dependencies)

    assert not result.successful
    assert result.findings == ()


def test_uom_mismatch(dependencies, forecast):

    forecast["stock_uom"] = "Gram"

    result = scan(dependencies)

    assert not result.successful
    assert result.findings == ()


def test_erpnext_unavailable(dependencies):

    source, _ = dependencies

    source.stock_quantities.side_effect = (
        RuntimeError("ERPNext unavailable.")
    )

    result = scan(dependencies)

    assert not result.successful
    assert result.findings == ()
    assert "RM-001" in result.errors