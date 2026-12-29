"""
Dashboard of the chat page: overview of all processes and one process in detail.
Read only (services/dashboard_service.py).
"""

import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException

from services.dashboard_service import DashboardService


router = APIRouter(prefix="/dashboard", tags=["Dashboard"])


@router.get("")
def overview(days: int = 30, level: Literal["L1", "L2", "L3"] | None = None, tests: bool = False):
    try:
        return DashboardService.overview(days=days, level=level, tests=tests)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Dashboard could not be loaded: {e}")


@router.get("/process/{process_id}")
def process_detail(process_id: str):
    try:
        uuid.UUID(process_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid process id.")
    try:
        detail = DashboardService.process_detail(process_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Process could not be loaded: {e}")
    if detail is None:
        raise HTTPException(status_code=404, detail="Process not found")
    return detail
