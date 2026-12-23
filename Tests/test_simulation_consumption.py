from datetime import datetime
from decimal import Decimal
from unittest.mock import Mock

import pytest

from simulation.consumption import (
    prepare_material_issue,
)


WAREHOUSE = "Raw Materials Store - MP"


@pytest.fixture
def event():

    return {
        "run_id": "simulation-run-001",
        "event_id": "consumption-001",
        "event_type": "material_consumption",
        "company": "Masterprojekt",
        "item_code": "RM-001",
        "quantity": Decimal("500"),
        "stock_uom": "Kg",
        "due_at": datetime.fromisoformat(
            "2026-12-22T08:00:00+01:00"
        ),
    }


@pytest.fixture
def item():

    return {
        "name": "RM-001",
        "stock_uom": "Kg",
        "is_stock_item": 1,
        "has_batch_no": 0,
        "has_serial_no": 0,
        "disabled": 0,
    }


@pytest.fixture
def warehouse():

    return {
        "name": WAREHOUSE,
        "company": "Masterprojekt",
        "is_group": 0,
        "disabled": 0,
    }


@pytest.fixture
def client(item, warehouse):

    client = Mock()

    def get_doc(doctype, name):

        if doctype == "Item":
            return item

        if doctype == "Warehouse":
            return warehouse

        return None

    client.get_doc.side_effect = get_doc

    client.get_list.return_value = [
        {
            "item_code": "RM-001",
            "warehouse": WAREHOUSE,
            "actual_qty": 3000,
        }
    ]

    return client


def test_prepare_material_issue(
    event,
    client,
):

    result = prepare_material_issue(
        event,
        warehouse=WAREHOUSE,
        client=client,
    )

    assert result["stock_entry_type"] == (
        "Material Issue"
    )

    assert result["company"] == "Masterprojekt"

    assert result["items"][0]["qty"] == 500

    assert result["items"][0]["s_warehouse"] == (
        WAREHOUSE
    )

    assert result["items"][0]["item_code"] == (
        "RM-001"
    )

    assert result["posting_date"] == "2026-12-22"

    assert result["posting_time"] == "08:00:00"

    assert result["remarks"] == (
        "simulation:simulation-run-001:"
        "consumption-001"
    )

    client.create_doc.assert_not_called()
    client.submit_doc.assert_not_called()


def test_insufficient_stock(
    event,
    client,
):

    client.get_list.return_value[0][
        "actual_qty"
    ] = 100

    with pytest.raises(
        ValueError,
        match="Insufficient stock",
    ):

        prepare_material_issue(
            event,
            warehouse=WAREHOUSE,
            client=client,
        )


def test_wrong_stock_uom(
    event,
    client,
):

    event["stock_uom"] = "Nos"

    with pytest.raises(
        ValueError,
        match="Stock UOM mismatch",
    ):

        prepare_material_issue(
            event,
            warehouse=WAREHOUSE,
            client=client,
        )


def test_unknown_item(
    event,
    client,
):

    client.get_doc.side_effect = None
    client.get_doc.return_value = None

    with pytest.raises(
        LookupError,
        match="Unknown item",
    ):

        prepare_material_issue(
            event,
            warehouse=WAREHOUSE,
            client=client,
        )


def test_wrong_warehouse_company(
    event,
    client,
    warehouse,
):

    warehouse["company"] = "Other Company"

    with pytest.raises(
        ValueError,
        match="another company",
    ):

        prepare_material_issue(
            event,
            warehouse=WAREHOUSE,
            client=client,
        )


@pytest.mark.parametrize(
    "quantity",
    [
        0,
        -500,
        "NaN",
        "Infinity",
    ],
)
def test_invalid_quantity(
    event,
    client,
    quantity,
):

    event["quantity"] = quantity

    with pytest.raises(ValueError):

        prepare_material_issue(
            event,
            warehouse=WAREHOUSE,
            client=client,
        )


def test_batch_item_rejected(
    event,
    client,
    item,
):

    item["has_batch_no"] = 1

    with pytest.raises(
        ValueError,
        match="Batch or serial",
    ):

        prepare_material_issue(
            event,
            warehouse=WAREHOUSE,
            client=client,
        )


def test_group_warehouse_rejected(
    event,
    client,
    warehouse,
):

    warehouse["is_group"] = 1

    with pytest.raises(
        ValueError,
        match="non-group warehouse",
    ):

        prepare_material_issue(
            event,
            warehouse=WAREHOUSE,
            client=client,
        )


def test_missing_inventory_record(
    event,
    client,
):

    client.get_list.return_value = []

    with pytest.raises(
        ValueError,
        match="inventory record",
    ):

        prepare_material_issue(
            event,
            warehouse=WAREHOUSE,
            client=client,
        )


def test_invalid_timestamp(
    event,
    client,
):

    event["due_at"] = (
        event["due_at"].replace(tzinfo=None)
    )

    with pytest.raises(
        ValueError,
        match="timezone-aware",
    ):

        prepare_material_issue(
            event,
            warehouse=WAREHOUSE,
            client=client,
        )