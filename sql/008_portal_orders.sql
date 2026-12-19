-- Order portal (Bestellportal): orders of customers -------------------------
-- Run once in the Supabase SQL editor (after 001-007).
-- services/portal_service.py
--
-- One row per order a customer placed in the portal. The agent creates the
-- Sales Order in the process (process_id); the portal only informs it.
-- status:  submitted | changed | cancelled
-- pending: messages to the agent that could not be delivered yet (process
--          busy or waiting for an approval); the scheduler retries them.
CREATE TABLE IF NOT EXISTS public.portal_orders (
    id             bigserial PRIMARY KEY,
    customer       text        NOT NULL,
    process_id     uuid,
    items          jsonb       NOT NULL,              -- [{item_code, item_name, qty, uom, rate}]
    delivery_date  date,
    note           text,
    status         text        NOT NULL DEFAULT 'submitted',
    pending        jsonb       NOT NULL DEFAULT '[]'::jsonb,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS portal_orders_customer_idx ON public.portal_orders (customer);
CREATE INDEX IF NOT EXISTS portal_orders_process_idx  ON public.portal_orders (process_id);
