-- Order portal: reports of suppliers ("Lieferung / Problem melden") ---------
-- Run once in the Supabase SQL editor (after 009).
-- services/portal_service.py supplier_report
--
-- kind:    partial (Teillieferung) | delay (Lieferverzug) | other (Problem)
-- payload: {items:[{item_code, ordered, deliverable}], new_date, text}
-- status:  pending (agent busy, the scheduler delivers it) | delivered
CREATE TABLE IF NOT EXISTS public.portal_reports (
    id              bigserial PRIMARY KEY,
    process_id      uuid,
    purchase_order  text        NOT NULL,
    supplier        text,
    kind            text        NOT NULL,
    payload         jsonb       NOT NULL DEFAULT '{}'::jsonb,
    message         text        NOT NULL,
    status          text        NOT NULL DEFAULT 'pending',
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS portal_reports_order_idx  ON public.portal_reports (purchase_order);
CREATE INDEX IF NOT EXISTS portal_reports_status_idx ON public.portal_reports (status);
