"""
LangGraph state of the agent.

One chat (process) = one LangGraph thread. The checkpointer keeps the
state between runs. services/agent_service.py resets the fields of a
single run (RESET_FIELDS) when a new message starts a new run. Fields
that describe the whole process stay: facts, documents, history.
"""

import operator
from typing import Annotated, Any, Literal, NotRequired

from config.business_time import stamp


def add_history(left: list | None, right: list | None) -> list:
    """Appends history events and stamps new ones with the business time."""
    stamped = None
    added = []
    for event in right or []:
        if isinstance(event, dict) and "business_at" not in event:
            stamped = stamped or stamp()
            event = {**event, "business_at": stamped}
        added.append(event)
    return operator.add(list(left or []), added)

from Governance.state_fields import GovernanceFields


class PlanningState(GovernanceFields, total=False):

    # --- Input of the run (services/agent_service.py) ---
    instruction: str                     # current message of the employee
    available_tools: list[dict[str, Any]]
    chat_history: list[dict[str, Any]]   # last chat messages {"role", "content"}
    process_context: dict[str, Any]      # name and description from process_list
    writer: dict[str, Any]               # who wrote the last message: {"id", "name", "role"} (services/user_service.py)
    playbook_id: str | None              # process playbook of this run (Agent/playbooks.py)
    # process_id, autonomy_level: see GovernanceFields

    # Trigger metadata of the current agent run.
    trigger: str
    trigger_context: dict[str, Any]

    # --- Investigation (Agent/nodes/investigator_node.py) ---
    situation: dict[str, Any]            # Lagebild: summary, findings, open_questions, is_exception, options

    # --- Planning ---
    goal: str
    playbook_fit: str                    # standard | deviation | none
    deviation_reason: str
    proposed_steps: list[dict[str, Any]]
    plan: list[dict[str, Any]]
    current_step: int                    # index of the step in progress
    missing_info: list[str]
    abort_reason: str
    plan_valid: bool
    validation_errors: list[str]
    replan_count: int                    # plan revisions in this run (max. 2)
    replan_reason: str                   # failure the current revision fixes

    # --- Execution of the current step ---
    condition_result: str                # "true" | "false" | "unknown"
    condition_reason: str
    prepared_action: dict[str, Any]      # the action the executor may run
    step_results: dict[str, Any]         # step id -> {status, result, reason}
    execution_error: str
    expected_state: dict[str, Any]       # executor -> evaluator (target vs actual)
    verification_result: dict[str, Any]
    evaluation_result: NotRequired[Literal["next", "replan", "completed", "stop"]]
    waited_stages: list[str]             # playbook stages whose event was confirmed in this run
    announced_documents: list[str]       # documents already named in a wait message of this run
    wait_note: str                       # first sentence of the next wait message (e.g. invoice disputed)
    status: str

    # --- Process memory (kept across runs of the same chat) ---
    facts: dict[str, Any]                # confirmed by the employee (answers, notes)
    documents: dict[str, Any]            # doctype -> {"name", "docstatus"} created in this chat

    # --- Result ---
    final_result: dict[str, Any]         # outcome and summary of the Finalizer
    response: str                        # chat answer of the Responder

    # Decision history of the whole chat (appended, never reset). Each new
    # event gets the business time (simulated clock) next to its real
    # "timestamp": the log shows the business time (config/business_time.py).
    history: Annotated[list[dict[str, Any]], add_history]

