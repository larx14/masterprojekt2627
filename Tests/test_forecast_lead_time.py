from datetime import date
from unittest.mock import Mock

import pytest

from autonomy.forecast_lead_time import (
    configured_lead_time,
    historical_lead_times,
    resolve_lead_time,
)


AS_OF = date(2026, 12, 14)


@pytest.mark.parametrize(
    "value, expected",
    [
        (3, 3),
        ("5", 5),
        (0, None),
        (None, None),
        ("", None),
    ],
)
def test_configured_lead_time(value, expected):

    assert configured_lead_time({
        "lead_time_days": value,
    }) == expected


@pytest.mark.parametrize(
    "value",
    [-1, 1.5, True, "NaN", "Infinity"],
)
def test_invalid_configured_lead_time(value):

    with pytest.raises(ValueError):

        configured_lead_time({
            "lead_time_days": value,
        })


def make_order(name="PO-001"):

    return {
        "name": name,
        "company": "Masterprojekt",
        "docstatus": 1,
        "transaction_date": "2026-12-01",
        "items": [
            {
                "name": f"{name}-ITEM",
                "item_code": "RM-001",
                "stock_qty": 100,
                "stock_uom": "Kg",
            },
        ],
    }


def make_receipt(
    quantity,
    posting_date,
    order_name="PO-001",
):

    return {
        "company": "Masterprojekt",
        "docstatus": 1,
        "is_return": 0,
        "posting_date": posting_date,
        "items": [
            {
                "item_code": "RM-001",
                "purchase_order": order_name,
                "purchase_order_item": f"{order_name}-ITEM",
                "stock_qty": quantity,
                "stock_uom": "Kg",
            },
        ],
    }


def test_complete_delivery():

    result = historical_lead_times(
        receipts=[
            make_receipt(100, "2026-12-04")
        ],
        orders={"PO-001": make_order()},
        item_code="RM-001",
        stock_uom="Kg",
        end_exclusive=AS_OF,
    )

    assert result == [3]


def test_partial_deliveries():

    result = historical_lead_times(
        receipts=[
            make_receipt(60, "2026-12-03"),
            make_receipt(40, "2026-12-05"),
        ],
        orders={"PO-001": make_order()},
        item_code="RM-001",
        stock_uom="Kg",
        end_exclusive=AS_OF,
    )

    assert result == [4]


def test_incomplete_delivery_excluded():

    result = historical_lead_times(
        receipts=[
            make_receipt(60, "2026-12-03"),
        ],
        orders={"PO-001": make_order()},
        item_code="RM-001",
        stock_uom="Kg",
        end_exclusive=AS_OF,
    )

    assert result == []


def test_future_receipt_excluded():

    result = historical_lead_times(
        receipts=[
            make_receipt(100, "2026-12-15"),
        ],
        orders={"PO-001": make_order()},
        item_code="RM-001",
        stock_uom="Kg",
        end_exclusive=AS_OF,
    )

    assert result == []


def test_master_data_has_priority():

    client = Mock()

    client.get_doc.return_value = {
        "name": "RM-001",
        "stock_uom": "Kg",
        "lead_time_days": 5,
    }

    result = resolve_lead_time(
        company="Masterprojekt",
        item_code="RM-001",
        as_of=AS_OF,
        client=client,
    )

    assert result.days == 5
    assert result.source == "item_master"
    assert result.sample_count == 0

    client.get_list.assert_not_called()


def test_historical_lead_time():

    client = Mock()

    documents = {
        ("Item", "RM-001"): {
            "stock_uom": "Kg",
            "lead_time_days": 0,
        },
    }

    for index, delivery_date in enumerate(
        [
            "2026-12-03",
            "2026-12-05",
            "2026-12-04",
        ],
        start=1,
    ):

        order_name = f"PO-{index}"
        receipt_name = f"PR-{index}"

        documents[
            ("Purchase Order", order_name)
        ] = make_order(order_name)

        documents[
            ("Purchase Receipt", receipt_name)
        ] = make_receipt(
            100,
            delivery_date,
            order_name,
        )

    client.get_doc.side_effect = (
        lambda doctype, name:
        documents.get((doctype, name))
    )

    client.get_list.return_value = [
        {"name": "PR-1"},
        {"name": "PR-2"},
        {"name": "PR-3"},
    ]

    client.get_count.return_value = 3

    result = resolve_lead_time(
        company="Masterprojekt",
        item_code="RM-001",
        as_of=AS_OF,
        client=client,
    )

    assert result.days == 5
    assert result.sample_count == 3
    assert result.source == "delivery_history"


def test_insufficient_delivery_history():

    client = Mock()

    client.get_doc.return_value = {
        "stock_uom": "Kg",
        "lead_time_days": 0,
    }

    client.get_list.return_value = []
    client.get_count.return_value = 0

    with pytest.raises(
        LookupError,
        match="Insufficient delivery history",
    ):

        resolve_lead_time(
            company="Masterprojekt",
            item_code="RM-001",
            as_of=AS_OF,
            client=client,
        )
        