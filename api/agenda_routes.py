"""
Follow-ups (Wiedervorlagen, autonomy/agenda.py): view them and hand the
due ones to their process.

    GET  /agenda                     open follow-ups of all processes
    GET  /processes/{id}/agenda      all follow-ups of one process
    POST /agenda/run-due             hand every due follow-up to its process now
    POST /agenda/{id}/cancel         cancel an open follow-up
    GET  /agenda/status              scheduler status

The scheduler (autonomy/scheduler.py) does run-due every 30 s by itself;
POST /agenda/run-due does it at once (tests, demo).
"""

import uuid

from fastapi import APIRouter, HTTPException

from autonomy import agenda, scheduler


router = APIRouter(tags=["Agenda"])


@router.get("/agenda")
def upcoming(limit: int = 100):
    try:
        return agenda.get_backend().upcoming(limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Agenda could not be loaded: {e}")


@router.get("/agenda/status")
def scheduler_status():
    return scheduler.status


@router.get("/processes/{process_id}/agenda")
def of_process(process_id: str):
    try:
        uuid.UUID(process_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid process id.")
    return agenda.get_backend().all_of(process_id)


@router.post("/agenda/run-due")
def run_due():
    """Hands every due follow-up to its process (busy processes: next time)."""
    try:
        return {"results": scheduler.run_once()}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Follow-ups could not be run: {e}")


@router.post("/agenda/{followup_id}/cancel")
def cancel(followup_id: str):
    if not agenda.cancel(followup_id, result="cancelled by the employee"):
        raise HTTPException(status_code=404, detail="No open follow-up with this id.")
    return {"cancelled": followup_id}
