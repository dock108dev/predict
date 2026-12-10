-- Compact read-side evidence. Provider accounting and original bytes remain
-- with their existing owners. These indexes contain no provider bodies.
CREATE TABLE public.receipt_audit_native (
    receipt_id text PRIMARY KEY,
    source text NOT NULL,
    lane text NOT NULL,
    received_at timestamptz NOT NULL,
    digest text,
    facts jsonb NOT NULL CHECK (octet_length(facts::text) <= 16384)
);
CREATE INDEX receipt_audit_native_arrival ON public.receipt_audit_native(received_at DESC,receipt_id DESC);
CREATE INDEX receipt_audit_native_source ON public.receipt_audit_native(source,received_at DESC,receipt_id DESC);
CREATE INDEX receipt_audit_native_digest ON public.receipt_audit_native(digest) WHERE digest IS NOT NULL;

CREATE TABLE public.receipt_audit_item (
    receipt_id text NOT NULL,
    locator text NOT NULL,
    game_id text,
    disposition text NOT NULL,
    reason text,
    last_stage text NOT NULL,
    destinations jsonb NOT NULL CHECK (octet_length(destinations::text) <= 16384),
    recorded_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    PRIMARY KEY(receipt_id,locator)
);
CREATE INDEX receipt_audit_item_age ON public.receipt_audit_item(recorded_at);
CREATE INDEX receipt_audit_item_game ON public.receipt_audit_item(game_id,receipt_id) WHERE game_id IS NOT NULL;

CREATE TABLE public.receipt_audit_use (
    revision text PRIMARY KEY,
    published_at timestamptz NOT NULL,
    receipts text[] NOT NULL CHECK (cardinality(receipts) BETWEEN 1 AND 64)
);
CREATE INDEX receipt_audit_use_receipts ON public.receipt_audit_use USING gin(receipts);
CREATE INDEX receipt_audit_use_age ON public.receipt_audit_use(published_at DESC,revision DESC);

CREATE TABLE public.receipt_audit_gap (
    source text NOT NULL,
    boundary text NOT NULL,
    reason text NOT NULL,
    first_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    last_at timestamptz NOT NULL DEFAULT transaction_timestamp(),
    occurrences bigint NOT NULL,
    PRIMARY KEY(source,boundary,reason)
);

-- The old index is ordered by pull; exact read-only resolution starts at the
-- physical attempt and may encounter several checkpoint members.
CREATE INDEX market_pull_receipt_attempt_audit ON public.market_pull_receipt(attempt_id,pull_id);
