"""Read the upcoming game index from committed sportsbook and capture data."""

from collections import Counter, defaultdict
from datetime import date, timedelta
from fractions import Fraction

from app.collection.current_policy import SPORTS
from app.comparison.pregame_valuation import american
from app.storage import market_board
from app.storage.pregame_known_withdrawals import phase_closed
from app.storage.research_catalog import game_search
from app.storage.store import stamp

from .local_security import PublicRequestError
from .market_history import PULL_LIMIT


FAMILIES = ('moneyline', 'spread', 'total')
HOURS = ('1', '3', '6', '12', '24')
SLOTS = '''
    WITH recent AS MATERIALIZED (
        SELECT pull_id, started_order, details FROM public.market_pull
        ORDER BY started_order DESC LIMIT %(pull_limit)s
    ), scopes AS MATERIALIZED (
        SELECT DISTINCT ON (s.event_id,s.family) s.event_id,s.family,s.pull_id,s.state,p.started_order
        FROM recent p JOIN public.market_pull_scope s USING(pull_id)
        WHERE s.period='full_game' AND s.coverage->>'covers_board'='true'
            AND (%(event)s::text IS NULL OR s.event_id=%(event)s)
        ORDER BY s.event_id,s.family,p.started_order DESC
    ), capture_schedule AS (
        SELECT DISTINCT ON (s.event_id) s.event_id,
            COALESCE(s.snapshot#>>'{event,scheduled_start}',p.details#>>'{event,starts_at}')::timestamptz starts_at,
            COALESCE(s.snapshot#>>'{event,competition}',p.details#>>'{event,league}') sport,
            COALESCE(s.snapshot#>>'{event,title}',p.details#>>'{event,title}') title
        FROM scopes newest JOIN public.market_pull_scope s USING(pull_id,event_id,family)
        JOIN recent p USING(pull_id) WHERE s.period='full_game'
        ORDER BY s.event_id,newest.started_order DESC,s.family
    ), games AS (
        SELECT event_id,COALESCE(NULLIF(e.facts->>'title',event_id),l.title,c.title,event_id) title,
            COALESCE(e.competition,l.league,c.sport) sport,
            COALESCE(e.scheduled_start::timestamptz,l.starts_at,c.starts_at) starts_at,
            l.starts_at last_seen_start,l.received_at last_seen_at,l.members
        FROM public.sgo_last_seen l FULL JOIN capture_schedule c USING(event_id)
        LEFT JOIN public.current_event e ON e.provider='sportsgameodds' AND e.native_event_id=event_id
        WHERE NOT COALESCE(''' + phase_closed('e') + ''',false)
    ), selected AS MATERIALIZED (
        SELECT * FROM games WHERE starts_at>%(at)s AND starts_at<=%(until)s
            AND (%(event)s::text IS NULL OR event_id=%(event)s)
            AND sport=ANY(%(sports)s)
            AND (%(date)s::date IS NULL OR (starts_at AT TIME ZONE 'America/New_York')::date=%(date)s)
    )
    SELECT g.*,s.family,s.pull_id,s.state,
        COALESCE(snap.snapshot#>>'{event,scheduled_start}',p.details#>>'{event,starts_at}')::timestamptz capture_start,
        snap.snapshot#>>'{times,received_at}' capture_at,
        CASE WHEN s.pull_id IS NOT NULL THEN ''' + market_board._game_identity_sql(
            'snap', 's.started_order', 'p.details') + ''' END game_id,
        snap.snapshot->'event' capture_event,snap.snapshot->'fee_mode' fee_mode,
        snap.snapshot#>'{source_event,teams}' teams, offers.items
    FROM (SELECT * FROM selected WHERE {search}) g
    LEFT JOIN scopes s ON s.event_id=g.event_id AND s.family=ANY(%(families)s)
    LEFT JOIN public.market_pull_scope snap ON (snap.pull_id,snap.event_id,snap.family,snap.period)
        =(s.pull_id,s.event_id,s.family,'full_game')
    LEFT JOIN recent p ON p.pull_id=s.pull_id
    LEFT JOIN LATERAL (
        SELECT jsonb_agg(jsonb_build_object('value',o.value,'ev_checked',
            CASE WHEN s.state='complete' THEN ({guards}) ELSE false END)) items
        FROM jsonb_array_elements(COALESCE(snap.snapshot->'offers','[]'::jsonb)) o(value)
        WHERE o.value#>>'{record,market_identity,family}'=s.family
            AND o.value#>>'{record,market_identity,period}'='full_game'
            AND o.value#>>'{record,quote,venue}'=ANY(%(venues)s)
            AND o.value#>>'{main,status}'=ANY(%(roles)s)
            AND o.value#>>'{record,quote,state}'='available'
    ) offers ON true
    ORDER BY g.starts_at,g.title,g.event_id,s.family
'''


