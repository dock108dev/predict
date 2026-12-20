"""Reopen exact Markets observations and compare read-only Novig books."""

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
from fractions import Fraction as F
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from app.collection.novig_experiment_depth import (
    EVENT_FRESH_SECONDS, NovigExperimentDepth, PublicEventDepth, _expiry, book_depth, catalog_depth,
)
from app.collection.current_policy import source_paused
from app.comparison.execution_contract import expected
from app.comparison.experiment_depth_execution import evaluate_at_stake, evaluate_current_net_win
from app.comparison.pregame_valuation import decimal_display
from app.comparison.trade_preview import parse_amount
from app.owned_work import joined_thread
from app.storage.native_trading_dashboard import current_offers
from app.storage.native_trading_quote import NOVIG_PRODUCTION_SOURCE
from app.storage.native_trading_values import dashboard_calculation
from app.storage.store import connect, hashed, stamp

from .novig_quote_check_paper import check_paper_quote
from .paper_price_audit import _book_observation, _quote_identity


class ObservationUnavailable(ValueError):
    """The requested immutable revision no longer has working evidence."""


class UnsupportedObservation(ValueError):
    """The saved selection is outside the Novig verification scope."""


def quote_identity(value):
    """Accept an exact View market history or market-export link."""
    params = parse_qs(urlsplit(value).query)
    keys = ('offer', 'offer_id', 'pull', 'pull_id', 'revision')
    if (any(len(params.get(key, ())) > 1 for key in keys) or {'offer', 'offer_id'} <= params.keys()
            or {'pull', 'pull_id'} <= params.keys()):
        raise argparse.ArgumentTypeError('Use one exact offer and revision link.')
    offer = next(iter(params.get('offer', params.get('offer_id', ()))), '')
    revision = next(iter(params.get('revision', ())), '')
    if not all(re.fullmatch(r'[0-9a-f]{64}', item) for item in (offer, revision)):
        raise argparse.ArgumentTypeError('Paste the exact Markets evidence link with offer and revision.')
    pull = next(iter(params.get('pull', params.get('pull_id', ()))), 'native:' + revision)
    if pull != 'native:' + revision:
        raise argparse.ArgumentTypeError('The evidence link refers to a different quote revision.')
    return offer, revision


def _current_head(db, offer, at):
    current, = current_offers(db, ids=[offer], at=at, exact=True, observed=True, paper=True) or (None,)
    return current


def _collection_controls(db):
    return db.execute('SELECT dispatch,global_stopped,paused_sources FROM public.data_runtime WHERE singleton').fetchone()


def _collection_stopped(controls):
    return controls and (not controls['dispatch'] or controls['global_stopped']
                         or source_paused('novig', controls['paused_sources']))


def read_current(connector, offer):
    with connector() as db, db.transaction():
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        db.execute("SET LOCAL statement_timeout='5s'")
        db.execute("SET LOCAL jit='off'")
        at = db.execute('SELECT transaction_timestamp() at').fetchone()['at']
        return _current_head(db, offer, at), _collection_controls(db)


def read_snapshot(connector, identity, recorded_only=False):
    offer, revision = identity
    with connector() as db, db.transaction():
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        db.execute("SET LOCAL statement_timeout='5s'")
        db.execute("SET LOCAL jit='off'")
        at = db.execute('SELECT transaction_timestamp() at').fetchone()['at']
        if revision is None:
            saved = db.execute('''SELECT s.payload FROM public.native_trading_offer o
                                JOIN public.native_trading_snapshot s ON s.id=o.snapshot_id AND s.offer_id=o.id
                                WHERE o.id=%s''', (offer,)).fetchone()
        else:
            saved = db.execute('''SELECT payload FROM public.native_trading_snapshot
                                WHERE id=%s AND offer_id=%s''', (revision, offer)).fetchone()
        if not saved:
            raise ObservationUnavailable('The exact Markets observation is outside working retention.')
        if recorded_only:
            return saved['payload'], None, None, at
        return saved['payload'], _current_head(db, offer, at), _collection_controls(db), at


def read_export(path):
    try:
        payload = json.loads(path.read_text())['native_offer']
        row = payload['row']
        identity = row['id'], row['revision']
        if not all(re.fullmatch(r'[0-9a-f]{64}', item) for item in identity):
            raise ValueError('Invalid offer identity')
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise ValueError('Use an exact native observation exported from Markets.') from error
    return identity, payload


