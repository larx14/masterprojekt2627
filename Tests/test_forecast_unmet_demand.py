from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from autonomy.forecast_source import (
    adjust_history_for_unmet_demand,
)


START = date(2026, 12, 23)
END = date(2026, 12, 26)


def event_row(
    day=23,
    requested="26",
    consumed="2.693",
    unmet="23.307",
    status="applied",
    uom="Kg",
):

    return (
        datetime(
            2026, 12, day, 22, 59, 59,
            tzinfo=timezone.utc,
        ),
        Decimal(requested),
        uom,
        status,
        {
            "history_verified": True,
            "stock_entry_submitted": (
                Decimal(consumed) > 0
            ),
            "stock_entry_skipped": (
                Decimal(consumed) == 0
            ),
            "allocation": {
                "requested_qty": requested,
                "consumed_qty": consumed,
                "unmet_qty": unmet,
            },
        },
    )


def adjust(rows, usage, *, expected_from=None):

    db_client = Mock()
    db_client.execute.return_value = rows

    return adjust_history_for_unmet_demand(
        company="Masterprojekt",
        item_code="RM-004",
        stock_uom="Kg",
        start_date=START,
        end_exclusive=END,
        daily_usage=[
            Decimal(str(value))
            for value in usage
        ],
        expected_from=expected_from,
        db_client=db_client,
    )

def test_unmet_demand_added_to_history():

    result = adjust(
        rows=[event_row()],
        usage=["2.693", "25", "27"],
    )

    assert result == [
        Decimal("26"),
        Decimal("25"),
        Decimal("27"),
    ]

def test_stockout_does_not_reduce_demand():

    result = adjust(
        rows=[
            event_row(
                requested="26",
                consumed="0",
                unmet="26",
            )
        ],
        usage=["0", "25", "27"],
    )

    assert result[0] == Decimal("26")

def test_full_consumption_unchanged():

    result = adjust(
        rows=[
            event_row(
                requested="26",
                consumed="26",
                unmet="0",
            )
        ],
        usage=["26", "25", "27"],
    )

    assert result == [
        Decimal("26"),
        Decimal("25"),
        Decimal("27"),
    ]

def test_legacy_history_unchanged():

    result = adjust(
        rows=[],
        usage=["24", "25", "27"],
    )

    assert result == [
        Decimal("24"),
        Decimal("25"),
        Decimal("27"),
    ]

@pytest.mark.parametrize(
    "status",
    [
        "pending",
        "running",
        "failed",
        "uncertain",
    ],
)
def test_unfinished_simulation_rejected(status):

    with pytest.raises(
        ValueError,
        match="not applied",
    ):

        adjust(
            rows=[
                event_row(status=status)
            ],
            usage=["2.693", "25", "27"],
        )

def test_erpnext_consumption_mismatch():

    with pytest.raises(
        ValueError,
        match="ERPNext consumption differs",
    ):

        adjust(
            rows=[event_row()],
            usage=["10", "25", "27"],
        )

def test_invalid_allocation_rejected():

    with pytest.raises(
        ValueError,
        match="Inconsistent consumption allocation",
    ):

        adjust(
            rows=[
                event_row(
                    consumed="10",
                    unmet="10",
                )
            ],
            usage=["10", "25", "27"],
        )

def test_duplicate_simulation_day_rejected():

    with pytest.raises(
        ValueError,
        match="Duplicate daily simulation event",
    ):

        adjust(
            rows=[
                event_row(),
                event_row(),
            ],
            usage=["2.693", "25", "27"],
        )

def test_simulation_uom_mismatch():

    with pytest.raises(
        ValueError,
        match="stock UOM mismatch",
    ):

        adjust(
            rows=[
                event_row(uom="Nos")
            ],
            usage=["2.693", "25", "27"],
        )

def test_missing_daily_simulation_event():

    with pytest.raises(
        LookupError,
        match="Missing daily simulation event",
    ):

        adjust(
            rows=[event_row()],
            usage=["2.693", "25", "27"],
            expected_from=START,
        )

def test_complete_daily_simulation():

    result = adjust(
        rows=[
            event_row(
                day=23,
                requested="26",
                consumed="2.693",
                unmet="23.307",
            ),
            event_row(
                day=24,
                requested="28",
                consumed="0",
                unmet="28",
            ),
            event_row(
                day=25,
                requested="27",
                consumed="27",
                unmet="0",
            ),
        ],
        usage=["2.693", "0", "27"],
        expected_from=START,
    )

    assert result == [
        Decimal("26"),
        Decimal("28"),
        Decimal("27"),
    ]

def test_unverified_history_rejected():

    row = event_row()

    row[4]["history_verified"] = False

    with pytest.raises(
        ValueError,
        match="history was not verified",
    ):

        adjust(
            rows=[row],
            usage=["2.693", "25", "27"],
        )

def test_unsubmitted_material_issue_rejected():

    row = event_row()

    row[4]["stock_entry_submitted"] = False

    with pytest.raises(
        ValueError,
        match="Material consumption was not submitted",
    ):

        adjust(
            rows=[row],
            usage=["2.693", "25", "27"],
        )

@pytest.mark.parametrize(
    "data_source, enabled, expected",
    [
        ("Simulation", "on", Decimal("26")),
        ("Simulation", "off", Decimal("2")),
        ("Actual", "on", Decimal("2")),
    ],
)
def test_forecast_context_uses_correct_history(
    monkeypatch,
    data_source,
    enabled,
    expected,
):

    from autonomy import forecast_context

    monkeypatch.setenv(
        "FORECAST_INCLUDE_UNMET_DEMAND",
        enabled,
    )

    monkeypatch.setenv(
        "SIMULATION_START_DATE",
        "2026-12-23",
    )

    client = Mock()

    client.get_doc.return_value = {
        "name": "RM-004",
        "item_name": "Test Material",
        "stock_uom": "Kg",
    }

    monkeypatch.setattr(
        forecast_context,
        "load_daily_consumption",
        Mock(
            return_value=[Decimal("2")] * 56
        ),
    )

    correction = Mock(
        return_value=[Decimal("26")] * 56
    )

    monkeypatch.setattr(
        forecast_context,
        "adjust_history_for_unmet_demand",
        correction,
    )

    monkeypatch.setattr(
        forecast_context,
        "load_calendar_context",
        Mock(return_value=[]),
    )

    context = forecast_context.build_forecast_context(
        company="Masterprojekt",
        item_code="RM-004",
        week_start=date(2026, 12, 28),
        as_of=date(2026, 12, 28),
        data_source=data_source,
        client=client,
    )

    assert context.baseline_per_day == expected

    should_correct = (
        enabled == "on"
        and data_source == "Simulation"
    )

    assert context.includes_unmet_demand == should_correct

    if should_correct:

        correction.assert_called_once()

        assert (
            context.to_prompt_data()[
                "historical_quantity_basis"
            ]
            == "material_demand_including_unmet_demand"
        )

    else:

        correction.assert_not_called()

