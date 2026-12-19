"""Persistent emergency stop for agent activities."""

import argparse
import logging

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from config.db_connection import db


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AgentControl:

    stopped: bool
    reason: str
    updated_at: datetime


def get_control(
    *,
    db_client=None,
) -> AgentControl:
    """Load the current agent control state."""

    database = db if db_client is None else db_client

    rows = database.execute(
        """
        SELECT
            stopped,
            reason,
            updated_at

        FROM public.agent_control

        WHERE id = 1
        """
    )

    if not rows:

        raise RuntimeError(
            "Agent control state is missing."
        )

    stopped, reason, updated_at = rows[0]

    if not isinstance(stopped, bool):

        raise ValueError(
            "Invalid agent control state."
        )

    return AgentControl(
        stopped=stopped,
        reason=reason,
        updated_at=updated_at,
    )


def is_stopped() -> bool:
    """Return whether agent execution is stopped."""

    try:

        return get_control().stopped

    except Exception:

        logger.exception(
            "Agent control state unavailable."
        )

        return True


def set_stopped(
    stopped: bool,
    reason: str,
    *,
    db_client=None,
) -> AgentControl:
    """Manually change the agent control state."""

    database = db if db_client is None else db_client

    if not isinstance(stopped, bool):

        raise ValueError(
            "Stopped must be a boolean."
        )

    if not reason or not reason.strip():

        raise ValueError(
            "A reason is required."
        )

    rows = database.execute(
        """
        UPDATE public.agent_control

        SET stopped = %s,
            reason = %s,
            updated_at = NOW()

        WHERE id = 1

        RETURNING
            stopped,
            reason,
            updated_at
        """,
        (
            stopped,
            reason.strip(),
        ),
    )

    if not rows:

        raise RuntimeError(
            "Agent control state could not be updated."
        )

    return AgentControl(*rows[0])


def write_block_reason(
    specification: dict[str, Any],
) -> str | None:
    """Block tool calls with side effects while stopped."""

    if (
        specification.get("risk") == "read"
        and not specification.get("side_effect")
    ):

        return None

    if is_stopped():

        return (
            "Agent execution is stopped by "
            "the emergency stop."
        )

    return None

def main() -> None:

    parser = argparse.ArgumentParser(
        description="Manage the agent emergency stop."
    )

    parser.add_argument(
        "command",
        choices=[
            "status",
            "stop",
            "resume",
        ],
    )

    parser.add_argument(
        "--reason",
        default="",
    )

    args = parser.parse_args()

    if args.command == "status":

        control = get_control()

    else:

        control = set_stopped(
            stopped=args.command == "stop",
            reason=args.reason,
        )

    print(f"Stopped: {control.stopped}")
    print(f"Reason: {control.reason}")
    print(f"Updated at: {control.updated_at}")


if __name__ == "__main__":

    main()

