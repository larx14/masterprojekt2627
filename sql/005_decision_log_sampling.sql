-- Sampling mode of the confidence measurement (Governance/config.yaml
-- sampling.mode) and which model voted for the winning action.
-- Run once in the Supabase SQL editor.

ALTER TABLE public.decision_log
    ADD COLUMN IF NOT EXISTS sampling_mode text,     -- 'single' | 'ensemble'
    ADD COLUMN IF NOT EXISTS sample_models jsonb;    -- {"deepseek": {"samples": 2, "winner": 2}, ...}

-- Compare the calibration of both modes, e.g.:
-- SELECT sampling_mode, count(*), avg(conf_consistency), avg(correct::int)
-- FROM public.decision_log WHERE correct IS NOT NULL GROUP BY sampling_mode;
