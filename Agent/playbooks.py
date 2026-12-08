"""
Process playbooks: how the company runs a business process
(e.g. Purchase-to-Pay), stored as YAML files in /playbooks.

The matching playbook is given to the agent as context:
- Planner, Replanner, Responder: the whole playbook (via format_process)
- Action Preparer: its defaults (e.g. the standard warehouse) and the
  choices of the current autonomy level (playbook_choices)

Selection is a simple, transparent keyword match ("triggers") on the
process name and description, the current message and the chat history.
Hard limits stay in the governance layer (Governance/config.yaml).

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


def _hits(playbook: dict[str, Any], text: str) -> int:
    """Number of triggers found (at the start of a word)."""
    return sum(
        1 for trigger in playbook.get("triggers") or []
        if re.search(rf"\b{re.escape(str(trigger).lower())}", text)
    )


def select_playbook(*texts: str | None) -> dict[str, Any] | None:
    """The playbook with the most trigger hits, or None."""

    text = " ".join(t for t in texts if t).lower()
    if not text:
        return None

    scored = [(_hits(p, text), p) for p in load_playbooks()]
    scored = [(hits, p) for hits, p in scored if hits > 0]
    if not scored:
        return None

    return max(scored, key=lambda item: item[0])[1]


def playbook_for_state(state: dict[str, Any]) -> dict[str, Any] | None:
    """Playbook for the current run (process, message and chat history)."""

    ctx = state.get("process_context") or {}
    history = " ".join(m.get("content") or "" for m in state.get("chat_history") or [])
    return select_playbook(ctx.get("name"), ctx.get("description"), state.get("instruction"), history)


# Blocks that are not sent with the whole playbook: the triggers are only
# needed for the selection, the choices go to the Action Preparer for the
# current autonomy level only (playbook_choices). With the choices in the
# Planner prompt, the Planner asked "which flour?" before any lookup.
HIDDEN_BLOCKS = ("triggers:", "choices:")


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


def playbook_choices(playbook: dict[str, Any] | None, level: str | None) -> dict[str, str]:
    """
    What the agent decides itself on this autonomy level, e.g.
    {"item": "several purchase items fit ...: take the item ordered most often ..."}.
    A rule for the level (L1 / L2 / L3) wins over the rule for "all".
    """

    result = {}
    for name, rule in ((playbook or {}).get("choices") or {}).items():
        if not isinstance(rule, dict):
            continue
        text = rule.get(level) or rule.get("all")
        if not text:
            continue
        result[str(name)] = f"{rule['when']}: {text}" if rule.get("when") else str(text)
    return result
