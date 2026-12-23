"""
Test cases of the evaluation: which process belongs to which test case.

The name of a process carries its test case, e.g. "T01 Filiale Werden".
For every run the agent service takes the number from the name
(services/agent_service.py), the governance gate writes it to the decision
log (scenario_id), and report, plot and label_tool filter by it
(--scenario T01). A purchase the agent starts itself for a production gets
the number of that process (services/material_supply.py).

    split_name("T01 Filiale Werden")  -> ("T01", "Filiale Werden")
    split_name("Mehl")                -> (None, "Mehl")

T01, T02 ... are the test cases, P01, P02 ... the scenarios of the simulation.
The LLM gets the process name without the number.

Processes nobody names by hand (order portal, e-mail, proactive agent) get
their test case afterwards, when the run is over:

    python -m Governance.scenario T05 --process "Portal-Bestellung: Lake"
"""

import argparse
import re
import sys
from typing import Any, Callable


SCENARIO_ID = re.compile(r"[TP]\d{2,3}", re.I)
IN_NAME = re.compile(rf"\s*\[?({SCENARIO_ID.pattern})(?!\w)\]?[\s:–-]*", re.I)

# The process itself and the purchases it started (goal_key "materials:<process>:<supplier>")
FIND = """
    WITH named AS (
        SELECT id FROM public.process_list
        WHERE id::text = %s OR strpos(lower(name), lower(%s)) > 0
    )
    SELECT p.id, p.name, p.autonomy_level, p.created_at,
           (SELECT count(*) FROM public.decision_log d WHERE d.process_id = p.id)
    FROM public.process_list p
    WHERE p.id IN (SELECT id FROM named)
       OR EXISTS (SELECT 1 FROM named n WHERE starts_with(p.goal_key, 'materials:' || n.id || ':'))
    ORDER BY p.created_at
"""


def split_name(name: str | None) -> tuple[str | None, str | None]:
    """(test case, name without it); (None, name) for a normal process."""

    match = IN_NAME.match(name or "")
    if not match:
        return None, name
    return match.group(1).upper(), name[match.end():].strip() or None


def with_scenario(scenario_id: str | None, name: str | None) -> str:
    """'T01 Einkauf: Fresh Yeast'; the name unchanged without a test case."""

    if not scenario_id:
        return name or ""
    return f"{scenario_id} {split_name(name)[1] or ''}".strip()


# ------------------------------------------------------------------ afterwards

def assign(
    scenario_id: str,
    process: str,
    execute: Callable[..., Any],
    ask: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
) -> int:
    """Put the processes (ID or part of the name) into a test case, after one confirmation."""

    rows = execute(FIND, (process, process)) or []
    if not rows:
        out("Kein passender Prozess gefunden.")
        return 0

    for process_id, name, level, created_at, decisions in rows:
        created = created_at.strftime("%Y-%m-%d %H:%M") if hasattr(created_at, "strftime") else created_at
        out(f"  {created}  {level or '?'}  {name}  ({decisions} Entscheidungen, {process_id})")

    try:
        answer = ask(f"{len(rows)} Prozess(e) dem Testfall {scenario_id} zuordnen? [j]a / [n]ein: ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("j", "ja", "y", "yes"):
        out("Nichts geändert.")
        return 0

    for process_id, name, *_ in rows:
        execute("UPDATE public.process_list SET name = %s WHERE id = %s",
                (with_scenario(scenario_id, name), process_id))
    execute("UPDATE public.decision_log SET scenario_id = %s WHERE process_id::text = ANY(%s)",
            (scenario_id, [str(row[0]) for row in rows]))
    out(f"Zugeordnet: {len(rows)} Prozess(e), {sum(row[4] for row in rows)} Entscheidungen.")
    return len(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Prozesse nachträglich einem Testfall zuordnen")
    parser.add_argument("scenario", help="Testfall, z. B. T05")
    parser.add_argument("--process", required=True, help="ID des Prozesses oder Teil des Namens")
    args = parser.parse_args(argv)

    if not SCENARIO_ID.fullmatch(args.scenario):
        parser.error("Der Testfall heißt T oder P und zwei bis drei Ziffern, z. B. T05.")

    from config.db_connection import db
    assign(args.scenario.upper(), args.process, db.execute)
    return 0


if __name__ == "__main__":
    sys.exit(main())
