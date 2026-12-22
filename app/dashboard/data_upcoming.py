"""Group committed current offers for Data’s upcoming lists and game detail."""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from time import monotonic
from zoneinfo import ZoneInfo

from psycopg.errors import QueryCanceled

from app.collection.current_policy import SPORTS
from app.comparison.native_evidence import sportsbook_side
from app.comparison.reference_scope import REQUEST_BOOKS, TRADING_BOOKS
from app.storage.native_trading_dashboard import current_games, current_offers
from app.storage.native_trading_values import dashboard_price, verified_main_line
from app.storage.pregame_known_withdrawals import reference_known_unavailable
from app.storage.store import stamp

from .local_security import PublicRequestError


FAMILIES = ('moneyline', 'spread', 'total')
HOURS = ('1', '3', '6', '12', '24')
EASTERN = ZoneInfo('America/New_York')
PAGE_SIZE = 25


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
    if set(query) - {'event', 'start', 'search', 'sport', 'date', 'family', 'hours', 'odds_min', 'odds_max', 'offset'}:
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
    if query.get('start'):
        try:
            if not query.get('event'):
                raise ValueError()
            stamp(query['start'])
        except (ValueError, TypeError):
            raise PublicRequestError('Choose a valid game start.') from None
    minimum, maximum = _bound(query, 'odds_min'), _bound(query, 'odds_max')
    if minimum is not None and maximum is not None and minimum > maximum:
        raise PublicRequestError('Minimum odds must be at or below maximum odds.')
    return offset, minimum, maximum


def _schedule_side(offer):
    return offer.get('schedule_side', offer['side'])


def _main_number(offer, family):
    if family == 'moneyline':
        return None
    line = Fraction(offer['line'])
    return -line if family == 'spread' and _schedule_side(offer) == 'away' else line


def _primary_main_number(main, books, family):
    # An explicit venue main takes priority. A fallback main is attributed
    # to the complete exact sportsbook pairs that deal that number.
    if main:
        pairs = defaultdict(set)
        venue_mains = set()
        for offer in main:
            number = _main_number(offer, family)
            evidence = offer.get('main_line') or {}
            pairs[number].update(evidence.get('main_books') or ())
            if evidence.get('source') == 'novig':
                venue_mains.add(number)
        return _main_number(min(main, key=lambda offer: (
            _main_number(offer, family) not in venue_mains,
            -len(pairs[_main_number(offer, family)]), _ev_order(offer),
        )), family)
    counts = Counter(_main_number(offer, family) for offer in books)
    return min(counts, key=lambda line: (-counts[line], str(line)))


def _preview_prices(main, books, family):
    """Use one main number per family, with up to one price for each side."""
    if not (main or books):
        return []
    sides = ('over', 'under') if family == 'total' else ('away', 'home')
    selected = _primary_main_number(main, books, family)
    # Native prices lead in their existing rank order. A reference can fill
    # the other side only on the same number, without being treated as EV.
    picks = {}
    for offer in (*main, *sorted(books, key=lambda item: (-item['american'], item['book']))):
        if _main_number(offer, family) == selected:
            picks.setdefault(_schedule_side(offer), offer)
    return [picks[role] for role in sides if role in picks]