def _bound(query, name):
    text = query.get(name, '')
    if not text:
        return None
    try:
        value = int(text)
    except ValueError:
        value = 0
    if not 100 <= abs(value) <= 100000:
        raise PublicRequestError('Enter American odds between −100000 and +100000, with magnitude at least 100.')
    return value


def validate(query):
    if set(query) - {'event', 'search', 'sport', 'date', 'family', 'hours', 'odds_min', 'odds_max', 'offset'}:
        raise PublicRequestError('Invalid upcoming Data filters.')
    if len(query.get('search', '')) > 150 or len(query.get('event', '')) > 256:
        raise PublicRequestError('The search or game identity is too long.')
    if any(query.get(key, '') not in ('', *choices)
           for key, choices in (('sport', SPORTS), ('family', FAMILIES), ('hours', HOURS))):
        raise PublicRequestError('Unknown sport, market or game time.')
    try:
        offset = int(query.get('offset', '0'))
        if not 0 <= offset <= 100000:
            raise ValueError()
        if query.get('date') and date.fromisoformat(query['date']).isoformat() != query['date']:
            raise ValueError()
    except ValueError:
        raise PublicRequestError('Choose a valid page or Eastern game date.') from None
    minimum, maximum = _bound(query, 'odds_min'), _bound(query, 'odds_max')
    if minimum is not None and maximum is not None and minimum > maximum:
        raise PublicRequestError('Minimum odds must be at or below maximum odds.')
    return offset, minimum, maximum


def _american_price(value, units):
    try:
        price = Fraction(str(value))
        if units == 'american_odds':
            return int(price) if price.denominator == 1 and abs(price) >= 100 else None
        if units == 'decimal_odds':
            result = american(price)
        else:
            scales = dict(usd_per_contract=1, probability=1, cents_per_contract=100, percent=100)
            scale = scales.get(units)
            if scale is None or not 0 < price < scale:
                return None
            result = american(scale / price)
        return int(result) if result is not None else None
    except (ValueError, ZeroDivisionError):
        return None


def _rank(row):
    return (-Fraction(row['ev']), row['book'], row['offer_id'])


def _best_prices(offers):
    by_side = defaultdict(list)
    for offer in offers:
        by_side[offer['side'] or offer.get('label')].append(offer)
    result = []
    for side_offers in by_side.values():
        # Compare prices only on the same exact line. Use the most represented
        # main line for this side, with a deterministic tie-break.
        counts = Counter(item['line'] for item in side_offers)
        line = min(counts, key=lambda key: (-counts[key], str(key)))
        result.append(min((item for item in side_offers if item['line'] == line),
                          key=lambda item: (-item['american'], item['book'])))
    return result


def _reference_lines(row, family, in_range, *, full):
    if row['last_seen_start'] != row['starts_at']:
        return []
    result = []
    away, separator, home = row['title'].partition(' at ')
    teams = {'away': away, 'home': home} if separator else {}
    for member in row['members'] or []:
        if member['family'] != family:
            continue
        price = _american_price(member['price_american'], 'american_odds')
        if price is None or not in_range(price):
            continue
        result.append(dict(
            side=member['side'], label=teams.get(member['side']), line=member['line'], american=price, book=member['bookmaker_id'],
            price_at=member.get('source_at'), reference=True, checked_at=row['last_seen_at'].isoformat()))
    return result if full else _best_prices(result)


