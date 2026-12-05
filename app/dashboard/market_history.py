"""Prepared Market history over recent saved observations and covering attempts."""

from itertools import groupby
import re
from time import monotonic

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
    SELECT pull_id,started_order,requested_at,details->>'checkpoint' AS checkpoint,
        details#>>'{checkpoint_identity,id}' AS checkpoint_id FROM public.market_pull
    ORDER BY started_order DESC LIMIT %s
), latest_scopes AS MATERIALIZED (
    SELECT DISTINCT ON (s.event_id,s.family,s.period)
        s.pull_id,s.event_id,s.family,s.period,s.state,p.started_order,p.requested_at,
        COALESCE(s.snapshot#>>'{times,received_at}',s.snapshot#>>'{times,captured_at}')::timestamptz received_at
    FROM recent_pulls p JOIN public.market_pull_scope s USING(pull_id)
    WHERE s.period='full_game' AND s.coverage->>'covers_board'='true'
    ORDER BY s.event_id,s.family,s.period,p.started_order DESC
), recent_slots AS MATERIALIZED (
    SELECT event_id,received_at,members FROM public.sgo_last_seen ORDER BY received_at DESC,event_id LIMIT %s
), recent_keys AS (
    SELECT p.*,GREATEST(COALESCE(p.received_at,p.requested_at),s.received_at) latest_at
    FROM latest_scopes p LEFT JOIN public.sgo_last_seen s ON s.event_id=p.event_id
        AND s.members @> jsonb_build_array(jsonb_build_object('family',p.family))
    UNION ALL
    SELECT NULL,s.event_id,f.family,'full_game','last_seen_only',NULL,NULL,NULL,s.received_at
    FROM recent_slots s CROSS JOIN LATERAL (
        SELECT DISTINCT member->>'family' family FROM jsonb_array_elements(s.members) member
    ) f WHERE NOT EXISTS (
        SELECT 1 FROM latest_scopes p WHERE p.event_id=s.event_id AND p.family=f.family AND p.period='full_game'
    )
), visible AS MATERIALIZED (
    SELECT * FROM recent_keys ORDER BY latest_at DESC,started_order DESC NULLS LAST,event_id,family,period LIMIT %s
), early_pulls AS (
    SELECT DISTINCT ON (checkpoint_id) checkpoint_id,pull_id FROM recent_pulls
    WHERE checkpoint='early' AND checkpoint_id IS NOT NULL
    ORDER BY checkpoint_id,started_order DESC
)
SELECT w.*,g.id AS checkpoint_game_id,
    CASE WHEN g.id IS NOT NULL THEN jsonb_build_object(
        'first_seen',jsonb_build_object('state',e.state,'reason',e.last_reason,
            'target_at',g.first_observed_at,'received_at',er.payload#>>'{summary,received_at}',
            'pull_id',ep.pull_id),
        't_minus_10',jsonb_build_object('state',l.state,'reason',l.last_reason,
            'target_at',l.target_at,'received_at',lr.payload#>>'{summary,received_at}',
            'pull_id',c.pull_id,'commit_verified',c.commit_observed_at<=c.deadline_at)
    ) END AS checkpoints,
    CASE WHEN m.members IS NOT NULL THEN jsonb_build_object('received_at',s.received_at,'title',s.title,
        'sport',s.league,'starts_at',s.starts_at,'receipt_sha256',s.receipt_sha256,'members',m.members) END AS last_seen
FROM visible w
LEFT JOIN public.ev_experiment_game g ON g.provider='sportsgameodds' AND g.source_event_id=w.event_id
LEFT JOIN public.ev_experiment_task e ON e.game_id=g.id AND e.checkpoint='early'
LEFT JOIN public.ev_experiment_task l ON l.game_id=g.id AND l.checkpoint='late' AND l.schedule_id=g.schedule_id
LEFT JOIN public.ev_experiment_record er ON er.id=g.early_id AND er.id=e.result_id AND e.state='captured'
LEFT JOIN public.ev_experiment_record lr ON lr.id=g.late_id AND lr.id=l.result_id AND l.state='captured'
    AND lr.id IS DISTINCT FROM er.id
LEFT JOIN early_pulls ep ON ep.checkpoint_id=er.id
LEFT JOIN public.ev_experiment_checkpoint_commit c ON c.checkpoint_id=lr.id AND c.schedule_id=l.schedule_id
LEFT JOIN public.sgo_last_seen s USING(event_id)
LEFT JOIN LATERAL (
    SELECT jsonb_agg(jsonb_build_object('bookmaker_id',member->'bookmaker_id','side',member->'side',
        'line',member->'line','price_american',member->'price_american','source_at',member->'source_at',
        'source_at_original',member->'source_at_original','price_received_at',member->'price_received_at',
        'price_receipt_sha256',member->'price_receipt_sha256','quote_id',member->'quote_id',
        'revision',member->'revision') ORDER BY ordinal) members
    FROM jsonb_array_elements(s.members) WITH ORDINALITY AS price(member,ordinal)
    WHERE member->>'family'=w.family
) m ON true
ORDER BY w.latest_at DESC,w.started_order DESC NULLS LAST,w.event_id,w.family,w.period'''

_NEW_SCOPES = '''SELECT w.*,p.details,selected.price,s.state,p.requested_at,
    COALESCE(s.snapshot#>>'{times,received_at}',s.snapshot#>>'{times,captured_at}')::timestamptz received_at,
    s.snapshot->'event' event,s.snapshot->'fee_mode' fee_mode,s.snapshot#>'{source_event,teams}' teams,
    ''' + market_board._game_identity_sql('s', 'p.started_order', 'p.details') + ''' game_id
FROM unnest(%s::text[],%s::text[],%s::text[],%s::text[]) w(pull_id,event_id,family,period)
JOIN LATERAL (
    SELECT snapshot,event_id,state FROM public.market_pull_scope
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
    return row['latest_at'], row['started_order']


def _missing_title(row):
    return not row['title'] or row['title'] == row['event_id']


def _capture_row(stored):
    event = stored['event'] or {}
    details = stored['details'] or {}
    requested_event = details.get('event') or {}
    game_id = stored['game_id']
    price = None
    if stored['price']:
        snapshot = dict(event=event, fee_mode=stored['fee_mode'], source_event={'teams': stored['teams'] or {}})
        price = market_board.offer_summary(market_board.offer(snapshot, stored['price'], stored['pull_id']))
    reference = (price or {}).get('reference') or {}
    received_at = stored['received_at']
    requested_at = stored['requested_at']
    calculation = bool(price and price['calculation'].get('net_ev_ratio') is not None)
    return {
        'id': '|'.join((game_id, stored['family'], stored['period'])),
        'game_id': game_id,
        **{key: stored[key] for key in ('pull_id', 'event_id', 'family', 'period', 'state')},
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


def _points(row):
    return (row.get('checkpoints') or {}).values()


def _point_key(row, point):
    return point['pull_id'], row['event_id'], row['family'], row['period']


def _last_seen_row(row):
    game_id = 'source:sportsgameodds:' + row['event_id']
    last = row['last_seen']
    return dict(
        id='|'.join((game_id, row['family'], row['period'])), game_id=game_id,
        **{key: row[key] for key in ('pull_id', 'event_id', 'family', 'period', 'state')},
        title=last['title'], sport=last['sport'], start_at=last['starts_at'], requested_at=None, received_at=None,
        reason=None, saved_price=None, reference_saved=False, calculation_saved=False,
    )


def _capture_fields(row):
    return {key: value for key, value in row.items() if key not in ('checkpoints', 'checkpoint_game_id', 'last_seen')}


def build_market_history(connector, previous=None):
    with connector() as db, db.transaction():
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        db.execute("SET LOCAL statement_timeout='2s'")
        db.execute("SET LOCAL jit='off'")
        window = db.execute(_RECENT_WINDOW, (PULL_LIMIT, ROW_LIMIT, ROW_LIMIT)).fetchall()
        watermark = hashed([(*_identity(row), row['state'], row['latest_at'].isoformat(), row['checkpoints'],
                             (row['last_seen'] or {}).get('receipt_sha256'),
                             (row['last_seen'] or {}).get('received_at')) for row in window])
        previous_rows = (previous or {}).get('rows', [])
        unchanged_window = bool(previous and previous.get('source_watermark') == watermark)
        if unchanged_window and not any(map(_missing_title, previous_rows)):
            return None
        saved = {_identity(row): row for row in previous_rows}
        for row in previous_rows:
            for point in _points(row):
                if point.get('capture'):
                    saved.setdefault(_point_key(row, point), point['capture'])
        changed = {_identity(row) for row in window if row['pull_id'] and
                   (_identity(row) not in saved or saved[_identity(row)]['state'] != row['state'])}
        changed.update(_point_key(row, point) for row in window for point in _points(row)
                       if point['pull_id'] and _point_key(row, point) not in saved)
        if changed:
            keys = zip(*sorted(changed))
            params = (*map(list, keys), list(market_board.VENUES))
            saved.update((_identity(row), _capture_row(row)) for row in db.execute(_NEW_SCOPES, params).fetchall())

        def materialize(row):
            capture = _capture_fields(saved[_identity(row)]) if row['pull_id'] else _last_seen_row(row)
            if row['checkpoints']:
                points = {}
                for label, point in row['checkpoints'].items():
                    point_capture = saved.get(_point_key(row, point)) if point['pull_id'] else None
                    if point_capture:
                        point_capture = _capture_fields(point_capture)
                    points[label] = dict(point, capture=point_capture)
                capture.update(checkpoints=points, checkpoint_game_id=row['checkpoint_game_id'])
            if row['last_seen']:
                capture['last_seen'] = row['last_seen']
            return capture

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
        range_start=window[-1]['latest_at'].isoformat() if window else None,
        range_end=window[0]['latest_at'].isoformat() if window else None,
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
    displayed = []
    for row in rows[offset:offset+limit]:
        if row.get('last_seen'):
            last = row['last_seen']
            books = {member['bookmaker_id'] for member in last['members']}
            row = dict(row, last_seen=dict(received_at=last['received_at'], books=len(books),
                                           prices=len(last['members'])))
        displayed.append(row)
    packet.update(schema='predict-market-history-1', rows=displayed,
                  offset=offset, total=len(rows), next_offset=offset+limit if offset+limit < len(rows) else None,
                  provider_requests=0, scheduled_calculations=0)
    if frame.get('snapshot_version'):
        packet['token'] = TOKEN_PREFIX + frame['snapshot_version']
    response = web.json_response(packet, headers=HEADERS)
    response.headers['Server-Timing'] = f'prepared;dur={(monotonic() - started) * 1000:.3f}'
    return response


def last_seen(prepared, query):
    token, event, family = (query.get(key, '') for key in ('token', 'event', 'family'))
    if (set(query) != {'token', 'event', 'family'} or not token.startswith(TOKEN_PREFIX)
            or not re.fullmatch(r'[0-9a-f]{32}', token[len(TOKEN_PREFIX):])
            or not 0 < len(event) <= 256 or family not in ('moneyline', 'spread', 'total')):
        raise web.HTTPBadRequest(reason='Choose a stored market and its prepared history version.')
    frame = prepared.frame(NAME, version=token[len(TOKEN_PREFIX):])
    if frame['snapshot_state'] == 'expired':
        raise web.HTTPGone(reason='This saved view expired. Use Show latest captures and open Last seen again.')
    row = next((row for row in frame.get('rows', []) if row['event_id'] == event and row['family'] == family), None)
    if not row or not row.get('last_seen'):
        raise web.HTTPNotFound(reason='No Last seen prices were saved for this market in this view.')
    return web.json_response(dict(row['last_seen'], event_id=event, family=family, token=token,
                                  provider_requests=0, scheduled_calculations=0), headers=HEADERS)
