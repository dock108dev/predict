-- Excluded detections never become admissions. Freeze the large, repeated
-- sportsbook body once. The on-line archive is part of the SQL backup.
CREATE TABLE public.paper_reference (
    digest bytea PRIMARY KEY,
    body jsonb NOT NULL CHECK (digest=sha256(convert_to(body::text,'UTF8')))
);
ALTER TABLE public.market_opportunity_revision
    ADD COLUMN reference_digest bytea REFERENCES public.paper_reference(digest),
    ADD CONSTRAINT paper_one_source CHECK (reference_digest IS NULL OR evidence_id IS NULL);

CREATE FUNCTION public.archive_paper_reference() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    source jsonb := NEW.original->'reference';
    saved jsonb;
    restored jsonb;
BEGIN
    IF NEW.reference_digest IS NOT NULL THEN
        RAISE EXCEPTION 'unexpected paper reference' USING ERRCODE='23514';
    END IF;
    IF NEW.original#>>'{markets,rule_id}' IS NOT NULL AND NEW.original#>>'{markets,exclusion}' IS NOT NULL
        AND jsonb_typeof(source)='object' AND pg_column_size(source)>2048 THEN
        NEW.reference_digest := sha256(convert_to(source::text,'UTF8'));
        INSERT INTO public.paper_reference VALUES (NEW.reference_digest,source) ON CONFLICT DO NOTHING;
        SELECT body INTO STRICT saved FROM public.paper_reference WHERE digest=NEW.reference_digest;
        restored := jsonb_set(NEW.original,'{reference}',saved);
        IF restored::text IS DISTINCT FROM NEW.original::text THEN
            RAISE EXCEPTION 'paper archive mismatch' USING ERRCODE='23514';
        END IF;
        NEW.original := jsonb_set(NEW.original,'{reference}',jsonb_build_object('book',source->'book'));
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER archive_paper_reference BEFORE INSERT ON public.market_opportunity_revision
    FOR EACH ROW EXECUTE FUNCTION public.archive_paper_reference();

CREATE FUNCTION public.restore_paper_reference(projection jsonb, expected bytea, body jsonb)
RETURNS jsonb LANGUAGE plpgsql STABLE AS $$
BEGIN
    IF sha256(convert_to(body::text,'UTF8')) IS DISTINCT FROM expected THEN
        RAISE EXCEPTION 'damaged paper reference' USING ERRCODE='23514';
    END IF;
    RETURN jsonb_set(projection,'{reference}',body);
END;
$$;
-- Keep the existing view's column order. All detail, replay and export
-- readers see the same complete detection, including pre-upgrade rows.
CREATE OR REPLACE VIEW public.paper_revision_evidence AS
    SELECT m.id,m.run_id,m.opportunity_id,m.game,m.offer_id,m.selection_key,m.cause,
           m.observed_at,m.economic_key,m.purchase_range,m.original,m.status,m.closed_at,
           m.close_reason,m.corroboration,m.admission_faults,m.evidence_id,
           CASE WHEN m.reference_digest IS NOT NULL
                THEN public.restore_paper_reference(m.original,m.reference_digest,a.body)
                WHEN m.evidence_id IS NULL THEN m.original
                ELSE public.paper_detection(o.original,m.original) END AS evidence
    FROM public.market_opportunity_revision m
    LEFT JOIN public.availability_observation o ON o.id=m.evidence_id AND o.run_id=m.run_id
    LEFT JOIN public.paper_reference a ON a.digest=m.reference_digest;

ALTER TABLE public.market_delivery_cursor ADD COLUMN consumed_at timestamptz;
CREATE TABLE public.paper_storage_sample (
    sampled_at timestamptz PRIMARY KEY,
    paper_bytes bigint NOT NULL,
    sql_bytes bigint NOT NULL,
    free_bytes bigint NOT NULL
);
CREATE INDEX paper_revision_clock ON public.market_opportunity_revision(observed_at);
CREATE INDEX paper_observation_clock ON public.availability_observation(committed_at);
CREATE INDEX paper_result_clock ON public.availability_observation(run_id,persisted_at DESC)
    WHERE persisted_at IS NOT NULL AND result ?& ARRAY['exchange','sportsbook'];
-- A decision commits once for the whole cohort. Existing rows retain
-- the original join-based fallback. No backfill or rewrite is needed.
ALTER TABLE public.availability_observation ADD COLUMN cohort_complete boolean NOT NULL DEFAULT false;
CREATE INDEX paper_open_cohort ON public.availability_observation(run_id,episode,id)
    WHERE NOT cohort_complete;
CREATE INDEX paper_reserve_check ON public.availability_observation(run_id,episode,id)
    WHERE persisted_at IS NULL OR (disposition='confirmed' AND NOT cohort_complete) OR
        (disposition IN ('interrupted','stopped','late','inconclusive')
         AND NOT coalesce(result ?& ARRAY['exchange','sportsbook'],false));
CREATE INDEX paper_reserve_execution ON public.verified_paper_attempt(run_id,observation_id)
    WHERE status IN ('waiting','checking','filled') OR (claimed_at IS NOT NULL AND execution IS NULL);
CREATE INDEX paper_revision_member ON public.availability_observation
    ((original#>>'{markets,revision_id}')) WHERE original ? 'markets';
