-- Geschäftszeit neben der echten Zeit (config/business_time.py).
--
-- created_at bleibt die echte Zeit (Evaluation: Dauer, Antwortzeiten).
-- business_at ist die Zeit in der Bäckerei, also die simulierte Uhr, wenn
-- sie läuft (SIM_CLOCK=on, sql/014). Angezeigt wird business_at, bei alten
-- Zeilen ohne business_at weiter created_at.
--
-- Die Datenbank setzt business_at selbst (DEFAULT public.business_now()),
-- der Code muss beim Einfügen nichts mitschicken. public.business_now()
-- rechnet wie config/clock.py:
--
--   simulierte Zeit = sim_anchor + (echte Zeit - real_anchor) * speed
--
-- aber nur, wenn sim_clock.active gesetzt ist. Das Backend setzt active beim
-- Start auf seine Einstellung SIM_CLOCK. Alle im Team sollten deshalb
-- dieselbe Einstellung nutzen.
--
-- Mehrfach ausführbar.

ALTER TABLE public.sim_clock ADD COLUMN IF NOT EXISTS active BOOLEAN NOT NULL DEFAULT FALSE;

CREATE OR REPLACE FUNCTION public.business_now() RETURNS TIMESTAMPTZ
LANGUAGE sql STABLE AS $$
    SELECT COALESCE(
        (SELECT CASE WHEN paused THEN sim_anchor
                     ELSE sim_anchor + (NOW() - real_anchor) * speed::float8 END
           FROM public.sim_clock
          WHERE id = 1 AND active),
        NOW())
$$;

-- Erst die Spalte ohne Default anlegen: sonst bekämen alle alten Zeilen die
-- Geschäftszeit von jetzt. Alte Zeilen bleiben leer (Anzeige: created_at).
DO $$
DECLARE
    t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['process_list', 'chat_messages', 'decision_log', 'process_documents',
                             'portal_orders', 'portal_reports', 'warehouse_events']
    LOOP
        IF to_regclass('public.' || t) IS NOT NULL THEN
            EXECUTE format('ALTER TABLE public.%I ADD COLUMN IF NOT EXISTS business_at TIMESTAMPTZ', t);
            EXECUTE format('ALTER TABLE public.%I ALTER COLUMN business_at SET DEFAULT public.business_now()', t);
        END IF;
    END LOOP;
END $$;
