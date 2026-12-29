"""
Process playbooks: how the company runs a business process
(e.g. Purchase-to-Pay), stored as YAML files in /playbooks.

The playbook of a run is chosen ONCE when the run starts
(select_for_run in services/agent_service.py) and stored in the state
as playbook_id. Every node then reads the same playbook with
playbook_for_state(), so the selection cannot change in the middle of
a run (e.g. after a resume).

Selection (transparent, no LLM), the first that decides wins:
1. the documents the process already has (a Sales Order: selling)
2. the event that started the run ("events" of the playbook, e.g. a
   purchase the agent starts itself because materials are missing)
3. words of the current message and of the process name and description.
   "strong_triggers" name the process clearly (a document number, a
   customer, "produzier") and count STRONG points, "triggers" only hint at
   it ("bestell", "liefer") and count 1. The playbook the chat used before
   gets STAY points, so a short answer ("50 Stück") does not change it.
4. the words of the chat history
5. the playbook marked "default: true"
Without a playbook the agent would miss the company defaults (e.g. the
standard warehouse) and ask for them.

What the playbook is used for:
- Planner, Replanner, Responder: the playbook text (playbook_prompt_text)
- Action Preparer: defaults and choices
- Event wait node: the stages with waits_for (stage_for_step)

The playbook is the same on every autonomy level. The autonomy level
is only used in the Governance Gate.

New process: put another YAML file into /playbooks, no code change.
Several processes need the same stages (e.g. selling and the supply of the
branches need the production): "- use: production" in the stages inserts
the document stages of that playbook, so they are written only once.
"""

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml


PLAYBOOK_DIR = Path(__file__).resolve().parent.parent / "playbooks"

STRONG = 3      # points of a strong trigger (a normal one: 1)
STAY = 2        # points for the playbook this chat used before


@lru_cache(maxsize=1)
def load_playbooks() -> tuple[dict[str, Any], ...]:
    """All playbooks from /playbooks (loaded once per server start)."""

    playbooks = []
    for path in sorted(PLAYBOOK_DIR.glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        data = yaml.safe_load(text) or {}
        if isinstance(data, dict) and data.get("id"):
            playbooks.append({**data, "_text": text})
    by_id = {p["id"]: p for p in playbooks}
    return tuple(_insert_used_stages(p, by_id) for p in playbooks)


# ------------------------------------------------------------ "- use: production"

USE_LINE = re.compile(r"^  - use: *([\w-]+).*\n?", re.M)


def _document_stages(playbook: dict[str, Any]) -> list[dict[str, Any]]:
    """The stages that write a document (without e.g. "check")."""
    return [s for s in playbook.get("stages") or [] if isinstance(s, dict) and s.get("document")]


def _stage_text(playbook: dict[str, Any], stage_id: str) -> str:
    """The YAML lines of one stage, exactly as written in the playbook."""
    lines = playbook["_text"].splitlines()
    start = next((i for i, line in enumerate(lines) if line.split("#")[0].rstrip() == f"  - id: {stage_id}"), None)
    if start is None:
        raise ValueError(f"Playbook {playbook['id']}: stage '{stage_id}' is not written as '  - id: {stage_id}'.")
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or lines[end].startswith("   ")):
        end += 1
    return "\n".join(lines[start:end]).rstrip()


