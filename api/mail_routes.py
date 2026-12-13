"""
Invoice mailbox (Mail/): status, log and a manual poll for demos/tests.
"""

from fastapi import APIRouter, HTTPException

from Mail import invoice_inbox, mailbox, poller


router = APIRouter(prefix="/mail", tags=["Mail"])


@router.get("/status")
def mail_status():
    return {**poller.status, "configured": mailbox.configured()}


@router.post("/poll")
def poll_now():
    """Checks the mailbox now instead of waiting for the next round."""
    if not mailbox.configured():
        raise HTTPException(status_code=400, detail="Mailbox not configured (.env).")
    return {"results": poller.poll_once(), **poller.status}


@router.get("/invoices")
def latest_invoices(limit: int = 50):
    """The last incoming invoice e-mails with status (public.inbound_invoices)."""
    try:
        return invoice_inbox.get_backend().latest(limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Invoices could not be loaded: {e}")
