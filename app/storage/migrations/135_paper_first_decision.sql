-- Start recording live decisions prospectively. Earlier campaign runs and
-- checkpoint evidence retain their original dates and coverage.
CREATE TABLE public.paper_first_decision_epoch (
    singleton boolean PRIMARY KEY CHECK (singleton),
    active_at timestamptz NOT NULL
);
INSERT INTO public.paper_first_decision_epoch VALUES (true, clock_timestamp());

CREATE TABLE public.paper_first_decision (
    campaign_id text NOT NULL REFERENCES public.paper_campaign(id),
    game_id text NOT NULL REFERENCES public.ev_experiment_game(id),
    schedule_id text NOT NULL REFERENCES public.ev_experiment_record(id),
    target_at timestamptz NOT NULL,
    deadline_at timestamptz NOT NULL CHECK (deadline_at>=target_at),
    checkpoint_id text REFERENCES public.ev_experiment_record(id),
    base_id text REFERENCES public.ev_experiment_depth(id),
    shadow_id text REFERENCES public.ev_experiment_depth_shadow(id),
    source_commit_at timestamptz,
    official_recorded_at timestamptz,
    decided_at timestamptz NOT NULL CHECK (decided_at>=target_at),
    state text NOT NULL CHECK (state IN ('trade','pass','source_failure','evidence_failure','deadline_miss')),
    reason text NOT NULL CHECK (octet_length(reason) BETWEEN 1 AND 160),
    quote_expires_at timestamptz,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload)='object' AND octet_length(payload::text)<=4096),
    PRIMARY KEY (campaign_id,game_id,schedule_id,target_at),
    CHECK (source_commit_at IS NULL OR
           (checkpoint_id IS NOT NULL AND source_commit_at BETWEEN target_at AND deadline_at)),
    CHECK ((shadow_id IS NULL)=(official_recorded_at IS NULL)),
    CHECK (shadow_id IS NULL OR (base_id IS NOT NULL AND official_recorded_at<=decided_at)),
    CHECK (state NOT IN ('trade','pass') OR (source_commit_at IS NOT NULL AND shadow_id IS NOT NULL)),
    CHECK (state<>'trade' OR (quote_expires_at IS NOT NULL AND decided_at<quote_expires_at)),
    CHECK (state NOT IN ('trade','pass') OR decided_at<=deadline_at + interval '30 seconds'),
    CHECK (state<>'deadline_miss' OR decided_at>=deadline_at + interval '30 seconds')
);
CREATE INDEX paper_first_decision_campaign_target ON public.paper_first_decision(campaign_id,target_at DESC);
CREATE TRIGGER paper_first_decision_immutable BEFORE UPDATE OR DELETE ON public.paper_first_decision
    FOR EACH ROW EXECUTE FUNCTION public.research_record_immutable();