def _reference_lines(db, games, families, *, at, in_range, detail=False):
    """Read accepted, exact sportsbook main lines when no venue mark is available."""
    references = defaultdict(list)
    if not games:
        return references
    events, starts = zip(*games, strict=True)
    # SGO also carries exchange prices. A paused exchange must not reappear
    # as a fallback in the preview or among the game's reference prices.
    runtime = db.execute('SELECT paused_sources FROM public.data_runtime WHERE singleton').fetchone()
    paused = runtime['paused_sources'] if runtime else ()
    books = [book for book in REQUEST_BOOKS if book not in TRADING_BOOKS or book not in paused]
    rows = db.execute('''SELECT q.id,q.revision,q.event_id,q.bookmaker_id,q.facts,game.starts_at,
            to_timestamp(COALESCE(q.checked_order,q.received_order)) AS checked_at,
            to_timestamp(COALESCE(q.price_source_order,q.source_order)) AS price_at
        FROM unnest(%(events)s::text[],%(starts)s::timestamptz[]) AS game(event_id,starts_at)
        JOIN public.sgo_quote_revision q ON q.event_id=game.event_id AND q.is_current
        WHERE q.bookmaker_id=ANY(%(books)s) AND q.facts->>'market'=ANY(%(families)s)
          AND q.facts->>'period'='game' AND (%(detail)s OR q.facts->>'alternate'='false')
          AND q.facts->>'partition' IS DISTINCT FROM 'three_way'
          AND q.facts->>'phase'='pregame'
          AND q.facts->>'available'='true' AND q.facts->>'provider_available'='true'
          AND q.facts->>'source_at' IS NOT NULL AND q.facts->>'price_american' IS NOT NULL
          AND COALESCE(q.checked_order,q.received_order)<=extract(epoch FROM %(at)s::timestamptz)
          AND (q.facts->>'starts_at')::timestamptz=game.starts_at
          AND NOT ''' + reference_known_unavailable('q.id', dashboard=True, exact_lookup=True) + '''
        ORDER BY q.event_id,q.facts->>'market',q.bookmaker_id,q.id''',
        dict(events=list(events), starts=list(starts), books=books, families=families, at=at, detail=detail))
    for row in rows:
        facts = row['facts']
        price = int(facts['price_american'])
        window = sportsbook_side(facts, at=at, kickoff=row['starts_at'])
        if not in_range(price) or not window or not window['known'] or window['expired']:
            continue
        game = games[row['event_id'], row['starts_at']]
        side = facts.get('canonical_side') or facts['side']
        labels = {role: team['name'] for role, team in (facts.get('teams') or {}).items()}
        if not labels:
            away, separator, home = game['title'].partition(' at ')
            labels = dict(away=away, home=home) if separator else {}
        references[row['event_id'], row['starts_at'], facts['market']].append(dict(
            side=side, label=labels.get(side), line=facts['line'], american=price,
            book=row['bookmaker_id'], price_at=(row['price_at'] or stamp(facts['source_at'])).isoformat(),
            checked_at=row['checked_at'].isoformat(), reference=True,
            revision=row['revision'], offer_id=row['id'], period='full_game',
            source_event_id=row['event_id'], source_start=row['starts_at'].isoformat(),
            source_outcome_id=facts['odd_id'], source_team_id=(facts.get('teams', {}).get(side) or {}).get('id'),
            attempt_id=(facts.get('acquisition') or {}).get('attempt_id'),
            role='alternate' if facts.get('alternate') else 'main'))
    return references


def _venue_line(mark):
    quote = mark['quote']
    display, calculation, clocks = (quote[key] for key in ('display', 'calculation', 'times'))
    price = display.get('posted_odds')
    saved = (quote.get('saved_price') if quote['venue'] == 'novig'
             and quote.get('book_status') == 'needs_recheck' else None)
    if not price or not (quote.get('book_status') == 'fresh' or saved):
        return None
    role = quote['line_role']
    if role == 'unknown' and quote['venue'] != 'novig':
        role = quote.get('sportsbook_line_role') or (
            'main' if verified_main_line(role, mark['reference']) else role)
    value = dict(
        label=quote['selection_label'], side=quote['side'], line=quote['line'],
        american=int(price), book=quote['venue'], role=role, period=quote['period'], family=quote['family'],
        fair_odds=display.get('fair_odds'), ev=calculation.get('net_ev_ratio'),
        reference_book=(mark['reference'] or {}).get('book'),
        basis=calculation, reference_status=quote.get('reference_status'),
        reference_as_of=quote.get('reference_as_of'), reference_checked_at=quote.get('reference_checked_at'),
        quote_authority=quote.get('quote_authority'), main_line=quote.get('main_line'),
        price_at=clocks.get('source_at') or clocks.get('received_at'),
        checked_at=clocks.get('confirmed_at') or clocks.get('received_at'),
        confirmed_at=clocks.get('confirmed_at'),
        quote_lane=clocks.get('quote_lane'),
        published_at=mark['published_at'].isoformat(), offer_id=quote['id'],
        source_event_id=quote['native_source']['native_event_id'], source_start=mark['member_start'].isoformat(),
        revision=mark['snapshot_id'], market_id=quote['market_id'], pull_id=quote['pull_id'])
    depth = quote['liquidity']
    if depth.get('price_model'):
        value.update(posted_probability=quote['posted'].get('native_price_probability'),
                     observed_quantity=depth.get('best_level_quantity'),
                     observed_purchase_usd=depth.get('best_level_purchase_usd'))
    if (depth.get('full_size_supported') or depth.get('price_model')) and depth.get('fee_mode'):
        value['fee_quote'] = {key: depth.get(key) for key in (
            'fee_mode', 'fee_is_upper_bound', 'full_size_supported', 'intended_stake_usd',
            'modeled_fee_usd', 'modeled_stake_usd', 'modeled_win_profit_usd',
            'target_profit_usd', 'price_model', 'modeled_native_quantity', 'size_status',
        )}
    if quote['venue'] == 'novig':
        # Only attach size to the observation supplying this exact price.
        witness = saved or quote.get('saved_price') or {}
        if saved or witness.get('revision') == mark['snapshot_id']:
            value.update(observed_quantity=witness.get('observed_quantity'),
                         observed_purchase_usd=witness.get('observed_purchase_usd'))
        elif depth.get('best_level_quantity') is not None:
            value.update(observed_quantity=depth['best_level_quantity'],
                         observed_purchase_usd=depth.get('best_level_purchase_usd'))
        value.update(book_sequence=quote.get('book_sequence'), reference_keys=quote.get('reference_keys'),
                     native_market_id=quote['native_source'].get('native_market_id'),
                     received_at=clocks.get('received_at'))
    if saved:
        # A gap snapshot may refer to an earlier saved offer. Its evidence
        # link and price must use the same immutable key, never the gap key.
        value.update(offer_id=saved['id'], revision=saved['revision'], market_id=saved['market_id'],
                     pull_id=saved['pull_id'], posted_probability=(saved.get('posted') or {}).get('native_price_probability'),
                     book_sequence=None, reference_keys=None, received_at=None,
                     last_observed=True, american=int(saved['odds']), price_at=saved['as_of'], confirmed_at=saved['as_of'],
                     fair_odds=(quote.get('saved_reference') or {}).get('odds'), ev=None,
                     reference_book=(quote.get('saved_reference') or {}).get('book'),
                     reference_status=(quote.get('reference_status') if
                         (quote.get('saved_reference') or {}).get('revision') == mark['snapshot_id'] else 'last_known'),
                     observed_purchase_usd=saved.get('observed_purchase_usd'),
                     recorded_ev=(quote.get('last_calculation') or {}).get('net_ev_percent'))
    elif quote['venue'] == 'novig':
        value['posted_probability'] = quote.get('posted', {}).get('native_price_probability')
    return value


