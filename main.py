


"""
FastAPI app: the API between the ERPNext chat page and the agent.

Start (from this folder, .venv active):
    uvicorn main:app --reload --port 8000
"""

import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from api.process_routes import router as process_router
from api.chat_routes import router as chat_router
from api.mail_routes import router as mail_router
from api.dashboard_routes import router as dashboard_router
from api.agenda_routes import router as agenda_router
from Mail import poller
from autonomy import scheduler


# Umgebungsvariablen laden
load_dotenv(override=True)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Postfach für Rechnungen abfragen (Mail/), aus ohne Zugangsdaten in .env
    poller.start()
    # Wiedervorlagen (autonomy/), aus mit SCHEDULER=off in .env
    scheduler.start()
    yield
    scheduler.stop()
    poller.stop()


# FastAPI erstellen
app = FastAPI(
    title="AI Process API",
    description="API zur Verbindung von ERPNext mit LangGraph",
    version="1.0.0",
    lifespan=lifespan,
)

# CORS konfigurieren
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        os.getenv("ERPNEXT_URL", "").rstrip("/")
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)


# Basis-Endpunkte
@app.get("/")
def root():
    return {
        "message": "AI Process API läuft",
        "status": "online"
    }


@app.get("/health")
def health():
    return {"status": "ok"}


# Router registrieren
app.include_router(process_router)
app.include_router(chat_router)
app.include_router(mail_router)
app.include_router(dashboard_router)
app.include_router(agenda_router)
