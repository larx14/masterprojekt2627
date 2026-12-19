"""
Follow-up tools (Wiedervorlagen), store: autonomy/agenda.py, table agenda.

    followup_create   look at this process again at a later time   internal
    followup_cancel   a follow-up is no longer needed               internal
    followup_list     open follow-ups of this process               read

Nothing is executed at the due time by itself: the process gets the
reason as a new message and the agent looks at the situation again.
"""

from datetime import datetime

from autonomy import agenda
from config import clock


RESULT_FIELDS = {"found": "bool", "count": "int", "name": "str", "data": "list"}


def get_agenda_tool_specs() -> list[dict]:
    return [
        {
            "name": "followup_create",
            "description": (
                "Set a follow-up (Wiedervorlage) for THIS process: at due_at the agent gets "
                "the reason as a new message and does the task then. If the employee wants "
                "something done later ('in 2 minutes', 'tomorrow'), this is the only step now - "
                "do not do the task already. Use it when "
                "something can only be checked later, e.g. a promised delivery date, an "
                "invoice that should have arrived, an answer of a supplier. due_at: "
                "'YYYY-MM-DD' (08:00) or 'YYYY-MM-DDTHH:MM' in the company's LOCAL time "
                "(see CURRENT TIME; 'in 2 minutes' = current time + 2 minutes), in the "
                "future, max. 60 days. "
                "reason: what to check then, with the facts (document number, item, quantity), "
                "e.g. 'Check whether the remaining 200 kg flour of PUR-ORD-2026-00117 arrived; "
                "otherwise ask the supplier.' Max. 5 open follow-ups per process."
            ),
            "risk": "read",
            "side_effect": "internal",
            "context": "process",
            "parameters": {"due_at": "str", "reason": "str"},
            "result_fields": {"created": "bool", "name": "str", "due_at": "str", "due_local": "str"},
        },
        {
            "name": "followup_cancel",
            "description": (
                "Cancel an open follow-up of this process that is no longer needed "
                "(e.g. the goods arrived early). followup_id: the id from followup_list."
            ),
            "risk": "read",
            "side_effect": "internal",
            "context": "process",
            "parameters": {"followup_id": "str"},
            "result_fields": {"cancelled": "bool", "name": "str"},
        },
        {
            "name": "followup_list",
            "description": "The open follow-ups of this process (id, due_local = local time, reason).",
            "risk": "read",
            "context": "process",
            "parameters": {},
            "result_fields": RESULT_FIELDS,
        },
    ]


def _local(value) -> str:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return clock.local_text(value)


def run_agenda_tool(tool: str, args: dict) -> dict:
    process_id = args.get("process_id")
    try:
        if tool == "followup_create":
            row = agenda.create(process_id, args["due_at"], args["reason"])
            result = {"created": True, "name": row["id"], "due_at": row["due_at"],
                      "due_local": row["due_local"]}
        elif tool == "followup_cancel":
            followup_id = str(args["followup_id"]).strip().lstrip("#")
            if not agenda.cancel(followup_id, process_id):
                raise ValueError(f"No open follow-up {followup_id} in this process.")
            result = {"cancelled": True, "name": followup_id}
        elif tool == "followup_list":
            rows = agenda.of_process(process_id) if process_id else []
            data = [{"id": r["id"], "due_local": _local(r["due_at"]), "reason": r["reason"]} for r in rows]
            result = {"found": bool(data), "count": len(data),
                      "name": data[0]["id"] if data else None, "data": data}
        else:
            return {"status": "failed", "result": None, "errors": [f"Unknown tool '{tool}'."]}
        return {"status": "completed", "result": result}
    except (KeyError, ValueError, TypeError) as exc:
        return {"status": "failed", "result": None, "errors": [str(exc)]}
