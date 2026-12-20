-- Parts are owned by the frozen audit; pruning native snapshots cannot remove them.
CREATE TABLE public.paper_price_audit_evidence (
    campaign_id text NOT NULL,
    ticket_id text NOT NULL,
    part integer NOT NULL CHECK (part BETWEEN 0 AND 1023),
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    body bytea NOT NULL CHECK (octet_length(body) BETWEEN 1 AND 8192),
    PRIMARY KEY (campaign_id,ticket_id,part),
    FOREIGN KEY (campaign_id,ticket_id) REFERENCES public.paper_price_audit_decision(campaign_id,ticket_id)
);
CREATE TRIGGER paper_price_audit_evidence_immutable BEFORE UPDATE OR DELETE ON public.paper_price_audit_evidence
    FOR EACH ROW EXECUTE FUNCTION public.research_record_immutable();
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='predict_collector') THEN
        GRANT SELECT,INSERT ON public.paper_price_audit_evidence TO predict_collector;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='predict_web') THEN
        GRANT SELECT ON public.paper_price_audit_evidence TO predict_web;
    END IF;
END $$;
