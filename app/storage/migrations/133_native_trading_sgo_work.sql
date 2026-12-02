-- A native offer can depend on either side of this exact sportsbook partition.
-- Stored native signed lines are canonical rational strings. Spread partitions
-- use the home handicap on both sides.
CREATE INDEX native_trading_sgo_occurrence ON public.native_trading_offer
    ((game_link->>'sgo_event_id'),family)
    WHERE active AND game_link->>'status'='matched';

-- Keep the most recent delivery witness per offer. A completed witness can
-- be replaced by the next receipt and expired offers are removed by pruning.
CREATE TABLE public.native_trading_sgo_work (
    offer_id text PRIMARY KEY,
    first_enqueued_at timestamptz NOT NULL,
    admitted_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL,
    receipt_sha256 text NOT NULL,
    input_revisions jsonb NOT NULL,
    material_revisions jsonb NOT NULL,
    material boolean NOT NULL,
    superseded integer NOT NULL DEFAULT 0,
    superseded_material integer NOT NULL DEFAULT 0,
    selected_at timestamptz,
    completed_at timestamptz,
    snapshot_id text,
    CHECK ((completed_at IS NULL) = (snapshot_id IS NULL))
);
CREATE INDEX native_trading_sgo_pending ON public.native_trading_sgo_work
    (material DESC,first_enqueued_at,offer_id) WHERE completed_at IS NULL;
