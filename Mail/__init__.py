"""
Invoices by e-mail: the agent waits for the supplier's invoice and
continues by itself when it arrives in the mailbox.

    poller.py           checks the Gmail mailbox every few seconds (IMAP)
    mailbox.py          reads new e-mails (last days, read or unread) with PDF
    invoice_parser.py   PDF -> invoice fields (format: RECHNUNGSFORMAT.md)
    invoice_inbox.py    table public.inbound_invoices (log, parked invoices)
    invoice_service.py  sender check -> parse -> assign to the process -> continue it
    make_test_invoice.py  creates a test invoice PDF for a Purchase Order

Flow: e-mail -> invoice -> Purchase Order number -> process
(services/process_documents.py) -> the process waits for the invoice?
yes: continue the paused graph with the invoice (services/chat_service.py)
not yet: park it; the waiting point takes it when it gets there
(Agent/waiting.py, register_event_source).
"""
