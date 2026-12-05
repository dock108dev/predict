"""Prepared Market history over the newest committed covering capture scopes."""

from time import monotonic

from itertools import groupby

from aiohttp import web

from app.storage import market_board
from app.storage.store import hashed
from .local_security import HEADERS


NAME = 'market-history'
TOKEN_PREFIX = NAME + ':'
PULL_LIMIT = 1024
ROW_LIMIT = 200

# Start from the existing started_order index. The data surface is a bounded
# recent slice; historical filters still use the unrestricted catalog path.
_RECENT_WINDOW = '''WITH recent_pulls AS MATERIALIZED (
    SELECT pull_id,started_order,requested_at FROM public.market_pull
    ORDER BY started_order DESC LIMIT %s
), latest_scopes AS MATERIALIZED (
    SELECT DISTINCT ON (s.event_id,s.family,s.period)
        s.pull_id,s.event_id,s.family,s.period,s.state,p.started_order,p.requested_at,
        COALESCE(s.snapshot#>>'{times,received_at}',s.snapshot#>>'{times,captured_at}')::timestamptz received_at
    FROM recent_pulls p JOIN public.market_pull_scope s USING(pull_id)
    WHERE s.period='full_game' AND s.coverage->>'covers_board'='true'
    ORDER BY s.event_id,s.family,s.period,p.started_order DESC
)
SELECT * FROM latest_scopes
ORDER BY COALESCE(received_at,requested_at) DESC,started_order DESC,event_id,family,period
LIMIT %s'''

_NEW_SCOPES = '''SELECT w.*,p.details,selected.price,
    s.snapshot->'event' event,s.snapshot->'fee_mode' fee_mode,s.snapshot#>'{source_event,teams}' teams,
    ''' + market_board._game_identity_sql('s', 'p.started_order', 'p.details') + ''' game_id
FROM unnest(%s::text[],%s::text[],%s::text[],%s::text[]) w(pull_id,event_id,family,period)
JOIN LATERAL (
    SELECT snapshot,event_id FROM public.market_pull_scope
    WHERE pull_id=w.pull_id AND event_id=w.event_id AND family=w.family AND period=w.period OFFSET 0
) s ON true
JOIN public.market_pull p ON p.pull_id=w.pull_id
LEFT JOIN LATERAL (
    SELECT item price FROM jsonb_array_elements(COALESCE(s.snapshot->'offers','[]'::jsonb)) WITH ORDINALITY candidate(item,ordinal)
    WHERE item#>>'{record,market_identity,family}'=w.family AND item#>>'{record,market_identity,period}'=w.period
      AND item#>>'{record,quote,venue}'=ANY(%s)
      AND item#>>'{record,quote,state}'='available'
      AND COALESCE(item#>>'{display_offer,price}',item#>>'{record,quote,original,value}') IS NOT NULL
    ORDER BY (item#>>'{main,status}'='main') DESC NULLS LAST,
      (item#>>'{display_offer,calculation,net_ev_ratio}' IS NOT NULL) DESC,
      item#>>'{record,quote,venue}',item#>>'{display_offer,id}',item#>>'{display_offer,revision}',ordinal
    LIMIT 1
) selected ON true'''

_EVENT_TITLES = '''SELECT wanted.event_id,COALESCE(
    (SELECT NULLIF(NULLIF(g.event->>'title',''),wanted.event_id) FROM public.ev_experiment_game g
       WHERE g.provider='sportsgameodds' AND g.source_event_id=wanted.event_id),
    (SELECT NULLIF(NULLIF(e.facts->>'title',''),wanted.event_id) FROM public.current_event e
       WHERE e.provider='sportsgameodds' AND e.native_event_id=wanted.event_id)) title
FROM unnest(%s::text[]) wanted(event_id)'''


def _identity(row):
    return row['pull_id'], row['event_id'], row['family'], row['period']


def _capture_order(row):
    return row['received_at'] or row['requested_at'], row['started_order']


def _missing_title(row):
    return not row['title'] or row['title'] == row['event_id']


