"""Simulated business clock (config/clock.py, sql/014_sim_clock.sql)."""

from datetime import datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from config import clock

router = APIRouter(prefix="/clock", tags=["Clock"])


class ClockChange(BaseModel):
    # Either speed (simulated seconds per real second) or seconds_per_hour
    # (real seconds for one simulated hour: 30, 10, 1)
    speed: float | None = Field(default=None, gt=0, le=clock.MAX_SPEED)
    seconds_per_hour: float | None = Field(default=None, gt=0)
    paused: bool | None = None
    jump_hours: float | None = None            # e.g. 24 = one day forward
    set_time: datetime | None = None           # e.g. "2026-12-01T06:00:00+01:00"


@router.get("")
def get_clock():
    """Simulated time, speed and paused. enabled false: the real time."""
    return clock.status()


@router.post("")
def change_clock(change: ClockChange):
    speed = change.speed
    if speed is None and change.seconds_per_hour is not None:
        speed = 3600 / change.seconds_per_hour
    try:
        return clock.set_clock(speed=speed, paused=change.paused,
                               jump_hours=change.jump_hours, set_time=change.set_time)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
