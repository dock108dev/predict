-- Optional first-failure detail. Existing gaps and older writers retain NULL.
-- The table already belongs to the shared decision charge and is insert-only
-- for both publishers and the consumer.
ALTER TABLE public.market_delivery_gap ADD COLUMN context jsonb
    CHECK (jsonb_typeof(context) = 'object' AND octet_length(context::text) <= 512);
