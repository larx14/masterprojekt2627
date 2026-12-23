"""
Formats the context of a run for the LLM prompts
(Planner, Replanner, Action Preparer, Responder).
"""

import json
from typing import Any

from Agent.playbooks import playbook_for_state, playbook_prompt_text


def dump(value: Any) -> str:
    """JSON for prompts (readable, umlauts kept)."""
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def format_history(state: dict[str, Any], max_chars: int = 2000) -> str:
    lines = [
        f"{'Employee' if m.get('role') == 'user' else 'Assistant'}: "
        f"{(m.get('content') or '')[:max_chars]}"
        for m in state.get("chat_history") or []
    ]
    return "\n".join(lines) or "(empty)"


ROLES = {"admin": "administrator", "employee": "employee"}


def format_writer(state: dict[str, Any]) -> str:
    """'Written by: Alex (administrator)'; empty if nobody is known (e-mail, goal, old page)."""

    writer = state.get("writer") or {}
    role = ROLES.get(writer.get("role"))
    if not writer.get("name") or not role:
        return ""
    return (
        f"Written by: {writer['name']} ({role}, from the ERPNext login)\n"
        "Only for your information: do not plan, allow or refuse anything because of the role."
    )


def format_process(state: dict[str, Any]) -> str:
    """
    Process name, description, who is writing and the process playbook.

    The autonomy level is deliberately not part of it: the plan is the
    same on every level, only the Governance Gate uses the level.
    """

    ctx = state.get("process_context") or {}
    text = (
        f"Name: {ctx.get('name') or '-'}\n"
        f"Description: {ctx.get('description') or '-'}"
    )

    writer = format_writer(state)
    if writer:
        text += "\n" + writer

    playbook = playbook_for_state(state)
    if playbook:
        text += (
            "\n\nPROCESS PLAYBOOK (how this company runs the process):\n"
            + playbook_prompt_text(playbook)
        )

    return text


DOCSTATUS = {0: "draft", 1: "submitted", 2: "cancelled"}


def format_documents(state: dict[str, Any]) -> str:
    """Documents created in this chat, e.g. 'Purchase Order: PUR-ORD-2026-00012 (submitted)'."""

    lines = [
        f"{doctype}: {doc.get('name')} ({DOCSTATUS.get(doc.get('docstatus'), 'unknown')})"
        for doctype, doc in (state.get("documents") or {}).items()
        if isinstance(doc, dict) and doc.get("name")
    ]
    return "\n".join(lines) or "None"


def format_facts(state: dict[str, Any]) -> str:
    return dump(state["facts"]) if state.get("facts") else "None"
