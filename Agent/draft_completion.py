"""
Complete prepared actions with the ERPNext draft (erp_map result).

The Governance Gate compares the samples without the fields that are
copied unchanged from the ERPNext draft (see Governance/fingerprint.py,
strip_reference). Consequence: a sample that leaves such a field out counts
as the same decision as one that copies it. If the executed sample leaves
out a mandatory field (e.g. received_amount of a Payment Entry), ERPNext
rejects it.

Therefore every sample is completed before the Gate scores it: fields the
sample did not set are taken from the ERPNext draft. Values the sample set
itself are never overwritten. Only approved fields per DocType are copied
(the same lists the mapped document preparer uses), so no protected or
technical fields (name, docstatus, ...) end up in the action.
"""

from copy import deepcopy
from typing import Any

from Agent.tools.registry import MAPPED_DOCUMENT_PROFILES, PAYMENT_ENTRY_PROFILE


def _approved_fields(doctype: str | None) -> tuple[tuple[str, ...], str | None, tuple[str, ...]]:
    """(header fields, name of the row table, row fields) for a DocType."""

    if doctype == "Payment Entry":
        return (
            tuple(PAYMENT_ENTRY_PROFILE.get("header_fields", ())),
            "references",
            tuple(PAYMENT_ENTRY_PROFILE.get("reference_fields", ())),
        )

    profile = MAPPED_DOCUMENT_PROFILES.get(doctype) or {}
    return (
        tuple(profile.get("header_fields", ())),
        "items" if profile.get("item_fields") else None,
        tuple(profile.get("item_fields", ())),
    )


def _missing(row: dict[str, Any], key: str) -> bool:
    return row.get(key) is None or row.get(key) == ""


def complete_from_draft(candidate: dict[str, Any], reference: dict[str, Any] | None) -> dict[str, Any]:
    """Candidate with the approved fields it left out taken from the ERPNext draft."""

    args = (candidate or {}).get("args")
    if (
        not reference
        or candidate.get("tool") != "erp_create"
        or not isinstance(args, dict)
        or not isinstance(args.get("data"), dict)
    ):
        return candidate

    header_fields, rows_key, row_fields = _approved_fields(args.get("doctype"))
    data = deepcopy(args["data"])

    for key in header_fields:
        if _missing(data, key) and not _missing(reference, key):
            data[key] = deepcopy(reference[key])

    ref_rows = reference.get(rows_key) if rows_key else None
    if rows_key and isinstance(ref_rows, list):
        rows = data.get(rows_key)
        if not isinstance(rows, list) or not rows:
            # no rows at all: take the rows of the draft (approved fields only)
            data[rows_key] = [
                {k: deepcopy(r[k]) for k in row_fields if isinstance(r, dict) and not _missing(r, k)}
                for r in ref_rows
            ]
        else:
            for i, row in enumerate(rows):
                if not isinstance(row, dict) or i >= len(ref_rows) or not isinstance(ref_rows[i], dict):
                    continue
                for key in row_fields:
                    if _missing(row, key) and not _missing(ref_rows[i], key):
                        row[key] = deepcopy(ref_rows[i][key])

    return {**candidate, "args": {**args, "data": data}}
