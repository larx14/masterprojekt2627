ALTER TABLE public.agenda
ADD COLUMN IF NOT EXISTS wait_key TEXT;


CREATE UNIQUE INDEX IF NOT EXISTS agenda_wait_key_unique_idx
ON public.agenda (
    process_id,
    wait_key
);