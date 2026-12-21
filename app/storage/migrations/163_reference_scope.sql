-- Old generations invalidate every matching offer. Future receipts can
-- exempt known unrelated lines. New concurrent heads remain fenced until
-- proven current, even if they committed after the admission read.
ALTER TABLE public.native_trading_reference_pending
    ADD COLUMN unaffected_ids text[] NOT NULL DEFAULT '{}'::text[],
    -- Only needed when a newer receipt covers a different line before
    -- the previous one drains. Preserve the actual trigger for that work.
    ADD COLUMN carried_receipts jsonb NOT NULL DEFAULT '{}'::jsonb;