def _validate_observation(book):
    if (book['venue'] != 'novig' or book['contract']['period'] != 'full_game'
            or book['contract']['family'] not in ('moneyline', 'spread', 'total')
            or not any(r.get('source') == NOVIG_PRODUCTION_SOURCE for r in book.get('receipts', ()))):
        raise UnsupportedObservation('Choose a Novig Production full-game moneyline, spread or total.')


def _stake_calculation(payload, stake):
    row, book = payload['row'], payload['book']
    price = row['posted'].get('native_price_probability')
    reference = payload.get('reference') or {}
    saved = payload.get('dashboard_calculation') or {}
    if saved.get('basis_usd') == str(stake):
        return saved
    if not price or not payload.get('fee_mode') or not reference.get('probability'):
        return dict(status='unavailable', reason=payload.get('reference_reason') or 'recorded_value_unavailable')
    # This reproduces the recorded stake calculation against the original inputs.
    # The independently read execution authority is reported alongside it.
    depth = evaluate_at_stake(
        dict(book, valid_until=row['eligible_until']), at=row['times']['calculated_at'],
        stake=stake, minimum='0', price_limit=price, probability=reference['probability'],
        expected=expected(payload['record']), fees_enabled=payload['fee_mode']['enabled'],
    )
    if (not depth.get('full_size_supported') or depth.get('modeled_net_ev') is None
            or F(depth.get('available_purchase_usd') or 0) < stake):
        return dict(status='unavailable', reason=depth.get('reason') or 'insufficient_displayed_size')
    return dashboard_calculation(depth) or dict(status='unavailable', reason=depth.get('reason'))


def _depth_at_limit(book, levels):
    """Compare both books at the original ask, including better-priced liquidity."""
    saved = book.get('levels') or []
    if not saved or saved[0].get('price') is None:
        return None, None, None
    limit = F(saved[0]['price'])
    eligible = [level for level in levels if F(level['price']) <= limit]
    cash = sum((F(level['price']) * F(level['quantity']) for level in eligible), F(0)) * F(book['payout_usd'])
    contracts = sum((F(level['quantity']) for level in eligible), F(0))
    previous = sum((F(level['quantity']) for level in saved if F(level['price']) <= limit), F(0))
    return cash, contracts, contracts - previous


