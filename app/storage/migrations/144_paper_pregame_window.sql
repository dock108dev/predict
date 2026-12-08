DO $$
DECLARE original name;
BEGIN
    SELECT conname INTO STRICT original FROM pg_constraint
    WHERE conrelid = 'public.paper_first_decision'::regclass AND contype = 'c'
      AND pg_get_constraintdef(oid) LIKE '%decided_at <=%deadline_at%';
    EXECUTE format('ALTER TABLE public.paper_first_decision DROP CONSTRAINT %I', original);
END;
$$;

ALTER TABLE public.paper_first_decision
    DROP CONSTRAINT paper_decision_input_witness,
    ADD CONSTRAINT paper_decision_input_witness CHECK (
        CASE WHEN payload->>'decision_policy' = 'dashboard-pregame-net-win25-1' THEN
            source_commit_at IS NULL AND shadow_id IS NULL AND checkpoint_id IS NULL AND
            deadline_at = target_at + interval '10 minutes' AND
            CASE WHEN board_read_at IS NULL THEN
                state = 'pass' AND decided_at >= deadline_at
            ELSE
                board_read_at >= target_at AND board_read_at <= decided_at
                AND decided_at < deadline_at
            END
        ELSE
            (state NOT IN ('trade','pass') OR decided_at <= deadline_at + interval '30 seconds') AND (
            (board_read_at IS NULL AND (state NOT IN ('trade','pass') OR
                (source_commit_at IS NOT NULL AND shadow_id IS NOT NULL)))
            OR (board_read_at IS NOT NULL
                AND board_read_at BETWEEN target_at AND LEAST(decided_at, target_at + interval '10 seconds')
                AND source_commit_at IS NULL AND shadow_id IS NULL AND checkpoint_id IS NULL))
        END
    );
