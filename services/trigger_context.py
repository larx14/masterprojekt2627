"""Metadata describing why an agent execution was triggered."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


TriggerSource = Literal[
    "human",
    "goal",
    "mail",
    "web",
    "followup",
    "external",
]

TriggerType = Literal[
    "time",
    "event",
    "self_planned",
]


DEFAULT_TRIGGER_TYPES = {
    "human": "event",
    "goal": "time",
    "mail": "event",
    "web": "event",
    "followup": "self_planned",
    "external": "event",
}


DEFAULT_EVENT_TYPES = {
    "human": "employee_message",
    "goal": "goal_deviation",
    "mail": "mail_received",
    "web": "web_request",
    "followup": "followup_due",
    "external": "external_event",
}


class TriggerContext(BaseModel):
    """Trusted metadata supplied by an internal trigger adapter."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
    )

    source: TriggerSource

    trigger_type: TriggerType

    event_type: str = Field(
        min_length=1,
        max_length=100,
    )

    event_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
    )

    channel: str | None = None

    actor_role: str | None = None

    actor_id: str | None = None


def build_trigger_context(
    source: TriggerSource,
    *,
    event_type: str | None = None,
    event_id: str | None = None,
    channel: str | None = None,
    actor_role: str | None = None,
    actor_id: str | None = None,
) -> TriggerContext:
    """Build trigger metadata using source-specific defaults."""

    if source not in DEFAULT_TRIGGER_TYPES:
        raise ValueError(
            f"Unsupported trigger source: {source}"
        )

    return TriggerContext(
        source=source,
        trigger_type=DEFAULT_TRIGGER_TYPES[source],
        event_type=(
            event_type
            if event_type is not None
            else DEFAULT_EVENT_TYPES[source]
        ),
        event_id=event_id,
        channel=channel,
        actor_role=actor_role,
        actor_id=actor_id,
    )

context = build_trigger_context(
    source="web",
    event_type="customer_order_request",
    event_id="ORDER-REQUEST-001",
    channel="customer_portal",
    actor_role="customer",
    actor_id="CUST-001",
)

context = build_trigger_context(
    source="web",
    event_type="goods_received",
    event_id="WAREHOUSE-EVENT-001",
    channel="warehouse_portal",
    actor_role="warehouse_worker",
    actor_id="EMP-002",
)

context = build_trigger_context(
    source="goal",
    event_type="replenishment_required",
    channel="inventory_monitor",
    actor_role="system/agent",
)

