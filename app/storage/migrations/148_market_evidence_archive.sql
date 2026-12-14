-- Keep pull, scope, receipt and audit identities online. The compressed
-- witness can move after the external copy is verified.
CREATE TABLE public.market_evidence_archive (
    pull_id text PRIMARY KEY REFERENCES public.market_pull(pull_id),
    batch_sha256 text NOT NULL CHECK (batch_sha256 ~ '^[0-9a-f]{64}$'),
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    raw_bytes integer NOT NULL CHECK (raw_bytes>0),
    compressed_bytes integer NOT NULL CHECK (compressed_bytes>0),
    staged_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    verified_at timestamptz,
    reclaimed_at timestamptz,
    vacuumed_at timestamptz
);
CREATE INDEX market_evidence_archive_batch ON public.market_evidence_archive(batch_sha256);
CREATE INDEX market_pull_active_ordinary_lease ON public.market_pull(pull_id)
    WHERE state='in_progress' AND details ? 'ordinary_page_lease_until';

CREATE FUNCTION public.guard_market_evidence_reclaim() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    IF TG_OP='DELETE' AND EXISTS (
        SELECT 1 FROM public.market_evidence_archive a
        WHERE a.pull_id=OLD.pull_id AND a.sha256=OLD.sha256
          AND a.raw_bytes=OLD.raw_bytes AND a.compressed_bytes=octet_length(OLD.body)
          AND a.verified_at IS NOT NULL
    ) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'market evidence requires a verified archive receipt';
END $$;

DROP TRIGGER market_pull_evidence_immutable ON public.market_pull_evidence;
CREATE TRIGGER market_pull_evidence_immutable BEFORE UPDATE OR DELETE ON public.market_pull_evidence
    FOR EACH ROW EXECUTE FUNCTION public.guard_market_evidence_reclaim();
