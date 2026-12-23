from decimal import Decimal

import pytest

from simulation.shortage import allocate_consumption
def test_sufficient_stock():

    result = allocate_consumption(
        requested_qty=500,
        available_qty=800,
    )

    assert result.requested_qty == Decimal("500")
    assert result.consumed_qty == Decimal("500")
    assert result.unmet_qty == Decimal("0")
    assert result.remaining_stock == Decimal("300")

    assert result.fulfillment_ratio == Decimal("1")
    assert result.shortage is False
    assert result.stockout is False

def test_partial_consumption():

    result = allocate_consumption(
        requested_qty=500,
        available_qty=300,
    )

    assert result.consumed_qty == Decimal("300")
    assert result.unmet_qty == Decimal("200")
    assert result.remaining_stock == Decimal("0")

    assert result.fulfillment_ratio == Decimal("0.6")
    assert result.shortage is True
    assert result.stockout is False

def test_no_stock():

    result = allocate_consumption(
        requested_qty=500,
        available_qty=0,
    )

    assert result.consumed_qty == Decimal("0")
    assert result.unmet_qty == Decimal("500")
    assert result.remaining_stock == Decimal("0")

    assert result.fulfillment_ratio == Decimal("0")
    assert result.shortage is True
    assert result.stockout is True


def test_exact_stock():

    result = allocate_consumption(
        requested_qty=500,
        available_qty=500,
    )

    assert result.consumed_qty == Decimal("500")
    assert result.unmet_qty == Decimal("0")
    assert result.remaining_stock == Decimal("0")
    assert result.shortage is False

def test_fractional_material_shortage():

    result = allocate_consumption(
        requested_qty=26,
        available_qty=2.693,
    )

    assert result.consumed_qty == Decimal("2.693")

    assert result.unmet_qty == Decimal("23.307")

    assert result.remaining_stock == Decimal("0")

    assert result.shortage is True

@pytest.mark.parametrize(
    "quantity",
    [
        0,
        -1,
        None,
        True,
        "NaN",
        "Infinity",
        "invalid",
    ],
)
def test_invalid_requested_quantity(quantity):

    with pytest.raises(ValueError):

        allocate_consumption(
            requested_qty=quantity,
            available_qty=500,
        )

@pytest.mark.parametrize(
    "quantity",
    [
        -1,
        None,
        True,
        "NaN",
        "Infinity",
        "invalid",
    ],
)
def test_invalid_available_quantity(quantity):

    with pytest.raises(ValueError):

        allocate_consumption(
            requested_qty=500,
            available_qty=quantity,
        )

def test_allocation_result():

    result = allocate_consumption(
        requested_qty=26,
        available_qty=2.693,
    )

    data = result.as_result()

    assert data["requested_qty"] == "26"
    assert data["available_qty"] == "2.693"
    assert data["consumed_qty"] == "2.693"
    assert data["unmet_qty"] == "23.307"
    assert data["remaining_stock"] == "0.000"

    assert data["shortage"] is True
    assert data["stockout"] is False

@pytest.mark.parametrize(
    "requested,available",
    [
        (500, 800),
        (500, 300),
        (500, 0),
        (500, 500),
        ("26", "2.693"),
    ],
)
def test_quantity_conservation(
    requested,
    available,
):

    result = allocate_consumption(
        requested_qty=requested,
        available_qty=available,
    )

    assert (
        result.consumed_qty
        + result.unmet_qty
        == result.requested_qty
    )

    assert (
        result.consumed_qty
        + result.remaining_stock
        == result.available_qty
    )

    assert result.remaining_stock >= 0

