-- Exact board reads reject superseded lines even when the original quote
-- is still current. Probe only the negative evidence, including alternates.
CREATE INDEX sgo_line_superseded ON public.sgo_line_presence(quote_id)
    WHERE superseded_at IS NOT NULL;

-- A native selection needs both signs of its strike and any direct outcome
-- link, even if that link contradicts the strike. Index the two routes
-- separately. A non-decimal line must still reach the exact matcher.
CREATE INDEX sgo_current_strike ON public.sgo_quote_revision
    (event_id, (left(facts->>'market',32)),
     (CASE WHEN facts->>'line' ~ '^[+-]?[0-9]{1,7}([.][0-9]{1,16})?$'
           THEN abs((facts->>'line')::numeric) ELSE -1 END))
    WHERE is_current;
CREATE INDEX sgo_current_novig_path ON public.sgo_quote_revision
    (event_id, (left(facts#>>'{bookmaker_market_link,path}',96)))
    WHERE is_current AND bookmaker_id='novig';

-- Competing reservations must use transaction-time totals. Read the two
-- compact projections without fetching historical experiment documents
-- or coverage. The scope index itself remains charged to scope_bytes.
CREATE INDEX ev_experiment_record_accounting ON public.ev_experiment_record(recorded_at)
    INCLUDE (payload_bytes);
CREATE INDEX market_pull_scope_accounting ON public.market_pull_scope(pull_id)
    INCLUDE (allocation_bytes) WHERE snapshot IS NULL;

-- Evaluate the immutable document once, keeping the original timestamp
-- text and the same JSON null semantics. Cast against each turn's deadline
-- only when testing a superseded candidate's prior images.
ALTER TABLE public.native_trading_snapshot ADD COLUMN ranked_book_until text
    GENERATED ALWAYS AS (CASE WHEN payload->>'reference' IS NOT NULL
        AND payload#>'{book,levels,0}' IS NOT NULL
        THEN payload#>>'{book,valid_until}' END) STORED;