def _ev_order(line):
    ev = line['ev']
    return ev is None, -Fraction(ev) if ev is not None else 0, line['book'], line['offer_id']


def read(connector, query, *, at=None):
    offset, minimum, maximum = validate(query)
    event = query.get('event') or None
    event_start = stamp(query['start']) if query.get('start') else None
    families = [query['family']] if query.get('family') and not event else list(FAMILIES)
    eastern_day = date.fromisoformat(query['date']) if query.get('date') and not event else None
    horizon = timedelta(hours=int(query.get('hours') or 24) if not event else 24)
    delayed = []
    started = monotonic()

    def in_range(price, probability=None):
        if not event and probability:
            return ((minimum is None or Fraction(probability) <= dashboard_price(minimum))
                    and (maximum is None or Fraction(probability) >= dashboard_price(maximum)))
        return bool(event) or (minimum is None or price >= minimum) and (maximum is None or price <= maximum)

    with connector() as db, db.transaction():
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        db.execute("SET LOCAL statement_timeout='4s'")
        db.execute("SET LOCAL jit='off'")
        at = stamp(at) if at else db.execute('SELECT transaction_timestamp() at').fetchone()['at']
        sport, search = (None, None) if event else (query.get('sport') or None, query.get('search') or None)
        games = current_games(db, at=at, until=at + horizon, event=event, start=event_start,
                              sport=sport, search=search)
        ambiguous = bool(event and len(games) > 1)
        if ambiguous:
            games = []
        by_occurrence = {(row['event_id'], row['kickoff']): row for row in games
                         if not eastern_day or row['kickoff'].astimezone(EASTERN).date() == eastern_day}
        # Schedule membership is already known unless a price filter is
        # active. Hydrate prices for this page only in the schedule-first view.
        schedule_total = None
        if not event and minimum is None and maximum is None:
            schedule_total = len(by_occurrence)
            by_occurrence = dict(list(by_occurrence.items())[offset:offset + PAGE_SIZE])
        slots = defaultdict(list)
        native_members, reference_members = {}, {}
        neutral_members = set()
        for key, game in by_occurrence.items():
            for member in game['members']:
                provider, source_id, start = (member[field] for field in ('provider', 'source_id', 'kickoff'))
                if provider == 'sportsgameodds':
                    reference_members[source_id, start] = game
                else:
                    native_key = provider, source_id, start, member["league"]
                    native_members[native_key] = key
                    if member['membership'] == 'reviewed_neutral_schedule':
                        neutral_members.add(native_key)
        scheduled = monotonic()
        if by_occurrence:
            try:
                with db.transaction():
                    offers = current_offers(db, at=at, until=at + horizon, games=by_occurrence, members=native_members,
                                            priced_only=True, observed=True,
                                            main_only=not event, include_recheck=bool(event),
                                            family=families[0] if len(families) == 1 else None)
            except QueryCanceled:
                offers = []
                delayed.append('trading')
            for mark in offers:
                line = _venue_line(mark)
                if line and in_range(line['american'], line.get('posted_probability')):
                    quote = mark['quote']
                    member = (quote['venue'], quote['native_source']['native_event_id'],
                              mark['member_start'], quote['league'])
                    if member in neutral_members and line['side'] in ('home', 'away'):
                        line['schedule_side'] = 'home' if line['side'] == 'away' else 'away'
                    slots[*native_members[member], quote['family']].append(line)
        native_read = monotonic()
        try:
            with db.transaction():
                references = _reference_lines(db, reference_members, families, at=at, in_range=in_range, detail=bool(event))
        except QueryCanceled:
            delayed.append('sportsbook')
            references = defaultdict(list)

    reference_read = monotonic()
    values = []
    for (key, kickoff), row in by_occurrence.items():
        game = dict(id=key, title=row['title'], sport=row['league'], starts_at=kickoff.isoformat(), markets={},
                    source_event_id=row['trail_event_id'],
                    source_start=row['trail_start'].isoformat() if row['trail_start'] else None)
        if event:
            game['members'] = [dict(provider=member['provider'], id=member['event_id'], event_id=member['source_id'],
                                    title=member['facts'].get('title'), start=member['kickoff'].isoformat(),
                                    membership=member['membership'], roles=member['roles'],
                                    participant_evidence=member['role_evidence'] or member['facts'].get('participant_evidence'))
                               for member in row['members']]
        for family in families:
            lines = sorted((line for line in slots[key, kickoff, family] if not line.get('last_observed')), key=_ev_order)
            main = [line for line in lines if line['role'] == 'main']
            books = references[row['trail_event_id'], row['trail_start'], family]
            if event:
                primary = _primary_main_number(main, (), family) if main else None
                market = dict(main=[line for line in main if _main_number(line, family) == primary],
                              other_main=[line for line in main if _main_number(line, family) != primary],
                              references=[line for line in books if line['role'] == 'main'],
                              alternate_references=[line for line in books if line['role'] == 'alternate'],
                              alternates=[line for line in lines if line['role'] != 'main'],
                              last_observed=[line for line in slots[key, kickoff, family] if line.get('last_observed')])
            else:
                market = dict(main=_preview_prices(main, books, family))
            game['markets'][family] = market
        if event or minimum is None and maximum is None or any(market['main'] for market in game['markets'].values()):
            values.append(game)
    total = len(values) if schedule_total is None else schedule_total
    rows = values[offset:offset + PAGE_SIZE] if schedule_total is None else values
    total_is_partial = bool(delayed and not event and (minimum is not None or maximum is not None))
    # Games is built on demand. Keep completion of this specific projection
    # separate from the SQL read clock and the later HTTP response clock.
    return dict(rows=rows, total=total, offset=offset, page_size=PAGE_SIZE,
                snapshot_built_at=datetime.now(timezone.utc).isoformat(),
                board_read_ms=dict(schedule=round((scheduled - started) * 1000, 3),
                                   native=round((native_read - scheduled) * 1000, 3),
                                   references=round((reference_read - native_read) * 1000, 3)),
                total_is_partial=total_is_partial,
                next_offset=offset + PAGE_SIZE if not total_is_partial and offset + PAGE_SIZE < total else None,
                ambiguous_game=ambiguous, read_at=at.isoformat(), price_sources_delayed=delayed, provider_requests=0, scheduled_calculations=0)


