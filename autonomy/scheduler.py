"""
Scheduler: checks every SCHEDULER_SECONDS (default 30) in a background
thread (started with the FastAPI app, main.py) and hands every due
follow-up (Wiedervorlage) to its process (autonomy/agenda.py run_due).

Later more jobs go into run_once() (e.g. the goal monitor: target vs.
actual stock).

Several rounds at once (thread + POST /agenda/run-due, or two server
processes) are safe: every follow-up is claimed atomically
(pending -> running) before it is handed over.

Off with SCHEDULER=off in .env.
"""
import traceback
import os
import threading
from datetime import datetime, timezone

from autonomy import agenda, event_dispatcher, kill_switch
from autonomy.scheduler_lock import scheduler_lock
from datetime import timedelta

from config import clock
from autonomy import goal_runner
from policy.loader import load_rules
from datetime import date
from time import monotonic

from autonomy import forecast_job
from autonomy.forecast_repository import week_start_for


SECONDS = int(os.getenv("SCHEDULER_SECONDS") or 30)

status = {"enabled": False, "last_run": None, "last_error": None, "handed_over": 0}
_stop = threading.Event()
_round = threading.Lock()
_thread: threading.Thread | None = None
_last_goal_scan: datetime | None = None
_last_forecast_check: tuple[date, float] | None = None

def _run_forecast_job() -> dict[str, str]:
    """Check and refresh weekly forecasts when required."""

    global _last_forecast_check
    global _last_goal_scan

    if os.getenv(
        "FORECAST_AUTO",
        "off",
    ).lower() != "on":

        return {}

    current = clock.now()

    week_start = week_start_for(
        clock.local(current).date()
    )

    technical_time = monotonic()

    if _last_forecast_check is not None:

        previous_week, previous_check = (
            _last_forecast_check
        )

        if (
            previous_week == week_start
            and technical_time - previous_check < 300
        ):

            return {}

    _last_forecast_check = (
        week_start,
        technical_time,
    )

    company = os.getenv(
        "AUTONOMY_COMPANY",
        "Masterprojekt",
    )

    rules = load_rules()

    item_codes = sorted(
        rules["supply"]["max_stock_coverage_days"]
    )

    results = forecast_job.run_due_forecasts(
        company=company,
        item_codes=item_codes,
    )
    print(f"Forecast job results: {results}")

    if "refreshed" in results.values():

        _last_goal_scan = None

    return {
        f"forecast:{key}": value
        for key, value in results.items()
    }

def _run_simulation_job() -> dict:
    """Run automatic daily material consumption."""

    global _last_goal_scan

    if os.getenv(
        "SIMULATION_DAILY_AUTO",
        "off",
    ).lower() != "on":

        return {}

    from simulation.daily_job import (
        run_daily_simulation,
    )

    company = os.getenv(
        "AUTONOMY_COMPANY",
        "Masterprojekt",
    )

    configured_start = os.getenv(
        "SIMULATION_START_DATE"
    )

    warehouse = os.getenv(
        "SIMULATION_WAREHOUSE"
    )

    if not configured_start:

        raise RuntimeError(
            "SIMULATION_START_DATE must be configured."
        )

    if not warehouse:

        raise RuntimeError(
            "SIMULATION_WAREHOUSE must be configured."
        )

    if os.getenv(
        "FORECAST_INCLUDE_UNMET_DEMAND",
        "off",
    ).lower() != "on":

        raise RuntimeError(
            "Automatic consumption requires "
            "unmet demand forecasting."
        )

    result = run_daily_simulation(
        company=company,
        start_date=date.fromisoformat(
            configured_start
        ),
        warehouse=warehouse,
    )

    if result["applied"] > 0:

        # Re-evaluate inventory immediately
        # after a simulated stock movement.
        _last_goal_scan = None

    return {
        "simulation": result
    }


