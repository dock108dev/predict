"""Bounded owner-triggered verification of one captured Markets quote."""

import asyncio
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
import json
import re
from time import monotonic

from aiohttp import web

from app.collection.novig_experiment_depth import NovigExperimentDepth
from app.comparison.trade_preview import parse_amount
from app.diagnostics import failure
from app.research.novig_quote_check import ObservationUnavailable, UnsupportedObservation, verify_quote
from app.storage.store import connect

from .local_security import HEADERS


ROUTE = '/api/markets/novig-verify'
RECORDED_ROUTE = '/api/markets/novig-recorded'
RECORDED_LATEST_ROUTE = RECORDED_ROUTE + '-latest'
LATEST_ROUTE = '/api/markets/novig-verify-latest'
PAPER_ROUTE = '/api/markets/novig-verify-paper'
RETRY_AFTER = 2
REQUEST_SECONDS = 16
MAX_WAITERS = 4
IDENTITY = re.compile(r'[0-9a-f]{64}')
MODEL = ('reason', 'status', 'size_status', 'limit_price', 'full_size_supported', 'modeled_net_ev',
         'modeled_native_quantity', 'modeled_stake_usd', 'modeled_fee_usd', 'modeled_win_profit_usd')
BOOK = ('ask_price', 'available_best_ask_quantity', 'received_at', 'source_at', 'valid_until', 'sequence')
CLOCKS = ('requested_at', 'received_at', 'valid_until')


def _request_key(query, *, latest):
    allowed = {'offer', 'stake'} if latest else {'offer', 'revision', 'stake'}
    if set(query) - allowed or any(len(query.getall(key)) != 1 for key in query):
        raise ValueError('query')
    offer, revision = query.get('offer', ''), query.get('revision')
    if not IDENTITY.fullmatch(offer) or (not latest and not IDENTITY.fullmatch(revision or '')):
        raise ValueError('identity')
    amount = query.get('stake', '25')
    if re.fullmatch(r'[0-9]{1,9}/[1-9][0-9]{0,2}', amount):
        stake = Fraction(amount)
        if not 0 < stake <= 1_000_000 or 100 % stake.denominator:
            raise ValueError('stake')
    else:
        stake = parse_amount(amount)
    return (offer, revision), stake


def _pick(source, *keys):
    return {key: source[key] for key in keys if key in source} if source is not None else None


def _response(packet):
    """Keep displayed economics and clocks while omitting provider receipt bodies."""
    quote = packet['dashboard']
    result = _pick(packet, 'kind', 'offer_id', 'revision', 'as_of', 'observation_source',
                   'current_revision', 'current_authority', 'receipt_skew_seconds', 'reason')
    result['dashboard'] = dict(
        _pick(quote, 'game', 'selection', 'posted_odds', 'fair_odds', 'stake_usd', 'stake_ev_as_displayed'),
        book=_pick(quote.get('book'), *BOOK),
        native_market=_pick(quote.get('native_market'), 'family', 'period', 'side', 'line', 'native_start_at',
                            'event_id', 'market_id', 'outcome_id', 'opposite_outcome_id', 'payout_usd'),
        reference=_pick(quote.get('reference'), 'book', 'probability', 'fair_odds', 'selection_policy'),
        fee_mode=_pick(quote.get('fee_mode'), 'enabled', 'revision'),
        stake_calculation=_pick(quote.get('stake_calculation'), 'status', 'reason', 'basis_usd', 'net_ev_ratio'),
        recorded_net_win=_pick(quote.get('recorded_net_win'), *MODEL),
    )
    if production := packet.get('production'):
        book_fields = ('received_at', 'valid_until', 'sequence') if production.get('reason') else BOOK
        result['production'] = dict(
            _pick(production, 'evidence_kind', 'reason', 'available_purchase_usd', 'stake_supported',
                  'ask_change', 'contracts_change', 'minimum_sequence', 'evaluated_at',
                  'displayed_price_purchase_usd', 'displayed_price_stake_supported',
                  'displayed_price_contracts', 'displayed_price_contracts_change'),
            book=_pick(production.get('book'), *book_fields),
            book_receipt=_pick(production.get('book_receipt'), *CLOCKS),
            stake_model=_pick(production.get('stake_model'), *MODEL),
            net_win=_pick(production.get('net_win'), *MODEL),
        )
    if paper := packet.get('paper'):
        sizing = paper.get('sizing')
        summary = _pick(sizing, 'best_ask_ev', 'full_size_supported', 'reason')
        if sizing is not None:
            summary.update(
                full_size=_pick(sizing.get('full_size'), 'limit', 'quantity', 'depth', 'ev', 'effective_price',
                                'fee_bound', 'maximum_cash', 'minimum_net_win'),
                approval=_pick(sizing.get('approval'), 'matches', 'reason', 'limit', 'effective_price',
                               'cash_commitment_usd', 'modeled_ev'),
            )
        result['paper'] = dict(
            _pick(paper, 'status', 'reason', 'reference_status', 'evidence_kind', 'sequence', 'participant_basis'),
            book_receipt=_pick(paper.get('book_receipt'), *CLOCKS),
            levels=[_pick(level, 'price', 'quantity') for level in paper.get('levels', ())[:1]],
            sizing=summary,
        )
    return result


