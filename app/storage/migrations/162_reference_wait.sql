-- The generation clock names the latest receipt. An outstanding head can
-- predate that generation. Keep its first due time until it is serviced.
ALTER TABLE public.native_trading_reference_pending
    ADD COLUMN due_since jsonb NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN paused_venues text[] NOT NULL DEFAULT '{}'::text[];

-- Older workers marked a generation completed when all remaining venues
-- were paused. Recover only the still-active, mismatched heads on upgrade.
-- The next maintenance turn rechecks persisted authority before publishing.
UPDATE public.native_trading_reference_pending p
SET completed=false
WHERE p.completed AND EXISTS (
    SELECT FROM public.native_trading_offer o
    WHERE o.active AND o.game_link->>'status'='matched'
      AND o.game_link->>'sgo_event_id'=p.event_id AND o.starts_at>now()
      AND o.game_link->>'reference_delivery_revision' IS DISTINCT FROM p.revision
);
