"""
Note tools: the agent's memory across processes (services/agent_notes.py).

    note_write   keep something worth knowing later    internal
    note_read    notes about a supplier, item, ...      read
"""

from services import agent_notes


RESULT_FIELDS = {"found": "bool", "count": "int", "name": "str", "data": "list"}


def get_notes_tool_specs() -> list[dict]:
    return [
        {
            "name": "note_write",
            "description": (
                "Keep a short note for later processes (the agent's memory), only for facts "
                "that matter again, e.g. 'Liefert seit 12/2026 nur dienstags' about a supplier "
                "or 'Type 550 was accepted as substitute for rolls on 14.12.' about an item. "
                "subject_type: supplier | item | process | general. subject: the supplier name "
                "or item code (\"\" for general). text: one or two sentences with the date. "
                "No guesses, only what happened or what someone said."
            ),
            "risk": "read",
            "side_effect": "internal",
            "context": "process",
            "parameters": {"subject_type": "str", "subject": "str", "text": "str"},
            "result_fields": {"created": "bool", "name": "str"},
        },
        {
            "name": "note_read",
            "description": (
                "Read notes of earlier processes. subject_type: supplier | item | process | "
                "general or \"\" for all. subject: part of the supplier name or item code, or "
                "\"\" for all. Newest first (max. 20)."
            ),
            "risk": "read",
            "parameters": {"subject_type": "str", "subject": "str"},
            "result_fields": RESULT_FIELDS,
        },
    ]


def run_notes_tool(tool: str, args: dict) -> dict:
    try:
        if tool == "note_write":
            note_id = agent_notes.write(args["subject_type"], args.get("subject") or "",
                                        args["text"], args.get("process_id"))
            result = {"created": True, "name": note_id}
        elif tool == "note_read":
            rows = agent_notes.read(args.get("subject_type") or "", args.get("subject") or "")
            data = [{k: r.get(k) for k in ("id", "subject_type", "subject", "text", "created_at")}
                    for r in rows]
            result = {"found": bool(data), "count": len(data),
                      "name": data[0]["id"] if data else None, "data": data}
        else:
            return {"status": "failed", "result": None, "errors": [f"Unknown tool '{tool}'."]}
        return {"status": "completed", "result": result}
    except (KeyError, ValueError, TypeError) as exc:
        return {"status": "failed", "result": None, "errors": [str(exc)]}
