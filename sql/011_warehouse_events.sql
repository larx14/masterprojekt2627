-- Warehouse UI: goods in / out reported by the warehouse -------------------
-- Run once in the Supabase SQL editor (after 010).
-- services/warehouse_service.py
--
-- direction: in (Purchase Order received) | out (Sales Order shipped)
-- status:    pending (agent busy, the scheduler delivers it) | delivered
CREATE TABLE IF NOT EXISTS public.warehouse_events (
    id          bigserial PRIMARY KEY,
    process_id  uuid,
    direction   text        NOT NULL,
    document    text        NOT NULL,
    items       jsonb       NOT NULL,          -- [{item_code, item_name, qty, uom, open}]
    note        text,
    message     text        NOT NULL,
    status      text        NOT NULL DEFAULT 'pending',
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS warehouse_events_document_idx ON public.warehouse_events (document);
CREATE INDEX IF NOT EXISTS warehouse_events_status_idx   ON public.warehouse_events (status);
