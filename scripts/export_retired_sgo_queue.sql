-- Offline schema-140 evidence only. Run with psql -XqAt -v ON_ERROR_STOP=1.
-- Save stdout as CSV and stderr as the source manifest in private storage.
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL TIME ZONE 'UTC';
SET LOCAL DateStyle TO 'ISO, YMD';
SET LOCAL lock_timeout TO '2s';
SET LOCAL statement_timeout TO '30s';

SELECT json_build_object(
    'table', 'public.native_trading_sgo_work',
    'migration', (SELECT max(version) FROM public.schema_migration),
    'rows', count(*),
    'unfinished_rows', count(*) FILTER (WHERE completed_at IS NULL),
    'last_admission', max(admitted_at),
    'rows_sha256', encode(sha256(convert_to(coalesce(
        string_agg(to_jsonb(work)::text, E'\n' ORDER BY offer_id COLLATE "C"), ''), 'UTF8')), 'hex')
) AS source_manifest
FROM public.native_trading_sgo_work work
\gset
\warn :source_manifest

COPY (SELECT * FROM public.native_trading_sgo_work ORDER BY offer_id COLLATE "C")
    TO STDOUT WITH (FORMAT CSV, HEADER, ENCODING 'UTF8');
COMMIT;
