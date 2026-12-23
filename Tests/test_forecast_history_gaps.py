"""Tests for explicitly documented simulation history gaps."""

from datetime import date, datetime
from decimal import Decimal

import pytest

from config import clock

from autonomy.forecast_source import (
    load_daily_consumption,
    adjust_history_for_unmet_demand,
)

from autonomy.forecast_context import (
    build_historical_gap_estimates,
)


DAY = date(2026, 12, 24)
END = date(2026, 12, 25)
SIMULATION_START = date(2026, 12, 28)


class FakeERPNext:

    def __init__(self, rows=None):
        self.rows = rows or []

    def get_doc(self, doctype, name):
        return {"stock_uom": "Kg"}

    def get_list(
        self,
        doctype,
        filters,
        fields,
        limit,
    ):
        return self.rows

    def get_count(self, doctype, filters):
        return len(self.rows)


class FakeDB:

    def __init__(self, rows):
        self.rows = rows

    def execute(self, query, params):
        return self.rows


def test_documented_missing_consumption():

    estimated = set()

    result = load_daily_consumption(
        company="Masterprojekt",
        item_code="RM-004",
        start_date=DAY,
        end_exclusive=END,
        data_source="Simulation",
        client=FakeERPNext(),
        missing_estimates={
            DAY: Decimal("27"),
        },
        estimated_used=estimated,
    )

    assert result == [Decimal("27")]
    assert estimated == {DAY}


def test_existing_consumption_has_priority():

    estimated = set()

    client = FakeERPNext([
        {
            "usage_date": DAY.isoformat(),
            "consumed_qty": "2.573",
            "stock_uom": "Kg",
        }
    ])

    result = load_daily_consumption(
        company="Masterprojekt",
        item_code="RM-004",
        start_date=DAY,
        end_exclusive=END,
        data_source="Simulation",
        client=client,
        missing_estimates={
            DAY: Decimal("27"),
        },
        estimated_used=estimated,
    )

    assert result == [Decimal("2.573")]
    assert estimated == set()


def test_undocumented_gap_is_rejected():

    with pytest.raises(
        LookupError,
        match="Missing consumption record",
    ):

        load_daily_consumption(
            company="Masterprojekt",
            item_code="RM-004",
            start_date=DAY,
            end_exclusive=END,
            data_source="Simulation",
            client=FakeERPNext(),
        )


def test_estimates_not_allowed_for_actual_data():

    with pytest.raises(
        ValueError,
        match="only allowed",
    ):

        load_daily_consumption(
            company="Masterprojekt",
            item_code="RM-004",
            start_date=DAY,
            end_exclusive=END,
            data_source="Actual",
            client=FakeERPNext(),
            missing_estimates={
                DAY: Decimal("27"),
            },
        )


@pytest.mark.parametrize(
    "item_code,quantity",
    [
        ("RM-001", "524"),
        ("RM-002", "138"),
        ("RM-004", "27"),
    ],
)
def test_estimates_match_existing_planned_demand(
    monkeypatch,
    item_code,
    quantity,
):

    monkeypatch.setenv(
        "FORECAST_ESTIMATED_GAP_DATES",
        "2026-12-24",
    )

    result = build_historical_gap_estimates(
        item_code=item_code,
        start_date=DAY,
        end_exclusive=END,
        simulation_start=SIMULATION_START,
    )

    assert result == {
        DAY: Decimal(quantity),
    }


def test_active_simulation_gap_is_rejected(
    monkeypatch,
):

    monkeypatch.setenv(
        "FORECAST_ESTIMATED_GAP_DATES",
        "2026-12-28",
    )

    with pytest.raises(
        ValueError,
        match="must precede",
    ):

        build_historical_gap_estimates(
            item_code="RM-004",
            start_date=DAY,
            end_exclusive=END,
            simulation_start=SIMULATION_START,
        )


def test_documented_pending_event():

    database = FakeDB([
        (
            datetime(
                2026, 12, 24, 23, 59, 59,
                tzinfo=clock.TZ,
            ),
            Decimal("27"),
            "Kg",
            "pending",
            None,
        )
    ])

    result = adjust_history_for_unmet_demand(
        company="Masterprojekt",
        item_code="RM-004",
        stock_uom="Kg",
        start_date=DAY,
        end_exclusive=END,
        daily_usage=[Decimal("27")],
        expected_from=SIMULATION_START,
        db_client=database,
        estimated_days={DAY},
    )

    assert result == [Decimal("27")]


@pytest.mark.parametrize(
    "status",
    [
        "running",
        "failed",
        "uncertain",
        "applied",
    ],
)
def test_conflicting_event_rejected(status):

    database = FakeDB([
        (
            datetime(
                2026, 12, 24, 23, 59, 59,
                tzinfo=clock.TZ,
            ),
            Decimal("27"),
            "Kg",
            status,
            None,
        )
    ])

    with pytest.raises(
        ValueError,
        match="conflicts",
    ):

        adjust_history_for_unmet_demand(
            company="Masterprojekt",
            item_code="RM-004",
            stock_uom="Kg",
            start_date=DAY,
            end_exclusive=END,
            daily_usage=[Decimal("27")],
            expected_from=SIMULATION_START,
            db_client=database,
            estimated_days={DAY},
        )


def test_estimate_quantity_mismatch_rejected():

    database = FakeDB([
        (
            datetime(
                2026, 12, 24, 23, 59, 59,
                tzinfo=clock.TZ,
            ),
            Decimal("27"),
            "Kg",
            "pending",
            None,
        )
    ])

    with pytest.raises(
        ValueError,
        match="differs from",
    ):

        adjust_history_for_unmet_demand(
            company="Masterprojekt",
            item_code="RM-004",
            stock_uom="Kg",
            start_date=DAY,
            end_exclusive=END,
            daily_usage=[Decimal("30")],
            expected_from=SIMULATION_START,
            db_client=database,
            estimated_days={DAY},
        )