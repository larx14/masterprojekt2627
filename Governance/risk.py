"""
Classify the business risk of an action.

1. Base risk: the explicit 'risk' in the tool specification wins.
   Otherwise it is derived from tool name and arguments, so generic
   tools (get/create/submit) are covered as well.
2. Payments: a non-read action on a payment DocType becomes 'payment'
   if its base risk is listed in config.yaml payment.from_risks
   (default: only submit, i.e. booking a Payment Entry; the draft
   moves no money). Generic tools like erp_submit declare 'submit',
   so without this step a payment would never be classified as such.
"""

from typing import Any

from Governance.config import RISK_LEVELS, get_config


READ_PREFIXES = ("get", "find", "list", "read", "search", "lookup", "fetch")


def _base_risk(tool_spec: dict[str, Any], args: dict[str, Any]) -> str:
    """Risk from the tool specification or, if not declared, from name and args."""

    explicit = tool_spec.get("risk")
    if explicit is not None:
        if explicit not in RISK_LEVELS:
            raise ValueError(f"Unknown risk level '{explicit}'.")
        return explicit

    name = str(tool_spec.get("name", "")).lower()

    if "payment" in name:
        return "payment"

    if name.startswith(READ_PREFIXES):
        return "read"

    if "submit" in name or args.get("docstatus") == 1:
        return "submit"

    return "draft"


def classify_risk(
    tool_spec: dict[str, Any] | None,
    args: dict[str, Any] | None,
    cfg: dict[str, Any] | None = None,
) -> str:

    tool_spec = tool_spec or {}
    args = args or {}

    risk = _base_risk(tool_spec, args)
    if risk == "read":
        return risk

    payment = (cfg if cfg is not None else get_config()).get("payment") or {}
    if (
        risk in (payment.get("from_risks") or [])
        and args.get("doctype") in (payment.get("doctypes") or [])
    ):
        return "payment"

    return risk


def initial_samples(
    tool_spec: dict[str, Any] | None,
    cfg: dict[str, Any]
) -> int:
    """
    Number of samples for the first preparation round.
    Read-only steps are not gated and need one sample.
    """

    if classify_risk(tool_spec, {}, cfg) == "read":
        return 1

    return int(cfg["sampling"]["n_initial"])
