-- A rejected record must not terminate the dispatcher or freeze a trade.
CREATE TABLE public.paper_audit_disposition (
    campaign_id text NOT NULL,
    game_id text NOT NULL,
    schedule_id text NOT NULL,
    target_at timestamptz NOT NULL,
    offer_revision text NOT NULL CHECK (length(offer_revision) BETWEEN 1 AND 128),
    reason text NOT NULL CHECK (reason='decision_audit_capacity_exceeded'),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload)='object' AND octet_length(payload::text)<=4096),
    PRIMARY KEY (campaign_id,game_id,schedule_id,target_at,offer_revision,reason)
);
CREATE TRIGGER paper_audit_disposition_immutable BEFORE UPDATE OR DELETE ON public.paper_audit_disposition
    FOR EACH ROW EXECUTE FUNCTION public.research_record_immutable();
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='predict_collector') THEN
        GRANT SELECT,INSERT ON public.paper_audit_disposition TO predict_collector;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='predict_web') THEN
        GRANT SELECT ON public.paper_audit_disposition TO predict_web;
    END IF;
END $$;
