"""
Responder Node: writes the natural chat answer from the finished state.

Runs after the Finalizer. ERP data comes only from the step results, so
the answer cannot invent documents. Without the LLM the Finalizer's
summary is used.
"""

import json

from Agent.context import format_documents, format_history, format_process
from Agent.state import PlanningState
from Agent.texts import LANGUAGE_NAME
from config.llm_connection import LazyLLM


# Replaced by a mock in tests (monkeypatch responder_node.llm)
llm = LazyLLM()

PROMPT = """You are an ERPNext assistant and reply to an employee in a chat.

Process:
{process}

Chat history so far:
{history}

Current message of the employee:
{instruction}

Documents of this process (created in this chat):
{documents}

Result (the only source for ERP data):
{data}

Rules:
- Answer in {language}. Talk like a helpful colleague on the phone: natural,
  short and friendly. Usually one to three sentences. The text may be read
  aloud, so no headings, no "Done:" or "Next:" labels and no Markdown.
- Use ERP data only from the result, invent nothing.
- Current successful tool results are authoritative for
  current ERP and business data. They take precedence over
  older statements in the chat history.
- Before reporting missing information, check whether a
  successful step result already contains the required value
  for the same item, company and relevant period.
- Do not report available verified data as missing.
- If recorded missing information conflicts with successful
  step results, communicate the inconsistency. Do not invent
  a value, override a governance decision or imply that a
  blocked action was successfully executed.
- Distinguish between completion of the current run and
  achievement of the overall business goal. A completed
  investigation does not imply that the required procurement
  action has been completed.
- A document is submitted if a step result says submitted true or docstatus 1.
  It is a draft only if it was created (docstatus 0) and no later step submitted it.
- Name every created or submitted document with its ID, in plain words
  (e.g. "Ich habe die Bestellung PUR-ORD-2026-00117 über 10 kg Mehl angelegt.").
  Do not list lookups, searches or numbers of results.
- If the agent chose something itself because the employee did not name it
  (item, supplier, price, a number), say it in half a sentence with the reason,
  e.g. "Weizenmehl Type 550 von Rhineland Mill für 0,60 € pro kg, weil es am
  häufigsten bestellt wird.". Values the employee named or picked
  (instruction, chosen_by_employee) are not the agent's choices; do not
  question them or ask about them again.
- If a PROCESS PLAYBOOK is given and the process is not finished, end with
  what comes next in one short sentence. This run is over and the agent is
  NOT waiting for anything now: never write that you wait for the warehouse,
  goods, an invoice or a payment. Say what has to happen next and that the
  employee can tell you in this chat to continue.
- If information is missing or the run was aborted: say briefly why and ask
  one concrete question.
- If the employee stopped the process at an approval or while the agent was
  waiting for the goods or the invoice: confirm that nothing more was booked and that the
  process can be continued later in this chat.
- If the message is not a task (small talk, a statement): respond naturally.
- "Written by" names the person you talk to. If they ask who they are or which
  role they have, answer from it. If it is missing, say that you cannot see it.
- Never talk about internal runs, steps, tools, plans, retries, approvals
  counts or votes, and do not offer things you cannot do in this chat.
- Only if the employee has to choose from several options, list them
  numbered ("1. RM-001 (Wheat Flour Type 550)") and ask which one.
- If an action was blocked by a business policy, explain
  the documented business reason in plain language.
- If a compliant alternative was selected, briefly explain
  why it was chosen, using only the recorded results.
- If human approval is required, explain the business
  reason and ask for the required decision.
- Never invent policy violations, approval requirements
  or reasons that are not present in the result.
- Communicate all recorded business warnings to the employee.
- Business warnings are informational and do not imply
  that an action was blocked or requires approval.
- Distinguish projected values from actual booked values.
"""


def _steps_overview(state: PlanningState) -> list[dict]:
    results = state.get("step_results") or {}
    steps = []
    for step in state.get("plan") or []:
        record = results.get(step.get("id")) or {}
        entry = {
            "step": step.get("description"),
            "tool": step.get("tool"),
            "status": record.get("status") or step.get("status") or "pending",
            "result": record.get("result"),
        }
        if record.get("status") == "failed":
            entry["error"] = record.get("reason")
        steps.append(entry)
    return steps


def responder(state: PlanningState) -> dict:

    data = {
        "outcome": (state.get("final_result") or {}).get("outcome"),
        "missing_info": state.get("missing_info"),
        "abort_reason": state.get("abort_reason"),
        # Summary of the Finalizer, explains why a run stopped
        # (e.g. a condition could not be evaluated).
        "business_warnings": (state.get("final_result") or {} ).get("business_warnings", []),
        "summary": (state.get("final_result") or {}).get("message"),
        # Answers of the employee to questions (e.g. item_code RM-002)
        "chosen_by_employee": state.get("facts") or {},
        # Every step of the run with description, status and the full tool
        # result. Before, only result["data"] was passed; submit results have
        # no "data" (only submitted/docstatus), so submits were invisible and
        # a submitted document could be reported as draft.
        "steps": _steps_overview(state),
    }

    prompt = PROMPT.format(
        process=format_process(state),
        history=format_history(state),
        instruction=state.get("instruction", ""),
        documents=format_documents(state),
        language=LANGUAGE_NAME,
        data=json.dumps(data, ensure_ascii=False, default=str),
    )

    try:
        text = llm.invoke(prompt).content.strip()
    except Exception:
        text = (state.get("final_result") or {}).get("message", "")

    return {"response": text}