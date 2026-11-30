"""
Normalise prepared actions into comparable fingerprints.

Two candidates with the same fingerprint describe the same
business decision and end up in the same cluster.
"""

import json
from typing import Any, Iterable


MISSING = "MISSING"
INVALID = "INVALID"


def canon(value: Any, ignore_fields: Iterable[str] = ()) -> Any:
    """
    Normalise a value recursively:
    - dicts: sorted keys, ignored and empty fields removed
    - lists: elements normalised and sorted (order-independent)
    - numbers: float rounded to two decimals (50 == 50.0)
    - strings: stripped and lower-cased
    """

    ignore = set(ignore_fields)

    if isinstance(value, dict):
        return {
            key: canon(val, ignore)
            for key, val in sorted(value.items())
            if key not in ignore and val is not None
        }

    if isinstance(value, (list, tuple)):
        items = [canon(item, ignore) for item in value]
        return sorted(
            items,
            key=lambda item: json.dumps(item, sort_keys=True)
        )

    if isinstance(value, bool):
        return value

    if isinstance(value, (int, float)):
        return round(float(value), 2)

    if isinstance(value, str):
        return value.strip().lower()

    return value


def find_reference(step_results: dict[str, Any] | None, doctype: str | None) -> dict[str, Any] | None:
    """
    The draft ERPNext prepared for this DocType in an earlier step (erp_map),
    e.g. the Purchase Invoice prepared from the Purchase Receipt.
    """

    reference = None
    for record in (step_results or {}).values():
        result = (record or {}).get("result") or {}
        if result.get("mapped") and result.get("target_doctype") == doctype:
            reference = result.get("data")
    return reference if isinstance(reference, dict) else None


def strip_reference(data: Any, reference: Any) -> Any:
    """
    Drop fields whose value equals the reference document.

    The reference is the draft ERPNext prepared from the source document
    (erp_map, e.g. Purchase Receipt -> Purchase Invoice). Whether a sample
    copies such a field (warehouse, credit_to, update_stock ...) or leaves
    it out does not change the decision. What remains are the values the
    LLM decided itself: changed or added values (rate, bill_no, ...).
    List rows (items, references) are compared by position.
    """

    if not isinstance(data, dict) or not isinstance(reference, dict):
        return data

    result = {}
    for key, value in data.items():
        ref = reference.get(key)
        if isinstance(value, list) and isinstance(ref, list):
            result[key] = [
                strip_reference(row, ref[i]) if i < len(ref) else row
                for i, row in enumerate(value)
            ]
        elif key in reference and canon(value) == canon(ref):
            continue
        else:
            result[key] = value
    return result


def fingerprint(
    candidate: dict[str, Any],
    ignore_fields: Iterable[str] = (),
    reference: dict[str, Any] | None = None,
) -> str:
    """
    Return a deterministic string key for a candidate.

    Candidates reporting missing information or failing
    validation get special keys and form their own clusters.
    """

    if candidate.get("missing_info"):
        return MISSING

    if not candidate.get("valid", True):
        return INVALID

    args = candidate.get("args", {})
    if reference and isinstance(args, dict) and isinstance(args.get("data"), dict):
        args = {**args, "data": strip_reference(args["data"], reference)}

    key = {
        "tool": candidate.get("tool"),
        "args": canon(args, ignore_fields),
    }

    return json.dumps(key, sort_keys=True, ensure_ascii=False)
