-- Incoming invoices by e-mail (Email/) ---------------------------------
-- Run once in the Supabase SQL editor.

-- Which chat (process) created which ERPNext document.
-- Written by the evaluator after a verified write (services/process_documents.py).
CREATE TABLE IF NOT EXISTS public.process_documents (
    id          bigserial PRIMARY KEY,
    process_id  uuid        NOT NULL,
    doctype     text        NOT NULL,
    docname     text        NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (doctype, docname)
);

CREATE INDEX IF NOT EXISTS process_documents_process_idx
    ON public.process_documents (process_id);


-- Every invoice e-mail the mailbox poller has seen (Email/invoice_inbox.py).
-- status: rejected_sender | invalid | unmatched | parked | matched | delivered
CREATE TABLE IF NOT EXISTS public.inbound_invoices (
    id            bigserial PRIMARY KEY,
    message_id    text        NOT NULL UNIQUE,     -- e-mail Message-ID (no double processing)
    received_at   timestamptz NOT NULL DEFAULT now(),
    sender        text,
    subject       text,
    filename      text,
    status        text        NOT NULL,
    process_id    uuid,
    invoice       jsonb,                           -- parsed fields (Email/invoice_parser.py)
    error         text,
    updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS inbound_invoices_process_status_idx
    ON public.inbound_invoices (process_id, status);
