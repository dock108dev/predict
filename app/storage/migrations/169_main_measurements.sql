-- No data is migrated. Legacy paper selections retain their original keys.
ALTER TABLE public.verified_paper_attempt ADD COLUMN main_game text;
CREATE UNIQUE INDEX verified_paper_main_game ON public.verified_paper_attempt(run_id, main_game)
    WHERE main_game IS NOT NULL AND status IN ('waiting','checking','filled');

-- Measure shared-ledger growth from installation, not from a run's Start.
-- Stopping and starting cannot grant another allocation.
CREATE TABLE public.main_paper_budget (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    initial_bytes bigint NOT NULL,
    generation bigint NOT NULL DEFAULT 0
);
INSERT INTO public.main_paper_budget(initial_bytes)
    SELECT pg_total_relation_size('public.availability_observation')
         + pg_total_relation_size('public.verified_paper_attempt')
         + pg_total_relation_size('public.availability_gap');

CREATE INDEX availability_main_game ON public.availability_observation
    (run_id,(original#>>'{row,canonical_game_id}'),id)
    WHERE original->>'paper_policy'='main-first-v1';

-- One entry per canonical game. Only reservations update the durable
-- attempt count. Sampled trends cannot affect the ranking or a reservation.
CREATE TABLE public.main_paper_game (
    run_id uuid REFERENCES public.availability_run,
    game text NOT NULL,
    close_retries smallint NOT NULL DEFAULT 0 CHECK (close_retries BETWEEN 0 AND 2),
    retry_after timestamptz,
    closing_frames bytea CHECK(octet_length(closing_frames) <= 8192),
    attempts smallint NOT NULL CHECK (attempts BETWEEN 1 AND 4),
    PRIMARY KEY (run_id, game)
);
CREATE TABLE public.main_paper_window (
    run_id uuid REFERENCES public.availability_run,
    game text NOT NULL,
    phase text NOT NULL CHECK (phase IN ('early','main','both','closing')),
    kickoff timestamptz NOT NULL,
    measured_at timestamptz NOT NULL,
    summary bytea NOT NULL CHECK (octet_length(summary) <= 1536),
    PRIMARY KEY (run_id, game, phase)
) WITH (fillfactor=75);
