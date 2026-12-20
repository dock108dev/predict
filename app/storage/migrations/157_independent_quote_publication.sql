-- Paid sportsbook receipt admission queues native revaluation without holding
-- native heads or allocating immutable native snapshots in the paid turn.
CREATE TABLE public.native_trading_reference_pending (
    event_id text PRIMARY KEY,
    revision text NOT NULL,
    received_at timestamptz NOT NULL,
    receipt_sha256 text NOT NULL,
    receipt_id text,
    after_offer_id text NOT NULL DEFAULT '',
    completed boolean NOT NULL DEFAULT false,
    CHECK (length(event_id) <= 512 AND length(revision) = 64),
    CHECK (length(receipt_sha256) = 64),
    CHECK (receipt_id IS NULL OR length(receipt_id) <= 512)
);
CREATE INDEX native_trading_reference_pending_clock
    ON public.native_trading_reference_pending(received_at,event_id);
ALTER TABLE public.native_trading_identity_pending
    ADD COLUMN after_offer_id text NOT NULL DEFAULT '';
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='predict_collector') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON public.native_trading_reference_pending TO predict_collector;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='predict_web') THEN
        GRANT SELECT ON public.native_trading_reference_pending TO predict_web;
    END IF;
END $$;
