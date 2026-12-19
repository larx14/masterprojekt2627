"""
Order portal (Bestellportal, frontend/bestellportal.*): services/portal_service.py

Supplier view
    GET  /portal/suppliers                        supplier names
    GET  /portal/supplier/orders?supplier=…       open Purchase Orders (+ invoice state)
    POST /portal/supplier/invoice/demo            {purchase_order, supplier}  invoice without PDF
    POST /portal/supplier/invoice                 {purchase_order, supplier, filename, content_base64}
    POST /portal/supplier/report                  {purchase_order, supplier, kind, items, new_date, text}

Customer view
    GET  /portal/customers                        customer names
    GET  /portal/catalog                          sales items with B2B price
    GET  /portal/customer/orders?customer=…       the portal orders of a customer
    POST /portal/customer/orders                  {customer, items:[{item_code, qty}], delivery_date, note}
    POST /portal/customer/orders/{id}/change      {customer, items, delivery_date, note}
    POST /portal/customer/orders/{id}/cancel      {customer}
    POST /portal/customer/orders/{id}/pay         {customer, amount}   "Zahlung senden" (demo)

The PDF comes as base64 in JSON (no multipart dependency).
"""

import base64
import binascii
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from Agent.tools.erpnext_client import ERPNextError
from services import portal_service
from services.portal_service import PortalError


router = APIRouter(prefix="/portal", tags=["Bestellportal"])

MAX_PDF = 5 * 1024 * 1024


class DemoInvoice(BaseModel):
    purchase_order: str
    supplier: str = ""


class InvoiceUpload(DemoInvoice):
    filename: str = "rechnung.pdf"
    content_base64: str


class ReportLine(BaseModel):
    item_code: str
    qty: float


class ReportIn(BaseModel):
    purchase_order: str
    supplier: str = ""
    kind: str
    items: list[ReportLine] = Field(default_factory=list)
    new_date: str = ""
    text: str = ""


class OrderLine(BaseModel):
    item_code: str
    qty: float


class OrderIn(BaseModel):
    customer: str
    items: list[OrderLine] = Field(default_factory=list)
    delivery_date: str
    note: str = ""


class CancelIn(BaseModel):
    customer: str = ""


class PaymentIn(BaseModel):
    customer: str = ""
    amount: float


def _call(function, *args, **kwargs) -> Any:
    try:
        return function(*args, **kwargs)
    except PortalError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except ERPNextError as exc:
        raise HTTPException(status_code=502, detail=f"ERPNext: {exc}")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}")


# ------------------------------------------------------------ supplier

@router.get("/suppliers")
def suppliers():
    return _call(portal_service.suppliers)


@router.get("/supplier/orders")
def supplier_orders(supplier: str):
    return _call(portal_service.supplier_orders, supplier)


@router.post("/supplier/invoice/demo")
def demo_invoice(body: DemoInvoice):
    return _call(portal_service.demo_invoice, body.purchase_order, body.supplier or None)


@router.post("/supplier/invoice")
def upload_invoice(body: InvoiceUpload):
    try:
        pdf = base64.b64decode(body.content_base64.split(",")[-1], validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="Die Datei konnte nicht gelesen werden.")
    if not pdf.startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="Bitte eine PDF-Datei hochladen.")
    if len(pdf) > MAX_PDF:
        raise HTTPException(status_code=400, detail="Die PDF ist größer als 5 MB.")
    return _call(portal_service.upload_invoice, body.purchase_order, pdf, body.filename,
                 body.supplier or None)


@router.post("/supplier/report")
def supplier_report(body: ReportIn):
    return _call(portal_service.supplier_report, body.purchase_order, body.kind,
                 [line.model_dump() for line in body.items], body.new_date or None, body.text,
                 body.supplier or None)


# ------------------------------------------------------------ customer

@router.get("/customers")
def customers():
    return _call(portal_service.customers)


@router.get("/catalog")
def catalog():
    return _call(portal_service.catalog)


@router.get("/customer/orders")
def customer_orders(customer: str):
    return _call(portal_service.customer_orders, customer)


@router.post("/customer/orders")
def place_order(body: OrderIn):
    return _call(portal_service.place_order, body.customer,
                 [line.model_dump() for line in body.items], body.delivery_date, body.note)


@router.post("/customer/orders/{order_id}/change")
def change_order(order_id: int, body: OrderIn):
    return _call(portal_service.change_order, order_id, [line.model_dump() for line in body.items],
                 body.delivery_date, body.note, body.customer or None)


@router.post("/customer/orders/{order_id}/cancel")
def cancel_order(order_id: int, body: CancelIn):
    return _call(portal_service.cancel_order, order_id, body.customer or None)


@router.post("/customer/orders/{order_id}/pay")
def pay_invoice(order_id: int, body: PaymentIn):
    return _call(portal_service.pay_invoice, order_id, body.amount, body.customer or None)
