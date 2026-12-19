-- Order portal: payments of customers ("Zahlung senden") ----------------------
-- Run once in the Supabase SQL editor (after 008).
-- services/portal_service.py pay_invoice
-- [{invoice, amount, reference, at}] - what the customer sent; the agent books
-- the Payment Entry (ERPNext shows the booked amount).
ALTER TABLE public.portal_orders
    ADD COLUMN IF NOT EXISTS payments jsonb NOT NULL DEFAULT '[]'::jsonb;
