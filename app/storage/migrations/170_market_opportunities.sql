-- One row per material positive revision. Keep original evidence distinct
-- from independent check results. Closing a revision never replaces its proof.
CREATE TABLE public.market_opportunity_revision (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES public.availability_run,
    opportunity_id uuid NOT NULL,
    game text NOT NULL,
    offer_id text NOT NULL,
    selection_key text NOT NULL,
    cause text NOT NULL,
    observed_at timestamptz NOT NULL,
    economic_key text NOT NULL,
    purchase_range boolean NOT NULL,
    original jsonb NOT NULL,
    status text NOT NULL,
    closed_at timestamptz,
    close_reason text,
    CHECK ((closed_at IS NULL) = (close_reason IS NULL)),
    UNIQUE (run_id, offer_id, cause)
);
CREATE UNIQUE INDEX market_open_selection ON public.market_opportunity_revision(run_id,selection_key)
    WHERE closed_at IS NULL;
CREATE INDEX market_open_offer ON public.market_opportunity_revision(run_id,offer_id)
    WHERE closed_at IS NULL;
CREATE INDEX market_ready_game ON public.market_opportunity_revision(run_id,game,status)
    WHERE closed_at IS NULL;
CREATE INDEX market_history ON public.market_opportunity_revision(run_id,opportunity_id,id);

-- Keep the database limit for all earlier studies. New groups are charged
-- against the shared evidence budget with their actual member count.
ALTER TABLE public.main_paper_game
    ADD COLUMN market_driven boolean NOT NULL DEFAULT false,
    DROP CONSTRAINT main_paper_game_attempts_check,
    ALTER COLUMN attempts TYPE integer,
    ADD CHECK (attempts >= 1 AND (market_driven OR attempts <= 4));

CREATE TABLE public.market_grade_history (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    observation_id bigint NOT NULL REFERENCES public.verified_paper_attempt,
    grade jsonb NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX market_grade_versions ON public.market_grade_history(observation_id,id);

CREATE FUNCTION public.market_grade_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.availability_run
               WHERE id=NEW.run_id AND settings->>'version'='markets-1') THEN
        INSERT INTO public.market_grade_history(observation_id,grade)
            VALUES (NEW.observation_id,NEW.grade);
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER market_grade_version AFTER UPDATE OF grade ON public.verified_paper_attempt
    FOR EACH ROW WHEN (NEW.grade IS NOT NULL AND NEW.grade IS DISTINCT FROM OLD.grade)
    EXECUTE FUNCTION public.market_grade_version();

-- The first deferred INSERT trigger samples the group's admission clock.
-- Later members share its exact timestamp. Existing policies still use
-- their individual deferred clock. No writer supplies this timestamp.
CREATE INDEX market_comparison_members ON public.availability_observation(run_id,episode,id)
    WHERE original ? 'markets';

CREATE OR REPLACE FUNCTION public.availability_commit_clock() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    admission timestamptz;
BEGIN
    IF NEW.original ? 'markets' THEN
        SELECT committed_at INTO admission FROM public.availability_observation
        WHERE run_id=NEW.run_id AND episode=NEW.episode AND id<NEW.id AND original ? 'markets'
        ORDER BY id LIMIT 1;
    END IF;
    UPDATE public.availability_observation SET committed_at=coalesce(admission,clock_timestamp()) WHERE id=NEW.id;
    RETURN NULL;
END;
$$;
