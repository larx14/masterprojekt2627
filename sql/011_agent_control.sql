CREATE TABLE IF NOT EXISTS public.agent_control (
    id INTEGER PRIMARY KEY CHECK (id = 1),

    stopped BOOLEAN NOT NULL DEFAULT TRUE,

    reason TEXT NOT NULL,

    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);


INSERT INTO public.agent_control (
    id,
    stopped,
    reason
)
VALUES (
    1,
    TRUE,
    'Initial setup. Manual activation required.'
)
ON CONFLICT (id) DO NOTHING;