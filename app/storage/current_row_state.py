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
                  current_row_state.state->'book_continuity_lost_at')) || excluded.state,
            received_at=excluded.received_at
        WHERE current_row_state.state-'book_continuity_lost_at'
              IS DISTINCT FROM excluded.state-'book_continuity_lost_at'
           OR (excluded.state ? 'book_continuity_lost_at'
              AND NOT (current_row_state.state ? 'book_continuity_lost_at'))''', (venue, Jsonb(state), at)).rowcount


def refresh_scopes(execute, values):
    execute('''INSERT INTO current_row_state (kind,identity,source_order,received_order)
        SELECT 'scope',* FROM unnest(%s::text[],%s::numeric[],%s::numeric[])
        ON CONFLICT (kind,identity) DO UPDATE
        SET source_order=excluded.source_order,received_order=excluded.received_order
        WHERE (current_row_state.source_order,current_row_state.received_order)
           IS DISTINCT FROM (excluded.source_order,excluded.received_order)''', tuple(map(list, zip(*values))))