async def check_production(client, book, record, fair, *, stake, fee_mode, current_sequence=None, refresh=None):
    event_id, market_id = book['event_id'], book['market_id']
    contract = expected(record)
    kickoff = stamp(contract['starts_at'])
    cutoff = min(kickoff, client.clock() + timedelta(seconds=10))
    if cutoff <= client.clock():
        return dict(reason='not_pregame')
    event, event_receipt, reason = await client.read_event_metadata(event_id, cutoff)
    if reason:
        return dict(reason=reason, event_receipt=event_receipt)
    if event.get('startsTs') != int(kickoff.timestamp() * 1000) or event.get('league') != contract['league']:
        return dict(reason='occurrence_changed', event_receipt=event_receipt)
    market, receipt, reason = await client.read_market_metadata(event_id, market_id, cutoff)
    if reason:
        return dict(reason=reason, market_receipt=receipt)
    if market.get('period', 'full_game') != contract['period']:
        return dict(reason='market_period_changed', market_receipt=receipt)
    subjects = record['event'].get('native_role_evidence', {}).get('subjects') or {}
    binding = dict(contract, **{key: book[key] for key in ('event_id','market_id','outcome_id','opposite_outcome_id')},
                   available=True, phase='scheduled', phase_verified=True,
                   subject_role_anchors=[{f'{side}_subject': subjects[side] for side in ('home','away')}]
                   if {'home','away'} <= subjects.keys() else [])
    catalog = catalog_depth(binding, PublicEventDepth({market_id: dict(market, receipt=receipt)}, (receipt,)),
                            client.clock(), dashboard=True)
    if catalog['reason']:
        return dict(reason=catalog['reason'], market_receipt=receipt)
    if hashed(catalog['contract']['settlement']) != record['market_identity']['rules']:
        return dict(reason='settlement_changed', market_receipt=receipt)
    snapshot = await client.read_book(market_id, cutoff)
    at = client.clock()
    depth = book_depth(binding, snapshot, at, catalog=catalog, dashboard=True)
    result = dict(evidence_kind='production_book_read',
                  event_receipt=event_receipt, market_receipt=receipt, book_receipt=snapshot.receipt,
                  book=_book_observation(depth), levels=depth['levels'])
    if refresh is None:
        result['reference_basis'] = 'saved_dashboard_reference'
    if depth['reason']:
        return dict(result, reason=depth['reason'])
    if refresh is not None:
        # A result arriving after either receipt's deadline is only historical.
        # Do not recheck through SQL when the provider result is already stale.
        valid_until = min(stamp(depth['valid_until']), _expiry(event_receipt, EVENT_FRESH_SECONDS))
        result['book']['valid_until'] = depth['valid_until'] = valid_until.isoformat()
        if at >= valid_until:
            return dict(result, reason='production_book_expired')
        current, controls = await refresh()
        at = client.clock()
        if _collection_stopped(controls):
            return dict(result, reason='novig_collection_stopped')
        state = (current or {}).get('state') or {}
        if state.get('schedule_changed'):
            return dict(result, reason='native_schedule_changed')
        if state.get('game_closed') or at >= kickoff:
            return dict(result, reason='not_pregame')
        if at >= valid_until:
            return dict(result, reason='production_book_expired')
        current_book = (current or {}).get('book') or {}
        if current_book and _quote_identity(current_book) != _quote_identity(book):
            return dict(result, reason='native_identity_changed')
        sequences = [seq for seq in (current_sequence, current_book.get('sequence')) if type(seq) is int]
        current_sequence = max(sequences, default=None)
        result['evaluated_at'] = at.isoformat()
    verified_sequences = [seq for seq in (book.get('sequence'), current_sequence) if type(seq) is int]
    if verified_sequences and depth['sequence'] < max(verified_sequences):
        return dict(result, reason='production_sequence_regressed', minimum_sequence=max(verified_sequences))
    if refresh is not None:
        at_saved, contracts, change = _depth_at_limit(book, depth['levels'])
        if not depth['levels']:
            if depth.get('complete') and contracts is not None:
                result.update(displayed_price_contracts=str(contracts), displayed_price_contracts_change=str(change))
            return dict(result, reason='production_no_ask')
        top = result['book']
        price, quantity = F(top['ask_price']), F(top['available_best_ask_quantity'])
        payout = F(book['payout_usd'])
        purchase = price * quantity * payout
        saved = (book.get('levels') or [{}])[0]
        saved_price = F(saved['price']) if saved.get('price') is not None else None
        # Include observed better levels. Never treat deeper quotes beyond the
        # displayed ask as cash available at the displayed price.
        return dict(result, available_purchase_usd=str(purchase), stake_supported=purchase >= stake,
                    displayed_price_contracts=str(contracts) if contracts is not None else None,
                    displayed_price_contracts_change=str(change) if change is not None else None,
                    ask_change=str(price - saved_price) if saved_price is not None else None,
                    contracts_change=str(quantity - F(saved['quantity'])) if saved.get('quantity') is not None else None,
                    displayed_price_purchase_usd=str(at_saved) if at_saved is not None else None,
                    displayed_price_stake_supported=at_saved >= stake if at_saved is not None else None)
    stake_model = evaluate_at_stake(
        depth, at=at, stake=stake, minimum='0', price_limit=result['book']['ask_price'], probability=fair,
        expected=contract, fees_enabled=(fee_mode or {}).get('enabled', True),
    )
    return dict(result, stake_model=stake_model, net_win=evaluate_current_net_win(
        depth, at=at, target=25, probability=fair, expected=contract, book_valid_until=depth.get('valid_until')))


