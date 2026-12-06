CREATE TABLE public.paper_first_decision_grade (
    campaign_id text NOT NULL,
    game_id text NOT NULL,
    schedule_id text NOT NULL,
    target_at timestamptz NOT NULL,
    outcome_id text NOT NULL REFERENCES public.ev_experiment_record(id),
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object' AND octet_length(payload::text) <= 4096),
    PRIMARY KEY (campaign_id, game_id, schedule_id, target_at),
    FOREIGN KEY (campaign_id, game_id, schedule_id, target_at)
        REFERENCES public.paper_first_decision(campaign_id, game_id, schedule_id, target_at)
);