def _run_jobs() -> dict:
    """Execute the scheduled jobs."""

    simulation_results = _run_simulation_job()

    results = agenda.run_due()

    results.update(simulation_results)

    # Messages that waited (process was busy): order portal and warehouse.
    # Productions that waited for raw materials which are in stock now.
    # Each part on its own: a missing table (SQL not run yet) only stops that
    # part, with its name.
    from services import material_supply, portal_service, warehouse_service
    for name, job in (("portal orders", portal_service.deliver_pending),
                      ("portal reports", portal_service.deliver_pending_reports),
                      ("warehouse", warehouse_service.deliver_pending),
                      ("materials", material_supply.continue_waiting)):
        try:
            job()
        except Exception as exc:
            print(f"Scheduler: {name}: {type(exc).__name__}: {exc}")

    status["handed_over"] += sum(
        1
        for result in results.values()
        if result == "delivered"
    )
    results.update(
    _run_forecast_job()
    )
    results.update(
    _run_goal_job()
    )

    if os.getenv(
        "EVENT_DISPATCHER",
        "off",
    ).lower() == "on":

        event_results = (
            event_dispatcher.dispatch_pending(
                limit=20
            )
        )

        status["handed_over"] += sum(
            1
            for result in event_results.values()
            if result == "handed_over"
        )

        results.update({
            f"event:{event_id}": result
            for event_id, result
            in event_results.items()
        })

    return results

def _run_goal_job() -> dict[str, str]:
    """Run the inventory goal monitor when due."""

    global _last_goal_scan

    if os.getenv(
        "GOAL_MONITOR",
        "off",
    ).lower() != "on":

        return {}

    interval_hours = float(
        os.getenv("GOAL_MONITOR_HOURS", "6")
    )

    if not 0 < interval_hours < float("inf"):

        raise ValueError(
            "Goal monitor interval must be positive."
        )

    current = clock.now()

    if (
        _last_goal_scan is not None
        and current >= _last_goal_scan
        and current - _last_goal_scan
        < timedelta(hours=interval_hours)
    ):

        return {}

    company = os.getenv(
        "AUTONOMY_COMPANY",
        "Masterprojekt",
    )

    autonomy_level = os.getenv(
        "GOAL_AUTONOMY_LEVEL",
        "L1",
    )

    rules = load_rules()

    item_codes = sorted(
        rules["supply"]["max_stock_coverage_days"]
    )

    results = goal_runner.run_goal_monitor(
        company=company,
        item_codes=item_codes,
        autonomy_level=autonomy_level,
    )

    if "skipped" not in results:

        _last_goal_scan = current

    return {
        f"goal:{key}": value
        for key, value in results.items()
    }

def run_once() -> dict:
    """Run one scheduler round with local and distributed locking."""

    if not _round.acquire(blocking=False):

        return {
            "skipped": "another round is running"
        }

    try:

        with scheduler_lock() as acquired:

            if not acquired:

                return {
                    "skipped": (
                        "another instance is running"
                    )
                }
            if kill_switch.is_stopped():

                return {
                    "skipped": "emergency stop active"
                }

            results = _run_jobs()

            status["last_error"] = None

            return results

    except Exception as exc:

        status["last_error"] = (
            f"{type(exc).__name__}: {exc}"
        )

        print(
            f"Scheduler: {status['last_error']}"
        )

        traceback.print_exc()

        return {}

    finally:

        status["last_run"] = (
            datetime.now(timezone.utc).isoformat()
        )

        _round.release()

def _loop() -> None:
    while not _stop.is_set():
        run_once()
        _stop.wait(SECONDS)


def start() -> bool:
    global _thread
    if (os.getenv("SCHEDULER") or "on").lower() == "off":
        print("Scheduler: off (SCHEDULER=off)")
        return False
    if _thread and _thread.is_alive():
        return True
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="scheduler", daemon=True)
    _thread.start()
    status["enabled"] = True
    print(f"Scheduler: on, every {SECONDS} s (follow-ups)")
    return True


def stop() -> None:
    _stop.set()
    status["enabled"] = False