def _venue_lines(row, in_range):
    if row['capture_start'] != row['starts_at']:
        return []
    snapshot = dict(event=row['capture_event'], fee_mode=row['fee_mode'], source_event={'teams': row['teams'] or {}})
    result = []
    for stored in row['items'] or []:
        offer = market_board.offer(snapshot, stored['value'], row['pull_id'])
        price = _american_price(offer['price'], offer['price_units'])
        if price is None or not in_range(price):
            continue
        ev = offer['calculation'].get('net_ev_ratio') if stored['ev_checked'] else None
        result.append(dict(
            label=offer['outcome'], side=offer['side'], line=offer['line'], american=price, book=offer['venue'],
            role=offer['main_role'], ev=ev, captured_at=row['capture_at'],
            fee_mode=offer['fee_mode'], offer_id=offer['id'], revision=offer['revision'],
            market_id='|'.join((row['game_id'], row['family'], 'full_game')), pull_id=row['pull_id']))
    return result


def read(connector, query, *, at=None):
    offset, minimum, maximum = validate(query)
    event = query.get('event')
    families = [query['family']] if query.get('family') and not event else list(FAMILIES)
    guard, _ = market_board._offer_guards({'include_alternates': '1'})
    search, args = game_search(query['search'], 'event_id') if query.get('search') and not event else ('true', [])
    named_search = search.split('%s')
    search = ''.join(part + (f'%(search_{index})s' if index < len(args) else '')
                     for index, part in enumerate(named_search))
    # The single guard parameter is the configured venue list already used by this read.
    sql = SLOTS.replace('{search}', search).replace('{guards}', guard.replace('%s', '%(venues)s'))
    with connector() as db, db.transaction():
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        db.execute("SET LOCAL statement_timeout='4s'")
        db.execute("SET LOCAL jit='off'")
        at = stamp(at) if at else db.execute('SELECT transaction_timestamp() at').fetchone()['at']
        rows = db.execute(sql, dict(
            pull_limit=PULL_LIMIT, event=event, at=at,
            until=at + timedelta(hours=int(query.get('hours') or 24) if not event else 24),
            sports=[query['sport']] if query.get('sport') and not event else SPORTS,
            date=(query.get('date') or None) if not event else None, families=families,
            venues=list(market_board.VENUES), roles=['main', 'alternate'] if event else ['main'],
            **{f'search_{index}': value for index, value in enumerate(args)})).fetchall()

    def in_range(price):
        return (event or minimum is None or price >= minimum) and (event or maximum is None or price <= maximum)

    games = {}
    by_family = {(row['event_id'], row['family']): row for row in rows}
    for row in rows:
        key = row['event_id']
        if key in games:
            continue
        game = dict(id=key, title=row['title'], sport=row['sport'], starts_at=row['starts_at'].isoformat(), markets={})
        for family in families:
            captured = by_family.get((key, family))
            venue = _venue_lines(captured, in_range) if captured else []
            references = _reference_lines(row, family, in_range, full=bool(event))
            ranked = sorted((offer for offer in venue if offer['role'] == 'main' and offer['ev'] is not None), key=_rank)
            main = [offer for offer in venue if offer['role'] == 'main']
            market = dict(main=ranked[:1] or references or _best_prices(main))
            if event:
                market.update(main=ranked + [offer for offer in main if offer['ev'] is None], references=references,
                              alternates=sorted((offer for offer in venue if offer['role'] == 'alternate'),
                                                key=lambda offer: (offer['ev'] is None, _rank(offer) if offer['ev'] else ())))
                if captured and captured['capture_start'] == row['starts_at']:
                    market.update(pull_id=captured['pull_id'],
                                  market_id='|'.join((captured['game_id'], family, 'full_game')))
            game['markets'][family] = market
        if event or any(market['main'] for market in game['markets'].values()):
            games[key] = game
    page_size = 25
    total = len(games)
    values = list(games.values())
    return dict(rows=values[offset:offset+page_size], total=total, offset=offset, page_size=page_size,
                next_offset=offset+page_size if offset+page_size < total else None,
                read_at=at.isoformat(), provider_requests=0, scheduled_calculations=0)
