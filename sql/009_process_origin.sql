-- Store the original source of a process.
ALTER TABLE public.process_list
ADD COLUMN IF NOT EXISTS origin TEXT NOT NULL
DEFAULT 'unknown'
CHECK (
    origin IN (
        'unknown',
        'human',
        'goal',
        'mail',
        'web',
        'followup',
        'external'
    )
);

-- Identify the business goal associated with
-- an autonomously initiated process.
ALTER TABLE public.process_list
ADD COLUMN IF NOT EXISTS goal_key TEXT;

-- A goal remains reserved until explicitly resolved.
ALTER TABLE public.process_list
ADD COLUMN IF NOT EXISTS goal_resolved_at TIMESTAMPTZ;

-- Prevent multiple unresolved processes for the same goal.
CREATE UNIQUE INDEX IF NOT EXISTS process_open_goal_unique_idx
ON public.process_list (goal_key)
WHERE goal_key IS NOT NULL
AND goal_resolved_at IS NULL;

CREATE INDEX IF NOT EXISTS process_origin_idx
ON public.process_list (origin);