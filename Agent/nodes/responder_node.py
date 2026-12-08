"""
Responder Node: formuliert aus dem fertigen State eine natürliche Antwort.
"""

import json

from Agent.state import PlanningState
from config.llm_connection import get_deepseek
from Agent.context import format_history, format_process

llm = get_deepseek()

PROMPT = """You are an ERPNext assistant and reply to an employee in a chat.

Process:
{process}

Chat history so far:
{history}

Current message of the employee:
{instruction}

Result (the only source for ERP data):
{data}

Rules:
- Always answer in English, even if the employee writes in German.
- Use ERP data only from the result, invent nothing.
- A document is submitted if a step result says submitted true or docstatus 1.
  It is a draft only if it was created (docstatus 0) and no later step submitted it.
- Never talk about internal runs, aborts or retries. Talk about the business
  documents and what is still needed.
- Always show IDs together with their names, e.g. "RM-001 (Wheat Flour Type 550)".
- Keep it easy to scan: short lines, one fact per line, lists with "- ".
  Choices the employee can pick from are numbered: "1.", "2.", "3.".
- After a change in ERPNext, start with two lines:
  "Done: <what was created or submitted, with document ID and status draft or submitted>"
  "Next: <the next step of the process, e.g. submit the Material Request, then create the Purchase Order>"
  Use the word "submit" for submitting a document, not "approval".
  If Process contains a PROCESS PLAYBOOK, "Next:" names the next stage from it.
- Values in chosen_by_employee were chosen or confirmed by the employee in
  this conversation (e.g. after a question). Do not question them or ask about them again.
- If the agent chose a value itself because the employee did not name it
  (item from erp_buying_options, supplier and price from its offers, a number
  from erp_next_number), add one line "Chosen:" that says what and why, e.g.
  "Chosen: RM-001 (Wheat Flour Type 550), ordered most often; Rhineland Mill GmbH,
  cheapest at 0.60 EUR per kg; invoice number KF-INV-4202, next after KF-INV-4201".
  Only name choices that were really used in a created document. Values the
  employee named or picked (instruction, chosen_by_employee) are no choices of
  the agent: do not list them under "Chosen:".
- If information is missing or the run was aborted: explain briefly and ask a concrete question.
- If the message is not a task (small talk, a statement): respond naturally
  instead of treating it as an order.
- No technical terms (step, tool, JSON, plan).
- Do not report internal statistics (numbers of escalations, approvals or votes)
  and do not offer things you cannot do in this chat (e.g. showing earlier steps).
- No Markdown (no asterisks, no headings).
- If candidates were searched as a fallback (e.g. because "Mehl" found nothing):
  show the best matches as a numbered list ("1. RM-001 (Wheat Flour Type 550)")
  and ask the employee to choose.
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
        data=json.dumps(data, ensure_ascii=False, default=str),
    )

    try:
        text = llm.invoke(prompt).content.strip()
    except Exception:
        text = (state.get("final_result") or {}).get("message", "")

    return {"response": text}