def _capture_row(header, stored):
    event = stored['event'] or {}
    details = stored['details'] or {}
    requested_event = details.get('event') or {}
    game_id = stored['game_id']
    price = None
    if stored['price']:
        snapshot = dict(event=event, fee_mode=stored['fee_mode'], source_event={'teams': stored['teams'] or {}})
        price = market_board.offer_summary(market_board.offer(snapshot, stored['price'], header['pull_id']))
    reference = (price or {}).get('reference') or {}
    received_at = header['received_at']
    requested_at = header['requested_at']
    calculation = bool(price and price['calculation'].get('net_ev_ratio') is not None)
    return {
        'id': '|'.join((game_id, header['family'], header['period'])),
        'game_id': game_id,
        **{key: header[key] for key in ('pull_id', 'event_id', 'family', 'period', 'state')},
        'title': event.get('title') or requested_event.get('title'),
        'sport': event.get('competition') or requested_event.get('league'),
        'start_at': event.get('scheduled_start') or requested_event.get('starts_at'),
        'received_at': received_at.isoformat() if received_at else None,
        'requested_at': requested_at.isoformat(),
        'reason': details.get('reason'),
        'saved_price': price,
        'reference_saved': bool(reference.get('book') and reference.get('probability') is not None),
        'calculation_saved': calculation,
    }


def build_market_history(connector, previous=None):
    with connector() as db, db.transaction():
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        db.execute("SET LOCAL statement_timeout='2s'")
        db.execute("SET LOCAL jit='off'")
        window = db.execute(_RECENT_WINDOW, (PULL_LIMIT, ROW_LIMIT)).fetchall()
        watermark = hashed([(*_identity(row), row['state'], row['received_at'].isoformat() if row['received_at'] else None)
                            for row in window])
        previous_rows = (previous or {}).get('rows', [])
        unchanged_window = bool(previous and previous.get('source_watermark') == watermark)
        if unchanged_window and not any(map(_missing_title, previous_rows)):
            return None
        saved = {_identity(row): row for row in previous_rows}
        changed = [row for row in window if _identity(row) not in saved or saved[_identity(row)]['state'] != row['state']]
        stored = {}
        if changed:
            keys = zip(*map(_identity, changed))
            params = (*map(list, keys), list(market_board.VENUES))
            stored = {_identity(row): row for row in db.execute(_NEW_SCOPES, params).fetchall()}
        def materialize(row):
            key = _identity(row)
            return _capture_row(row, stored[key]) if key in stored else saved[key]

        rows = []
        for _, same_capture in groupby(window, _capture_order):
            # Keep each capture in time order and lead with its saved quotes
            # before its incomplete markets when timestamps are identical.
            rows.extend(sorted(map(materialize, same_capture), key=lambda row: row['saved_price'] is None))
        # A cancelled attempt may have neither a request title nor a snapshot.
        # Recover a display label by exact source ID without reopening its capture.
        unnamed = {row['event_id'] for row in rows if _missing_title(row)}
        if unnamed:
            titles = {row['event_id']: row['title'] for row in db.execute(_EVENT_TITLES, (sorted(unnamed),)).fetchall()}
            rows = [dict(row, title=titles[row['event_id']]) if _missing_title(row) else row for row in rows]
        if unchanged_window and rows == previous_rows:
            return None
        at = db.execute('SELECT transaction_timestamp() at').fetchone()['at'].isoformat()
    return dict(
        schema='predict-market-history-1', captured_at=at, rows=rows, total=len(rows),
        source_watermark=watermark,
        range_start=(rows[-1]['received_at'] or rows[-1]['requested_at']) if rows else None,
        range_end=(rows[0]['received_at'] or rows[0]['requested_at']) if rows else None,
        provider_requests=0, scheduled_calculations=0,
    )


def uses_prepared(query):
    return all(not value or key in ('offset', 'limit', 'release', 'token')
               or (key == 'sort' and value == 'capture_desc')
               or (key == 'reference_scope' and value == 'selected')
               for key, value in query.items())


def page(prepared, query):
    started = monotonic()
    token = query.get('token', '')
    version = token[len(TOKEN_PREFIX):] if token.startswith(TOKEN_PREFIX) else None
    frame = prepared.frame(NAME, version=version)
    rows = frame.get('rows', [])
    offset, limit = int(query.get('offset', 0)), int(query.get('limit', 50))
    packet = {key: value for key, value in frame.items() if key not in ('rows', 'source_watermark')}
    packet.update(schema='predict-market-history-1', rows=rows[offset:offset+limit],
                  offset=offset, total=len(rows), next_offset=offset+limit if offset+limit < len(rows) else None,
                  provider_requests=0, scheduled_calculations=0)
    if frame.get('snapshot_version'):
        packet['token'] = TOKEN_PREFIX + frame['snapshot_version']
    response = web.json_response(packet, headers=HEADERS)
    response.headers['Server-Timing'] = f'prepared;dur={(monotonic() - started) * 1000:.3f}'
    return response
