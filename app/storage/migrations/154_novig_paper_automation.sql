ALTER TABLE public.execution_order_intent
    ADD COLUMN time_in_force text NOT NULL DEFAULT 'GTT'
    CHECK (time_in_force = 'GTT' OR (time_in_force = 'FOK' AND environment = 'novig_paper'));
ALTER TABLE public.execution_order_intent
    DROP CONSTRAINT execution_order_intent_check1,
    ADD CHECK (filled_quantity >= 0 AND (time_in_force = 'FOK' OR filled_quantity <= native_quantity));

CREATE TABLE public.novig_paper_activation (
    campaign_id text PRIMARY KEY REFERENCES public.paper_campaign(id),
    activated_at timestamptz,
    stopped_at timestamptz,
    CHECK (activated_at IS NOT NULL OR stopped_at IS NOT NULL),
    CHECK (stopped_at IS NULL OR stopped_at >= activated_at)
);

CREATE TABLE public.novig_paper_work (
    campaign_id text NOT NULL REFERENCES public.novig_paper_activation(campaign_id),
    ticket_id text NOT NULL,
    game_id text NOT NULL,
    match_key text NOT NULL,
    source_evidence jsonb NOT NULL,
    intent_id uuid UNIQUE REFERENCES public.execution_order_intent(id),
    skip_reason text,
    paper_evidence jsonb,
    PRIMARY KEY (campaign_id,ticket_id),
    UNIQUE (campaign_id,game_id),
    UNIQUE (campaign_id,match_key),
    FOREIGN KEY (campaign_id,ticket_id)
        REFERENCES public.paper_price_audit_decision(campaign_id,ticket_id)
);
CREATE INDEX novig_paper_pending ON public.novig_paper_work(campaign_id,ticket_id)
    WHERE skip_reason IS NULL;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='predict_web') THEN
        GRANT SELECT, INSERT ON public.novig_paper_activation TO predict_web;
        GRANT UPDATE (stopped_at) ON public.novig_paper_activation TO predict_web;
        GRANT SELECT ON public.novig_paper_work TO predict_web;
        GRANT UPDATE (intent_id, skip_reason, paper_evidence) ON public.novig_paper_work TO predict_web;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='predict_collector') THEN
        GRANT SELECT ON public.novig_paper_activation TO predict_collector;
        GRANT SELECT, INSERT ON public.novig_paper_work TO predict_collector;
    END IF;
END $$;
