"""Post-trigger Kalshi reads. Only /markets/orderbooks supplies liquidity.

The one-ticker batch route echoes the ticker and returns both complete bid
ladders, even for unknown tickers. A separate market lookup corroborates
identity, terms and active status. Its quote fields never supply prices.
https://docs.kalshi.com/api-reference/market/get-multiple-market-orderbooks
https://docs.kalshi.com/getting_started/fixed_point_migration
"""

from copy import deepcopy
from datetime import timedelta
from email.utils import parsedate_to_datetime
from fractions import Fraction as F
from hashlib import sha256
import json
import re
from uuid import uuid4

from app.adapters import kalshi
from app.comparison.scanner_kalshi import _valid_price
from app.comparison.source_clock import NATIVE_BOOK_MAX_AGE_SECONDS
from app.storage.store import stamp

from .admission_enrichment import TEAM_KEYS
from .dashboard_kalshi import _grid
from .native_experiment_depth import ERRORS, HEADER_FIELDS, KALSHI_BATCH_BOOK, KALSHI_MARKETS
from .native_scope_bindings import series_binding


def _proof(response, url, after, *, book):
    sent = stamp(response.extensions['requested_at'])
    received = stamp(response.extensions['received_at'])
    headers = {k: response.headers[k] for k in (*HEADER_FIELDS, 'x-kalshi-cache-hits')
               if k in response.headers}
    proof = dict(requested_at=sent.isoformat(), received_at=received.isoformat(),
                 path=response.url.path, url=str(response.url), headers=headers,
                 sha256=sha256(response.content).hexdigest(), status=response.status_code)
    if response.request.method != 'GET' or str(response.url) != url:
        return proof, 'mismatched_receipt'
    if response.status_code != 200:
        return proof, {404: 'market_unavailable', 429: 'rate_limited'}.get(
            response.status_code, 'native_book_unavailable')
    # Kalshi supplies a whole-second Date, no matching engine clock. Demand
    # an independent request sent after the observation and a current origin.
    # The separate catalog response may use Kalshi's internal metadata cache.
    try:
        origin = stamp(parsedate_to_datetime(headers['date']))
        cache = ' '.join(headers.get(k, '') for k in ('cf-cache-status', 'x-cache'))
        if (not after <= sent <= received or not sent.replace(microsecond=0) <= origin <= received
                or 'last-modified' in headers and not sent.replace(microsecond=0)
                <= stamp(parsedate_to_datetime(headers['last-modified'])) <= received
                or int(headers.get('age', '0')) != 0
                or re.search('hit|stale|revalidated', cache, re.I)
                or book and int(headers.get('x-kalshi-cache-hits', '0')) != 0):
            return proof, 'stale'
    except ERRORS:
        return proof, 'stale'
    return proof, None


def _selection(receipt, market, identity):
    contract = receipt['contract']
    league, family, side = contract['league'], contract['family'], contract['selected_side']
    yes = receipt['native_side'] == 'yes'
    series = series_binding(receipt['event_id'].split('-', 1)[0])
    if (not series or series['sport'] != league or series['family'] != family
            or series['period'] != contract['period'] or contract['period'] != 'full_game'):
        return False
    if family != 'moneyline':
        if (market.get('strike_type') != 'greater' or market.get('cap_strike') is not None
                or isinstance(market['floor_strike'], bool)):
            return False
        strike, selected = F(market['floor_strike']), F(contract['signed_line'])
        if family == 'total':
            return selected == strike and side == ('over' if yes else 'under')
        if family != 'spread' or selected != (-strike if yes else strike):
            return False
    elif (market.get('strike_type') != 'structured' or contract['signed_line'] is not None
          or not yes and league == 'NFL'):
        return False
    # The immutable discovery witness binds the structured strike to an
    # actual team, including the complementary selection on a NO contract.
    if side not in ('home', 'away'):
        return False
    named = side if yes else ('away' if side == 'home' else 'home')
    team, = identity
    ids = team['native_team_ids']
    if not ids['home'] or not ids['away'] or ids['home'] == ids['away']:
        return False
    return market['custom_strike'][TEAM_KEYS[league]] == ids[named]


def _market_reason(receipt, market, proof, identity):
    if (market.get('ticker'), market.get('event_ticker')) != (receipt['market_id'], receipt['event_id']):
        return 'mismatched_receipt'
    if market.get('status') != 'active':
        if market.get('status') in ('initialized', 'inactive', 'suspended', 'closed', 'settled',
                                    'determined', 'disputed', 'amended', 'finalized'):
            return 'market_unavailable'
        return 'native_market_open_unverified'
    at = stamp(proof['received_at'])
    if not stamp(market['open_time']) <= at < stamp(market['close_time']) or market.get('result'):
        return 'market_unavailable'
    if not _selection(receipt, market, identity):
        return 'mismatched_receipt'
    # Match discovery's canonical string representation of decimal strikes.
    if market.get('fractional_trading_enabled', True) is not True:
        return 'market_terms_changed'
    grid, revision = _grid(json.loads(json.dumps(market, default=str)), receipt['event_id'],
                           receipt['market_id'], receipt['native_side'], proof)
    proof['market_revision'] = revision
    rules = receipt['contract']['settlement']['native_rules']
    if (not rules['primary'] or rules['primary'] != market['rules_primary']
            or rules['secondary'] != market.get('rules_secondary', '')
            or F(receipt['payout_usd']) != 1
            or F(receipt['quantity_increment']) != F(grid['increment'])
            or F(receipt['quantity_minimum']) != F(grid['minimum'])
            or [list(map(F, b)) for b in receipt['price_bands']] !=
               [list(map(F, b)) for b in grid['price_ranges']]
            or market.get('fee_waiver_expiration_time') and at < stamp(market['fee_waiver_expiration_time'])):
        return 'market_terms_changed'
    return None


