from datetime import datetime
from decimal import Decimal
from unittest.mock import Mock

import pytest

from simulation import consumption_runner as runner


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
def dependencies(monkeypatch, event):

    client = Mock()

    guard = Mock(
        return_value=event["due_at"]
    )

    claim = Mock(return_value=event)
    finish = Mock(return_value=True)

    prepare = Mock(
        return_value={
            "company": "Masterprojekt",
            "remarks": "simulation:test",
            "items": [],
        }
    )

    existing = Mock()

    monkeypatch.setattr(
        runner,
        "ensure_writes_allowed",
        guard,
    )

    monkeypatch.setattr(
        runner,
        "claim_next_event",
        claim,
    )

    monkeypatch.setattr(
        runner,
        "finish_event",
        finish,
    )

    monkeypatch.setattr(
        runner,
        "prepare_material_issue",
        prepare,
    )

    monkeypatch.setattr(
        runner,
        "check_existing_documents",
        existing,
    )

    monkeypatch.setattr(
        runner,
        "validate_stock_entry",
        Mock(),
    )

    monkeypatch.setattr(
        runner,
        "validate_history_record",
        Mock(),
    )

    client.create_doc.side_effect = [
        {"name": "STE-TEST-001"},
        {"name": "CONS-TEST-001"},
    ]

    return {
        "client": client,
        "guard": guard,
        "claim": claim,
        "finish": finish,
        "prepare": prepare,
        "existing": existing,
    }


def execute(dependencies):

    return runner.run_one_consumption(
        "simulation-run-001",
        warehouse="Raw Materials Store - MP",
        client=dependencies["client"],
    )


def test_successful_consumption(dependencies):

    result = execute(dependencies)

    assert result["status"] == "applied"

    assert result["result"]["stock_entry"] == (
        "STE-TEST-001"
    )

    client = dependencies["client"]

    assert client.create_doc.call_count == 2

    client.submit_doc.assert_called_once_with(
        "Stock Entry",
        "STE-TEST-001",
    )

    assert (
        dependencies["finish"]
        .call_args.kwargs["status"]
        == "applied"
    )


def test_no_due_event(dependencies):

    dependencies["claim"].return_value = None

    result = execute(dependencies)

    assert result["status"] == "idle"

    dependencies[
        "client"
    ].create_doc.assert_not_called()

    dependencies[
        "finish"
    ].assert_not_called()


def test_preparation_failure(dependencies):

    dependencies["prepare"].side_effect = (
        ValueError("Insufficient stock")
    )

    result = execute(dependencies)

    assert result["status"] == "failed"

    dependencies[
        "client"
    ].create_doc.assert_not_called()


def test_existing_document(dependencies):

    dependencies["existing"].side_effect = (
        runner.ExistingSimulationData(
            "Stock entry already exists."
        )
    )

    result = execute(dependencies)

    assert result["status"] == "uncertain"

    dependencies[
        "client"
    ].create_doc.assert_not_called()


def test_create_timeout(dependencies):

    dependencies[
        "client"
    ].create_doc.side_effect = TimeoutError(
        "ERPNext timeout"
    )

    result = execute(dependencies)

    assert result["status"] == "uncertain"

    dependencies[
        "client"
    ].submit_doc.assert_not_called()


def test_submit_timeout(dependencies):

    dependencies[
        "client"
    ].submit_doc.side_effect = TimeoutError(
        "ERPNext timeout"
    )

    result = execute(dependencies)

    assert result["status"] == "uncertain"

    assert result["result"]["stock_entry"] == (
        "STE-TEST-001"
    )

    assert (
        dependencies["client"].create_doc.call_count
        == 1
    )


def test_history_write_failure(dependencies):

    dependencies[
        "client"
    ].create_doc.side_effect = [
        {"name": "STE-TEST-001"},
        TimeoutError("History write timed out"),
    ]

    result = execute(dependencies)

    assert result["status"] == "uncertain"

    assert (
        result["result"]["stock_entry_submitted"]
        is True
    )


def test_disabled_simulation(dependencies):

    dependencies["guard"].side_effect = (
        RuntimeError(
            "Simulation writes are disabled."
        )
    )

    with pytest.raises(RuntimeError):

        execute(dependencies)

    dependencies[
        "claim"
    ].assert_not_called()

    dependencies[
        "client"
    ].create_doc.assert_not_called()


def test_result_not_saved(dependencies):

    dependencies["finish"].return_value = False

    with pytest.raises(
        RuntimeError,
        match="Manual reconciliation",
    ):

        execute(dependencies)