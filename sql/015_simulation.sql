BEGIN;

CREATE TABLE IF NOT EXISTS public.simulation_runs (
    id UUID PRIMARY KEY,

    scenario_id TEXT NOT NULL,

    scenario_name TEXT NOT NULL,

    company TEXT NOT NULL,

    started_at TIMESTAMPTZ NOT NULL,

    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);


CREATE TABLE IF NOT EXISTS public.simulation_events (
    run_id UUID NOT NULL
        REFERENCES public.simulation_runs(id),

    event_id TEXT NOT NULL,

    event_type TEXT NOT NULL,

    due_at TIMESTAMPTZ NOT NULL,

    item_code TEXT NOT NULL,

    quantity NUMERIC NOT NULL
        CHECK (quantity > 0),

    stock_uom TEXT NOT NULL,

    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (
            status IN (
                'pending',
                'running',
                'applied',
                'failed',
                'uncertain'
            )
        ),

    claimed_at TIMESTAMPTZ,

    finished_at TIMESTAMPTZ,

    result JSONB,

    error TEXT,

    PRIMARY KEY (run_id, event_id)
);


CREATE INDEX IF NOT EXISTS simulation_events_due_idx
ON public.simulation_events (
    run_id,
    due_at,
    event_id
)
WHERE status <> 'applied';

COMMIT;