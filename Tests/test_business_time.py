"""
Business time next to the real time (config/business_time.py, sql/016):
history events, log lines, SELECT expressions, follow-ups.

Start: python -m pytest Tests/test_business_time.py
"""

from datetime import datetime, timezone

import pytest

from Agent.state import add_history
from autonomy import agenda
from config import business_time, clock
from services.log_service import LogService


SIM = datetime(2027, 1, 4, 5, 0, tzinfo=timezone.utc)          # 06:00 in Berlin


@pytest.fixture
def simulated(monkeypatch):
    monkeypatch.setattr(clock, "now", lambda: SIM)


def test_new_history_events_get_the_business_time(simulated):
    old = [{"event": "run_started", "timestamp": "2026-12-29T14:00:00+00:00", "business_at": "x"}]
    merged = add_history(old, [{"event": "plan_created", "timestamp": "2026-12-29T14:00:05+00:00"}])

    assert merged[0]["business_at"] == "x"                      # old events stay as they are
    assert merged[1]["business_at"] == SIM.isoformat()          # new ones: simulated clock
    assert merged[1]["timestamp"] == "2026-12-29T14:00:05+00:00"  # real time kept


def test_events_with_their_own_business_time_are_kept(simulated):
    merged = add_history([], [{"event": "x", "business_at": "2027-01-01T00:00:00+00:00"}])
    assert merged[0]["business_at"] == "2027-01-01T00:00:00+00:00"


def test_log_shows_the_business_time_and_the_date_where_the_day_changes():
    from services.log_service import _moment
    real = {"timestamp": "2026-12-29T14:00:00+00:00"}
    business = {**real, "business_at": "2027-01-04T05:00:00+00:00"}

    assert _moment(real).strftime("%d.%m. %H:%M") == "29.12. 15:00"     # old events: real time
    assert _moment(business).strftime("%d.%m. %H:%M") == "04.01. 06:00"


def test_log_lines(monkeypatch):
    history = [
        {"event": "run_started", "playbook_id": "p", "autonomy_level": "L2",
         "timestamp": "2026-12-29T14:00:00+00:00", "business_at": "2027-01-04T05:00:00+00:00"},
        {"event": "run_started", "playbook_id": "p", "autonomy_level": "L2",
         "timestamp": "2026-12-29T14:00:30+00:00", "business_at": "2027-01-04T06:00:00+00:00"},
        {"event": "run_started", "playbook_id": "p", "autonomy_level": "L2",
         "timestamp": "2026-12-29T14:01:00+00:00", "business_at": "2027-01-05T07:00:00+00:00"},
    ]

    class Snapshot:
        values = {"history": history, "plan": []}
        next = ()

    class Graph:
        def get_state(self, config):
            return Snapshot()

    import Agent.graph as graph_module
    from services import log_service
    monkeypatch.setattr(graph_module, "get_graph", lambda: Graph())
    monkeypatch.setattr(log_service, "load_decisions", lambda pid: [])

    times = [line["time"] for line in LogService.get_log("22222222-2222-2222-2222-222222222222")["lines"]]
    assert times == ["04.01. 06:00:00", "07:00:00", "05.01. 08:00:00"]


def test_select_expressions_fall_back_without_the_column(monkeypatch):
    monkeypatch.setattr(business_time, "has_column", lambda table: False)
    assert business_time.column("process_list") == "created_at"
    assert business_time.select_list(("id", "created_at"), "decision_log") == "id, created_at"


def test_select_expressions_with_the_column(monkeypatch):
    monkeypatch.setattr(business_time, "has_column", lambda table: True)
    assert business_time.column("process_list") == "COALESCE(business_at, created_at)"
    assert business_time.column("chat_messages") == "COALESCE(business_at, created_at AT TIME ZONE 'UTC')"
    assert business_time.select_list(("id", "created_at", "x"), "decision_log") == \
        "id, COALESCE(business_at, created_at), x"


def test_missing_column_is_checked_again_later(monkeypatch):
    calls = []

    class DB:
        def execute(self, query, params=None):
            calls.append(params)
            return []

    import importlib
    importlib.reload(business_time)                      # the real has_column (conftest replaces it)
    monkeypatch.setattr(business_time, "_db", lambda: DB())
    business_time.clear_cache()
    assert business_time.has_column("process_list") is False
    assert business_time.has_column("process_list") is False
    assert len(calls) == 1                               # cached for RECHECK_SECONDS
    business_time.clear_cache()


def test_followup_done_at_is_business_time(monkeypatch):
    seen = {}

    class DB:
        def execute(self, query, params=None):
            seen["query"], seen["params"] = query, params
            return [(1,)]

    backend = agenda.PostgresBackend() if hasattr(agenda, "PostgresBackend") else None
    if backend is None:
        pytest.skip("no Postgres backend class in autonomy/agenda.py")
    monkeypatch.setattr(backend, "_db", lambda: DB())
    monkeypatch.setattr(agenda, "now", lambda: SIM)

    assert backend.claim(7, "running", "done", "ok")
    assert "now()" not in seen["query"].lower()
    assert seen["params"] == ("done", "ok", SIM, 7, "running")

    backend.claim(7, "pending", "running")
    assert seen["params"] == ("running", None, None, 7, "pending")


def test_sync_tells_the_database_the_clock_setting(monkeypatch):
    seen = []

    class DB:
        def execute(self, query, params=None):
            seen.append((query, params))

    monkeypatch.setattr(business_time, "_db", lambda: DB())
    monkeypatch.setenv("SIM_CLOCK", "on")
    business_time.sync_database_clock()
    assert seen == [("UPDATE public.sim_clock SET active = %s WHERE id = 1", (True,))]


def test_sync_without_the_table_does_not_fail(monkeypatch):
    def broken():
        raise RuntimeError("column active does not exist")
    monkeypatch.setattr(business_time, "_db", broken)
    business_time.sync_database_clock()                  # no exception
