from pathlib import Path
from typing import Any

import yaml
import math


POLICY_PATH = Path(__file__).resolve().parent / "rules.yaml"


class PolicyConfigurationError(Exception):
    """Raised when the business policy configuration is invalid."""


def load_rules() -> dict[str, Any]:
    """Load and validate the business policy configuration."""

    try:
        with POLICY_PATH.open("r", encoding="utf-8") as file:
            rules = yaml.safe_load(file)

    except (OSError, yaml.YAMLError) as exc:
        raise PolicyConfigurationError(
            f"Unable to load business policies: {exc}"
        ) from exc

    validate_rules(rules)

    return rules


def _require(
    mapping: dict[str, Any],
    key: str,
    path: str = "",
) -> Any:
    """Return a required configuration value."""

    full_path = f"{path}.{key}" if path else key

    if key not in mapping:
        raise PolicyConfigurationError(
            f"Missing required policy field: {full_path}"
        )

    return mapping[key]


def _mapping(
    value: Any,
    path: str,
) -> dict[str, Any]:
    """Require a mapping."""

    if not isinstance(value, dict):
        raise PolicyConfigurationError(
            f"{path} must be a mapping."
        )

    return value


def _text(
    value: Any,
    path: str,
) -> None:
    """Require a non-empty string."""

    if not isinstance(value, str) or not value.strip():
        raise PolicyConfigurationError(
            f"{path} must be a non-empty string."
        )


def _string_list(
    value: Any,
    path: str,
) -> None:
    """Require a non-empty list of strings."""

    if not isinstance(value, list) or not value:
        raise PolicyConfigurationError(
            f"{path} must be a non-empty list."
        )

    for index, entry in enumerate(value):
        _text(entry, f"{path}[{index}]")


def _positive_number(
    value: Any,
    path: str,
) -> None:
    """Require a finite number greater than zero."""

    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or (
            isinstance(value, float)
            and not math.isfinite(value)
        )
        or value <= 0
    ):
        raise PolicyConfigurationError(
            f"{path} must be a positive number."
        )


def _positive_integer(
    value: Any,
    path: str,
) -> None:
    """Require an integer greater than zero."""

    if type(value) is not int or value <= 0:
        raise PolicyConfigurationError(
            f"{path} must be a positive integer."
        )


def _ratio(
    value: Any,
    path: str,
) -> None:
    """Require a ratio between zero and one."""

    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 <= value <= 1
    ):
        raise PolicyConfigurationError(
            f"{path} must be between 0 and 1."
        )


def _boolean(
    value: Any,
    path: str,
) -> None:
    """Require a boolean configuration value."""

    if not isinstance(value, bool):
        raise PolicyConfigurationError(
            f"{path} must be a boolean."
        )


