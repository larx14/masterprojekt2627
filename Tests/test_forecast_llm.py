from datetime import date
from decimal import Decimal
from unittest.mock import Mock

import pytest

from autonomy.forecast_context import ForecastContext
from autonomy.forecast_llm import suggest_adjustment


@pytest.fixture
def context():

    return ForecastContext(
        company="Masterprojekt",
        item_code="RM-001",
        item_name="Wheat Flour",
        item_group="Raw Material",
        item_description="Flour used in bakery products.",
        stock_uom="Kg",
        as_of=date(2026, 12, 17),
        week_start=date(2026, 12, 14),
        history_start=date(2026, 10, 19),
        data_source="Simulation",
        daily_usage=(Decimal("100"),) * 56,
        evidence=(
            {
                "evidence_id": "history:2026-12-07",
                "source": "consumption_history",
                "average_daily_consumption": "120",
            },
            {
                "evidence_id": "calendar:2026-12-25",
                "source": "public_holiday_calendar",
                "date": "2026-12-25",
                "name": "Christmas Day",
            },
            {
                "evidence_id": "business:mail-125",
                "source": "customer_email",
                "description": "Additional customer demand.",
            },
        ),
    )


@pytest.fixture
def model():

    model = Mock()

    model.with_structured_output.return_value.invoke.return_value = {
        "parsed": {
            "adjustment_factor": "1.20",
            "reason": "Recent demand has increased.",
            "evidence_ids": [
                "history:2026-12-07"
            ],
            "follow_up": None,
        },
    }

    return model


def proposal(model):

    return (
        model.with_structured_output.return_value
        .invoke.return_value["parsed"]
    )


def test_valid_adjustment(context, model):

    result = suggest_adjustment(
        context,
        model=model,
    )

    assert result.factor == Decimal("1.20")
    assert result.source == "llm"

    assert result.evidence_ids == (
        "history:2026-12-07",
    )


def test_neutral_adjustment(context, model):

    proposal(model)["adjustment_factor"] = "1.0"
    proposal(model)["evidence_ids"] = []

    result = suggest_adjustment(
        context,
        model=model,
    )

    assert result.factor == Decimal("1")
    assert result.source == "llm"


@pytest.mark.parametrize(
    "factor",
    [
        "0.50",
        "2.00",
        "-1",
        "NaN",
        "Infinity",
    ],
)
def test_invalid_factor_rejected(
    context,
    model,
    factor,
):

    proposal(model)["adjustment_factor"] = factor

    result = suggest_adjustment(
        context,
        model=model,
    )

    assert result.factor == Decimal("1")
    assert result.source == "fallback"


def test_unknown_evidence_rejected(context, model):

    proposal(model)["evidence_ids"] = [
        "invented_event"
    ]

    result = suggest_adjustment(
        context,
        model=model,
    )

    assert result.source == "fallback"


def test_duplicate_evidence_rejected(context, model):

    proposal(model)["evidence_ids"] = [
        "history:2026-12-07",
        "history:2026-12-07",
    ]

    result = suggest_adjustment(
        context,
        model=model,
    )

    assert result.source == "fallback"


def test_non_neutral_adjustment_requires_evidence(
    context,
    model,
):

    proposal(model)["evidence_ids"] = []

    result = suggest_adjustment(
        context,
        model=model,
    )

    assert result.factor == Decimal("1")
    assert result.source == "fallback"


def test_missing_reason_rejected(context, model):

    proposal(model)["reason"] = "   "

    result = suggest_adjustment(
        context,
        model=model,
    )

    assert result.source == "fallback"


def test_llm_failure_fallback(context, model):

    model.with_structured_output.return_value.invoke.side_effect = (
        RuntimeError("LLM unavailable")
    )

    result = suggest_adjustment(
        context,
        model=model,
    )

    assert result.factor == Decimal("1")
    assert result.source == "fallback"


def test_invalid_llm_response(context, model):

    model.with_structured_output.return_value.invoke.return_value = {
        "parsed": None,
    }

    result = suggest_adjustment(
        context,
        model=model,
    )

    assert result.source == "fallback"


def test_follow_up_returned(context, model):

    proposal(model)["adjustment_factor"] = "1.0"

    proposal(model)["follow_up"] = (
        "Check whether the customer order is confirmed."
    )

    proposal(model)["evidence_ids"] = [
        "business:mail-125"
    ]

    result = suggest_adjustment(
        context,
        model=model,
    )

    assert result.source == "llm"

    assert result.follow_up == (
        "Check whether the customer order is confirmed."
    )


def test_dynamic_context_in_prompt(context, model):

    suggest_adjustment(
        context,
        model=model,
    )

    messages = (
        model.with_structured_output.return_value
        .invoke.call_args.args[0]
    )

    assert len(messages) == 2

    assert messages[0].type == "system"

    assert messages[1].type == "human"

    assert "Wheat Flour" in messages[1].content
    assert "Christmas Day" in messages[1].content
    assert "business:mail-125" in messages[1].content
    assert "history:2026-12-07" in messages[1].content