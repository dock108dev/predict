-- Preserve the original quote revision and receipt for checkpoint and replay.
-- Repeated exact observations advance only this separately ordered clock.
ALTER TABLE public.sgo_quote_revision
    ADD COLUMN checked_order numeric,
    ADD COLUMN checked_receipt_sha256 text,
    ADD CONSTRAINT sgo_quote_check_receipt CHECK (
        (checked_order IS NULL AND checked_receipt_sha256 IS NULL)
        OR (checked_order IS NOT NULL AND checked_receipt_sha256 IS NOT NULL
            AND checked_order >= received_order AND checked_receipt_sha256 ~ '^[0-9a-f]{64}$')
    );

-- Legacy omission grace stays in expired. Dashboard uses explicit main-line
-- replacement evidence, with the replacing side's source and receipt clocks.
ALTER TABLE public.sgo_line_presence
    ADD COLUMN superseded_at numeric,
    ADD COLUMN superseding_source_order numeric;

WITH mains AS (
    SELECT q.id, q.source_order, q.received_order,
        first_value(q.source_order) OVER w AS latest_source,
        first_value(q.received_order) OVER w AS latest_receipt
    FROM public.sgo_quote_revision q
    WHERE q.is_current AND q.facts->'alternate'='false'::jsonb
        AND q.facts->'available'='true'::jsonb AND q.source_order IS NOT NULL
    WINDOW w AS (PARTITION BY q.event_id, q.bookmaker_id, q.facts->>'odd_id'
        ORDER BY q.source_order DESC,q.received_order DESC,q.id)
)
UPDATE public.sgo_line_presence p
SET superseded_at=m.latest_receipt, superseding_source_order=m.latest_source
FROM mains m
WHERE p.quote_id=m.id AND m.source_order<m.latest_source AND m.received_order<=m.latest_receipt;