async def verify_quote(client, identity, *, stake, connector=connect, exported=None, probe='comparison'):
    if exported is None:
        payload, current, controls, at = await joined_thread(
            __name__, 'novig_quote_snapshot_after_cancellation', read_snapshot, connector, identity, probe == 'recorded',
        )
    else:
        payload, current, controls, at = exported, None, None, datetime.now(timezone.utc)
    row, book, record = (payload[name] for name in ('row','book','record'))
    _validate_observation(book)
    reference = payload.get('reference')
    fair = (reference or {}).get('probability')
    recorded_net = evaluate_current_net_win(
        book, at=book['received_at'], target=25, probability=fair, expected=expected(record),
        book_valid_until=book.get('valid_until'),
    )
    calculation = _stake_calculation(payload, stake)
    ev = calculation.get('net_ev_ratio')
    shown_ev = None if ev is None else decimal_display(F(ev) * 100, signed=F(ev) > 0) + '%'
    packet = dict(
        kind='novig-read-only-comparison', as_of=at, offer_id=identity[0], revision=row['revision'],
        observation_source=('market_evidence_export' if exported is not None else
                            'latest_database_quote' if identity[1] is None else 'database'),
        dashboard=dict(game=row['game'], selection=row['selection_label'], native_market=_quote_identity(book),
                       book=_book_observation(book), reference=reference, posted_odds=row['display']['posted_odds'],
                       fair_odds=row['display']['fair_odds'], fee_mode=payload.get('fee_mode'),
                       stake_usd=str(stake), stake_calculation=calculation, stake_ev_as_displayed=shown_ev,
                       recorded_net_win=recorded_net),
        current_revision=(current or {}).get('snapshot_id'),
        current_authority=(current or {}).get('quote_authority'),
    )
    if probe == 'recorded':
        return packet
    if _collection_stopped(controls):
        return dict(packet, reason='novig_collection_stopped')
    state = (current or {}).get('state') or {}
    if state.get('schedule_changed'):
        return dict(packet, reason='native_schedule_changed')
    if state.get('game_closed') or datetime.now(timezone.utc) >= stamp(book['contract']['starts_at']):
        return dict(packet, reason='not_pregame')
    current_book = (current or {}).get('book') or {}
    if probe == 'production':
        async def refresh():
            nonlocal current
            current, controls = await joined_thread(
                __name__, 'novig_quote_current_head_after_cancellation', read_current, connector, identity[0],
            )
            return current, controls

        production = await check_production(
            client, book, record, None, stake=stake, fee_mode=None, current_sequence=current_book.get('sequence'),
            refresh=refresh,
        )
        return dict(packet, production=production, current_revision=(current or {}).get('snapshot_id'),
                    current_authority=(current or {}).get('quote_authority'))
    if probe == 'paper':
        paper = await joined_thread(__name__, 'novig_quote_paper_after_cancellation', check_paper_quote,
                                    book, record, reference, approved=recorded_net)
        return dict(packet, paper=paper)
    async with asyncio.TaskGroup() as work:
        production = work.create_task(check_production(
            client, book, record, fair, stake=stake, fee_mode=payload.get('fee_mode'),
            current_sequence=current_book.get('sequence'),
        ))
        paper = work.create_task(joined_thread(
            __name__, 'novig_quote_paper_after_cancellation', check_paper_quote,
            book, record, reference, approved=recorded_net,
        ))
    production, paper = production.result(), paper.result()
    clocks = [(result.get('book_receipt') or {}).get('received_at') for result in (production, paper)]
    skew = abs((stamp(clocks[0])-stamp(clocks[1])).total_seconds()) if all(clocks) else None
    return dict(packet, production=production, paper=paper, receipt_skew_seconds=skew)


async def run(args):
    async with NovigExperimentDepth() as client:
        for identity in args.quotes:
            try:
                outcome = await verify_quote(client, identity, stake=args.stake)
            except ValueError as error:
                outcome = dict(offer_id=identity[0], revision=identity[1], reason=str(error))
            print(json.dumps(outcome, default=str), flush=True)
        for path in args.exports:
            try:
                identity, payload = read_export(path)
                outcome = await verify_quote(client, identity, stake=args.stake, exported=payload)
            except (KeyError, TypeError, ValueError) as error:
                outcome = dict(export=str(path), reason=str(error))
            print(json.dumps(outcome, default=str), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('quotes', nargs='*', type=quote_identity, metavar='MARKETS_EVIDENCE_URL')
    parser.add_argument('--export', dest='exports', action='append', type=Path, default=[],
                        help='Path to a downloaded Markets observation. Repeat for multiple quotes.')
    parser.add_argument('--stake', type=parse_amount, default=F(25), help='The stake displayed on Markets (default: 25).')
    args = parser.parse_args()
    if not (args.quotes or args.exports):
        parser.error('Provide a Markets evidence link or a downloaded observation.')
    asyncio.run(run(args))


if __name__ == '__main__':
    main()
