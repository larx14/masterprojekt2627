-- Temperature of the samples (Governance/config.yaml sampling.temperature_mode):
-- fixed = every sample with sampling.temperature, monte_carlo = one temperature
-- per sample (0.1 / 0.325 / 0.55 / 0.775 / 1.0, samples 6-10 repeat them).
-- Run once in the Supabase SQL editor. Without it the decisions are written
-- without these two columns (Governance/decision_log.py).

ALTER TABLE public.decision_log
    ADD COLUMN IF NOT EXISTS temperature_mode text,          -- 'fixed' | 'monte_carlo' | 'default'
    ADD COLUMN IF NOT EXISTS sample_temperatures jsonb;      -- {"0.1": {"samples": 2, "winner": 2}, ...}

-- Compare the calibration of both modes, e.g.:
-- SELECT coalesce(temperature_mode, 'fixed') AS mode, sampling_mode, count(*),
--        avg(conf_consistency), avg(correct::int)
-- FROM public.decision_log WHERE correct IS NOT NULL
-- GROUP BY 1, 2;
