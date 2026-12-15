-- Decision inputs and independently observed follow-up evidence outlive working books.
CREATE TABLE public.paper_price_audit_decision (
    campaign_id text NOT NULL,
    ticket_id text NOT NULL,
    game_id text NOT NULL,
    schedule_id text NOT NULL,
    target_at timestamptz NOT NULL,
    decided_at timestamptz NOT NULL,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object' AND octet_length(payload::text) <= 16384),
    PRIMARY KEY (campaign_id,ticket_id),
    FOREIGN KEY (campaign_id,game_id,schedule_id,target_at)
        REFERENCES public.paper_first_decision(campaign_id,game_id,schedule_id,target_at)
);
CREATE INDEX paper_price_audit_decision_pending ON public.paper_price_audit_decision(decided_at);

CREATE TABLE public.paper_price_audit_dispatch (
    campaign_id text NOT NULL,
    ticket_id text NOT NULL,
    captured_at timestamptz NOT NULL,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object' AND octet_length(payload::text) <= 16384),
    PRIMARY KEY (campaign_id,ticket_id),
    FOREIGN KEY (campaign_id,ticket_id) REFERENCES public.paper_price_audit_decision(campaign_id,ticket_id)
);

CREATE TABLE public.paper_price_audit_sportsbook (
    campaign_id text NOT NULL,
    ticket_id text NOT NULL,
    captured_at timestamptz NOT NULL,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object' AND octet_length(payload::text) <= 16384),
    screenshot bytea CHECK (octet_length(screenshot) BETWEEN 1 AND 1048576),
    PRIMARY KEY (campaign_id,ticket_id),
    FOREIGN KEY (campaign_id,ticket_id) REFERENCES public.paper_price_audit_decision(campaign_id,ticket_id)
);

-- A spent or uncertain request is never repeated after a worker restart.
CREATE TABLE public.paper_price_audit_capture_claim (
    campaign_id text NOT NULL,
    ticket_id text NOT NULL,
    requested_at timestamptz NOT NULL,
    method text NOT NULL CHECK (method IN ('firecrawl','playwright')),
    PRIMARY KEY (campaign_id,ticket_id),
    FOREIGN KEY (campaign_id,ticket_id) REFERENCES public.paper_price_audit_decision(campaign_id,ticket_id)
);
CREATE TRIGGER paper_price_audit_capture_claim_immutable BEFORE UPDATE OR DELETE ON public.paper_price_audit_capture_claim
    FOR EACH ROW EXECUTE FUNCTION public.research_record_immutable();

CREATE TRIGGER paper_price_audit_decision_immutable BEFORE UPDATE OR DELETE ON public.paper_price_audit_decision
    FOR EACH ROW EXECUTE FUNCTION public.research_record_immutable();
CREATE TRIGGER paper_price_audit_dispatch_immutable BEFORE UPDATE OR DELETE ON public.paper_price_audit_dispatch
    FOR EACH ROW EXECUTE FUNCTION public.research_record_immutable();
CREATE TRIGGER paper_price_audit_sportsbook_immutable BEFORE UPDATE OR DELETE ON public.paper_price_audit_sportsbook
    FOR EACH ROW EXECUTE FUNCTION public.research_record_immutable();

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'predict_collector') THEN
        GRANT SELECT, INSERT ON public.paper_price_audit_decision, public.paper_price_audit_dispatch,
            public.paper_price_audit_sportsbook, public.paper_price_audit_capture_claim TO predict_collector;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'predict_web') THEN
        GRANT SELECT ON public.paper_price_audit_decision, public.paper_price_audit_dispatch,
            public.paper_price_audit_sportsbook, public.paper_price_audit_capture_claim TO predict_web;
    END IF;
END;
$$;
