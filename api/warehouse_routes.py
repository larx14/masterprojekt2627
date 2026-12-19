"""
Warehouse UI (frontend/lager.*): services/warehouse_service.py

    GET  /warehouse/inbound          open Purchase Orders (goods to receive)
    GET  /warehouse/outbound         open Sales Orders (goods to ship)
    POST /warehouse/report           {direction: "in"|"out", document, items:[{item_code, qty}], note}
"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from Agent.tools.erpnext_client import ERPNextError
from services import warehouse_service
from services.warehouse_service import WarehouseError


router = APIRouter(prefix="/warehouse", tags=["Lager"])


class Line(BaseModel):
    item_code: str
    qty: float


class ReportIn(BaseModel):
    direction: str
    document: str
    items: list[Line] = Field(default_factory=list)
    note: str = ""


def _call(function, *args):
    try:
        return function(*args)
    except WarehouseError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except ERPNextError as exc:
        raise HTTPException(status_code=502, detail=f"ERPNext: {exc}")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}")


@router.get("/inbound")
def inbound():
    return _call(warehouse_service.inbound)


@router.get("/outbound")
def outbound():
    return _call(warehouse_service.outbound)


@router.post("/report")
def report(body: ReportIn):
    return _call(warehouse_service.report, body.direction, body.document,
                 [line.model_dump() for line in body.items], body.note)
