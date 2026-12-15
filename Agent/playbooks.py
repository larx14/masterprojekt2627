"""
Process playbooks: how the company runs a business process
(e.g. Purchase-to-Pay), stored as YAML files in /playbooks.

The playbook of a run is chosen ONCE when the run starts
(select_for_run in services/agent_service.py) and stored in the state
as playbook_id. Every node then reads the same playbook with
playbook_for_state(), so the selection cannot change in the middle of
a run (e.g. after a resume).

Selection: transparent keyword match ("triggers") on the process name
and description, the current message and the chat history. If nothing
matches, the playbook marked "default: true" is used. Without a
playbook the agent would miss the company defaults (e.g. the standard
warehouse) and ask for them.

What the playbook is used for:
- Planner, Replanner, Responder: the playbook text (playbook_prompt_text)
- Action Preparer: defaults and choices
- Event wait node: the stages with waits_for (stage_for_step)

The playbook is the same on every autonomy level. The autonomy level
is only used in the Governance Gate.

New process: put another YAML file into /playbooks, no code change.
"""

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml


PLAYBOOK_DIR = Path(__file__).resolve().parent.parent / "playbooks"


@lru_cache(maxsize=1)
def load_playbooks() -> tuple[dict[str, Any], ...]:
    """All playbooks from /playbooks (loaded once per server start)."""

    playbooks = []
    for path in sorted(PLAYBOOK_DIR.glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        data = yaml.safe_load(text) or {}
        if isinstance(data, dict) and data.get("id"):
            playbooks.append({**data, "_text": text})
    return tuple(playbooks)


def get_playbook(playbook_id: str | None) -> dict[str, Any] | None:
    return next((p for p in load_playbooks() if p["id"] == playbook_id), None)


def _hits(playbook: dict[str, Any], text: str) -> int:
    """Number of triggers found (at the start of a word)."""
    return sum(
        1 for trigger in playbook.get("triggers") or []
        if re.search(rf"\b{re.escape(str(trigger).lower())}", text)
    )


def select_playbook(*texts: str | None) -> tuple[dict[str, Any] | None, str]:
    """
    (playbook, how it was selected). The playbook with the most trigger
    hits; without hits the default playbook; else (None, "none").
    """

    text = " ".join(t for t in texts if t).lower()
    scored = [(_hits(p, text), p) for p in load_playbooks()] if text else []
    scored = [(hits, p) for hits, p in scored if hits > 0]
    if scored:
        hits, playbook = max(scored, key=lambda item: item[0])
        return playbook, f"triggers ({hits} hits)"

    default = next((p for p in load_playbooks() if p.get("default")), None)
    if default:
        return default, "default"
    return None, "none"


def playbook_of_documents(doctypes: set[str]) -> dict[str, Any] | None:
    """The playbook whose stages hold most of these document types (a process
    that already has documents keeps its playbook), None if none or a tie."""
    scored = []
    for playbook in load_playbooks():
        stage_docs = {s.get("document") for s in playbook_stages(playbook)}
        hits = len(doctypes & stage_docs)
        if hits:
            scored.append((hits, playbook))
    scored.sort(key=lambda item: -item[0])
    if scored and (len(scored) == 1 or scored[0][0] > scored[1][0]):
        return scored[0][1]
    return None


def select_for_run(state: dict[str, Any]) -> tuple[str | None, str]:
    """(playbook_id, how) for a new run: the documents the process already
    has (e.g. a payment e-mail in a selling process stays selling), else
    keywords of process, message and chat history."""

    if state.get("process_id"):
        try:
            from services import process_documents
            doctypes = set(process_documents.documents_of(state["process_id"]))
        except Exception:                          # no database: keywords only
            doctypes = set()
        playbook = playbook_of_documents(doctypes) if doctypes else None
        if playbook:
            return playbook["id"], f"documents of the process ({', '.join(sorted(doctypes))})"

    ctx = state.get("process_context") or {}
    history = " ".join(m.get("content") or "" for m in state.get("chat_history") or [])
    playbook, how = select_playbook(
        ctx.get("name"), ctx.get("description"), state.get("instruction"), history
    )
    return (playbook["id"] if playbook else None), how


def playbook_for_state(state: dict[str, Any]) -> dict[str, Any] | None:
    """The playbook of the current run (playbook_id), else a fresh selection."""

    if state.get("playbook_id"):
        return get_playbook(state["playbook_id"])
    playbook_id, _ = select_for_run(state)
    return get_playbook(playbook_id)


# Blocks that are not sent with the playbook text: the triggers are only
# needed for the selection, the choices only by the Action Preparer.
# With the choices in the Planner prompt, the Planner asked "which flour?"
# before any lookup.
HIDDEN_BLOCKS = ("triggers:", "choices:", "default:")


def playbook_prompt_text(playbook: dict[str, Any]) -> str:
    """The YAML text for the prompt, without the blocks in HIDDEN_BLOCKS."""

    lines, skip = [], False
    for line in playbook["_text"].splitlines():
        if line.startswith(HIDDEN_BLOCKS):
            skip = True
            continue
        if skip and line and not line.startswith((" ", "-", "#")):
            skip = False
        if not skip:
            lines.append(line)
    return "\n".join(lines).strip()


def playbook_defaults(playbook: dict[str, Any] | None) -> dict[str, Any]:
    return dict((playbook or {}).get("defaults") or {})


def playbook_choices(playbook: dict[str, Any] | None) -> dict[str, str]:
    """
    What the agent decides itself when the employee leaves it open, e.g.
    {"item": "several purchase items fit ...: take the item ordered most often ..."}.
    """

    result = {}
    for name, rule in ((playbook or {}).get("choices") or {}).items():
        if isinstance(rule, dict) and rule.get("rule"):
            text = str(rule["rule"])
            result[str(name)] = f"{rule['when']}: {text}" if rule.get("when") else text
    return result


def playbook_stages(playbook: dict[str, Any] | None) -> list[dict[str, Any]]:
    return [s for s in (playbook or {}).get("stages") or [] if isinstance(s, dict) and s.get("id")]


def stage_for_step(playbook: dict[str, Any] | None, step: dict[str, Any] | None) -> dict[str, Any] | None:
    """
    The playbook stage a plan step belongs to.

    1. The stage id the Planner set on the step ("stage").
    2. Otherwise the latest stage whose document is named in the step
       description ("Create the Purchase Invoice from the Purchase Receipt"
       -> invoice, because the target document belongs to the later stage).
    """

    stages = playbook_stages(playbook)
    if not step or not stages:
        return None

    by_id = {s["id"]: s for s in stages}
    if step.get("stage") in by_id:
        return by_id[step["stage"]]

    text = (step.get("description") or "").lower()
    named = [s for s in stages if s.get("document") and s["document"].lower() in text]
    return named[-1] if named else None
