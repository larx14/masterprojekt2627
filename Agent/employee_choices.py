"""
Employee choices: values the employee picked from a list after a question,
e.g. "Which item is meant? 1. RM-001 (Wheat Flour Type 550) 2. ...".

The choice reaches the Action Preparer as provided_info in the governance
record of the same step (see human_review_node). The LLM sees it in the
prompt, but it is sampled 5 times at temperature 0.7, and if most samples
still report the field as missing, the employee gets the same question
again (bug seen on 04.12.: "1" and "RM-001" were not taken).

apply_choices() makes the choice deterministic: a sample that reports only
chosen fields as missing gets the chosen value where its proposal has none
and no longer counts as missing. Values a sample set itself are kept.

change_for_step() is the other kind of answer: the employee saw a complete
proposal and wants something different ("change: 50 Kg").
"""

import copy
import re
from typing import Any

from Governance.fingerprint import INVALID
from Governance.labels import winner_key

# Fields the employee can pick from a suggestion list (Governance/chat_format.py)
CHOICE_FIELDS = ("item_code", "item", "supplier", "warehouse", "set_warehouse",
                 "company", "customer")
ALIASES = {"item": "item_code"}
NAMES = {"item_code": ("item_code", "item")}
EMPTY = (None, "", "[missing]")
HEADER_FIELDS = ("supplier", "company", "customer", "set_warehouse")


def choices_for_step(state: dict[str, Any], step_id: str | None) -> dict[str, str]:
    """{field: value} the employee picked for this step, else {}."""

    g = state.get("governance") or {}
    if not step_id or g.get("step_id") != step_id or g.get("human_action") != "provide_info":
        return {}

    result = {}
    for key, value in (g.get("provided_info") or {}).items():
        if key in CHOICE_FIELDS and isinstance(value, str) and value.strip():
            result[ALIASES.get(key, key)] = value.strip()
    return result


def change_for_step(state: dict[str, Any], step_id: str | None) -> dict[str, Any] | None:
    """
    {"change": "50 Kg", "previous_proposal": {...}} if the employee wants
    this step changed (human_review: revise), else None.
    """

    g = state.get("governance") or {}
    if not step_id or g.get("step_id") != step_id or g.get("human_action") != "revise":
        return None

    proposal = {} if winner_key(g) == INVALID else g.get("proposal") or {}
    return {"change": g.get("change_request"), "previous_proposal": proposal.get("args") or None}


def choices_from_candidates(candidates: list[dict[str, Any]] | None) -> dict[str, str]:
    """
    The choices the earlier samples of this step were prepared with. The
    Governance Gate replaces the governance record when it asks for more
    samples, so the choice is carried by the samples themselves.
    """

    for candidate in candidates or []:
        if isinstance(candidate, dict) and candidate.get("employee_choices"):
            return dict(candidate["employee_choices"])
    return {}


def _covers(entry: Any, field: str) -> bool:
    """True if a missing_info entry is about this field ('item_code: several items ...')."""

    text = str(entry).strip().lower()
    for name in NAMES.get(field, (field,)):
        if re.match(rf"^\W*{re.escape(name)}\b", text):
            return True
        if "_" in name and name in text:
            return True
    return False


def _fill(data: dict[str, Any], field: str, value: str) -> bool:
    """Put the value where the proposal has none. True if the field is set afterwards."""

    items = data.get("items") if isinstance(data.get("items"), list) else []
    rows = [row for row in items if isinstance(row, dict)]

    if field == "item_code":
        if not rows:
            return False
        for row in rows:
            if row.get("item_code") in EMPTY:
                row["item_code"] = value
        return True

    if field == "warehouse":
        for row in rows:
            if row.get("warehouse") in EMPTY:
                row["warehouse"] = value
        if "set_warehouse" in data and data["set_warehouse"] in EMPTY:
            data["set_warehouse"] = value
        return bool(rows) or "set_warehouse" in data

    if field in HEADER_FIELDS or field in data:
        if data.get(field) in EMPTY:
            data[field] = value
        return True

    return False


def apply_choices(candidate: dict[str, Any], choices: dict[str, str]) -> dict[str, Any]:
    """
    The candidate with the employee's choices filled in, if it reports only
    chosen fields as missing. Otherwise the candidate unchanged.
    """

    missing = candidate.get("missing_info") or []
    if not choices or not missing:
        return candidate

    if not all(any(_covers(entry, field) for field in choices) for entry in missing):
        return candidate

    args = copy.deepcopy(candidate.get("args") or {})
    data = args["data"] if isinstance(args.get("data"), dict) else args

    for field, value in choices.items():
        if not _fill(data, field, value):
            return candidate

    return {**candidate, "args": args, "missing_info": [], "choices_applied": dict(choices)}
