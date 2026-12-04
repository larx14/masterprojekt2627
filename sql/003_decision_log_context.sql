-- ============================================================
-- VOR DEM DEPLOY DES NEUEN CODES AUSFÜHREN
-- (Governance-Gate schreibt ab dieser Version die Spalten
-- instruction und step_description. Ohne Migration schlägt jeder
-- INSERT fehl und es wird nichts mehr geloggt.)
-- Mehrfaches Ausführen schadet nicht (if not exists).
-- Ausführen: im Supabase SQL-Editor.
-- ============================================================

-- Kontext für das Labeln (Governance/label_tool.py):
-- Anfrage des Mitarbeiters und Beschreibung des Planschritts.

alter table public.decision_log add column if not exists instruction text;
alter table public.decision_log add column if not exists step_description text;
