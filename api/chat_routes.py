from config.clock import iso_utc
from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel, Field

from services.process_service import ProcessService
from services.chat_service import ChatService
from services.activity_service import ActivityService
from services.agent_service import AgentService

router = APIRouter(prefix="/processes", tags=["Chat"])


class ChatMessage(BaseModel):
    message: str
    # ERPNext user logged in on the chat page (services/user_service.py)
    user: str | None = Field(default=None, max_length=140)




@router.post("/{process_id}/messages")
def send_message(process_id: str, request: ChatMessage, background_tasks: BackgroundTasks):

    process = ProcessService.get_process(process_id)

    if not process:
        raise HTTPException(status_code=404, detail="Process not found")

    # Atomar prüfen und setzen: läuft schon etwas (z. B. eine Rechnungs-Mail),
    # wird nicht parallel ein zweiter Lauf gestartet.
    if not ActivityService.try_start(process_id, "Starte …"):
        raise HTTPException(
            status_code=409,
            detail="Der Agent arbeitet noch an der vorherigen Anfrage."
        )

    ChatService.save_message(process_id, "user", request.message)
    background_tasks.add_task(ChatService.run_agent, process_id, request.message, user=request.user)

    return {"status": "started"}



@router.get("/{process_id}/messages")
def get_chat_messages(process_id: str):

    try:
        process = ProcessService.get_process(process_id)

        if not process:
            raise HTTPException(
                status_code=404,
                detail="Process not found."
            )

        rows = ChatService.get_messages(process_id)

        return [
            {
                "id": row[0],
                "role": row[1],
                "content": row[2],
                "created_at": iso_utc(row[3]),        # with zone (column holds UTC)
            }
            for row in rows
        ]

    except HTTPException:
        raise

    except Exception as e:
        print("Fehler beim Laden der Chatnachrichten:", e)

        raise HTTPException(
            status_code=500,
            detail="Chat messages could not be loaded."
        )

@router.get("/{process_id}/activity")
def get_activity(process_id: str):
    return AgentService.activity(process_id)
