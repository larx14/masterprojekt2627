"""Simulated business clock (config/clock.py, api/clock_routes.py, sql/014)."""

from datetime import datetime, timedelta, timezone

import pytest

from config import clock

REAL = datetime(2026, 12, 20, 11, 0, tzinfo=timezone.utc)
START = datetime(2026, 12, 1, 5, 0, tzinfo=timezone.utc)          # 06:00 in Berlin


class FakeDb:
    """public.sim_clock with one row."""

    def __init__(self, paused=False, speed=120):
        self.row = [START, REAL, speed, paused, REAL]
        self.updates = []

    def execute(self, query, params=None):
        q = " ".join(query.split())
        if q.startswith("SELECT sim_anchor"):
            return [tuple(self.row)]
        if q.startswith("UPDATE public.sim_clock"):
            self.updates.append(params)
            self.row[:4] = list(params)
            return []
        raise AssertionError(q)


@pytest.fixture
def sim(monkeypatch):
    db = FakeDb()
    real = {"now": REAL}
    monkeypatch.setenv("SIM_CLOCK", "on")
    monkeypatch.setattr(clock, "_db", lambda: db)
    monkeypatch.setattr(clock, "real_now", lambda: real["now"])
    clock.clear_cache()
    yield db, real
    clock.clear_cache()


def test_off_means_the_real_time(monkeypatch):
    monkeypatch.setattr(clock, "_db", lambda: (_ for _ in ()).throw(AssertionError("no DB when off")))
    assert abs((clock.now() - datetime.now(timezone.utc)).total_seconds()) < 5


def test_thirty_real_seconds_are_one_simulated_hour(sim):
    db, real = sim
    assert clock.now() == START
    real["now"] = REAL + timedelta(seconds=30)
    clock.clear_cache()
    assert clock.now() == START + timedelta(hours=1)
    assert clock.local().strftime("%H:%M") == "07:00"
    assert clock.today().isoformat() == "2026-12-01"


def test_paused_clock_stands_still(sim):
    db, real = sim
    db.row[3] = True
    real["now"] = REAL + timedelta(hours=5)
    clock.clear_cache()
    assert clock.now() == START


def test_faster_speed_keeps_the_time_and_re_anchors(sim):
    db, real = sim
    real["now"] = REAL + timedelta(seconds=60)                    # 2 h simulated at speed 120
    result = clock.set_clock(speed=3600)                           # 1 s = 1 h
    assert result["seconds_per_hour"] == 1 and result["speed"] == 3600
    sim_anchor, real_anchor, speed, paused = db.updates[-1]
    assert sim_anchor == START + timedelta(hours=2) and real_anchor == real["now"]
    real["now"] += timedelta(seconds=24)
    clock.clear_cache()
    assert clock.now() == START + timedelta(hours=26)              # no jump, then 24 h in 24 s


def test_jump_and_set_time(sim):
    db, real = sim
    clock.set_clock(jump_hours=24)
    assert db.updates[-1][0] == START + timedelta(days=1)
    clock.set_clock(set_time=datetime(2027, 1, 4, 6, 0, tzinfo=timezone.utc), paused=True)
    assert db.updates[-1][0] == datetime(2027, 1, 4, 6, 0, tzinfo=timezone.utc) and db.updates[-1][3] is True


def test_invalid_changes_are_refused(sim, monkeypatch):
    with pytest.raises(ValueError):
        clock.set_clock(speed=0)
    with pytest.raises(ValueError):
        clock.set_clock(jump_hours=24 * 400)
    monkeypatch.setenv("SIM_CLOCK", "off")
    with pytest.raises(RuntimeError):
        clock.set_clock(speed=120)


def test_missing_table_falls_back_to_the_real_time(monkeypatch):
    monkeypatch.setenv("SIM_CLOCK", "on")
    monkeypatch.setattr(clock, "_db", lambda: (_ for _ in ()).throw(RuntimeError("relation does not exist")))
    clock.clear_cache()
    assert abs((clock.now() - datetime.now(timezone.utc)).total_seconds()) < 5
    assert clock.status()["available"] is False
    clock.clear_cache()


def test_prompts_get_the_simulated_date(sim):
    assert clock.now_text().startswith("Dienstag, 01.12.2026, 06:00 Uhr")


def test_documents_get_the_simulated_date(sim):
    from Agent.tools.erp_create import apply_simulated_dates

    # erp_map prepared it with the real date: simulated date + posting time
    dn = apply_simulated_dates("Delivery Note", {"customer": "Bistro", "posting_date": "2026-12-20"})
    assert dn["posting_date"] == "2026-12-01" and dn["set_posting_time"] == 1 and dn["posting_time"] == "06:00:00"
    # a date the agent chose itself stays
    so = apply_simulated_dates("Sales Order", {"transaction_date": "2026-11-30", "delivery_date": "2026-12-03"})
    assert so["transaction_date"] == "2026-11-30"
    assert apply_simulated_dates("Purchase Order", {"supplier": "Mill"})["transaction_date"] == "2026-12-01"
    # due date from the real date before the simulated posting date -> ERPNext recalculates
    pinv = apply_simulated_dates("Purchase Invoice", {"posting_date": "2026-12-20", "due_date": "2026-11-15",
                                                      "payment_schedule": [{"due_date": "2026-11-15"}]})
    assert "due_date" not in pinv and "payment_schedule" not in pinv
    assert apply_simulated_dates("Supplier", {"supplier_name": "X"}) == {"supplier_name": "X"}


def test_documents_unchanged_without_simulation():
    from Agent.tools.erp_create import apply_simulated_dates
    data = {"posting_date": "2026-12-20"}
    assert apply_simulated_dates("Delivery Note", data) == data


def test_clock_api(sim):
    from fastapi.testclient import TestClient
    from fastapi import FastAPI
    from api.clock_routes import router

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    body = client.get("/clock").json()
    assert body["enabled"] is True and body["seconds_per_hour"] == 30
    body = client.post("/clock", json={"seconds_per_hour": 10, "paused": False}).json()
    assert body["speed"] == 360 and body["paused"] is False
    assert client.post("/clock", json={"speed": 0}).status_code == 422