def research_for_game(connector, event_id, kickoff):
    """Expose recorded decisions for the exact odds-provider game occurrence."""
    from app.research.paper_ledger import decision_evaluation

    with connector() as db, db.transaction():
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        db.execute("SET LOCAL statement_timeout='3s'")
        rows = db.execute('''
            SELECT d.campaign_id, c.payload->>'name' campaign, d.state, d.reason, d.decided_at, d.payload
            FROM public.ev_experiment_game g
            JOIN public.paper_first_decision d ON d.game_id=g.id
            JOIN public.ev_experiment_record schedule ON schedule.id=d.schedule_id
            LEFT JOIN public.ev_experiment_record blob
                ON blob.id=schedule.payload#>>'{value,$ev_checkpoint_ref}' AND blob.kind='blob'
            JOIN public.visible_paper_campaign c ON c.id=d.campaign_id
            WHERE g.provider='sportsgameodds' AND g.source_event_id=%s
                AND COALESCE(schedule.payload#>>'{value,starts_at}',
                    blob.payload#>>'{value,starts_at}')::timestamptz=%s
                AND c.payload->'discoverable'='true'::jsonb
            ORDER BY d.decided_at DESC LIMIT 101
            ''', (event_id, kickoff)).fetchall()
    return dict(decisions=[dict(
        campaign_id=row['campaign_id'], campaign=row['campaign'], state=row['state'], evaluation=decision_evaluation(row),
        decided_at=row['decided_at'].isoformat(),
        tickets=[{key: ticket.get(key) for key in ('id', 'label', 'family', 'side', 'line', 'venue', 'posted_odds')}
                 for ticket in (row['payload'].get('tickets') or [])],
    ) for row in rows[:100]], bounded=len(rows) > 100, provider_requests=0)
