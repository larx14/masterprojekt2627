"""
Mailbox (Mail/): status, log and a manual poll for demos/tests.

    GET  /mail/status     poller status
    POST /mail/poll       check the mailbox now
    GET  /mail/invoices   invoice e-mails (public.inbound_invoices)
    GET  /mail/messages   all other e-mails and drafts (public.mail_messages)
"""

from fastapi import APIRouter, HTTPException

from Mail import invoice_inbox, mail_store, mailbox, poller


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


@router.get("/messages")
def latest_messages(query: str = "", sender: str = "", days: int = 30, limit: int = 50):
    """E-mails the agent knows (incoming + its drafts), newest first, with status and process."""
    try:
        return mail_store.get_backend().search(query, sender, days, limit=limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"E-mails could not be loaded: {e}")
