CREATE UNIQUE INDEX paper_campaign_novig_week_variant
    ON public.paper_campaign ((payload->>'variant'))
    WHERE payload->>'experiment_policy'='novig-final-ten-minutes-1';

CREATE UNIQUE INDEX paper_decision_novig_week_variant_game
    ON public.paper_first_decision (campaign_id,game_id)
    WHERE payload->>'experiment_policy'='novig-final-ten-minutes-1'
      AND (state='trade' OR payload ? 'post_only');

CREATE TABLE public.paper_novig_week_collector (
    campaign_id text PRIMARY KEY REFERENCES public.paper_campaign(id),
    checked_at timestamptz NOT NULL,
    due_games integer NOT NULL CHECK (due_games>=0),
    next_window_at timestamptz
);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='predict_collector') THEN
        GRANT SELECT, INSERT, UPDATE ON public.paper_novig_week_collector TO predict_collector;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='predict_web') THEN
        GRANT SELECT ON public.paper_novig_week_collector TO predict_web;
    END IF;
END $$;
