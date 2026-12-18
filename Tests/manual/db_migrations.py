"""
Which sql/ migrations already ran in Supabase? Uses the DB connection from .env,
so no Supabase dashboard login is needed.

    .venv\\Scripts\\python.exe -m Tests.manual.db_migrations          # check only
    .venv\\Scripts\\python.exe -m Tests.manual.db_migrations apply    # run 005 + 013 if missing

"apply" only touches decision_log (sql/005 sampling_mode/sample_models,
sql/013 temperature_mode/sample_temperatures). Everything uses
ADD COLUMN IF NOT EXISTS, so running it twice changes nothing.
The other migrations are only checked and reported.
"""

import sys
from pathlib import Path

import psycopg
from psycopg.conninfo import make_conninfo

from config.load_variables import DB_HOST, DB_NAME, DB_PASSWORD, DB_PORT, DB_USER


ROOT = Path(__file__).resolve().parents[2]

# (migration, table, columns; None = the table itself)
CHECKS = [
    ("001", "decision_log", None),
    ("002", "decision_log", ["final_action"]),
    ("003", "decision_log", ["instruction", "step_description"]),
    ("004", "process_documents", None),
    ("004", "inbound_invoices", None),
    ("005", "decision_log", ["sampling_mode", "sample_models"]),
    ("006", "mail_messages", None),
    ("006", "agenda", None),
    ("006", "agent_notes", None),
    ("007", "decision_log", ["playbook_fit", "off_playbook"]),
    ("008", "forecast", None),
    ("009", "process_list", ["origin", "goal_key", "goal_resolved_at"]),
    ("010", "agent_events", None),
    ("011", "agent_control", None),
    ("012", "agenda", ["wait_key"]),
    ("013", "decision_log", ["temperature_mode", "sample_temperatures"]),
]

APPLY = ["005_decision_log_sampling.sql", "013_decision_log_temperature.sql"]


def connect():
    return psycopg.connect(
        make_conninfo(host=DB_HOST, port=DB_PORT, dbname=DB_NAME,
                      user=DB_USER, password=DB_PASSWORD),
        autocommit=True,
        prepare_threshold=None,          # the Supabase pooler does not keep prepared statements
    )


def missing_parts(cur):
    cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")
    tables = {r[0] for r in cur.fetchall()}
    cur.execute("SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public'")
    columns = {(r[0], r[1]) for r in cur.fetchall()}

    result = {}
    for nr, table, cols in CHECKS:
        if table not in tables:
            gaps = [f"Tabelle {table} fehlt"]
        else:
            gaps = [f"{table}.{c} fehlt" for c in (cols or []) if (table, c) not in columns]
        result.setdefault(nr, []).extend(gaps)
    return result


def report(cur):
    result = missing_parts(cur)
    print("Migrationen in Supabase:")
    for nr in sorted(result):
        gaps = result[nr]
        print(f"  {nr}: {'OK' if not gaps else 'FEHLT -> ' + ', '.join(gaps)}")

    if not result["011"]:
        cur.execute("SELECT stopped, reason, updated_at FROM public.agent_control WHERE id = 1")
        row = cur.fetchone()
        if row:
            state = "GESTOPPT (Agent darf nichts schreiben)" if row[0] else "laeuft"
            print(f"\nNot-Aus (agent_control): {state}; Grund: {row[1]}; geaendert: {row[2]:%d.%m.%Y %H:%M}")
        else:
            print("\nNot-Aus (agent_control): Tabelle leer, gilt als GESTOPPT")
    return result


def main():
    with connect() as conn, conn.cursor() as cur:
        result = report(cur)

        if sys.argv[1:] == ["apply"]:
            for name in APPLY:
                nr = name[:3]
                if not result[nr]:
                    print(f"\n{name}: schon da, nichts zu tun")
                    continue
                cur.execute((ROOT / "sql" / name).read_text(encoding="utf-8"))
                print(f"\n{name}: ausgefuehrt")
            print()
            report(cur)


if __name__ == "__main__":
    main()
