-- Compact per-occurrence timings. No source body or research reservation.
CREATE TABLE public.paper_t10_trail (
    campaign_id text NOT NULL REFERENCES public.paper_campaign(id),
    game_id text NOT NULL REFERENCES public.ev_experiment_game(id),
    schedule_id text NOT NULL REFERENCES public.ev_experiment_record(id),
    target_at timestamptz NOT NULL,
    sportsbook_received_at timestamptz,
    sportsbook_written_at timestamptz,
    working_disposition varchar(80),
    venue varchar(24),
    market_id varchar(160),
    request_market_id varchar(160),
    request_selected_at timestamptz,
    book_attempts jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(book_attempts)='array'
        AND jsonb_array_length(book_attempts)<=3 AND octet_length(book_attempts::text)<=744),
    request_started_at timestamptz,
    response_at timestamptz,
    http_status smallint CHECK (http_status BETWEEN 100 AND 599),
    valid_until timestamptz,
    not_started_reason varchar(80),
    match_status varchar(64),
    offer_revision varchar(64),
    offer_committed_at timestamptz,
    decision_read_at timestamptz,
    decision_committed_at timestamptz,
    posted_odds varchar(24),
    confirmation_state varchar(48),
    skip_reason varchar(80),
    missing_stage varchar(48),
    PRIMARY KEY (campaign_id,game_id,schedule_id,target_at)
);
CREATE INDEX paper_t10_trail_recent ON public.paper_t10_trail(target_at DESC);
CREATE INDEX paper_t10_trail_game ON public.paper_t10_trail(game_id,target_at DESC);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'predict_collector') THEN
        GRANT SELECT, INSERT, UPDATE ON public.paper_t10_trail TO predict_collector;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'predict_web') THEN
        GRANT SELECT ON public.paper_t10_trail TO predict_web;
    END IF;
END;
$$;
