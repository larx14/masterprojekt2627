"""Preview scheduled simulation events without side effects."""

import argparse
from datetime import datetime

from simulation.scenario import (
    events_due,
    load_scenario,
)


def main() -> None:

    parser = argparse.ArgumentParser(
        description="Preview business simulation events."
    )

    parser.add_argument(
        "--scenario",
        required=True,
    )

    parser.add_argument(
        "--start",
        required=True,
        type=datetime.fromisoformat,
    )

    parser.add_argument(
        "--previous",
        type=datetime.fromisoformat,
        default=None,
    )

    parser.add_argument(
        "--until",
        required=True,
        type=datetime.fromisoformat,
    )

    args = parser.parse_args()

    scenario = load_scenario(args.scenario)

    previous_at = (
        args.previous
        if args.previous is not None
        else args.start
    )

    events = events_due(
        scenario,
        started_at=args.start,
        previous_at=previous_at,
        current_at=args.until,
    )

    print(f"Scenario: {scenario.scenario_id}")
    print(f"Company: {scenario.company}")
    print(f"Started at: {args.start}")
    print(f"Previous time: {previous_at}")
    print(f"Current time: {args.until}")
    print("Mode: DRY RUN")
    print(f"Due events: {len(events)}")

    for event in events:

        print()
        print(f"Event: {event.event_id}")
        print(f"Type: {event.event_type}")
        print(f"Due at: {event.due_at}")
        print(f"Item: {event.item_code}")
        print(
            f"Quantity: "
            f"{event.quantity} {event.stock_uom}"
        )


if __name__ == "__main__":
    main()