def _insert_used_stages(playbook: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Replace every "- use: <playbook>" by the document stages of that playbook,
    in the data (waiting points) and in the text (prompts)."""

    def used(name: str) -> dict[str, Any]:
        if name not in by_id or name == playbook["id"]:
            raise ValueError(f"Playbook {playbook['id']}: unknown playbook '{name}' in 'use'.")
        return by_id[name]

    stages = []
    for stage in playbook.get("stages") or []:
        if isinstance(stage, dict) and stage.get("use"):
            stages += _document_stages(used(stage["use"]))
        else:
            stages.append(stage)

    def text_of(match: re.Match) -> str:
        source = used(match.group(1))
        return "\n".join(_stage_text(source, s["id"]) for s in _document_stages(source)) + "\n"

    return {**playbook, "stages": stages, "_text": USE_LINE.sub(text_of, playbook["_text"])}


def get_playbook(playbook_id: str | None) -> dict[str, Any] | None:
    return next((p for p in load_playbooks() if p["id"] == playbook_id), None)


def _found(trigger: Any, text: str) -> bool:
    """A trigger matches at the start of a word ("bestell": "bestellen"). It may
    be a small regular expression, e.g. "stell\\w* .*her" for "stelle 50 Brote her"."""
    trigger = str(trigger).lower()
    try:
        return re.search(rf"\b(?:{trigger})", text) is not None
    except re.error:
        return re.search(rf"\b{re.escape(trigger)}", text) is not None


def _points(playbook: dict[str, Any], text: str) -> int:
    """How clearly a text names the process of this playbook."""
    return (sum(_found(t, text) for t in playbook.get("triggers") or [])
            + STRONG * sum(_found(t, text) for t in playbook.get("strong_triggers") or []))


def select_playbook(
    *texts: str | None,
    previous: str | None = None,
    among: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """
    (playbook, how it was selected). The playbook with the most points for the
    texts; without any point the default playbook; else (None, "none").

    previous: the playbook this chat used before (gets STAY points)
    among:    only these playbooks (default: all)
    """

    text = " ".join(t for t in texts if t).lower()
    points = [(_points(p, text), p) for p in among or load_playbooks()] if text else []
    if any(n for n, _ in points):
        # With equal points the first one wins (order of the file names)
        n, playbook = max(points, key=lambda item: item[0] + (STAY if item[1]["id"] == previous else 0))
        return playbook, f"triggers ({n} points)" if n else "as before"

    default = next((p for p in load_playbooks() if p.get("default")), None)
    if default:
        return default, "default"
    return None, "none"


def playbooks_of_documents(doctypes: set[str]) -> list[dict[str, Any]]:
    """The playbooks whose stages hold most of these document types."""
    found = [(len(doctypes & {s.get("document") for s in playbook_stages(p)}), p) for p in load_playbooks()]
    most = max((n for n, _ in found), default=0)
    return [p for n, p in found if n == most] if most else []


def playbook_of_event(event_type: str | None) -> dict[str, Any] | None:
    """The playbook an event belongs to ("events" in the YAML), else None."""
    return next((p for p in load_playbooks() if event_type and event_type in (p.get("events") or [])), None)


def previous_playbook(history: list[dict[str, Any]] | None) -> str | None:
    """The playbook of the last run of this chat; None for the first run or if
    nothing in the chat had named a process yet (default)."""
    last = next((e for e in reversed(history or []) if e.get("event") == "run_started"), None)
    if not last or str(last.get("playbook_selection") or "default").startswith("default"):
        return None
    return last.get("playbook_id")


def _document_types(process_id: str | None) -> set[str]:
    if not process_id:
        return set()
    try:
        from services import process_documents
        return set(process_documents.documents_of(process_id))
    except Exception:                              # no database: words only
        return set()


def select_for_run(state: dict[str, Any], previous: str | None = None) -> tuple[str | None, str]:
    """(playbook_id, how) for a new run, see "Selection" in the module doc.
    previous: the playbook of the last run of this chat (previous_playbook)."""

    # 1. The documents of the process, e.g. a payment e-mail in a selling
    #    process stays selling.
    doctypes = _document_types(state.get("process_id"))
    fitting = playbooks_of_documents(doctypes)
    if len(fitting) > 1 and previous in [p["id"] for p in fitting]:
        fitting = [p for p in fitting if p["id"] == previous]
    if len(fitting) == 1:
        return fitting[0]["id"], f"documents of the process ({', '.join(sorted(doctypes))})"

    # 2. The event that started the run
    playbook = playbook_of_event((state.get("trigger_context") or {}).get("event_type"))
    if playbook and (not fitting or playbook in fitting):
        return playbook["id"], f"event {state['trigger_context']['event_type']}"

    # 3. + 4. Words (if the documents fit several playbooks: only these)
    ctx = state.get("process_context") or {}
    playbook, how = select_playbook(ctx.get("name"), ctx.get("description"), state.get("instruction"),
                                    previous=previous, among=fitting or None)
    if how in ("default", "none") and previous:
        return previous, "as before"
    if how in ("default", "none"):
        history = " ".join(m.get("content") or "" for m in state.get("chat_history") or [])
        playbook, how = select_playbook(history, among=fitting or None)
        if how in ("default", "none") and fitting:
            playbook = next((p for p in fitting if p.get("default")), fitting[0])
            how = f"documents of the process ({', '.join(sorted(doctypes))})"
    return (playbook["id"] if playbook else None), how


def playbook_for_state(state: dict[str, Any]) -> dict[str, Any] | None:
    """The playbook of the current run (playbook_id), else a fresh selection."""

    if state.get("playbook_id"):
        return get_playbook(state["playbook_id"])
    playbook_id, _ = select_for_run(state)
    return get_playbook(playbook_id)


# Blocks that are not sent with the playbook text: triggers and events are
# only needed for the selection, the choices only by the Action Preparer.
# With the choices in the Planner prompt, the Planner asked "which flour?"
# before any lookup.
HIDDEN_BLOCKS = ("triggers:", "strong_triggers:", "events:", "choices:", "default:")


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
       Several stages with the same document (the two Stock Entries of a
       production): the one whose name is in the description, too.
    """

    stages = playbook_stages(playbook)
    if not step or not stages:
        return None

    by_id = {s["id"]: s for s in stages}
    if step.get("stage") in by_id:
        return by_id[step["stage"]]

    text = (step.get("description") or "").lower()
    named = [s for s in stages if s.get("document") and s["document"].lower() in text]
    if not named:
        return None
    same = [s for s in named if s["document"] == named[-1]["document"]]
    return next((s for s in same if s["id"].replace("_", " ") in text), named[-1])
