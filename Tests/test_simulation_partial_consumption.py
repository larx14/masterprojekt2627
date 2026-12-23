from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from simulation import consumption_runner as runner


WAREHOUSE = "Raw Materials Store - MP"

DUE_AT = datetime(
    2026, 12, 23, 22, 59, 59,
    tzinfo=timezone.utc,
)


@pytest.fixture
def environment(monkeypatch):

    event = {
        "run_id": "run-001",
        "event_id": "consumption-RM-004",
        "event_type": "material_consumption",
        "company": "Masterprojekt",
        "item_code": "RM-004",
        "quantity": Decimal("26"),
        "stock_uom": "Kg",
        "due_at": DUE_AT,
    }

    state = {
        "available_qty": Decimal("26"),
        "documents": {},
        "existing_stock_entry": False,
        "existing_history": False,
    }

    client = Mock()

    def get_doc(doctype, name):

        if doctype == "Item":

            return {
                "name": name,
                "disabled": 0,
                "is_stock_item": 1,
                "has_batch_no": 0,
                "has_serial_no": 0,
                "stock_uom": "Kg",
            }

        if doctype == "Warehouse":

            return {
                "name": name,
                "company": "Masterprojekt",
                "is_group": 0,
                "disabled": 0,
            }

        return deepcopy(
            state["documents"].get(
                (doctype, name)
            )
        )

    def get_list(
        doctype,
        filters,
        fields,
        limit,
    ):

        if doctype == "Bin":

            return [{
                "item_code": "RM-004",
                "warehouse": WAREHOUSE,
                "actual_qty": state["available_qty"],
            }]

        if (
            doctype == "Stock Entry"
            and state["existing_stock_entry"]
        ):

            return [{"name": "EXISTING-STOCK-ENTRY"}]

        if (
            doctype == "Daily Material Consumption"
            and state["existing_history"]
        ):

            return [{"name": "EXISTING-HISTORY"}]

        return []

    def create_doc(doctype, data):

        document = deepcopy(data)

        if doctype == "Stock Entry":

            name = "STOCK-001"

            document["docstatus"] = 0

        else:

            name = document["history_key"]

        document["name"] = name

        state["documents"][
            (doctype, name)
        ] = document

        return deepcopy(document)

    def submit_doc(doctype, name):

        document = state["documents"][
            (doctype, name)
        ]

        document["docstatus"] = 1

        return deepcopy(document)

    client.get_doc.side_effect = get_doc
    client.get_list.side_effect = get_list
    client.create_doc.side_effect = create_doc
    client.submit_doc.side_effect = submit_doc

    monkeypatch.setattr(
        runner,
        "ensure_writes_allowed",
        lambda: DUE_AT + timedelta(hours=1),
    )

    monkeypatch.setattr(
        runner,
        "claim_next_event",
        Mock(return_value=event),
    )

    monkeypatch.setattr(
        runner,
        "finish_event",
        Mock(return_value=True),
    )

    return {
        "client": client,
        "state": state,
        "event": event,
    }

def execute(
    environment,
    *,
    allow_partial=True,
):

    return runner.run_one_consumption(
        "run-001",
        warehouse=WAREHOUSE,
        client=environment["client"],
        allow_partial=allow_partial,
    )

def test_full_consumption(environment):

    result = execute(environment)

    assert result["status"] == "applied"

    allocation = result["result"]["allocation"]

    assert Decimal(
        allocation["consumed_qty"]
    ) == Decimal("26")

    assert Decimal(
        allocation["unmet_qty"]
    ) == Decimal("0")

    assert allocation["shortage"] is False

    assert (
        result["result"]["stock_entry_submitted"]
        is True
    )

    assert (
        result["result"]["history_verified"]
        is True
    )

    environment[
        "client"
    ].submit_doc.assert_called_once()

def test_partial_consumption(environment):

    environment["state"]["available_qty"] = (
        Decimal("2.693")
    )

    result = execute(environment)

    assert result["status"] == "applied"

    allocation = result["result"]["allocation"]

    assert Decimal(
        allocation["requested_qty"]
    ) == Decimal("26")

    assert Decimal(
        allocation["consumed_qty"]
    ) == Decimal("2.693")

    assert Decimal(
        allocation["unmet_qty"]
    ) == Decimal("23.307")

    assert allocation["shortage"] is True

    documents = environment["state"]["documents"]

    stock_entry = documents[
        ("Stock Entry", "STOCK-001")
    ]

    assert stock_entry["docstatus"] == 1

    assert Decimal(
        str(stock_entry["items"][0]["qty"])
    ) == Decimal("2.693")

    history_name = result["result"][
        "history_document"
    ]

    history = documents[
        ("Daily Material Consumption", history_name)
    ]

    assert Decimal(
        str(history["consumed_qty"])
    ) == Decimal("2.693")

def test_zero_stock(environment):

    environment["state"]["available_qty"] = (
        Decimal("0")
    )

    result = execute(environment)

    assert result["status"] == "applied"

    allocation = result["result"]["allocation"]

    assert Decimal(
        allocation["consumed_qty"]
    ) == Decimal("0")

    assert Decimal(
        allocation["unmet_qty"]
    ) == Decimal("26")

    assert allocation["stockout"] is True

    assert result["result"]["stock_entry_skipped"] is True

    client = environment["client"]

    client.submit_doc.assert_not_called()

    # Only the daily history document is created.
    assert client.create_doc.call_count == 1

    doctype, payload = (
        client.create_doc.call_args.args
    )

    assert doctype == "Daily Material Consumption"

    assert payload["consumed_qty"] == 0

def test_partial_consumption_disabled(environment):

    environment["state"]["available_qty"] = (
        Decimal("2.693")
    )

    result = execute(
        environment,
        allow_partial=False,
    )

    assert result["status"] == "failed"

    assert "Insufficient stock" in result["error"]

    environment[
        "client"
    ].create_doc.assert_not_called()

@pytest.mark.parametrize(
    "existing_document",
    [
        "existing_stock_entry",
        "existing_history",
    ],
)
def test_existing_document_with_zero_stock(
    environment,
    existing_document,
):

    environment["state"]["available_qty"] = (
        Decimal("0")
    )

    environment["state"][existing_document] = True

    result = execute(environment)

    assert result["status"] == "uncertain"

    environment[
        "client"
    ].create_doc.assert_not_called()

    environment[
        "client"
    ].submit_doc.assert_not_called()

def test_zero_consumption_history_failure(environment):

    environment["state"]["available_qty"] = (
        Decimal("0")
    )

    environment[
        "client"
    ].create_doc.side_effect = TimeoutError(
        "ERPNext request timed out."
    )

    result = execute(environment)

    assert result["status"] == "uncertain"

    assert "TimeoutError" in result["error"]

    environment[
        "client"
    ].submit_doc.assert_not_called()

    assert (
        runner.finish_event.call_args.kwargs["status"]
        == "uncertain"
    )

def test_negative_stock_rejected(environment):

    environment["state"]["available_qty"] = (
        Decimal("-10")
    )

    result = execute(environment)

    assert result["status"] == "failed"

    environment[
        "client"
    ].create_doc.assert_not_called()

def test_partial_stock_submission_failure(environment):

    environment["state"]["available_qty"] = (
        Decimal("2.693")
    )

    environment[
        "client"
    ].submit_doc.side_effect = TimeoutError(
        "Stock entry submission timed out."
    )

    result = execute(environment)

    assert result["status"] == "uncertain"

    assert "stock_entry" in result["result"]

    assert "history_document" not in result["result"]

    assert (
        runner.finish_event.call_args.kwargs["status"]
        == "uncertain"
    )

