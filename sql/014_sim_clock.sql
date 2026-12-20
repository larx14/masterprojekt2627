-- Simulierte Geschäftszeit (config/clock.py, api/clock_routes.py).
-- Eine Zeile für alle: jedes Backend rechnet daraus dieselbe Uhrzeit,
-- es wird nichts hochgezählt.
--
--   simulierte Zeit = sim_anchor + (echte Zeit - real_anchor) * speed
--
-- speed = simulierte Sekunden pro echter Sekunde
--   120  -> 30 s echt = 1 h simuliert (Standard)
--   360  -> 10 s = 1 h
--   3600 ->  1 s = 1 h
--   1    -> Echtzeit
-- Aktiv nur mit SIM_CLOCK=on in der .env; sonst gilt die echte Uhr.

CREATE TABLE IF NOT EXISTS public.sim_clock (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    sim_anchor  TIMESTAMPTZ NOT NULL,
    real_anchor TIMESTAMPTZ NOT NULL,
    speed       NUMERIC NOT NULL DEFAULT 120 CHECK (speed > 0 AND speed <= 36000),
    paused      BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Start: angehalten, simulierte Zeit = jetzt. Startdatum und Tempo
-- stellt man im Frontend (Uhr-Leiste) oder per POST /clock ein.
INSERT INTO public.sim_clock (id, sim_anchor, real_anchor, speed, paused)
VALUES (1, NOW(), NOW(), 120, TRUE)
ON CONFLICT (id) DO NOTHING;
