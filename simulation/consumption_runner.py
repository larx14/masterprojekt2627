"""Execute persistent material consumption events."""

import os
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from autonomy import kill_switch
from config import clock

from simulation.consumption import (
    _get_client,
    prepare_material_issue,
    prepare_consumption,
    simulation_reference,
)
from simulation.repository import (
    claim_next_event,
    finish_event,
)
from simulation.seed_consumption_history import (
    history_key,
)


STOCK_DOCTYPE = "Stock Entry"
HISTORY_DOCTYPE = "Daily Material Consumption"


class ExistingSimulationData(Exception):
    """Existing documents require reconciliation."""


def ensure_writes_allowed(
    *,
    allow_running_clock: bool = False,
) -> datetime:  
    """Fail closed unless simulation writes are enabled."""

    if os.getenv(
        "SIMULATION_WRITE_ENABLED",
        "off",
    ).lower() != "on":

        raise RuntimeError(
            "Simulation writes are disabled."
        )

    actual_url = os.getenv(
        "ERPNEXT_URL", ""
    ).rstrip("/")

    expected_url = os.getenv(
        "SIMULATION_ERPNEXT_URL", ""
    ).rstrip("/")

    if (
        not expected_url
        or actual_url != expected_url
    ):

        raise RuntimeError(
            "ERPNext URL does not match the "
            "configured simulation instance."
        )

    if kill_switch.is_stopped():

        raise RuntimeError(
            "Emergency stop is active."
        )

    status = clock.status()

    if (
        not status.get("enabled")
        or not status.get("available")
    ):

        raise RuntimeError(
            "Simulated clock is unavailable."
        )

    # Keep the business time stable during
    # the initial manual integration tests.
    if (
    not allow_running_clock
    and not status.get("paused")
    ):

        raise RuntimeError(
            "Pause the simulated clock before "
            "executing a manual consumption event."
        )

    return datetime.fromisoformat(
        status["now"]
    )


def prepare_history_record(
    event: dict[str, Any],
) -> dict[str, Any]:
    """Build the daily consumption history document."""

    usage_date = clock.local(
        event["due_at"]
    ).date()

    return {
        "history_key": history_key(
            event["company"],
            event["item_code"],
            usage_date,
        ),
        "company": event["company"],
        "item_code": event["item_code"],
        "usage_date": usage_date.isoformat(),
        "consumed_qty": float(event["quantity"]),
        "stock_uom": event["stock_uom"],
        "data_source": "Simulation",
    }


def check_existing_documents(
    payload: dict[str, Any],
    history: dict[str, Any],
    *,
    client,
) -> None:
    """Detect existing simulation documents before writing."""

    existing_stock_entries = client.get_list(
        STOCK_DOCTYPE,
        [
            [
                "company",
                "=",
                payload["company"],
            ],
            [
                "remarks",
                "=",
                payload["remarks"],
            ],
        ],
        [
            "name",
            "docstatus",
            "remarks",
        ],
        0,
    )

    if existing_stock_entries:

        raise ExistingSimulationData(
            "A stock entry already exists for "
            "this simulation event."
        )

    existing_history = client.get_list(
        HISTORY_DOCTYPE,
        [
            ["company", "=", history["company"]],
            ["item_code", "=", history["item_code"]],
            ["usage_date", "=", history["usage_date"]],
            ["data_source", "=", "Simulation"],
        ],
        [
            "name",
            "usage_date",
            "consumed_qty",
        ],
        0,
    )

    if existing_history:

        raise ExistingSimulationData(
            "Consumption history already exists "
            "for this item and date."
        )


def validate_stock_entry(
    document: dict,
    payload: dict,
    *,
    expected_status: int,
) -> None:
    """Verify that the ERPNext document matches the event."""

    if not document:

        raise ValueError(
            "Stock entry could not be verified."
        )

    expected_fields = (
        "company",
        "stock_entry_type",
        "posting_date",
        "remarks",
    )

    for field in expected_fields:

        if document.get(field) != payload[field]:

            raise ValueError(
                f"Unexpected stock entry field: {field}"
            )

    if document.get("docstatus") != expected_status:

        raise ValueError(
            "Unexpected stock entry status."
        )

    items = document.get("items") or []

    if len(items) != 1:

        raise ValueError(
            "Unexpected number of stock entry items."
        )

    expected = payload["items"][0]
    actual = items[0]

    for field in (
        "item_code",
        "s_warehouse",
        "uom",
        "stock_uom",
    ):

        if actual.get(field) != expected[field]:

            raise ValueError(
                f"Unexpected stock entry item field: "
                f"{field}"
            )

    if (
        Decimal(str(actual.get("qty")))
        != Decimal(str(expected["qty"]))
    ):

        raise ValueError(
            "Unexpected material consumption quantity."
        )

    if (
        Decimal(str(actual.get("conversion_factor")))
        != Decimal("1")
    ):

        raise ValueError(
            "Unexpected stock UOM conversion factor."
        )

    if actual.get("t_warehouse"):

        raise ValueError(
            "Material issue must not have a target warehouse."
        )