def _wire(value):
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError('Invalid Novig verification response value')


def _json(data, *, status=200, headers=None):
    return web.json_response(data, status=status, headers={**HEADERS, **(headers or {})},
                             dumps=lambda value: json.dumps(value, default=_wire, allow_nan=False))


@dataclass
class _Turn:
    key: tuple
    task: asyncio.Task
    waiters: int = 0


class _Verification:
    def __init__(self, probe='production'):
        self.probe = probe
        self.active = None
        self.next_start = 0
        self.missing_exact = None

    async def _read(self, key):
        identity, stake = key
        if self.probe in ('paper', 'recorded'):
            return _response(await verify_quote(None, identity, stake=stake, connector=connect, probe=self.probe))
        async with NovigExperimentDepth() as client:
            return _response(await verify_quote(client, identity, stake=stake, connector=connect, probe=self.probe))

    def _completed(self, task):
        if not task.cancelled():
            # A disconnected browser may leave nobody awaiting this task.
            error = task.exception()
            offer, revision = self.active.key[0]
            if revision is not None and isinstance(error, ObservationUnavailable):
                self.missing_exact = offer
        self.active = None

    async def request(self, request):
        latest = request.path in (LATEST_ROUTE, RECORDED_LATEST_ROUTE)
        try:
            key = _request_key(request.query, latest=latest)
        except ValueError:
            return _json({'reason': 'invalid_novig_verification_request'}, status=400)

        turn = self.active
        now = monotonic()
        if turn is None and (now >= self.next_start or latest and key[0][0] == self.missing_exact):
            self.missing_exact = None
            turn = self.active = _Turn(key, asyncio.create_task(self._read(key)))
            self.next_start = now + (0 if self.probe == 'recorded' else RETRY_AFTER)
            turn.task.add_done_callback(self._completed)
        if turn is None or turn.key != key or turn.waiters >= MAX_WAITERS:
            return _json({'reason': 'novig_verification_busy'}, status=503, headers={'Retry-After': str(RETRY_AFTER)})

        turn.waiters += 1
        try:
            async with asyncio.timeout(REQUEST_SECONDS):
                return _json(await asyncio.shield(turn.task))
        except ObservationUnavailable:
            return _json({'reason': 'novig_latest_quote_unavailable' if latest else 'novig_snapshot_unavailable'},
                         status=410)
        except UnsupportedObservation:
            return _json({'reason': 'novig_quote_outside_scope'}, status=422)
        except TimeoutError:
            return _json({'reason': 'novig_verification_timeout'}, status=504)
        except Exception as error:
            failure(__name__, 'novig_quote_verification', error)
            return _json({'reason': 'novig_verification_unavailable'}, status=503)
        finally:
            turn.waiters -= 1

    async def close(self, _app):
        if self.active:
            await asyncio.gather(self.active.task, return_exceptions=True)


def mount(app):
    recorded = _Verification('recorded')
    app.router.add_get(RECORDED_ROUTE, recorded.request, allow_head=False)
    app.router.add_get(RECORDED_LATEST_ROUTE, recorded.request, allow_head=False)
    app.on_shutdown.append(recorded.close)
    verifier = _Verification()
    paper = _Verification('paper')
    app.router.add_get(ROUTE, verifier.request, allow_head=False)
    app.router.add_get(LATEST_ROUTE, verifier.request, allow_head=False)
    app.router.add_get(PAPER_ROUTE, paper.request, allow_head=False)
    app.on_shutdown.append(verifier.close)
    app.on_shutdown.append(paper.close)
