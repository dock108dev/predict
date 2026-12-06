ALTER TABLE public.paper_first_decision_epoch
    ADD COLUMN board_active_at timestamptz NOT NULL DEFAULT clock_timestamp();

ALTER TABLE public.paper_first_decision ADD COLUMN board_read_at timestamptz;

-- Earlier decisions retain their original checkpoint and native-depth proof.
DO $$
DECLARE original name;
        trade_expiry name;
BEGIN
    SELECT conname INTO STRICT original FROM pg_constraint
    WHERE conrelid = 'public.paper_first_decision'::regclass AND contype = 'c'
      AND pg_get_constraintdef(oid) LIKE '%source_commit_at IS NOT NULL%shadow_id IS NOT NULL%';
    EXECUTE format('ALTER TABLE public.paper_first_decision DROP CONSTRAINT %I', original);
    SELECT conname INTO STRICT trade_expiry FROM pg_constraint
    WHERE conrelid = 'public.paper_first_decision'::regclass AND contype = 'c'
      AND pg_get_constraintdef(oid) LIKE '%quote_expires_at IS NOT NULL%decided_at < quote_expires_at%';
    EXECUTE format('ALTER TABLE public.paper_first_decision DROP CONSTRAINT %I', trade_expiry);
END;
$$;

ALTER TABLE public.paper_first_decision ADD CONSTRAINT paper_decision_input_witness CHECK (
    (board_read_at IS NULL AND (state NOT IN ('trade','pass') OR
        (source_commit_at IS NOT NULL AND shadow_id IS NOT NULL)))
    OR (board_read_at IS NOT NULL
        AND board_read_at BETWEEN target_at AND LEAST(decided_at, target_at + interval '10 seconds')
        AND source_commit_at IS NULL AND shadow_id IS NULL AND checkpoint_id IS NULL)
);

ALTER TABLE public.paper_first_decision ADD CONSTRAINT paper_decision_trade_expiry CHECK (
    state <> 'trade' OR (quote_expires_at IS NOT NULL AND COALESCE(board_read_at, decided_at) < quote_expires_at)
);

CREATE INDEX paper_first_trade_game ON public.paper_first_decision (game_id) WHERE state='trade';
