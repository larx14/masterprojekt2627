"""
Lädt die Governance-Konfiguration aus config.yaml.
"""

from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml


CONFIG_PATH = Path(__file__).with_name("config.yaml")

AUTONOMY_LEVELS = ("L1", "L2", "L3")
RISK_LEVELS = ("read", "draft", "submit", "payment")
RULE_MODES = ("block", "approve", "log")


@lru_cache(maxsize=1)
def _load(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as file:
        return yaml.safe_load(file) or {}


def get_config(path: str | Path | None = None) -> dict[str, Any]:
    """
    Return a copy of the configuration so callers can
    modify it (e.g. in tests) without side effects.
    """

    cfg = deepcopy(_load(str(path or CONFIG_PATH)))

    level = cfg.get("default_autonomy_level")
    if level not in AUTONOMY_LEVELS:
        raise ValueError(f"Unknown default_autonomy_level '{level}'.")

    missing = [r for r in RISK_LEVELS if r not in cfg.get("thresholds", {})]
    if missing:
        raise ValueError(f"Missing thresholds for: {missing}")

    payment = cfg.get("payment") or {}
    unknown = [r for r in payment.get("from_risks") or [] if r not in RISK_LEVELS or r == "read"]
    if unknown:
        raise ValueError(f"payment.from_risks contains invalid risk levels: {unknown}")

    for hit, modes in (cfg.get("rule_modes") or {}).items():
        if not isinstance(modes, dict) or any(
                lv not in AUTONOMY_LEVELS or mode not in RULE_MODES for lv, mode in modes.items()):
            raise ValueError(f"rule_modes.{hit} must be {{L1|L2|L3: block|approve|log}}, not {modes}.")

    for lv, limit in (cfg.get("level_max_amount") or {}).items():
        if lv not in AUTONOMY_LEVELS or isinstance(limit, bool) or not isinstance(limit, (int, float)) or limit <= 0:
            raise ValueError(f"level_max_amount.{lv} must be a positive amount of a known level.")

    if not isinstance(
        cfg.get("business_policy_enabled", False),
        bool,
        ):
        raise ValueError(
            "business_policy_enabled must be a boolean."
        )

    return cfg
