from datetime import date
from decimal import Decimal
from unittest.mock import Mock

import pytest

from autonomy.forecast_source import load_daily_consumption


START = date(2026, 12, 1)
END = date(2026, 12, 4)


@pytest.fixture
def client():

    client = Mock()

    client.get_doc.return_value = {
        "name": "RM-001",
        "stock_uom": "Kg",
    }

    client.get_list.return_value = [
        {
            "name": "CONS-003",
            "usage_date": "2026-12-03",
            "consumed_qty": 120,
            "stock_uom": "Kg",
        },
        {
            "name": "CONS-001",
            "usage_date": "2026-12-01",
            "consumed_qty": 100,
            "stock_uom": "Kg",
        },
        {
            "name": "CONS-002",
            "usage_date": "2026-12-02",
            "consumed_qty": 110,
            "stock_uom": "Kg",
        },
    ]

    client.get_count.return_value = 3

    return client


def load(client):

    return load_daily_consumption(
        company="Masterprojekt",
        item_code="RM-001",
        start_date=START,
        end_exclusive=END,
        data_source="Simulation",
        client=client,
    )


def test_load_consumption_chronologically(client):

    assert load(client) == [
        Decimal("100"),
        Decimal("110"),
        Decimal("120"),
    ]


def test_correct_erpnext_filters(client):

    load(client)

    client.get_list.assert_called_once_with(
        "Daily Material Consumption",
        [
            ["company", "=", "Masterprojekt"],
            ["item_code", "=", "RM-001"],
            ["usage_date", ">=", "2026-12-01"],
            ["usage_date", "<", "2026-12-04"],
            ["data_source", "=", "Simulation"],
        ],
        [
            "name",
            "usage_date",
            "consumed_qty",
            "stock_uom",
        ],
        0,
    )


def test_missing_day(client):

    client.get_list.return_value.pop()
    client.get_count.return_value = 2

    with pytest.raises(
        LookupError,
        match="Missing consumption record",
    ):
        load(client)


def test_duplicate_day(client):

    client.get_list.return_value[0]["usage_date"] = (
        "2026-12-01"
    )

    with pytest.raises(
        ValueError,
        match="Duplicate consumption record",
    ):
        load(client)


def test_incomplete_erpnext_response(client):

    client.get_count.return_value = 4

    with pytest.raises(
        ValueError,
        match="Incomplete ERPNext",
    ):
        load(client)


def test_inconsistent_stock_uom(client):

    client.get_list.return_value[0]["stock_uom"] = "Gram"

    with pytest.raises(
        ValueError,
        match="Inconsistent stock UOM",
    ):
        load(client)


@pytest.mark.parametrize(
    "quantity",
    [
        -10,
        None,
        "NaN",
        "Infinity",
        True,
        "invalid",
    ],
)
def test_invalid_consumption_quantity(client, quantity):

    client.get_list.return_value[0]["consumed_qty"] = (
        quantity
    )

    with pytest.raises(ValueError):
        load(client)


def test_zero_consumption_is_valid(client):

    client.get_list.return_value[0]["consumed_qty"] = 0

    result = load(client)

    assert result[-1] == Decimal("0")


def test_unknown_item(client):

    client.get_doc.return_value = None

    with pytest.raises(
        LookupError,
        match="Unknown item",
    ):
        load(client)


def test_invalid_date_range(client):

    with pytest.raises(
        ValueError,
        match="Invalid consumption history period",
    ):

        load_daily_consumption(
            company="Masterprojekt",
            item_code="RM-001",
            start_date=END,
            end_exclusive=START,
            data_source="Simulation",
            client=client,
        )


def test_consumption_date_outside_period(client):

    client.get_list.return_value[0]["usage_date"] = (
        "2026-12-04"
    )

    with pytest.raises(
        ValueError,
        match="outside requested period",
    ):
        load(client)


def test_unsupported_data_source(client):

    with pytest.raises(
        ValueError,
        match="Unsupported consumption data source",
    ):

        load_daily_consumption(
            company="Masterprojekt",
            item_code="RM-001",
            start_date=START,
            end_exclusive=END,
            data_source="Unknown",
            client=client,
        )

