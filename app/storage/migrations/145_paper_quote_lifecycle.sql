ALTER TABLE public.paper_first_decision
    ADD CONSTRAINT paper_decision_trade_lifecycle CHECK (
        payload->>'quote_deadline_basis' IS DISTINCT FROM 'pregame_lifecycle' OR
        (state = 'trade' AND board_read_at IS NOT NULL AND quote_expires_at IS NOT NULL
         AND decided_at < quote_expires_at AND quote_expires_at <= deadline_at)
    );

ALTER TABLE public.paper_t10_trail
    ADD COLUMN window_evidence jsonb CHECK (octet_length(window_evidence::text) <= 4096);
