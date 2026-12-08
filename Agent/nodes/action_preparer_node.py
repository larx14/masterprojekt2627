
"""
Implement the generic Action Preparer Node.

The node prepares arguments for exactly one plan step.
The Action Preparer generates one or more LLM candidates.
It does not select an action, execute tools, or approve
ERPNext operations.
"""

import json
from datetime import datetime, timezone
from typing import Any

from langchain_core.output_parsers import PydanticOutputParser

from Agent.models import PreparedAction
from Agent.state import PlanningState
from config.llm_connection import get_deepseek

from Agent.employee_choices import apply_choices, choices_for_step, choices_from_candidates
from Agent.playbooks import playbook_choices, playbook_defaults, playbook_for_state
from Governance.config import get_config
from Governance.risk import initial_samples


# llm = get_deepseek()


ACTION_PREPARER_PROMPT = """
You are the Action Preparer of a generic ERPNext AI agent.

Your responsibility is to prepare the arguments for exactly
one tool invocation based on a validated execution plan.

EMPLOYEE INSTRUCTION:
{instruction}

BUSINESS GOAL:
{goal}

CURRENT PLAN STEP:
{step}

SELECTED TOOL SPECIFICATION:
{tool}

KNOWN BUSINESS FACTS:
{facts}

COMPANY DEFAULTS (from the process playbook):
{defaults}

AUTONOMY LEVEL:
{level}

CHOICE RULES (from the process playbook, for this autonomy level):
{choices}

EMPLOYEE CHOICES (picked by the employee from a list for this step):
{employee_choices}

EXISTING ERP DOCUMENTS:
{artifacts}

RESULTS OF PREVIOUS STEPS:
{step_results}

TODAY:
{today}

RULES:

1. Prepare arguments exclusively for the tool specified
   in the current plan step.

2. Use the exact tool name and parameter names from
   the selected tool specification.

3. Use only information explicitly provided in the
   instruction or available in the supplied context.

4. Prefer verified results from previous steps when
   selecting ERPNext identifiers and document references.

5. Do not invent customer identifiers, item codes,
   suppliers, quantities, prices, dates, document
   names, or any other business data.

6. Do not invent default values unless they are
   explicitly defined in the available information.

7. If required arguments cannot be determined,
   report them in missing_info.

8. Do not guess missing argument values.

9. Include only arguments defined by the tool specification.

10. Briefly explain the source and justification
    of the selected argument values in reason.

11. Report your confidence as a value between 0 and 1.
    This is a self-assessment, not a guarantee of correctness.

12. Do not execute the tool.

13. Do not evaluate execution conditions.
    Conditional execution is handled by a downstream component.

14. Do not modify the plan or select another plan step.


15. Dates without a year refer to the current year (see TODAY).
    If no transaction or posting date is given, use TODAY.

16. Search steps by name (erp_search): ERPNext master data is in
    English. Translate German terms first (e.g. "Mehl" -> "flour") and
    filter the display field with "like" and a short keyword, e.g.
    [["item_name", "like", "%flour%"]] or
    [["supplier_name", "like", "%mill%"]].
    Use ID fields (item_code, name) only for values that look like
    IDs (e.g. "RM-001" or "Raw Materials Store - MP").

17. The EMPLOYEE INSTRUCTION can be only a short answer to a question
    (e.g. "flour 3, warehouse 1"). Then BUSINESS GOAL and CURRENT PLAN
    STEP contain the full request. Numbers in such an answer select
    options from a list, they are never quantities.

18. If a previous search returned several records that fit and neither
    the instruction, EMPLOYEE CHOICES nor KNOWN BUSINESS FACTS say which
    one is meant (e.g. three kinds of flour), follow the CHOICE RULES for
    "item":
    - If they say to ask the employee (or there are no CHOICE RULES): do
      not pick one yourself. Report it in missing_info and start the entry
      with the field name, e.g. "item_code: several items match 'flour'".
      The employee then chooses from the list.
    - If they say to take the item ordered most often: use the row with
      most_likely true from erp_buying_options.

19. COMPANY DEFAULTS are company rules (e.g. the standard warehouse).
    Use them when the instruction and the plan step give no other
    value. They are not invented values (rules 5 and 6 do not apply).

20. Supplier and price: a supplier or price the employee names always
    wins. Never replace a supplier the employee named by another one (not
    by the cheapest, not by the default_supplier), also not if it was not
    found. Otherwise follow the CHOICE RULES: the supplier is
    cheapest_supplier of the chosen item from erp_buying_options, the rate
    is the rate of that supplier's offer (if it has no offer: list_rate).
    These values were looked up, they are not invented (rules 5, 6 and 8
    do not apply). For erp_map the supplier goes into mapping_args.

21. bill_no (supplier invoice number) and reference_no (payment
    reference): a number the employee gives always wins. Otherwise use
    the result "name" of the erp_next_number step for that field. It was
    looked up, it is not invented.

22. EMPLOYEE CHOICES are binding for this step: use them and never report
    these fields as missing.

OUTPUT REQUIREMENTS:

Return a single JSON object matching the schema below.
Do not include additional explanations.

JSON SCHEMA:
{schema}
"""

