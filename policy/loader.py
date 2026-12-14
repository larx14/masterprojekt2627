from pathlib import Path
from typing import Any

import yaml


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


def validate_rules(rules: dict[str, Any]) -> None:
    """Validate the structure of the business policies."""

    if not isinstance(rules, dict):
        raise PolicyConfigurationError(
            "Business policies must be a mapping."
        )

    required_sections = (
        "mission",
        "goal_priorities",
        "decision_guidance",
        "supply",
        "finance",
        "logistics",
        "suppliers",
        "safety",
    )

    for section in required_sections:
        if section not in rules:
            raise PolicyConfigurationError(
                f"Missing required policy section: {section}"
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

    lines.extend([
        "",
        "All hard constraints are enforced by governance.",
        "Never attempt to bypass governance decisions.",
        "Escalate if no compliant action is available.",
    ])

    return "\n".join(lines)