"""
Formatiert Chatverlauf und Prozesskontext für LLM-Prompts.
"""

from Agent.playbooks import playbook_for_state, playbook_prompt_text
from Agent.state import PlanningState


def format_history(state: PlanningState, max_chars: int = 2000) -> str:
    lines = [
        f"{'Employee' if m.get('role') == 'user' else 'Assistant'}: "
        f"{(m.get('content') or '')[:max_chars]}"
        for m in state.get("chat_history") or []
    ]
    return "\n".join(lines) or "(empty)"


def format_process(state: PlanningState) -> str:
    ctx = state.get("process_context") or {}
    text = (
        f"Name: {ctx.get('name') or '-'}\n"
        f"Description: {ctx.get('description') or '-'}\n"
        f"Autonomy level: {state.get('autonomy_level') or '-'}"
    )

    # Company rules for this process (playbooks/*.yaml), if one matches
    playbook = playbook_for_state(state)
    if playbook:
        text += (
            "\n\nPROCESS PLAYBOOK (how this company runs the process):\n"
            + playbook_prompt_text(playbook)
        )

    return text