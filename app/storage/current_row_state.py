"""Committed source health and authoritative replacement cursors."""

from psycopg.types.json import Jsonb


def source_status(execute, venue, state, at):
    # Direct Kalshi books survive as immutable reads across reconnects. Keep
    # the last continuity loss alongside subsequent healthy source status so
    # a healthy image for one market cannot rehabilitate another market.
    if venue == 'kalshi' and state.get('state') not in ('available', 'budget_delayed'):
        state = dict(state, book_continuity_lost_at=at if isinstance(at, str) else at.isoformat())
    return execute('''INSERT INTO current_row_state (kind, identity, state, received_at)
        VALUES ('source',%s,%s,%s) ON CONFLICT (kind,identity) DO UPDATE
        SET state=jsonb_strip_nulls(jsonb_build_object('book_continuity_lost_at',
                  current_row_state.state->'book_continuity_lost_at',
                  'rejected_events',current_row_state.state->'rejected_events')) || excluded.state,
            received_at=excluded.received_at
        WHERE current_row_state.state-'book_continuity_lost_at'-'rejected_events'
              IS DISTINCT FROM excluded.state-'book_continuity_lost_at'
           OR (excluded.state ? 'book_continuity_lost_at'
              AND NOT (current_row_state.state ? 'book_continuity_lost_at'))''', (venue, Jsonb(state), at)).rowcount


def reject_reference(db, event, reason):
    """Keep the receipt barrier across later successes for unrelated games and restarts."""
    from .sportsgameodds_reference import notify_dashboard_reference_change
    from .store import hashed, stamp
    from . import market_delivery, native_trading

    db.execute('SELECT pg_advisory_xact_lock(%s)', (native_trading.PUBLICATION_LOCK,))
    row = db.execute("""SELECT state FROM public.current_row_state
        WHERE kind='source' AND identity='sportsgameodds' FOR UPDATE""").fetchone()
    if not row or row['state'].get('state') != 'available':
        return False
    at = stamp(event['received_at'])
    barriers = {key: item for key, item in row['state'].get('rejected_events', {}).items()
                if stamp(item['starts_at']) > at}
    key = event['event_id']
    if key in barriers and stamp(barriers[key]['received_at']) >= at:
        return False
    barriers[key] = dict(received_at=event['received_at'], starts_at=event['starts_at'], reason=reason)
    db.execute("""UPDATE public.current_row_state SET state=jsonb_set(state,'{rejected_events}',%s)
        WHERE kind='source' AND identity='sportsgameodds'""", (Jsonb(barriers),))
    market_delivery.revalue(db, db.execute("SELECT clock_timestamp() AS at").fetchone()['at'],
                            'reference_rejected', [key])
    notify_dashboard_reference_change(db, [event['league']], hashed([key, event['received_at'], reason]))
    return True


def refresh_scopes(execute, values):
    execute('''INSERT INTO current_row_state (kind,identity,source_order,received_order)
        SELECT 'scope',* FROM unnest(%s::text[],%s::numeric[],%s::numeric[])
        ON CONFLICT (kind,identity) DO UPDATE
        SET source_order=excluded.source_order,received_order=excluded.received_order
        WHERE (current_row_state.source_order,current_row_state.received_order)
           IS DISTINCT FROM (excluded.source_order,excluded.received_order)''', tuple(map(list, zip(*values))))
