-- The book count shares the exact offer transaction. Keep its inputs small
-- enough to read without hydrating every stored depth document in the scope.
LOCK TABLE public.native_trading_offer IN SHARE ROW EXCLUSIVE MODE;

CREATE TABLE public.native_trading_book_summary (
    offer_id text PRIMARY KEY REFERENCES public.native_trading_offer(id) ON DELETE CASCADE,
    venue text NOT NULL,
    native_event_id text NOT NULL,
    native_market_id text NOT NULL,
    league text NOT NULL,
    family text NOT NULL,
    starts_at timestamptz NOT NULL,
    published_at timestamptz NOT NULL,
    active boolean NOT NULL,
    sgo_event_id text,
    sgo_start timestamptz,
    reason text,
    lifecycle_until timestamptz,
    receipt_source text,
    received_at text,
    priced boolean
);
CREATE INDEX native_trading_book_summary_scope ON public.native_trading_book_summary
    (league,family,starts_at);

-- Accepted book adapters store numeric strings, including exact ratios.
-- An unfamiliar legacy encoding falls back to the original Python predicate.
CREATE FUNCTION public.native_book_level_priced(level jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE RETURN (
    SELECT CASE
        WHEN jsonb_typeof(level->'price') IS DISTINCT FROM 'string'
          OR jsonb_typeof(level->'quantity') IS DISTINCT FROM 'string' THEN NULL
        ELSE
            CASE WHEN price ~ '^[0-9]{1,90}/[0-9]{1,90}$' THEN
                split_part(price,'/',1)::numeric > 0
                AND split_part(price,'/',1)::numeric < split_part(price,'/',2)::numeric
            WHEN price ~ '^[0-9]{0,90}[.]?[0-9]{1,90}$' THEN
                price::numeric > 0 AND price::numeric < 1
            END
            AND
            CASE WHEN quantity ~ '^[0-9]{1,90}/[0-9]{1,90}$' THEN
                split_part(quantity,'/',1)::numeric > 0
                AND split_part(quantity,'/',2)::numeric > 0
            WHEN quantity ~ '^[0-9]{0,90}[.]?[0-9]{1,90}$' THEN quantity::numeric > 0
            END
        END
    FROM (SELECT level->>'price' price, level->>'quantity' quantity) numbers
);

CREATE FUNCTION public.native_book_priced(levels jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE RETURN (
    CASE WHEN levels IS NULL THEN false
         WHEN jsonb_typeof(levels) IS DISTINCT FROM 'array' THEN NULL
         WHEN public.native_book_level_priced(levels->0) THEN true
         ELSE (SELECT CASE WHEN bool_or(priced) THEN true
                           WHEN count(*)=count(priced) THEN false END
               FROM jsonb_array_elements(levels) level
               CROSS JOIN LATERAL (SELECT public.native_book_level_priced(level) priced) known)
    END
);

CREATE FUNCTION public.native_book_summary(o public.native_trading_offer)
RETURNS public.native_trading_book_summary LANGUAGE sql STABLE RETURN (
    SELECT ROW(o.id,o.venue,o.native_event_id,o.native_market_id,o.league,o.family,
        o.starts_at,o.published_at,o.active,game.sgo_event_id,game.sgo_start,book.reason,
        book.lifecycle_valid_until,book.receipts->0->>'source',book.received_at,
        public.native_book_priced(book.levels))::public.native_trading_book_summary
    FROM jsonb_to_record(o.game_link) game(sgo_event_id text,sgo_start timestamptz)
    CROSS JOIN jsonb_to_record(o.book) book(reason text,lifecycle_valid_until timestamptz,
        receipts jsonb,received_at text,levels jsonb)
);

INSERT INTO public.native_trading_book_summary
SELECT summary.* FROM public.native_trading_offer o
CROSS JOIN LATERAL public.native_book_summary(o) summary;

CREATE FUNCTION public.native_book_summary_changed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO public.native_trading_book_summary
    SELECT summary.* FROM public.native_book_summary(NEW) summary
    ON CONFLICT (offer_id) DO UPDATE SET
        venue=excluded.venue,native_event_id=excluded.native_event_id,
        native_market_id=excluded.native_market_id,league=excluded.league,family=excluded.family,
        starts_at=excluded.starts_at,published_at=excluded.published_at,active=excluded.active,
        sgo_event_id=excluded.sgo_event_id,sgo_start=excluded.sgo_start,reason=excluded.reason,
        lifecycle_until=excluded.lifecycle_until,receipt_source=excluded.receipt_source,
        received_at=excluded.received_at,priced=excluded.priced;
    RETURN NEW;
END
$$;

CREATE TRIGGER native_book_summary_changed AFTER INSERT OR UPDATE ON public.native_trading_offer
    FOR EACH ROW EXECUTE FUNCTION public.native_book_summary_changed();

ANALYZE public.native_trading_book_summary;
