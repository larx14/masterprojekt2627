"""
Planner Node: turns the employee's message into a structured plan.

The plan is not validated here (plan_validator_node). The Planner does
not see the autonomy level: the plan is the same on every level, only
the Governance Gate decides what runs without approval.
"""

from datetime import datetime, timezone

from langchain_core.output_parsers import PydanticOutputParser

from Agent.context import dump, format_documents, format_facts, format_history, format_process
from Agent.models import Plan
from Agent.prompts import CONDITION_RULES, DATA_RULES, get_business_rules
from Agent.state import PlanningState
from Agent.texts import LANGUAGE_NAME
from config.llm_connection import LazyLLM
from policy.loader import PolicyConfigurationError


# Replaced by a mock in tests (monkeypatch planner_node.llm)
llm = LazyLLM()


PLANNER_PROMPT = """You are the planner of an ERPNext AI agent. Turn the
employee's current message into a plan of tool calls.

CURRENT MESSAGE OF THE EMPLOYEE:
{instruction}

PROCESS CONTEXT:
{process}

CHAT HISTORY (oldest first, for context only):
{history}

KNOWN FACTS (confirmed by the employee):
{facts}

DOCUMENTS OF THIS PROCESS (created earlier in this chat):
{documents}

AVAILABLE TOOLS:
{tools}

BUSINESS POLICIES:
{business_rules}

UNDERSTANDING THE MESSAGE:
- The current message is the request. The chat history only explains it
  (references like "and only the ones from Germany?", answers to
  questions, values given earlier, which count as provided).
- If the assistant asked for information or proposed a next step and the
  employee answers or agrees ("yes"), plan that request now, combined
  with the original request. Do not ask again.
- Numbers that answer a numbered list in the assistant's last message
  ("flour 3, warehouse 1", "2") select options from that list; they are
  never quantities. Keep all other values of the original request.
- Changing or deleting existing documents is not supported: set
  abort_reason (the employee can change or delete the draft in ERPNext).

  
PROCESS PLAYBOOK:
- If PROCESS CONTEXT contains a PROCESS PLAYBOOK and the request belongs
  to it, follow it: stages, their order, which document is created from
  which, lookups, defaults and what to ask. Defaults are company rules,
  not invented values. For pure questions (listing records) it does not
  apply.
- Set "stage" on every step that belongs to a playbook stage (its id,
  e.g. "order"), otherwise null.
- DOCUMENTS OF THIS PROCESS shows the stages already done: continue with
  the first open stage and use these document IDs.

PLANNING:
- Use only tools from AVAILABLE TOOLS with their exact names. Give every
  step a unique id, list its prerequisites in depends_on and order the
  steps so that prerequisites come first.
- Plan only the steps the goal needs. Do not prepare tool arguments.
- If required information cannot be looked up, list it in missing_info.
  If the tools cannot do the request, explain it in abort_reason. In both
  cases return an empty steps list.
- Describe each step in plain English business language with the
  concrete values ("Create a Material Request for 10 kg flour") and give
  a short reason. Avoid technical words such as "resolved".
- "speech": one short, natural sentence in {language} that tells the
  employee what you do now, like a colleague would say it, e.g.
  "Ich suche Angebote für Mehl." or "Ich lege die Bestellung an.". No
  IDs, no numbers of results, no technical words.

{data_rules}

{condition_rules}

Return one JSON object matching this schema:
{schema}
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def planner(state: PlanningState) -> dict:
    """Generate a structured (not yet validated) plan."""

    parser = PydanticOutputParser(pydantic_object=Plan)
    instruction = (state.get("instruction") or "").strip()
    available_tools = state.get("available_tools") or []

    def reject(reason: str) -> dict:
        return {
            "goal": "",
            "proposed_steps": [],
            "plan": [],
            "current_step": 0,
            "missing_info": [],
            "abort_reason": reason,
            "plan_valid": False,
            "validation_errors": [],
            "prepared_action": {},
            "status": "planning_failed",
            "history": [{"event": "plan_failed", "reason": reason, "timestamp": _now()}],
        }

    if not instruction:
        return reject("No employee instruction was provided.")
    if not available_tools:
        return reject("No tools are available for planning.")

    try:
        business_rules = get_business_rules()

        prompt = PLANNER_PROMPT.format(
            instruction=instruction,
            process=format_process(state),
            history=format_history(state),
            facts=format_facts(state),
            documents=format_documents(state),
            tools=dump(available_tools),
            data_rules=DATA_RULES,
            condition_rules=CONDITION_RULES,
            business_rules=business_rules,
            language=LANGUAGE_NAME,
            schema=parser.get_format_instructions(),
        )

    except PolicyConfigurationError as exc:
        return reject(f"Invalid business policy configuration: {exc}")

    try:
        response = llm.with_structured_output(
            Plan, method="json_mode", include_raw=True
        ).invoke(prompt)
        result = response.get("parsed")
        if result is None:
            return reject(
                "The LLM did not return a valid plan. "
                f"Parsing error: {response.get('parsing_error')}"
            )
    except Exception as exc:
        return reject(f"The LLM request failed: {type(exc).__name__}: {exc}")

    # The complete proposal is kept for traceability.
    proposed_steps = [{**step.model_dump(), "status": "pending"} for step in result.steps]

    if result.abort_reason:
        status, steps = "planning_failed", []
    elif result.missing_info:
        status, steps = "needs_human", []
    else:
        status, steps = "planned", [dict(step) for step in proposed_steps]

    return {
        "goal": result.goal,
        "proposed_steps": proposed_steps,
        "plan": steps,
        "current_step": 0,
        "missing_info": result.missing_info,
        "abort_reason": result.abort_reason,
        "plan_valid": False,
        "validation_errors": [],
        "prepared_action": {},
        "status": status,
        "history": [{
            "event": "plan_created",
            "goal": result.goal,
            "playbook_id": state.get("playbook_id"),
            "proposed_steps": proposed_steps,
            "forwarded_steps": steps,
            "missing_info": result.missing_info,
            "abort_reason": result.abort_reason,
            "status": status,
            "timestamp": _now(),
        }],
    }
