from typing import Literal

from config.clock import iso_utc
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from services.log_service import LogService
from services.process_service import ProcessService, VALID_STATUSES, started_by


router = APIRouter(prefix="/processes", tags=["Processes"])


class ProcessCreate(BaseModel):
    name: str
    description: str | None = None
    autonomy_level: Literal["L1", "L2", "L3"] = "L1"


class StatusUpdate(BaseModel):
    status: str


def row_to_dict(row):
    """Wandelt eine DB-Zeile in ein JSON-fähiges Dict um."""
    origin = (row[6] if len(row) > 6 else None) or "unknown"
    return {
        "id": str(row[0]),
        "name": row[1],
        "description": row[2],
        "status": (row[3] or "INACTIVE").upper(),
        "created_at": iso_utc(row[4]),
        "autonomy_level": row[5] or "L1",
        # who started it: agent (goal / follow-up), human, request (portal / mail)
        "origin": origin,
        "started_by": started_by(origin),
    }


@router.get("")
def get_all_processes():
    try:
        rows = ProcessService.get_all_processes()
        return [row_to_dict(row) for row in rows]

    except Exception as e:
        print("Fehler beim Laden der Prozesse:", e)
        raise HTTPException(
            status_code=500,
            detail="Processes could not be loaded."
        )


@router.get("/message-counts")
def get_message_counts():
    """{process_id: number of agent messages} for the unread numbers of the
    process list, in one query. Defined before /{process_id}."""
    from services.chat_service import ChatService

    try:
        return ChatService.agent_message_counts()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Message counts could not be loaded: {e}")


@router.get("/activity")
def get_all_activity():
    """
    State of every chat for the process list (spinner / waiting sign):
    {process_id: {"running": bool, "state": "running" | "waiting_email" |
    "waiting_user" | "idle"}}. Defined before /{process_id}.
    """
    from services.agent_service import AgentService

    try:
        ids = [str(row[0]) for row in ProcessService.get_all_processes()]
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Processes could not be loaded: {e}")

    result = {}
    for process_id in ids:
        activity = AgentService.activity(process_id)
        waiting = activity.get("waiting") or {}
        if activity.get("running"):
            state = "running"
        elif waiting.get("auto") == "email":
            state = "waiting_email"
        elif waiting:
            state = "waiting_user"
        else:
            state = "idle"
        result[process_id] = {"running": bool(activity.get("running")), "state": state}
    return result


@router.post("")
def create_process(data: ProcessCreate):
    name = data.name.strip()

    if not name:
        raise HTTPException(
            status_code=400,
            detail="The process name must not be empty."
        )

    description = (data.description or "").strip() or None

    try:
        process_id = ProcessService.create_process(
            name,
            description,
            data.autonomy_level
        )

        return {
            "id": process_id,
            "name": name,
            "description": description,
            "status": "ACTIVE",
            "autonomy_level": data.autonomy_level,
            "origin": "human",
            "started_by": "human",
        }

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    except Exception as e:
        print("Fehler beim Erstellen des Prozesses:", e)
        raise HTTPException(
            status_code=500,
            detail="Process could not be created."
        )


@router.get("/{process_id}")
def get_process(process_id: str):
    try:
        row = ProcessService.get_process(process_id)

        if not row:
            raise HTTPException(
                status_code=404,
                detail="Process not found."
            )

        return row_to_dict(row)

    except HTTPException:
        raise

    except Exception as e:
        print("Fehler beim Laden des Prozesses:", e)
        raise HTTPException(
            status_code=500,
            detail="Process could not be loaded."
        )


@router.delete("/{process_id}")
def delete_process(process_id: str):
    """
    Deletes the process and everything belonging to it in Supabase: chat,
    decision log, document registry, invoice e-mails and the agent state.
    Documents in ERPNext stay. Not while the agent is working (409).
    """
    from services.activity_service import ActivityService

    if not ProcessService.get_process(process_id):
        raise HTTPException(status_code=404, detail="Process not found")

    # Blocks new runs (chat, invoice e-mail) while deleting.
    if not ActivityService.try_start(process_id, "Lösche …"):
        raise HTTPException(status_code=409, detail="Der Agent arbeitet noch an diesem Prozess.")

    try:
        deleted = ProcessService.delete_process(process_id)
    except Exception as e:
        ActivityService.finish(process_id)
        raise HTTPException(status_code=500, detail=f"Process could not be deleted: {e}")

    ActivityService.forget(process_id)
    return {"deleted": True, "rows": deleted}


@router.patch("/{process_id}/status")
def update_process_status(process_id: str, data: StatusUpdate):
    new_status = (data.status or "").strip().upper()

    if new_status not in VALID_STATUSES:
        raise HTTPException(
            status_code=400,
            detail="Status muss ACTIVE oder INACTIVE sein."
        )

    try:
        updated_status = ProcessService.update_status(process_id, new_status)

        if updated_status is None:
            raise HTTPException(
                status_code=404,
                detail="Process not found."
            )

        return {
            "success": True,
            "id": process_id,
            "status": updated_status
        }

    except HTTPException:
        raise

    except Exception as e:
        print("Fehler beim Aktualisieren des Status:", e)
        raise HTTPException(
            status_code=500,
            detail="Status could not be updated."
        )

@router.get("/{process_id}/log")
def get_technical_log(process_id: str):
    """Technical log of the chat: agent history + decision_log (services/log_service.py)."""
    try:
        return LogService.get_log(process_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid process id.")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Log could not be loaded: {e}")
