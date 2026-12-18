-- Durable event-level invalidation for identity changes without a quote.
CREATE TABLE public.native_trading_identity_pending (
    event_id text NOT NULL,
    kind text NOT NULL,
    observed_at timestamptz NOT NULL,
    revision text NOT NULL,
    processed text[] NOT NULL DEFAULT ARRAY[]::text[],
    PRIMARY KEY (event_id, kind)
);
CREATE INDEX native_trading_identity_pending_clock
    ON public.native_trading_identity_pending (observed_at, event_id);
CREATE TABLE public.native_trading_identity_policy (
    singleton boolean PRIMARY KEY CHECK (singleton),
    revision text NOT NULL
);
