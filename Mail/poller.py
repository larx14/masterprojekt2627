"""
Checks the mailbox every INVOICE_POLL_SECONDS in a background thread
(started with the FastAPI app, main.py). Off without GMAIL_ADDRESS and
GMAIL_APP_PASSWORD in .env.

    poll_once()   one round: new e-mails + invoices of busy processes
"""

import threading
import time
from datetime import datetime, timezone

from Mail import invoice_inbox, invoice_service, mailbox
from config.load_variables import INVOICE_POLL_SECONDS


status = {"enabled": False, "last_poll": None, "last_error": None, "processed": 0}
_stop = threading.Event()
_round = threading.Lock()          # one poll round at a time (thread and POST /mail/poll)
_thread: threading.Thread | None = None


def poll_once() -> dict:
    """One round. Returns the status of every new e-mail."""

    results = {}
    if not _round.acquire(blocking=False):
        return {"skipped": "another poll round is running"}
    try:
        for mail in mailbox.fetch_new(invoice_inbox.get_backend().exists):
            results[mail.message_id] = invoice_service.process_mail(mail)
        invoice_service.deliver_pending()
        status["last_error"] = None
    except Exception as exc:
        status["last_error"] = f"{type(exc).__name__}: {exc}"
        print(f"Mail poller: {status['last_error']}")
    finally:
        _round.release()

    status["last_poll"] = datetime.now(timezone.utc).isoformat()
    status["processed"] += len(results)
    return results


def _loop() -> None:
    while not _stop.is_set():
        poll_once()
        _stop.wait(INVOICE_POLL_SECONDS)


def start() -> bool:
    """Starts the background thread (once). False if the mailbox is not configured."""

    global _thread
    if not mailbox.configured():
        print("Mail poller: off (GMAIL_ADDRESS / GMAIL_APP_PASSWORD missing in .env)")
        return False
    if _thread and _thread.is_alive():
        return True

    _stop.clear()
    _thread = threading.Thread(target=_loop, name="mail-poller", daemon=True)
    _thread.start()
    status["enabled"] = True
    print(f"Mail poller: on, every {INVOICE_POLL_SECONDS} s")
    return True


def stop() -> None:
    _stop.set()
    status["enabled"] = False
