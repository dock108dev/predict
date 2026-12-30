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
