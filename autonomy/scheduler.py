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

import os
import threading
from datetime import datetime, timezone

from autonomy import agenda


SECONDS = int(os.getenv("SCHEDULER_SECONDS") or 30)

status = {"enabled": False, "last_run": None, "last_error": None, "handed_over": 0}
_stop = threading.Event()
_round = threading.Lock()
_thread: threading.Thread | None = None


def run_once() -> dict:
    """One round. Returns {followup_id: outcome}."""

    if not _round.acquire(blocking=False):
        return {"skipped": "another round is running"}
    try:
        results = agenda.run_due()
        # Messages that waited (process was busy). Each part on its own: a
        # missing table (SQL not run yet) only stops that part, with its name.
        from services import portal_service, warehouse_service
        for name, job in (("portal orders", portal_service.deliver_pending),
                          ("portal reports", portal_service.deliver_pending_reports),
                          ("warehouse", warehouse_service.deliver_pending)):
            try:
                job()
            except Exception as exc:
                print(f"Scheduler: {name}: {type(exc).__name__}: {exc}")
        status["handed_over"] += sum(1 for r in results.values() if r == "delivered")
        status["last_error"] = None
        return results
    except Exception as exc:
        status["last_error"] = f"{type(exc).__name__}: {exc}"
        print(f"Scheduler: {status['last_error']}")
        return {}
    finally:
        status["last_run"] = datetime.now(timezone.utc).isoformat()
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
