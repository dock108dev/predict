-- Additive only. Neither a policy nor a worker starts with this migration.
CREATE TABLE public.paper_rule (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    prior_id bigint UNIQUE REFERENCES public.paper_rule,
    effective_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    rules jsonb NOT NULL CHECK (jsonb_typeof(rules) = 'object')
);
CREATE UNIQUE INDEX paper_rule_root ON public.paper_rule ((true)) WHERE prior_id IS NULL;
ALTER TABLE public.availability_run ADD COLUMN current_rule_id bigint REFERENCES public.paper_rule;
ALTER TABLE public.market_opportunity_revision ADD COLUMN corroboration jsonb;
CREATE TABLE public.paper_game_claim (
    occurrence text PRIMARY KEY,
    observation_id bigint NOT NULL REFERENCES public.verified_paper_attempt(observation_id)
);

CREATE OR REPLACE FUNCTION public.market_grade_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.availability_run
               WHERE id=NEW.run_id AND settings->>'version' IN ('markets-1','markets-2')) THEN
        INSERT INTO public.market_grade_history(observation_id,grade)
            VALUES (NEW.observation_id,NEW.grade);
    END IF;
    RETURN NULL;
END;
$$;

-- One clock per distinct admission blocker on a revision. A later admission
-- must not erase a preceding deferral or imply the provider refused a call.
ALTER TABLE public.market_opportunity_revision ADD COLUMN admission_faults jsonb;

-- An older sampler can mistake an unknown version for legacy Main-first.
-- Refuse its unversioned enrollment before either worker can claim it.
CREATE FUNCTION public.check_reviewer_admission() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    current_version text;
BEGIN
    SELECT coalesce(current_rule_id::text,'0') INTO current_version
      FROM public.availability_run WHERE id=NEW.run_id AND settings->>'version'='markets-2';
    IF FOUND AND (NEW.original#>>'{markets,rule_id}' IS DISTINCT FROM current_version
            OR NEW.original#>>'{markets,revision_id}' IS NULL
            OR NEW.original#>>'{markets,exclusion}' IS NOT NULL) THEN
        RAISE EXCEPTION 'incompatible reviewer admission' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER check_reviewer_admission BEFORE INSERT ON public.availability_observation
    FOR EACH ROW EXECUTE FUNCTION public.check_reviewer_admission();

-- A pre-upgrade executor cannot complete a versioned fill. This check is
-- on the execution transition only, so grading remains possible after Stop.
CREATE FUNCTION public.check_reviewer_execution() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.availability_run WHERE id=NEW.run_id AND settings->>'version'='markets-2')
       AND NOT EXISTS (SELECT 1 FROM public.paper_game_claim WHERE observation_id=NEW.observation_id) THEN
        RAISE EXCEPTION 'missing reviewer claim' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER check_reviewer_execution BEFORE UPDATE OF status ON public.verified_paper_attempt
    FOR EACH ROW WHEN (NEW.status='filled' AND OLD.status <> 'filled')
    EXECUTE FUNCTION public.check_reviewer_execution();

-- For a new reviewer revision only, share its first immutable admission.
-- Keep the original clock verbatim, including its timezone and precision.
ALTER TABLE public.market_opportunity_revision
    ADD COLUMN evidence_id bigint REFERENCES public.availability_observation(id);

CREATE FUNCTION public.paper_detection(admission jsonb, detection jsonb)
RETURNS jsonb LANGUAGE sql IMMUTABLE STRICT AS $$
    SELECT (admission - 'evaluated_at' - 'opportunity' #- '{markets,revision_id}')
           || jsonb_build_object('cutoff', detection->'cutoff')
$$;

CREATE FUNCTION public.link_paper_detection() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    body jsonb;
BEGIN
    IF NEW.evidence_id IS NOT DISTINCT FROM OLD.evidence_id THEN
        RETURN NEW;
    END IF;
    SELECT o.original INTO body FROM public.availability_observation o
        JOIN public.availability_run r ON r.id=o.run_id
        WHERE o.id=NEW.evidence_id AND o.run_id=OLD.run_id
          AND r.settings->>'version'='markets-2'
          AND o.original#>>'{markets,revision_id}'=OLD.id::text;
    IF OLD.evidence_id IS NOT NULL OR body IS NULL
       OR public.paper_detection(body, OLD.original) IS DISTINCT FROM OLD.original THEN
        RAISE EXCEPTION 'paper evidence mismatch' USING ERRCODE='23514';
    END IF;
    -- The ordinary SQL report and scheduler use this small projection.
    -- Admission, page detail, rule previews and export use the full view.
    NEW.original := jsonb_build_object(
        'cutoff', OLD.original->'cutoff',
        'markets', (OLD.original->'markets') - 'rules',
        'row', (OLD.original->'row') - ARRAY['liquidity','calculation','display','times','posted','revision','bet_id','native_source'],
        'reference', jsonb_build_object('book',OLD.original#>'{reference,book}'),
        'book', jsonb_build_object('levels',jsonb_build_array(OLD.original#>'{book,levels,0}')));
    RETURN NEW;
END;
$$;
CREATE TRIGGER link_paper_detection BEFORE UPDATE OF evidence_id ON public.market_opportunity_revision
    FOR EACH ROW EXECUTE FUNCTION public.link_paper_detection();

CREATE VIEW public.paper_revision_evidence AS
    SELECT m.*, CASE WHEN m.evidence_id IS NULL THEN m.original
        ELSE public.paper_detection(o.original, m.original) END AS evidence
    FROM public.market_opportunity_revision m
    LEFT JOIN public.availability_observation o ON o.id=m.evidence_id AND o.run_id=m.run_id;
