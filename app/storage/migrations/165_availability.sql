-- No active run is installed. The working offer is replaced on the next
-- ordinary publication. Old snapshots and every acted-on price stay intact.
UPDATE public.native_trading_offer SET active=false,net_ev=NULL
    WHERE venue IN ('kalshi','polymarket_us');

CREATE TABLE public.availability_run (
    id uuid PRIMARY KEY,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    stopped_at timestamptz,
    settings jsonb NOT NULL,
    worker_at timestamptz,
    pressure boolean NOT NULL DEFAULT false,
    CHECK (stopped_at IS NULL OR stopped_at >= started_at)
);
CREATE UNIQUE INDEX availability_active ON public.availability_run ((true)) WHERE stopped_at IS NULL;
CREATE TABLE public.availability_head (
    run_id uuid REFERENCES public.availability_run,
    offer_id text NOT NULL,
    selection_id text NOT NULL,
    venue text NOT NULL,
    episode uuid,
    terms jsonb,
    valid_until timestamptz NOT NULL,
    ended_reason text,
    revision text NOT NULL,
    PRIMARY KEY (run_id,offer_id)
);
CREATE INDEX availability_expiry ON public.availability_head(run_id,valid_until) WHERE episode IS NOT NULL;

-- The immutable detection and its initially pending work are one row.
-- Neither the board snapshot rotation nor campaign archival can erase it.
CREATE TABLE public.availability_observation (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES public.availability_run,
    selection_id text NOT NULL,
    episode uuid NOT NULL,
    venue text NOT NULL CHECK (venue IN ('kalshi','polymarket_us')),
    revision text NOT NULL,
    original jsonb NOT NULL,
    change_reason text NOT NULL,
    detected_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    committed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    deadline timestamptz NOT NULL,
    claimed_at timestamptz,
    sent_at timestamptz,
    response_at timestamptz,
    persisted_at timestamptz,
    disposition text NOT NULL DEFAULT 'pending' CHECK (disposition IN
       ('pending','checking','confirmed','price_moved','insufficient_depth','edge_below_threshold',
        'market_unavailable','inconclusive','late','stopped','interrupted')),
    result jsonb,
    CHECK ((disposition IN ('pending','checking')) = (persisted_at IS NULL))
);
CREATE INDEX availability_queue ON public.availability_observation(venue,id)
    WHERE disposition IN ('pending','checking');
CREATE INDEX availability_report ON public.availability_observation(run_id,id);
CREATE TABLE public.availability_gap (
    run_id uuid REFERENCES public.availability_run,
    venue text NOT NULL,
    reason text NOT NULL,
    started_at timestamptz NOT NULL,
    ended_at timestamptz,
    missed bigint NOT NULL DEFAULT 0,
    PRIMARY KEY(run_id,venue,reason,started_at)
);
CREATE UNIQUE INDEX availability_open_gap ON public.availability_gap(run_id,venue,reason)
    WHERE ended_at IS NULL;

-- The development cluster runs without track_commit_timestamp. Stamp the
-- conservative start of the final commit phase instead of the earlier insert.
CREATE FUNCTION public.availability_commit_clock() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE public.availability_observation SET committed_at=clock_timestamp() WHERE id=NEW.id;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER availability_commit_clock AFTER INSERT ON public.availability_observation
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.availability_commit_clock();