def _asks(receipt, book):
    sides = {}
    increment = F(receipt['quantity_increment'])
    for side in ('yes', 'no'):
        rows = book[side + '_dollars']
        if not isinstance(rows, list):
            raise ValueError('missing bid ladder')
        for price, quantity in rows:
            if (not re.fullmatch(r'0\.\d{1,4}', price)
                    or not re.fullmatch(r'\d+(?:\.\d{1,2})?', quantity)):
                raise ValueError('invalid fixed point')
        bids = kalshi.levels(rows)
        if list(bids) != sorted(bids):
            raise ValueError('unsorted bids')
        for price, quantity in bids.items():
            selected = F(price) if side == receipt['native_side'] else 1 - F(price)
            if F(quantity) % increment or not _valid_price(selected, receipt['price_bands']):
                raise ValueError('off grid')
        sides[side] = bids
    if sides['yes'] and sides['no'] and max(sides['yes']) + max(sides['no']) >= 1:
        raise ValueError('crossed book')
    opposite = sides[receipt['opposite_outcome_id']]
    return [dict(price=str(1 - F(bid)), quantity=str(size)) for bid, size in reversed(opposite.items())]


async def read_book(receipt, *, get, trigger_at):
    """The caller owns transport, Stop, shared budgets and retry deadlines."""
    ticker = receipt.get('market_id')
    side = receipt.get('native_side')
    if (receipt.get('venue') != 'kalshi' or not isinstance(ticker, str)
            or not re.fullmatch('[A-Za-z0-9_-]{1,200}', ticker)
            or receipt.get('route') != ticker or side not in ('yes', 'no')
            or receipt.get('outcome_id') != side
            or receipt.get('opposite_outcome_id') != ('no' if side == 'yes' else 'yes')):
        return dict(reason='mismatched_receipt')
    try:
        start = stamp(receipt['contract']['starts_at'])
        if receipt['contract']['phase'] != 'pregame' or start <= trigger_at:
            return dict(reason='market_unavailable')
        if receipt.get('lifecycle_valid_until'):
            start = min(start, stamp(receipt['lifecycle_valid_until']))
            if start <= trigger_at:
                return dict(reason='stale')
    except ERRORS:
        return dict(reason='mismatched_receipt')
    nonce = uuid4().hex
    url = f'{KALSHI_BATCH_BOOK}?tickers={ticker}&request_id={nonce}'
    response = await get(url)
    proofs = []
    try:
        proof, reason = _proof(response, url, stamp(trigger_at), book=True)
        proofs.append(proof)
        if reason:
            return dict(reason=reason, receipts=proofs)
        row, = kalshi.decode(response.content)['orderbooks']
        if row['ticker'] != ticker:
            return dict(reason='mismatched_receipt', receipts=proofs)
        book = row['orderbook_fp']
        levels = _asks(receipt, book)
        received = stamp(proof['received_at'])
        expiry = min(received + timedelta(seconds=NATIVE_BOOK_MAX_AGE_SECONDS), start)
        if received >= expiry:
            return dict(reason='stale', receipts=proofs)
    except ERRORS:
        return dict(reason='native_book_invalid', receipts=proofs)
    status_url = f'{KALSHI_MARKETS}{ticker}?request_id={nonce}'
    status = await get(status_url)
    try:
        witness, reason = _proof(status, status_url, received, book=False)
        proofs.append(witness)
        if reason:
            return dict(reason=reason, receipts=proofs)
        market = kalshi.decode(status.content)['market']
        # Execution checks the saved decision again. Carry only the discovery
        # mapping that binds this team's strike, never a previous listing or book.
        identity = []
        if receipt['contract']['family'] in ('moneyline', 'spread'):
            identity = [r for r in receipt['identity_receipts'] if 'native_team_ids' in r]
        if reason := _market_reason(receipt, market, witness, identity):
            return dict(reason=reason, receipts=proofs)
        expiry = min(expiry, stamp(market['close_time']))
        if stamp(witness['received_at']) >= expiry:
            return dict(reason='stale', receipts=proofs)
    except ERRORS:
        return dict(reason='native_market_open_unverified', receipts=proofs)
    result = dict(receipt, levels=levels, native_book=book, complete=True, truncated=False,
                  receipts=[proof], identity_receipts=[witness, *deepcopy(identity)],
                  market_revision=witness['market_revision'],
                  reason=None, source_at=None, received_at=received.isoformat(), valid_until=expiry.isoformat(),
                  terms_valid_until=expiry.isoformat(), market_status=market['status'])
    for field in ('book_confirmation', 'sequence', 'selected_best_bid_probability', 'continuity_lost_at'):
        result.pop(field, None)
    return result
