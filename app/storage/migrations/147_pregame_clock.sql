CREATE TABLE public.pregame_clock (
    source_event_id text NOT NULL,
    source_starts_at timestamptz NOT NULL,
    starts_at timestamptz NOT NULL,
    venue text NOT NULL,
    native_event_id text NOT NULL,
    PRIMARY KEY (source_event_id, source_starts_at),
    CHECK (starts_at >= source_starts_at - interval '15 minutes' AND starts_at < source_starts_at)
);

INSERT INTO public.pregame_clock
SELECT DISTINCT ON (source_event_id, source_starts_at)
    source_event_id, source_starts_at, starts_at, venue, native_event_id
FROM (
    SELECT game_link->>'sgo_event_id' AS source_event_id,
           (game_link->>'sgo_start')::timestamptz AS source_starts_at,
           starts_at, venue, native_event_id
    FROM public.native_trading_offer
    WHERE game_link->>'status'='matched'
) linked
WHERE source_starts_at > clock_timestamp()
    AND starts_at >= source_starts_at - interval '15 minutes' AND starts_at < source_starts_at
ORDER BY source_event_id, source_starts_at, starts_at, venue, native_event_id;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='predict_collector') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON public.pregame_clock TO predict_collector;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='predict_web') THEN
        GRANT SELECT ON public.pregame_clock TO predict_web;
    END IF;
END $$;