def validate_history_record(
    document: dict,
    expected: dict,
) -> None:
    """Verify the persisted consumption history."""

    if not document:

        raise ValueError(
            "Consumption history could not be verified."
        )

    if document.get("name") != expected["history_key"]:

        raise ValueError(
            "Unexpected consumption history document name."
        )

    for field in (
        "company",
        "item_code",
        "usage_date",
        "stock_uom",
        "data_source",
    ):

        if document.get(field) != expected[field]:

            raise ValueError(
                f"Unexpected history field: {field}"
            )

    if (
        Decimal(str(document.get("consumed_qty")))
        != Decimal(str(expected["consumed_qty"]))
    ):

        raise ValueError(
            "Unexpected consumption history quantity."
        )

def run_one_consumption(
    run_id: str,
    *,
    warehouse: str,
    client=None,
    db_client=None,
    allow_partial: bool = False,
    automatic_day: date | None = None,
) -> dict[str, Any]:
    """Claim and execute at most one due consumption event."""

    client = _get_client(client)

    def current_business_time() -> datetime:
        """Check that the simulation remains on the expected day."""

        if automatic_day is None:

            return ensure_writes_allowed()

        current = ensure_writes_allowed(
            allow_running_clock=True
        )

        if clock.local(current).date() != automatic_day:

            raise RuntimeError(
                "Business day changed during "
                "automatic consumption."
            )

        return current


    current_at = current_business_time()

    event = claim_next_event(
        run_id,
        current_at=current_at,
        db_client=db_client,
    )

    if event is None:

        return {
            "status": "idle",
            "run_id": run_id,
        }

    event_id = event["event_id"]

    result = {}
    write_started = False
    error = None

    def check_before_write():

        current =  current_business_time()

        if current < event["due_at"]:

            raise RuntimeError(
                "Business time moved before the event."
            )

    try:
        if automatic_day is not None:

                expected_usage_date = (
                    automatic_day - timedelta(days=1)
                )

                event_usage_date = clock.local(
                    event["due_at"]
                ).date()

                if event_usage_date != expected_usage_date:

                    raise ValueError(
                        "Automatic consumption requires "
                        "the previous business day."
                    )

        allocation = None

        # Read-only preparation.
        if allow_partial:

            payload, allocation = prepare_consumption(
                event,
                warehouse=warehouse,
                client=client,
                allow_partial=True,
            )

            result["allocation"] = allocation.as_result()

            history_event = {
                **event,
                "quantity": allocation.consumed_qty,
            }

        else:

            payload = prepare_material_issue(
                event,
                warehouse=warehouse,
                client=client,
            )

            history_event = event

        history = prepare_history_record(
            history_event
        )

        # Check for existing documents even if
        # no stock movement is required.
        reference = (
            payload
            if payload is not None
            else {
                "company": event["company"],
                "remarks": simulation_reference(event),
            }
        )

        check_existing_documents(
            reference,
            history,
            client=client,
        )

        if payload is not None:

            # Create stock entry draft.
            check_before_write()

            write_started = True

            draft = client.create_doc(
                STOCK_DOCTYPE,
                payload,
            )

            stock_entry_name = draft.get("name")

            if not stock_entry_name:
                raise ValueError(
                    "ERPNext returned no stock entry name."
                )

            result["stock_entry"] = stock_entry_name

            draft = client.get_doc(
                STOCK_DOCTYPE,
                stock_entry_name,
            )

            validate_stock_entry(
                draft,
                payload,
                expected_status=0,
            )

            # Submit the stock entry.
            check_before_write()

            client.submit_doc(
                STOCK_DOCTYPE,
                stock_entry_name,
            )

            submitted = client.get_doc(
                STOCK_DOCTYPE,
                stock_entry_name,
            )

            validate_stock_entry(
                submitted,
                payload,
                expected_status=1,
            )

            result["stock_entry_submitted"] = True

        else:

            # No stock available. Record zero consumption
            # without creating a stock movement.
            result["stock_entry_skipped"] = True

            result["stock_entry_submitted"] = False

        # Persist the actual daily consumption,
        # including zero consumption on stockout days.
        check_before_write()

        write_started = True

        history_document = client.create_doc(
            HISTORY_DOCTYPE,
            history,
        )

        result["history_document"] = (
            history_document.get("name")
        )

        persisted_history = client.get_doc(
            HISTORY_DOCTYPE,
            history["history_key"],
        )

        validate_history_record(
            persisted_history,
            history,
        )

        result["history_verified"] = True

        final_status = "applied"

    except ExistingSimulationData as exc:

        final_status = "uncertain"
        error = str(exc)

    except Exception as exc:

        final_status = (
            "uncertain"
            if write_started
            else "failed"
        )

        error = (
            f"{type(exc).__name__}: {exc}"
        )

    saved = finish_event(
        run_id,
        event_id,
        status=final_status,
        result=result,
        error=error,
        db_client=db_client,
    )

    if not saved:

        raise RuntimeError(
            "Simulation event result could not be saved. "
            "Manual reconciliation required."
        )

    return {
        "run_id": run_id,
        "event_id": event_id,
        "status": final_status,
        "result": result,
        "error": error,
    }