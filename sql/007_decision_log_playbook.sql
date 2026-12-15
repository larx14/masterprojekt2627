-- In or outside the process playbook (Planner: playbook_fit, step.off_playbook).
-- For the evaluation: are decisions outside the playbook as reliable?
-- Run once in the Supabase SQL editor. Running it twice does no harm.
-- Without it the decisions are logged without these two columns.

alter table public.decision_log add column if not exists playbook_fit text;      -- standard | deviation | none
alter table public.decision_log add column if not exists off_playbook boolean;   -- this step is the agent's own solution
