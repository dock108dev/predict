-- Consumer progress is separate from publisher progress so draining work never
-- takes a row lock needed by either of the two ordinary exchange writers.
CREATE TABLE public.market_delivery_cursor (
    run_id uuid REFERENCES public.availability_run,
    lane text CHECK (lane IN ('kalshi','polymarket_us','shared','authority')),
    endpoint text CHECK (endpoint IN ('published','consumed')),
    position bigint NOT NULL CHECK (position >= 0),
    PRIMARY KEY(run_id,lane,endpoint)
);
CREATE TABLE public.market_delivery (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES public.availability_run,
    lane text NOT NULL,
    predecessor bigint NOT NULL,
    accepted_at timestamptz NOT NULL,
    source text NOT NULL,
    offers text[] NOT NULL CHECK (cardinality(offers) BETWEEN 1 AND 24),
    witness bytea NOT NULL CHECK (octet_length(witness) BETWEEN 1 AND 4194304),
    digest bytea NOT NULL CHECK (octet_length(digest)=32),
    UNIQUE(run_id,lane,predecessor)
);
CREATE INDEX market_delivery_order ON public.market_delivery(run_id,id);

-- One replaceable timer per offer. The previous witness is necessary when a
-- writer advances across the opening before the consumer can observe it.
CREATE TABLE public.market_delivery_timer (
    run_id uuid REFERENCES public.availability_run,
    offer_id text,
    venue text NOT NULL,
    due_at timestamptz NOT NULL,
    origin text NOT NULL,
    witness bytea NOT NULL CHECK (octet_length(witness) BETWEEN 1 AND 4194304),
    digest bytea NOT NULL CHECK (octet_length(digest)=32),
    PRIMARY KEY(run_id,offer_id)
);
CREATE INDEX market_delivery_due ON public.market_delivery_timer(run_id,due_at,offer_id);

-- An interrupted run is never silently declared complete after a restart.
CREATE TABLE public.market_delivery_gap (
    run_id uuid PRIMARY KEY REFERENCES public.availability_run,
    observed_at timestamptz NOT NULL,
    reason text NOT NULL
);