def validate_rules(rules: dict[str, Any]) -> None:
    """Validate all required business policy settings."""

    rules = _mapping(rules, "policy")

    # General configuration

    for key in ("version", "company", "mission"):
        _text(_require(rules, key), key)

    for key in ("goal_priorities", "decision_guidance"):
        _string_list(_require(rules, key), key)

    priorities = rules["goal_priorities"]

    required_goals = {
        "supply_availability",
        "procurement_costs",
        "capital_commitment",
    }

    if (
        set(priorities) != required_goals
        or len(priorities) != len(required_goals)
    ):
        raise PolicyConfigurationError(
            "goal_priorities must contain each required goal exactly once."
        )

    # Required sections

    sections = {}

    for name in (
        "supply",
        "finance",
        "logistics",
        "suppliers",
        "safety",
    ):
        sections[name] = _mapping(
            _require(rules, name),
            name,
        )

    supply = sections["supply"]
    finance = sections["finance"]
    logistics = sections["logistics"]
    suppliers = sections["suppliers"]
    safety = sections["safety"]

    # Supply

    coverage_limits = _mapping(
        _require(
            supply,
            "max_stock_coverage_days",
            "supply",
        ),
        "supply.max_stock_coverage_days",
    )

    if not coverage_limits:
        raise PolicyConfigurationError(
            "At least one stock coverage limit is required."
        )

    for item_code, days in coverage_limits.items():
        _text(item_code, "Stock coverage item code")

        _positive_integer(
            days,
            f"supply.max_stock_coverage_days.{item_code}",
        )

    forecast = _mapping(
        _require(supply, "forecast", "supply"),
        "supply.forecast",
    )

    _positive_integer(
        _require(
            forecast,
            "update_interval_days",
            "supply.forecast",
        ),
        "supply.forecast.update_interval_days",
    )

    # Finance

    currency = _require(
        finance,
        "currency",
        "finance",
    )

    if currency != "EUR":
        raise PolicyConfigurationError(
            "Only EUR is currently supported."
        )

    for key in (
        "monthly_procurement_budget",
        "purchase_order_approval_threshold",
    ):
        _positive_number(
            _require(finance, key, "finance"),
            f"finance.{key}",
        )

    for key in (
        "budget_warning_ratio",
        "minimum_liquidity_ratio",
    ):
        _ratio(
            _require(finance, key, "finance"),
            f"finance.{key}",
        )

    _positive_integer(
        _require(
            finance,
            "revenue_reference_months",
            "finance",
        ),
        "finance.revenue_reference_months",
    )

    _boolean(
        _require(
            finance,
            "payment_approval_required",
            "finance",
        ),
        "finance.payment_approval_required",
    )

    # Outbound logistics

    outbound = _mapping(
        _require(logistics, "outbound", "logistics"),
        "logistics.outbound",
    )

    for key in (
        "vehicles",
        "trips_per_vehicle_per_day",
    ):
        _positive_integer(
            _require(outbound, key, "logistics.outbound"),
            f"logistics.outbound.{key}",
        )

    _positive_number(
        _require(
            outbound,
            "maximum_daily_delivery_weight_kg",
            "logistics.outbound",
        ),
        "logistics.outbound.maximum_daily_delivery_weight_kg",
    )

    # Procurement logistics

    procurement = _mapping(
        _require(
            logistics,
            "procurement",
            "logistics",
        ),
        "logistics.procurement",
    )

    _boolean(
        _require(
            procurement,
            "enforce_packaging_units",
            "logistics.procurement",
        ),
        "logistics.procurement.enforce_packaging_units",
    )

    # Suppliers

    for key in (
        "new_supplier_approval_required",
        "approved_substitute_items_only",
        "allow_bank_details_changes",
    ):
        _boolean(
            _require(suppliers, key, "suppliers"),
            f"suppliers.{key}",
        )

    # Optional (default true): minimum order value of the supplier
    if "enforce_minimum_order_value" in suppliers:
        _boolean(
            suppliers["enforce_minimum_order_value"],
            "suppliers.enforce_minimum_order_value",
        )
        substitutes = _mapping(
        _require(
            suppliers,
            "approved_substitute_items",
            "suppliers",
        ),
        "suppliers.approved_substitute_items",
    )

    for item_code, alternatives in substitutes.items():

        _text(item_code, "Original item code")

        _string_list(
            alternatives,
            f"suppliers.approved_substitute_items.{item_code}",
        )

        if item_code in alternatives:
            raise PolicyConfigurationError(
                f"Item {item_code} cannot substitute itself."
            )

    # Safety

    for key in (
        "maximum_write_actions_per_hour",
        "maximum_attempts_per_step",
    ):
        _positive_integer(
            _require(safety, key, "safety"),
            f"safety.{key}",
        )

    for key in (
        "allow_document_deletion",
        "decision_logging_required",
        "kill_switch_enabled",
    ):
        _boolean(
            _require(safety, key, "safety"),
            f"safety.{key}",
        )

    # Soft policy guidance

    for name in ("supply", "logistics", "suppliers"):
        _string_list(
            _require(sections[name], "guidance", name),
            f"{name}.guidance",
        )


def get_policy_prompt() -> str:
    """Return business policies as guidance for the agent."""

    rules = load_rules()

    lines = [
        "BUSINESS MISSION",
        rules["mission"],
        "",
        "GOAL PRIORITIES",
    ]

    for index, goal in enumerate(
        rules["goal_priorities"], start=1
    ):
        lines.append(f"{index}. {goal}")

    lines.append("")
    lines.append("DECISION GUIDANCE")

    for guidance in rules["decision_guidance"]:
        lines.append(f"- {guidance}")

    for section in ("supply", "logistics", "suppliers"):
        lines.append("")
        lines.append(f"{section.upper()} GUIDANCE")

        for guidance in rules[section].get("guidance", []):
            lines.append(f"- {guidance}")

    lines.extend(["", "LIMITS (plan within them yourself)"])
    for code, days in rules["supply"]["max_stock_coverage_days"].items():
        lines.append(f"- {code}: stock plus open orders last at most {days} days.")
    lines.append(
        "- Customer deliveries: at most "
        f"{rules['logistics']['outbound']['maximum_daily_delivery_weight_kg']:g} kg per day.")
    if rules["suppliers"]["approved_substitute_items_only"]:
        for code, allowed in rules["suppliers"]["approved_substitute_items"].items():
            lines.append(f"- Substitute for {code}: only {', '.join(allowed)}.")
        lines.append("- All other items have no approved substitute.")

    lines.extend([
        "",
        "All hard constraints are enforced by governance.",
        "Never attempt to bypass governance decisions.",
        "Escalate if no compliant action is available.",
    ])

    return "\n".join(lines)