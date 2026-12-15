-- Agent tools: e-mails, follow-ups (Wiedervorlagen), notes --------------
-- Run once in the Supabase SQL editor (after 001-005).


-- Every e-mail the agent knows: incoming supplier e-mails (Mail/router.py)
-- and drafts the agent wrote (mail_draft). Mail/mail_store.py
-- direction: in | out
-- status (in):  ignored | invoice | matched | delivering | delivered
-- status (out): draft
CREATE TABLE IF NOT EXISTS public.mail_messages (
    id            bigserial PRIMARY KEY,
    message_id    text        NOT NULL UNIQUE,     -- e-mail Message-ID (no double processing)
    direction     text        NOT NULL DEFAULT 'in',
    received_at   timestamptz NOT NULL DEFAULT now(),
    sender        text,
    recipient     text,
    subject       text,
    body          text,
    in_reply_to   text,
    attachments   jsonb,                           -- file names
    process_id    uuid,
    status        text        NOT NULL,
    match_reason  text,                            -- why it belongs to the process
    error         text,
    updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS mail_messages_process_idx ON public.mail_messages (process_id);
CREATE INDEX IF NOT EXISTS mail_messages_status_idx  ON public.mail_messages (status);
CREATE INDEX IF NOT EXISTS mail_messages_sender_idx  ON public.mail_messages (sender);


-- Follow-ups (Wiedervorlagen): "look at this process again at due_at".
-- No stored action: at due_at the agent looks at the situation again.
-- autonomy/agenda.py
-- status: pending | running | done | cancelled
CREATE TABLE IF NOT EXISTS public.agenda (
    id          bigserial PRIMARY KEY,
    process_id  uuid        NOT NULL,
    due_at      timestamptz NOT NULL,
    reason      text        NOT NULL,
    status      text        NOT NULL DEFAULT 'pending',
    created_by  text        NOT NULL DEFAULT 'agent',   -- agent | system | human
    created_at  timestamptz NOT NULL DEFAULT now(),
    done_at     timestamptz,
    result      text
);

CREATE INDEX IF NOT EXISTS agenda_due_idx     ON public.agenda (status, due_at);
CREATE INDEX IF NOT EXISTS agenda_process_idx ON public.agenda (process_id);


-- Notes (memory of the agent across processes), e.g. about a supplier:
-- "Lieferant liefert seit Dezember nur noch dienstags".
-- services/agent_notes.py
-- subject_type: supplier | item | process | general
CREATE TABLE IF NOT EXISTS public.agent_notes (
    id            bigserial PRIMARY KEY,
    subject_type  text        NOT NULL,
    subject       text        NOT NULL DEFAULT '',
    text          text        NOT NULL,
    process_id    uuid,                            -- the process that wrote it (may be null)
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS agent_notes_subject_idx ON public.agent_notes (subject_type, subject);
