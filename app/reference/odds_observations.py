"""Pure parsing for retained Odds API observations and original receipts."""
from decimal import Decimal
from hashlib import sha256
import json

from .product import SPORT_KEYS, probability, time

BOOKS = ('prophetx', 'novig', 'pinnacle', 'draftkings', 'betmgm')
MARKETS = ('h2h', 'spreads', 'totals')


def normalize(body, sport, received_at, *, _event_object=False, _parsed_events=None, _receipt_sha256=None):
    """Preserve source identity/lines; implied probabilities are NOT fair value/EV."""
    time(received_at)
    events = json.loads(body, parse_float=str) if _parsed_events is None else _parsed_events
    if _event_object:
        events = [events]
    if not isinstance(events, list):
        raise ValueError('Expected events array')
    rows = []
    for event in events:
        if event['sport_key'] != SPORT_KEYS[sport]:
            raise ValueError('Unexpected sport')
        time(event['commence_time'])
        if not all(isinstance(event.get(k), str) and event[k] for k in ('id', 'home_team', 'away_team')):
            raise ValueError('Missing event identity')
        for book in event['bookmakers']:
            if book['key'] not in BOOKS:
                raise ValueError('Unexpected bookmaker')
            for market in book['markets']:
                from app.reference.odds_bindings import period_binding
                binding = period_binding(sport, market['key']) if _event_object else None
                if market['key'] not in MARKETS and binding is None:
                    raise ValueError('Unexpected market')
                base_market = binding['base'] if binding else market['key']
                source_at = market.get('last_update') or book.get('last_update')
                if source_at:
                    time(source_at)
                for outcome in market['outcomes']:
                    if not isinstance(outcome.get('name'), str) or not outcome['name']:
                        raise ValueError('Missing outcome name')
                    point = outcome.get('point')
                    if base_market not in ('h2h', 'h2h_3_way') and (point is None or not Decimal(str(point)).is_finite()):
                        raise ValueError('Missing or invalid line')
                    try:
                        implied = probability(outcome['price'], 'decimal_odds')
                        price_issue = None
                    except (ValueError, ArithmeticError):
                        implied = None
                        price_issue = 'Invalid decimal odds; retained as source data only'
                    rows.append(dict(
                        provider='the_odds_api', evidence_mode='observation', sport=sport,
                        source_event_id=event['id'], scheduled_start=event['commence_time'],
                        home_team=event['home_team'], away_team=event['away_team'],
                        bookmaker=book['key'],
                        role='aggregated_venue_observation' if book['key'] in ('prophetx', 'novig') else 'bookmaker_reference',
                        market=market['key'], outcome=outcome['name'],
                        point=None if point is None else str(point),
                        decimal_odds=str(outcome['price']),
                        raw_implied_probability=implied, price_issue=price_issue,
                        source_at=source_at, received_at=received_at,
                        source_fields=dict(event=({k:v for k,v in event.items() if k != 'bookmakers'} if _event_object else {k:event[k] for k in ('id','sport_key')}),
                                           book={k:v for k,v in book.items() if k != 'markets'},
                                           market={k:v for k,v in market.items() if k != 'outcomes'},
                                           outcome=outcome),
                        receipt_sha256=_receipt_sha256 or sha256(body).hexdigest(),
                        executable=False, settlement=None, fees=None, purchasable_depth=None,
                        source_delay_seconds=None, fair_probability=None, ev=None))
                    if binding:
                        rows[-1]['period'] = binding['period']
    return rows


def strict_json(body, *, parse_float=None):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('Duplicate JSON key')
            result[key] = value
        return result
    def invalid(value):
        raise ValueError('Nonfinite JSON')
    options={} if parse_float is None else dict(parse_float=parse_float)
    return json.loads(body, object_pairs_hook=pairs, parse_constant=invalid, **options)
