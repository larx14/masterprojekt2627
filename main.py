


"""
FastAPI app: the API between the ERPNext chat page and the agent.

Start (from this folder, .venv active):
    uvicorn main:app --reload --port 8000
"""

import os
import time
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from Agent.tools.erpnext_client import REQUEST_COUNT

from api.process_routes import router as process_router
from api.chat_routes import router as chat_router
from api.mail_routes import router as mail_router
from api.dashboard_routes import router as dashboard_router
from api.agenda_routes import router as agenda_router
from api.portal_routes import router as portal_router
from api.warehouse_routes import router as warehouse_router
from api.twin_routes import router as twin_router
from api.clock_routes import router as clock_router
from Mail import poller
from autonomy import scheduler
from config import business_time


# Umgebungsvariablen laden
load_dotenv(override=True)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Geschäftszeit der Datenbank an SIM_CLOCK anpassen (sql/016)
    business_time.sync_database_clock()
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


# Langsame Anfragen in der Konsole melden (Dauer + Zahl der ERPNext-Anfragen),
# um Performance-Probleme zu finden. Grenze: SLOW_REQUEST_MS in .env (Standard 1000).
SLOW_REQUEST_MS = int(os.getenv("SLOW_REQUEST_MS", "1000"))


@app.middleware("http")
async def log_slow_requests(request: Request, call_next):
    counter = [0]
    token = REQUEST_COUNT.set(counter)
    start = time.perf_counter()
    try:
        return await call_next(request)
    finally:
        ms = (time.perf_counter() - start) * 1000
        REQUEST_COUNT.reset(token)
        if ms >= SLOW_REQUEST_MS:
            print(f"Langsam: {request.method} {request.url.path} {ms:,.0f} ms, "
                  f"{counter[0]} ERPNext-Anfragen")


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
app.include_router(portal_router)
app.include_router(warehouse_router)
app.include_router(twin_router)
app.include_router(clock_router)
