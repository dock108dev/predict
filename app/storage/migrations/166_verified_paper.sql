-- Created empty. Only an explicitly started paper run can enroll a new
-- observation. Failed first attempts occupy the same key as successful ones.
CREATE TABLE public.verified_paper_attempt (
    observation_id bigint PRIMARY KEY REFERENCES public.availability_observation(id),
    run_id uuid NOT NULL REFERENCES public.availability_run(id),
    pick text NOT NULL,
    status text NOT NULL DEFAULT 'waiting'
        CHECK (status IN ('waiting','checking','abstained','unfilled','filled')),
    reason text,
    claimed_at timestamptz,
    finished_at timestamptz,
    execution jsonb,
    game_id text REFERENCES public.ev_experiment_game(id),
    schedule_id text REFERENCES public.ev_experiment_record(id),
    grade jsonb,
    UNIQUE (run_id, pick),
    CHECK ((game_id IS NULL) = (schedule_id IS NULL)),
    CHECK (status = 'filled' OR (grade IS NULL AND game_id IS NULL)),
    CHECK ((status IN ('waiting','checking')) = (finished_at IS NULL)),
    CHECK (status NOT IN ('checking','filled','unfilled') OR claimed_at IS NOT NULL),
    CHECK (status <> 'filled' OR execution IS NOT NULL)
);
CREATE INDEX verified_paper_open ON public.verified_paper_attempt(observation_id)
    WHERE status IN ('waiting','checking');
CREATE INDEX verified_paper_grading ON public.verified_paper_attempt(observation_id)
    WHERE status='filled' AND grade IS NULL;
CREATE INDEX verified_paper_games ON public.verified_paper_attempt(game_id,schedule_id)
    WHERE status='filled';
