"""
Checks before a write step (deterministic, no LLM).

The plan is written before any lookup has run, so it cannot know that a
record the employee named does not exist. These checks run in the
Condition Evaluator right before each write step (tools with risk other
than "read", e.g. erp_create, erp_submit). If a check finds a problem, the
run stops before anything is written and the agent asks the employee, on
every autonomy level. The employee's answer is a new message, so the next
run is planned with it (e.g. "take 1" or "create the supplier").

Each check is one function: (state) -> question or None. A new check
(e.g. "this item cannot be bought") is one more function in CHECKS, not a
new rule in a prompt.
"""

from typing import Any, Callable

# Words that show a step creates a business document, not a supplier
DOCUMENT_WORDS = ("purchase", "material request", "payment", "invoice", "receipt")


def _rows(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Result rows of all completed steps of this run."""
    rows = []
    for record in (state.get("step_results") or {}).values():
        if isinstance(record, dict) and record.get("status") == "completed":
            data = (record.get("result") or {}).get("data")
            if isinstance(data, list):
                rows.extend(r for r in data if isinstance(r, dict))
    return rows


def _plan_creates_supplier(plan: list[dict[str, Any]] | None, supplier: str) -> bool:
    """True if this run's plan creates the supplier itself (the employee asked for it)."""
    for step in plan or []:
        text = str(step.get("description") or "").lower()
        if (step.get("tool") == "erp_create" and supplier.lower() in text
                and "supplier" in text and not any(w in text for w in DOCUMENT_WORDS)):
            return True
    return False


def named_supplier_missing(state: dict[str, Any]) -> str | None:
    """
    The employee named a supplier that does not exist (erp_buying_options:
    supplier_found false). Team decision 04.12. (variant A): always ask,
    never take another supplier without asking.
    """

    for row in _rows(state):
        if row.get("supplier_found") is not False:
            continue

        supplier = str(row.get("named_supplier") or "").strip()
        if not supplier or _plan_creates_supplier(state.get("plan"), supplier):
            return None

        similar = [s["name"] for s in row.get("similar_suppliers") or []
                   if isinstance(s, dict) and s.get("name")]
        text = f"supplier: '{supplier}' does not exist in ERPNext."
        if similar:
            text += " Similar suppliers: " + ", ".join(similar) + "."
            text += " Ask whether one of them is meant"
        else:
            text += " Ask whether another existing supplier is meant"
        return text + f" or whether '{supplier}' should be created as a new supplier."

    return None


CHECKS: tuple[Callable[[dict[str, Any]], str | None], ...] = (
    named_supplier_missing,
)


def questions_before_write(state: dict[str, Any]) -> list[str]:
    """Questions for the employee that stop the run before a write step."""
    return [question for check in CHECKS if (question := check(state))]
