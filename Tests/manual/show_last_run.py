"""
Shows what the agent did in the last run of a chat: selected playbook,
the plan (with conditions and stages), the status of every step, the
gate decisions and the outcome. Reads the LangGraph checkpointer
(Supabase), changes nothing.

    python -m Tests.manual.show_last_run <process_id>

The process_id is the chat's id (shown in the URL / GET /processes).
"""

import json
import sys

from Agent.graph import get_graph


def short(value, limit=300):
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + " …"


def main(process_id: str) -> None:
    snapshot = get_graph().get_state({"configurable": {"thread_id": process_id}})
    state = snapshot.values
    if not state:
        print("No agent state for this process.")
        return

    history = state.get("history") or []
    start = max((i for i, h in enumerate(history) if h.get("event") == "run_started"), default=0)

    print("instruction    :", state.get("instruction"))
    print("autonomy_level :", state.get("autonomy_level"))
    print("playbook_id    :", state.get("playbook_id"))
    print("status         :", state.get("status"))
    print("waiting in     :", list(snapshot.next) or "-")
    print()

    print("PLAN")
    results = state.get("step_results") or {}
    for step in state.get("plan") or []:
        result = results.get(step["id"]) or {}
        print(f"- {step['id']} [{step.get('stage')}] {step['tool']}: {step['description']}")
        print(f"    status: {step.get('status')} / {result.get('status')}  reason: {result.get('reason') or ''}")
        if step.get("execution_condition"):
            print("    condition:", short(step["execution_condition"]))
    print()

    print("EVENTS OF THE LAST RUN")
    for event in history[start:]:
        name = event.get("event")
        details = {k: v for k, v in event.items()
                   if k in ("playbook_id", "playbook_selection", "goal", "missing_info",
                            "abort_reason", "status", "decision", "reason", "step_id",
                            "conf_consistency", "risk", "stage", "answer", "outcome")}
        print(f"- {name}: {short(details)}")
    print()

    final = state.get("final_result") or {}
    print("outcome :", final.get("outcome"))
    print("summary :", final.get("message"))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(1)
    main(sys.argv[1])
