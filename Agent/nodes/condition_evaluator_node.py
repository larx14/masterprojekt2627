
"""
Evaluate structured execution conditions deterministically.

The evaluator uses previously recorded step results.
It does not call an LLM or execute ERPNext tools.
"""

from datetime import datetime, timezone
from typing import Any, Literal

from Agent.models import ExecutionCondition
from Agent.state import PlanningState
from Agent.write_checks import questions_before_write


ConditionResult = Literal["true", "false", "unknown"]


def evaluate_comparison(
    comparison: dict[str, Any],
    step_results: dict[str, Any]
) -> ConditionResult:
    """
    Evaluate one comparison against a completed step result.
    """

    source = step_results.get(comparison["source_step"])

    if not isinstance(source, dict):
        return "unknown"

    if source.get("status") != "completed":
        return "unknown"

    data = source.get("result")

    if not isinstance(data, dict):
        return "unknown"

    field = comparison["field"]

    if field not in data:
        return "unknown"

    actual = data[field]
    expected = comparison["value"]
    operator = comparison["operator"]

    # Require matching runtime types.
    # bool is a subclass of int in Python.
    if type(actual) is not type(expected):
        if (
            not isinstance(actual, bool)
            and not isinstance(expected, bool)
            and isinstance(actual, (int, float))
            and isinstance(expected, (int, float))
        ):
            pass
        else:
            return "unknown"

    if operator == "eq":
        return "true" if actual == expected else "false"

    if operator == "ne":
        return "true" if actual != expected else "false"

    return "unknown"


def evaluate_all(
    results: list[ConditionResult]
) -> ConditionResult:
    """
    Evaluate a logical AND using three-valued logic.
    """

    if "false" in results:
        return "false"

    if "unknown" in results:
        return "unknown"

    return "true"


def evaluate_any(
    results: list[ConditionResult]
) -> ConditionResult:
    """
    Evaluate a logical OR using three-valued logic.
    """

    if "true" in results:
        return "true"

    if "unknown" in results:
        return "unknown"

    return "false"


def evaluate_execution_condition(
    condition: dict[str, Any] | None,
    step_results: dict[str, Any]
) -> ConditionResult:
    """
    Evaluate an optional structured execution condition.

    An absent condition is treated as unconditional.
    """

    if condition is None:
        return "true"

    try:
        validated = ExecutionCondition.model_validate(condition)
    except Exception:
        return "unknown"

    all_results = [
        evaluate_comparison(
            comparison.model_dump(),
            step_results
        )
        for comparison in validated.all
    ]

    any_results = [
        evaluate_comparison(
            comparison.model_dump(),
            step_results
        )
        for comparison in validated.any
    ]

    # Empty groups impose no restriction.
    all_result = evaluate_all(all_results)

    any_result = (
        evaluate_any(any_results)
        if any_results
        else "true"
    )

    return evaluate_all([all_result, any_result])


def _is_write_step(state: PlanningState, step: dict[str, Any]) -> bool:
    """True if the step's tool writes to ERPNext (risk other than read)."""
    spec = next((t for t in state.get("available_tools") or []
                 if isinstance(t, dict) and t.get("name") == step.get("tool")), None)
    return bool(spec) and spec.get("risk") not in (None, "read")


def _before(plan: list[dict[str, Any]], step: dict[str, Any]) -> set[str]:
    """The IDs of all steps this step depends on, directly or through other steps."""
    by_id = {s["id"]: s for s in plan}
    found, todo = set(), list(step.get("depends_on") or [])
    while todo:
        step_id = todo.pop()
        if step_id not in found:
            found.add(step_id)
            todo += (by_id.get(step_id) or {}).get("depends_on") or []
    return found


def document_was_skipped(
    plan: list[dict[str, Any]],
    step: dict[str, Any],
    step_results: dict[str, Any]
) -> bool:
    """
    True if the document this step works on was not written because its
    steps were skipped: nothing to submit without the create step, nothing
    to create without the mapping, no Stock Entry without the Work Order.
    The Planner often sets the condition only on the first step of such a
    chain ("only if the goods have to be produced").
    """

    def is_work_order(s: dict[str, Any]) -> bool:
        return "work order" in (s.get("description") or "").lower()

    if step.get("tool") == "erp_map_document":
        before = _before(plan, step) if is_work_order(step) else set()
        source = [s["id"] for s in plan if s["id"] in before and s.get("tool") == "erp_create" and is_work_order(s)]
    else:
        source_tool = {"erp_submit": "erp_create", "erp_create": "erp_map_document"}.get(step.get("tool"))
        source = [s["id"] for s in plan if s.get("tool") == source_tool and s["id"] in (step.get("depends_on") or [])]

    return bool(source) and all((step_results.get(i) or {}).get("status") == "skipped" for i in source)


def condition_evaluator(state: PlanningState) -> dict:
    """
    Determine whether the current plan step should
    execute, be skipped, or require resolution.
    """

    def outcome(result: str, reason: str, step_id=None):
        return {
            "condition_result": result,
            "condition_reason": reason,
            "prepared_action": {},
            "status": (
                "condition_met" if result == "true"
                else "condition_not_met" if result == "false"
                else "condition_unknown"
            ),
            "history": [{
                "event": "condition_evaluated",
                "step_id": step_id,
                "result": result,
                "reason": reason,
                "timestamp": datetime.now(
                    timezone.utc
                ).isoformat()
            }]
        }

    if state.get("plan_valid") is not True:
        return outcome(
            "unknown",
            "The plan has not been validated."
        )

    plan = state.get("plan", [])
    current = state.get("current_step", 0)

    if (
        not isinstance(current, int)
        or isinstance(current, bool)
        or current < 0
    ):
        return outcome(
            "unknown",
            "The current step index is invalid."
        )

    if current >= len(plan):
        return {
            "status": "plan_exhausted",
            "condition_result": "unknown",
            "condition_reason": "No remaining plan steps.",
            "prepared_action": {}
        }

    step = plan[current]
    step_id = step["id"]
    step_results = state.get("step_results", {})

    if step.get("status", "pending") != "pending":
        return outcome(
            "unknown",
            "The current step is not pending.",
            step_id
        )

    # All prerequisites must have reached a terminal state.
    for dependency in step.get("depends_on", []):
        record = step_results.get(dependency, {})
        dependency_status = record.get("status")

        if dependency_status not in ("completed", "skipped"):
            return outcome(
                "unknown",
                f"Dependency '{dependency}' is not resolved.",
                step_id
            )

    if not step.get("execution_condition") and document_was_skipped(plan, step, step_results):
        return outcome(
            "false",
            "The step that provides the document was skipped.",
            step_id
        )

    result = evaluate_execution_condition(
        step.get("execution_condition"),
        step_results
    )

    # Before a write step: deterministic checks of the looked-up data
    # (Agent/write_checks.py). A problem stops the run with a question for
    # the employee before anything is written, on every autonomy level.
    if result == "true" and _is_write_step(state, step):
        questions = questions_before_write(state)
        if questions:
            return {
                "condition_result": "unknown",
                "condition_reason": "Question before a write step: " + " ".join(questions),
                "prepared_action": {},
                "missing_info": questions,
                "status": "needs_human",
                "history": [{
                    "event": "write_check_failed",
                    "step_id": step_id,
                    "questions": questions,
                    "timestamp": datetime.now(timezone.utc).isoformat()
                }]
            }

    reason = {
        "true": "The execution condition is satisfied.",
        "false": "The execution condition is not satisfied.",
        "unknown": (
            "The execution condition cannot be determined "
            "from the available step results."
        )
    }[result]

    return outcome(result, reason, step_id)
