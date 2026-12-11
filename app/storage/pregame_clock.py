"""The earliest confirmed pregame clock for an exact sportsbook occurrence."""

from datetime import timedelta

from .store import stamp


KICKOFF_TOLERANCE = timedelta(minutes=15)
CLOCK_LOCK = 120147


def note(clocks, link, *, venue, native_event_id):
    source, native = stamp(link['sgo_start']), stamp(link['native_start'])
    if not timedelta(0) < source - native <= KICKOFF_TOLERANCE:
        return
    key = link['sgo_event_id'], source
    witness = native, venue, native_event_id
    if key not in clocks or witness < clocks[key]:
        clocks[key] = witness


def record(db, clocks):
    if not clocks:
        return
    with db.transaction():
        # Serialize an earlier witness with this event's final paper check.
        db.execute("""SELECT pg_advisory_xact_lock(%s,hashtext(event_id))
            FROM unnest(%s::text[]) AS events(event_id) ORDER BY event_id""",
            (CLOCK_LOCK, sorted({event_id for event_id, _ in clocks})))
        db.execute("""INSERT INTO public.pregame_clock AS old
            (source_event_id,source_starts_at,starts_at,venue,native_event_id)
            SELECT * FROM unnest(%s::text[],%s::timestamptz[],%s::timestamptz[],%s::text[],%s::text[])
            ON CONFLICT (source_event_id,source_starts_at) DO UPDATE SET
                starts_at=excluded.starts_at,venue=excluded.venue,native_event_id=excluded.native_event_id
            WHERE excluded.starts_at<old.starts_at""",
            tuple(map(list, zip(*(key + clocks[key] for key in sorted(clocks)), strict=True))))
