CREATE TABLE IF NOT EXISTS public.agent_events (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    process_id UUID NOT NULL,

    source TEXT NOT NULL CHECK (
        source IN (
            'human',
            'goal',
            'mail',
            'web',
            'followup',
            'external'
        )
    ),

    event_id TEXT NOT NULL,
    event_type TEXT NOT NULL,

    trigger_context JSONB NOT NULL,
    message TEXT NOT NULL,

    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (
            status IN (
                'pending',
                'running',
                'handed_over',
                'failed',
                'uncertain'
            )
        ),

    attempts INTEGER NOT NULL DEFAULT 0
        CHECK (attempts >= 0),

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    available_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    claimed_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,

    last_error TEXT,

    UNIQUE (source, event_id)
);


CREATE INDEX IF NOT EXISTS agent_events_pending_idx
ON public.agent_events (available_at, created_at)
WHERE status = 'pending';


CREATE INDEX IF NOT EXISTS agent_events_process_idx
ON public.agent_events (process_id);