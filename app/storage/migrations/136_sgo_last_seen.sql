-- One replaceable, source-owned odds snapshot per exact SGO event.
CREATE TABLE public.sgo_last_seen (
    event_id text PRIMARY KEY CHECK (length(event_id) BETWEEN 1 AND 256),
    league text NOT NULL CHECK (league IN ('NFL','NCAAF','NBA','NCAAB','MLB','NHL')),
    title text NOT NULL CHECK (length(title) BETWEEN 1 AND 512),
    starts_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL CHECK (received_at < starts_at),
    receipt_sha256 text NOT NULL CHECK (receipt_sha256 ~ '^[0-9a-f]{64}$'),
    members jsonb NOT NULL CHECK (jsonb_typeof(members) = 'array'
        AND jsonb_array_length(members) BETWEEN 1 AND 84),
    payload_bytes integer GENERATED ALWAYS AS (octet_length(members::text)) STORED
        CHECK (payload_bytes BETWEEN 1 AND 49152)
);
CREATE INDEX sgo_last_seen_recent ON public.sgo_last_seen (received_at DESC, event_id);