# Helper function for logging
def make_event(event: str, **details: Any) -> dict[str, Any]:
    return {
        "event": event,
        **details,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

# Formatting python to JSON for LLM 
def _dump(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        indent=2,
        default=str,
    )


def validate_arguments(
    args: dict[str, Any],
    parameters: dict[str, str]
) -> list[str]:
    """
    Validate argument names and simple parameter types.

    The current prototype uses mock tool specifications
    with parameter types represented as strings.
    """

    errors = []

    expected_types = {
        "str": str,
        "int": int,
        "float": (int, float),
        "bool": bool,
        "list": list,
        "dict": dict,
    }

    for name in args:
        if name not in parameters:
            errors.append(
                f"Unknown argument '{name}'."
            )

    for name, type_name in parameters.items():
        if type_name not in expected_types:
            errors.append(
                f"Unsupported parameter type '{type_name}' "
                f"for argument '{name}'."
            )
            continue

        if name not in args:
            errors.append(
                f"Missing required argument '{name}'."
            )
            continue

        value = args[name]
        expected_type = expected_types[type_name]

        # Booleans must not be accepted as numeric values.
        if type_name in ("int", "float") and isinstance(value, bool):
            errors.append(
                f"Argument '{name}' must be of type '{type_name}'."
            )
            continue

        if not isinstance(value, expected_type):
            errors.append(
                f"Argument '{name}' must be of type '{type_name}'."
            )

    return errors

def invalid_candidate(
    tool_name: str,
    error: str,
) -> dict[str, Any]:
    """
    Return an invalid candidate without failing
    the entire sampling batch.
    """

    return {
        "tool": tool_name,
        "args": {},
        "missing_info": [],
        "valid": False,
        "errors": [error],
        "reason": "",
        "confidence": None,
    }


def to_candidate(
    response: Any,
    tool_name: str,
    parameters: dict[str, str],
) -> dict[str, Any]:
    """
    Convert one structured LLM response into a
    candidate compatible with the Governance Gate.
    """

    if not isinstance(response, dict):
        return invalid_candidate(
            tool_name,
            f"Invalid LLM response type: {type(response).__name__}",
        )

    action = response.get("parsed")

    if action is None:
        return invalid_candidate(
            tool_name,
            str(response.get("parsing_error") or "Parsing failed."),
        )

    errors = []

    if action.tool != tool_name:
        errors.append(
            f"Tool mismatch: expected '{tool_name}', "
            f"received '{action.tool}'."
        )

    if not action.missing_info:
        errors.extend(
            validate_arguments(action.args, parameters)
        )

    return {
        "tool": action.tool,
        "args": action.args,
        "missing_info": action.missing_info,
        "valid": not errors,
        "errors": errors,
        "reason": action.reason,
        "confidence": action.confidence,
    }


def _revalidated(
    candidate: dict[str, Any],
    tool_name: str,
    parameters: dict[str, str],
) -> dict[str, Any]:
    """Validate a candidate again after apply_choices() filled in a choice."""

    if "choices_applied" not in candidate:
        return candidate

    errors = []
    if candidate.get("tool") != tool_name:
        errors.append(
            f"Tool mismatch: expected '{tool_name}', "
            f"received '{candidate.get('tool')}'."
        )
    errors.extend(validate_arguments(candidate.get("args") or {}, parameters))

    return {**candidate, "valid": not errors, "errors": errors}


def action_preparer(state: PlanningState) -> dict[str, Any]:
    """
    Generate action candidates for the current plan step.

    Governance may request additional samples by setting
    n_requested to a positive integer.
    """

    def fail(reason: str) -> dict[str, Any]:
        return {
            "prepared_action": {},
            "status": "action_invalid",
            "history": [
                make_event(
                    "action_preparation_failed",
                    reason=reason,
                )
            ],
        }

    if state.get("plan_valid") is not True:
        return fail("The plan has not been validated.")

    plan = state.get("plan") or []
    current = state.get("current_step", 0)

    if (
        not isinstance(current, int)
        or isinstance(current, bool)
        or not 0 <= current < len(plan)
    ):
        return fail("Invalid current step index.")

    step = plan[current]

    if step.get("status", "pending") != "pending":
        return fail("The current step is not pending.")

    tool_name = step.get("tool")

    selected_tool = next(
        (
            tool
            for tool in state.get("available_tools", [])
            if (
                isinstance(tool, dict)
                and tool.get("name") == tool_name
            )
        ),
        None,
    )

    if selected_tool is None:
        return fail(
            f"Tool '{tool_name}' is not available."
        )

    parameters = selected_tool.get("parameters")

    if (
        not isinstance(parameters, dict)
        or not all(
            isinstance(name, str)
            and isinstance(type_name, str)
            for name, type_name in parameters.items()
        )
    ):
        return fail("Invalid tool parameter specification.")

    cfg = get_config()
    sampling = cfg["sampling"]

    existing = list(state.get("candidates") or [])
    requested = state.get("n_requested") or 0

    if requested:
        n = requested
    elif existing:
        return fail(
            "Existing candidates require an explicit "
            "sampling request."
        )
    else:
        n = initial_samples(selected_tool, cfg)

    max_samples = int(sampling["n_max"])

    if (
        not isinstance(n, int)
        or isinstance(n, bool)
        or n < 1
        or len(existing) + n > max_samples
    ):
        return fail("Invalid candidate sampling request.")

    temperature = (
        sampling["temperature"] if n > 1 else 0
    )

    parser = PydanticOutputParser(
        pydantic_object=PreparedAction
    )

    # Autonomy level (as in the Governance Gate) and what the agent may
    # decide itself on it (playbook choices, e.g. take the item ordered most
    # often on L2/L3, ask on L1).
    level = state.get("autonomy_level") or cfg["default_autonomy_level"]
    playbook = playbook_for_state(state)
    choices = playbook_choices(playbook, level)

    # Values the employee picked from a list for this step (after a question).
    # When the gate asks for more samples, the earlier samples carry them.
    employee_choices = (
        choices_for_step(state, step.get("id"))
        or choices_from_candidates(existing)
    )

    prompt = ACTION_PREPARER_PROMPT.format(
        instruction=state.get("instruction", ""),
        goal=state.get("goal", ""),
        step=_dump(step),
        tool=_dump(selected_tool),
        today=datetime.now(timezone.utc).date().isoformat(),
        facts=_dump(state.get("facts") or {}),
        defaults=_dump(playbook_defaults(playbook)) or "None",
        level=level,
        choices=_dump(choices) if choices else "None",
        employee_choices=_dump(employee_choices) if employee_choices else "None",
        artifacts=_dump(state.get("artifacts") or {}),
        step_results=_dump(
            state.get("step_results") or {}
        ),
        schema=parser.get_format_instructions(),
    )

    try:
        structured_llm = get_deepseek(
            temperature=temperature
        ).with_structured_output(
            PreparedAction,
            method="json_mode",
            include_raw=True,
        )

        responses = structured_llm.batch(
            [prompt] * n,
            return_exceptions=True,
        )

    except Exception as exc:
        responses = [exc] * n

    new_candidates = []

    for response in responses:
        if isinstance(response, dict):
            candidate = to_candidate(
                response,
                tool_name,
                parameters,
            )
        else:
            candidate = invalid_candidate(
                tool_name,
                f"{type(response).__name__}: {response}",
            )

        new_candidates.append(candidate)

    # The employee's choice is binding: a sample that still reports the
    # chosen field as missing gets the chosen value (Agent/employee_choices.py).
    if employee_choices:
        new_candidates = [
            {**_revalidated(apply_choices(candidate, employee_choices), tool_name, parameters),
             "employee_choices": employee_choices}
            for candidate in new_candidates
        ]

    return {
        "candidates": existing + new_candidates,
        "n_requested": 0,
        "prepared_action": {},
        "status": "action_prepared",
        "history": [
            make_event(
                "candidates_prepared",
                step_id=step["id"],
                n=len(new_candidates),
                total_candidates=len(existing) + len(new_candidates),
                valid_candidates=sum(
                    1 for candidate in new_candidates
                    if candidate["valid"]
                ),
            )
        ],
    }

