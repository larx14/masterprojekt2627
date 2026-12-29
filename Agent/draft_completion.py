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

Protected fields a sample copied from the draft are removed (ERPNext sets
them, erp_create refuses them), and so is the booking time: ERPNext books
at the moment of saving, only a posting date of its own is a decision.

Documents ERPNext prepares completely (profile "only_approved", the Stock
Entries): only the approved fields of a sample are kept. The samples copy
different technical fields of the draft (posting time, calculated amounts,
an empty cost table). That looked like disagreement although item and
quantity were the same, and a copied posting time booked the finished
goods before the raw materials.
"""

from copy import deepcopy
from typing import Any

from Agent.tools.registry import MAPPED_DOCUMENT_PROFILES, PAYMENT_ENTRY_PROFILE, PROTECTED_FIELDS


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


def _without_technical_fields(data: dict[str, Any], reference: dict[str, Any]) -> dict[str, Any]:
    """A sample without the fields only ERPNext sets (see module doc)."""

    result = {k: v for k, v in data.items() if k not in PROTECTED_FIELDS and k != "posting_time"}
    if _missing(result, "posting_date") or result["posting_date"] == reference.get("posting_date"):
        result.pop("posting_date", None)
        result.pop("set_posting_time", None)
    return result


def _only_approved(data: dict[str, Any], reference: dict[str, Any], header_fields: tuple[str, ...],
                   rows_key: str | None, row_fields: tuple[str, ...]) -> dict[str, Any]:
    """The approved fields of a sample. Header fields the draft leaves empty are
    dropped (e.g. from_warehouse: every row has its own warehouse)."""

    result = {k: data[k] for k in header_fields if not _missing(data, k) and not _missing(reference, k)}
    if rows_key and isinstance(data.get(rows_key), list):
        result[rows_key] = [
            {k: row[k] for k in row_fields if not _missing(row, k)} if isinstance(row, dict) else row
            for row in data[rows_key]
        ]
    return result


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
    data = _without_technical_fields(deepcopy(args["data"]), reference)
    if (MAPPED_DOCUMENT_PROFILES.get(args.get("doctype")) or {}).get("only_approved"):
        data = _only_approved(data, reference, header_fields, rows_key, row_fields)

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
