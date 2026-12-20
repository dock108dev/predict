-- Last seen and both main-line replacement scans need every explicit main
-- for an event, including unavailable heads, but no retained alternate.
-- Keep (event_id,id) on the full history for the other read paths.
CREATE INDEX sgo_current_main_event ON public.sgo_quote_revision(event_id)
    WHERE is_current AND facts->'alternate'='false'::jsonb;
